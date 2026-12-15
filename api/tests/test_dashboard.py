"""Dashboard del operador: clasificación de llamadas, protección con clave propia, métricas y cola."""
import json

import pytest

from tests.test_calls import URL, report

API = "/dashboard/api"


def check_call(order_id=3, postal="08002"):
    args = json.dumps({"order_id": order_id, "postal_code": postal})
    return {"role": "tool_calls", "toolCalls": [{"id": "c1", "type": "function", "function": {"name": "check_eligibility", "arguments": args}}]}


def check_result(code):
    return {"role": "tool_call_result", "toolCallId": "c1", "name": "check_eligibility", "result": json.dumps({"eligible": code == "ok", "code": code})}


def create_call(order_id=3):
    args = json.dumps({"order_id": order_id, "postal_code": "08002", "reason": "talla", "resolution": "refund"})
    return {"role": "tool_calls", "toolCalls": [{"id": "r1", "type": "function", "function": {"name": "create_return", "arguments": args}}]}


def create_result():
    return {"role": "tool_call_result", "toolCallId": "r1", "name": "create_return", "result": json.dumps({"registered": True})}


def transfer_call():
    return {"role": "tool_calls", "toolCalls": [{"id": "x1", "type": "function", "function": {"name": "transfer_call_tool", "arguments": "{}"}}]}


def send(vapi_client, call_id, messages):
    assert vapi_client.post(URL, json=report(call_id, messages)).json()["status"] == "saved"


def row(db, call_id):
    return db.execute(
        "SELECT outcome, order_id, last_check_code, follow_up_status FROM calls WHERE vapi_call_id = %s", (call_id,)
    ).fetchone()


# ---------- Clasificación al guardar ----------

@pytest.mark.parametrize(
    "messages, expected",
    [
        ([check_call(3), check_result("ok"), create_call(3), create_result()], ("return_created", 3, "ok", "none")),
        ([check_call(3), check_result("ok"), transfer_call()], ("transferred", 3, "ok", "pending")),
        ([check_call(999), check_result("not_found")], ("order_not_found", 999, "not_found", "pending")),
        ([check_call(3), check_result("ok")], ("abandoned", 3, "ok", "pending")),
        ([check_call(2), check_result("expired")], ("rejected", 2, "expired", "none")),
        ([check_call(4), check_result("outlet")], ("rejected", 4, "outlet", "none")),
        ([check_call(8), check_result("already_returned")], ("rejected", 8, "already_returned", "none")),
        ([], ("no_request", None, None, "none")),
        ([check_call(3)], ("no_result", 3, None, "pending")),
    ],
)
def test_call_is_classified(vapi_client, db, messages, expected):
    send(vapi_client, "c-1", messages)
    assert row(db, "c-1") == expected


def test_last_check_wins(vapi_client, db):
    send(vapi_client, "c-1", [check_call(999), check_result("not_found"), check_call(3), check_result("ok"), create_call(3), create_result()])
    assert row(db, "c-1") == ("return_created", 3, "ok", "none")


def test_weird_arguments_do_not_break_ingestion(vapi_client, db):
    bad = {"role": "tool_calls", "toolCalls": [{"function": {"name": "check_eligibility", "arguments": "no es json"}}, {"function": {"name": "create_return", "arguments": json.dumps({"order_id": 10**12})}}]}
    send(vapi_client, "c-1", [bad, "texto suelto", None])
    assert row(db, "c-1")[1] is None


# ---------- Protección ----------

PROTECTED = [("get", "/summary"), ("get", "/calls"), ("get", "/calls/1"), ("get", "/insights"), ("patch", "/calls/1/follow-up")]


@pytest.mark.parametrize("method, path", PROTECTED)
def test_data_without_key_is_401(anon_client, method, path):
    assert getattr(anon_client, method)(API + path, **({"json": {"status": "done"}} if method == "patch" else {})).status_code == 401


@pytest.mark.parametrize("method, path", PROTECTED)
def test_api_key_and_vapi_secret_do_not_open_dashboard(client, vapi_client, method, path):
    kwargs = {"json": {"status": "done"}} if method == "patch" else {}
    assert getattr(client, method)(API + path, **kwargs).status_code == 401
    assert getattr(vapi_client, method)(API + path, **kwargs).status_code == 401


def test_dashboard_key_does_not_open_the_rest(dash_client):
    assert dash_client.get("/orders/1").status_code == 401
    assert dash_client.post("/vapi/end-of-call", json=report()).status_code == 401


def test_key_not_configured_is_503(anon_client, monkeypatch):
    monkeypatch.delenv("DASHBOARD_KEY")
    assert anon_client.get(API + "/summary", headers={"X-Dashboard-Key": "x"}).status_code == 503


def test_page_is_served_without_data(anon_client):
    r = anon_client.get("/dashboard")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "Venison" in r.text and "Operaciones" in r.text


# ---------- Métricas y cola ----------

def seed_calls(vapi_client):
    send(vapi_client, "a", [check_call(3), check_result("ok"), create_call(3), create_result()])
    send(vapi_client, "b", [check_call(999), check_result("not_found")])
    send(vapi_client, "c", [check_call(3), check_result("ok"), transfer_call()])
    send(vapi_client, "d", [check_call(2), check_result("expired")])


def test_summary(vapi_client, dash_client):
    seed_calls(vapi_client)
    s = dash_client.get(API + "/summary").json()
    assert s["total_calls"] == 4 and s["returns_created"] == 1 and s["pending_follow_ups"] == 2
    assert s["resolved_without_human_pct"] == 75.0
    assert {o["outcome"]: o["count"] for o in s["outcomes"]} == {"return_created": 1, "order_not_found": 1, "transferred": 1, "rejected": 1}
    assert sum(d["count"] for d in s["calls_by_day"]) == 4


def test_summary_has_previous_period_and_escalation(vapi_client, dash_client, db):
    seed_calls(vapi_client)
    db.execute("UPDATE calls SET started_at = NOW() - interval '40 days' WHERE vapi_call_id IN ('a', 'b')")
    db.commit()
    s = dash_client.get(API + "/summary?days=30").json()
    assert s["total_calls"] == 2 and s["transferred_pct"] == 50.0
    assert s["previous"]["total_calls"] == 2 and s["previous"]["returns_created"] == 1
    assert dash_client.get(API + "/summary?days=7").json()["previous"]["total_calls"] == 0


def test_queue_filters_by_order_and_days(vapi_client, dash_client, db):
    seed_calls(vapi_client)
    assert dash_client.get(API + "/calls?follow_up=all&order_id=3").json()["total"] == 2
    assert dash_client.get(API + "/calls?follow_up=all&order_id=0").status_code == 422
    db.execute("UPDATE calls SET started_at = NOW() - interval '40 days' WHERE vapi_call_id = 'a'")
    db.commit()
    assert dash_client.get(API + "/calls?follow_up=all&days=30").json()["total"] == 3


def test_summary_without_calls(dash_client):
    s = dash_client.get(API + "/summary").json()
    assert s["total_calls"] == 0 and s["resolved_without_human_pct"] is None and s["outcomes"] == []


def test_summary_validates_days(dash_client):
    assert dash_client.get(API + "/summary?days=0").status_code == 422
    assert dash_client.get(API + "/summary?days=abc").status_code == 422


def test_queue_defaults_to_pending_and_can_be_filtered(vapi_client, dash_client):
    seed_calls(vapi_client)
    pending = dash_client.get(API + "/calls").json()
    assert pending["total"] == 2 and {c["outcome"] for c in pending["calls"]} == {"order_not_found", "transferred"}
    assert "transcript" not in pending["calls"][0]
    assert dash_client.get(API + "/calls?follow_up=all").json()["total"] == 4
    assert dash_client.get(API + "/calls?follow_up=all&outcome=rejected").json()["total"] == 1
    assert dash_client.get(API + "/calls?follow_up=raro").status_code == 422


def test_call_detail_has_transcript(vapi_client, dash_client):
    seed_calls(vapi_client)
    call_id = dash_client.get(API + "/calls?follow_up=all").json()["calls"][0]["id"]
    detail = dash_client.get(f"{API}/calls/{call_id}").json()
    assert "transcript" in detail and detail["vapi_call_id"]
    assert dash_client.get(API + "/calls/99999").status_code == 404


def test_operator_can_close_a_call_with_a_note(vapi_client, dash_client):
    seed_calls(vapi_client)
    call_id = dash_client.get(API + "/calls").json()["calls"][0]["id"]
    r = dash_client.patch(f"{API}/calls/{call_id}/follow-up", json={"status": "done", "note": "  Llamé al cliente  "})
    assert r.status_code == 200 and r.json()["follow_up_note"] == "Llamé al cliente"
    assert dash_client.get(API + "/calls").json()["total"] == 1
    done = dash_client.get(API + "/calls?follow_up=done").json()["calls"][0]
    assert done["id"] == call_id and done["follow_up_note"] == "Llamé al cliente" and done["follow_up_updated_at"]
    assert dash_client.get(API + "/summary").json()["pending_follow_ups"] == 1


def test_follow_up_validation(vapi_client, dash_client):
    seed_calls(vapi_client)
    call_id = dash_client.get(API + "/calls").json()["calls"][0]["id"]
    assert dash_client.patch(f"{API}/calls/{call_id}/follow-up", json={"status": "otro"}).status_code == 422
    assert dash_client.patch(f"{API}/calls/{call_id}/follow-up", json={"status": "done", "note": "x" * 1001}).status_code == 422
    assert dash_client.patch(f"{API}/calls/99999/follow-up", json={"status": "done"}).status_code == 404


def test_insights_group_unresolved_calls(vapi_client, dash_client):
    seed_calls(vapi_client)
    items = {i["outcome"]: i for i in dash_client.get(API + "/insights").json()["insights"]}
    assert set(items) == {"order_not_found", "transferred", "rejected"}
    assert items["order_not_found"]["count"] == 1 and len(items["order_not_found"]["call_ids"]) == 1
    assert dash_client.get(API + "/insights?days=0").status_code == 422
