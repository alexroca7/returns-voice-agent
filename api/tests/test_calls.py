"""Tests de POST /vapi/end-of-call (informe de fin de llamada de Vapi).

Los informes de ejemplo usan solo campos confirmados: los que documenta Vapi (message.type, call.id,
startedAt, endedAt, endedReason, cost, artifact.transcript, artifact.messages) y la forma REAL de los mensajes
de herramienta de `create_return`, copiada de una llamada de prueba del 2026-12-15 (REAL_*). De la herramienta
de transferencia solo se conoce lo que documenta Vapi: `toolCalls[].function.name`; su forma real aún no se ha
verificado con una llamada que transfiera.
"""
import copy
from datetime import datetime, timezone

import pytest

URL = "/vapi/end-of-call"

REPORT = {
    "message": {
        "type": "end-of-call-report",
        "call": {"id": "call-0001"},
        "startedAt": "2026-12-15T10:25:02.000Z",
        "endedAt": "2026-12-15T10:26:13.000Z",  # 71 s: 1 min 11 s
        "endedReason": "assistant-ended-call",
        "cost": 0.0775,
        "artifact": {
            "transcript": "AI: Hola, gracias por llamar a Venison.\nUser: Hola.",
            "messages": [
                {"role": "bot", "message": "Hola, gracias por llamar a Venison.", "time": 1795127450950, "secondsFromStart": 0.5},
                {"role": "user", "message": "Hola.", "time": 1795127455000, "secondsFromStart": 4.5},
            ],
        },
    }
}


# Mensajes reales (copiados de Vapi) de una llamada donde create_return registró una devolución.
REAL_CREATE_RETURN_CALL = {
    "role": "tool_calls",
    "time": 1797326759364,
    "message": "",
    "toolCalls": [
        {
            "id": "call_2wxi0WLWwWLM1LWon63X3LlV",
            "type": "function",
            "function": {
                "name": "create_return",
                "arguments": "{\n  \"order_id\": 9,\n  \"postal_code\": \"28005\",\n  \"resolution\": \"refund\",\n  \"reason\": \"Me ha quedado pequeña.\"\n}",
            },
        }
    ],
    "secondsFromStart": 58.118,
}
REAL_CREATE_RETURN_RESULT = {
    "name": "create_return",
    "role": "tool_call_result",
    "time": 1797326760058,
    "result": "{\n  \"registered\": true,\n  \"code\": \"registered\",\n  \"message\": \"Perfecto, he registrado tu devolución. El equipo te confirmará los plazos.\",\n  \"return_id\": 2\n}",
    "metadata": {
        "responseBody": {
            "code": "registered",
            "message": "Perfecto, he registrado tu devolución. El equipo te confirmará los plazos.",
            "return_id": 2,
            "registered": True,
        },
        "responseHeaders": {
            "date": "Tue, 15 Dec 2026 09:25:59 GMT",
            "server": "uvicorn",
            "connection": "keep-alive",
            "content-type": "application/json",
            "content-length": "142",
        },
    },
    "toolType": "apiRequest",
    "toolCallId": "call_2wxi0WLWwWLM1LWon63X3LlV",
    "secondsFromStart": 58.812,
}

def tool_call(name):
    return {"role": "tool_calls", "toolCalls": [{"id": "t1", "type": "function", "function": {"name": name, "arguments": "{}"}}]}


def tool_result(name, result):
    return {"role": "tool_call_result", "toolCallId": "t1", "name": name, "result": result}


def report(call_id="call-0001", messages=None):
    data = copy.deepcopy(REPORT)
    data["message"]["call"]["id"] = call_id
    if messages is not None:
        data["message"]["artifact"]["messages"] = messages
    return data


def all_calls(db):
    return db.execute(
        "SELECT vapi_call_id, started_at, ended_at, duration_seconds, ended_reason, cost, transcript, "
        "transferred, return_created FROM calls ORDER BY id"
    ).fetchall()


# ---------- Secreto ----------

def test_without_secret_is_401(anon_client, db):
    assert anon_client.post(URL, json=report()).status_code == 401
    assert all_calls(db) == []


def test_wrong_secret_is_401(anon_client, db):
    r = anon_client.post(URL, json=report(), headers={"X-Vapi-Secret": "otro"})
    assert r.status_code == 401
    assert all_calls(db) == []


def test_api_key_does_not_open_vapi_endpoint(client, db):
    """El secreto de Vapi es distinto de la X-API-Key: la clave del agente no sirve aquí."""
    assert client.post(URL, json=report()).status_code == 401
    assert all_calls(db) == []


def test_vapi_secret_does_not_open_the_rest_of_the_api(vapi_client):
    assert vapi_client.get("/orders/1").status_code == 401
    assert vapi_client.post("/returns/eligibility", json={"order_id": 1, "postal_code": "28001"}).status_code == 401


def test_secret_not_configured_is_503(anon_client, monkeypatch, db):
    monkeypatch.delenv("VAPI_SECRET")
    r = anon_client.post(URL, json=report(), headers={"X-Vapi-Secret": "lo-que-sea"})
    assert r.status_code == 503
    assert all_calls(db) == []


# ---------- Informe completo ----------

def test_saves_report_fields(vapi_client, db):
    r = vapi_client.post(URL, json=report())
    assert r.status_code == 200
    assert r.json() == {"status": "saved"}
    (row,) = all_calls(db)
    call_id, started, ended, duration, reason, cost, transcript, transferred, return_created = row
    assert call_id == "call-0001"
    # Mismo instante, sea cual sea la zona horaria con la que Postgres devuelva la fecha.
    assert started == datetime(2026, 12, 15, 10, 25, 2, tzinfo=timezone.utc)
    assert ended == datetime(2026, 12, 15, 10, 26, 13, tzinfo=timezone.utc)
    assert duration == 71.0
    assert reason == "assistant-ended-call"
    assert float(cost) == 0.0775
    assert transcript == "AI: Hola, gracias por llamar a Venison.\nUser: Hola."
    assert (transferred, return_created) == (False, False)


def test_same_report_twice_does_not_duplicate_and_returns_200(vapi_client, db):
    assert vapi_client.post(URL, json=report()).json() == {"status": "saved"}
    changed = report()
    changed["message"]["cost"] = 99  # un reenvío no debe pisar la fila ya guardada
    r = vapi_client.post(URL, json=changed)
    assert r.status_code == 200
    assert r.json() == {"status": "duplicate"}
    rows = all_calls(db)
    assert len(rows) == 1
    assert float(rows[0][5]) == 0.0775


def test_different_calls_are_two_rows(vapi_client, db):
    vapi_client.post(URL, json=report("call-a"))
    vapi_client.post(URL, json=report("call-b"))
    assert [row[0] for row in all_calls(db)] == ["call-a", "call-b"]


# ---------- transferred y return_created (deducidos de artifact.messages) ----------

def test_return_created_with_real_vapi_messages(vapi_client, db):
    messages = [REAL_CREATE_RETURN_CALL, REAL_CREATE_RETURN_RESULT]
    vapi_client.post(URL, json=report(messages=messages))
    (row,) = all_calls(db)
    assert (row[7], row[8]) == (False, True)


def test_return_created_when_create_return_succeeded(vapi_client, db):
    messages = [
        tool_call("create_return"),
        tool_result("create_return", '{"registered": true, "code": "registered", "message": "ok", "return_id": 2}'),
    ]
    vapi_client.post(URL, json=report(messages=messages))
    (row,) = all_calls(db)
    assert (row[7], row[8]) == (False, True)


def test_return_not_created_when_create_return_was_rejected(vapi_client, db):
    messages = [
        tool_call("create_return"),
        tool_result("create_return", '{"registered": false, "code": "already_returned", "message": "x", "return_id": null}'),
    ]
    vapi_client.post(URL, json=report(messages=messages))
    (row,) = all_calls(db)
    assert (row[7], row[8]) == (False, False)


def test_return_not_created_when_only_eligibility_was_checked(vapi_client, db):
    messages = [
        tool_call("check_eligibility"),
        tool_result("check_eligibility", '{"eligible": true, "code": "ok", "message": "x"}'),
    ]
    vapi_client.post(URL, json=report(messages=messages))
    (row,) = all_calls(db)
    assert (row[7], row[8]) == (False, False)


def test_transferred_when_agent_called_transfer_tool(vapi_client, db):
    vapi_client.post(URL, json=report(messages=[tool_call("transfer_call_tool")]))
    (row,) = all_calls(db)
    assert (row[7], row[8]) == (True, False)


def test_return_result_that_is_not_json_does_not_break(vapi_client, db):
    messages = [tool_call("create_return"), tool_result("create_return", "error raro, no es JSON")]
    assert vapi_client.post(URL, json=report(messages=messages)).status_code == 200
    (row,) = all_calls(db)
    assert row[8] is False


# ---------- Informes vacíos o raros ----------

def test_report_with_only_type_and_id_is_saved(vapi_client, db):
    """Una llamada que nunca conectó llega con casi todo vacío."""
    r = vapi_client.post(URL, json={"message": {"type": "end-of-call-report", "call": {"id": "call-vacia"}}})
    assert r.status_code == 200
    assert r.json() == {"status": "saved"}
    assert all_calls(db) == [("call-vacia", None, None, None, None, None, None, False, False)]


def test_report_with_nulls_and_empty_values_is_saved(vapi_client, db):
    data = {
        "message": {
            "type": "end-of-call-report",
            "call": {"id": "call-nulos"},
            "startedAt": None,
            "endedAt": "",
            "endedReason": None,
            "cost": None,
            "artifact": {"transcript": None, "messages": None},
        }
    }
    assert vapi_client.post(URL, json=data).status_code == 200
    assert all_calls(db) == [("call-nulos", None, None, None, None, None, None, False, False)]


def test_report_with_wrong_types_is_saved_without_breaking(vapi_client, db):
    data = {
        "message": {
            "type": "end-of-call-report",
            "call": {"id": "call-raros"},
            "startedAt": "ayer",
            "endedAt": 123,
            "endedReason": "fin\x00al",
            "cost": "mucho",
            "artifact": {"transcript": "hola\x00", "messages": ["no soy un dict", 5, {"toolCalls": "no"}]},
        }
    }
    assert vapi_client.post(URL, json=data).status_code == 200
    (row,) = all_calls(db)
    assert row[0] == "call-raros"
    assert row[1:6] == (None, None, None, "final", None)
    assert row[6] == "hola"
    assert (row[7], row[8]) == (False, False)


def test_end_before_start_leaves_duration_empty(vapi_client, db):
    data = report()
    data["message"]["endedAt"] = "2026-12-15T10:00:00.000Z"
    vapi_client.post(URL, json=data)
    (row,) = all_calls(db)
    assert row[3] is None


def test_other_message_types_are_ignored_with_200(vapi_client, db):
    r = vapi_client.post(URL, json={"message": {"type": "status-update", "call": {"id": "call-x"}}})
    assert r.status_code == 200
    assert r.json() == {"status": "ignored"}
    assert all_calls(db) == []


@pytest.mark.parametrize("call", [None, {}, {"id": ""}, {"id": 5}, "texto"])
def test_report_without_usable_call_id_is_422(vapi_client, db, call):
    r = vapi_client.post(URL, json={"message": {"type": "end-of-call-report", "call": call}})
    assert r.status_code == 422
    assert all_calls(db) == []


def test_body_that_is_not_an_object_is_422(vapi_client):
    assert vapi_client.post(URL, json=[1, 2]).status_code == 422
