"""Dashboard del operador: métricas de las llamadas, cola de seguimiento y mejoras sugeridas para el agente.

- La página (`GET /dashboard`) es HTML sin datos y está abierta; los datos salen de `/dashboard/api/...`.
- Esos endpoints exigen la cabecera `X-Dashboard-Key` (variable DASHBOARD_KEY): un secreto distinto de la
  `X-API-Key` del agente y del `X-Vapi-Secret` de Vapi, para que cada puerta tenga su propia llave.
"""
import os
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Security
from fastapi.responses import HTMLResponse
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field

from app.db import get_connection

dashboard_key_header = APIKeyHeader(name="X-Dashboard-Key", scheme_name="DashboardKey", auto_error=False)


def verify_dashboard_key(key: str | None = Security(dashboard_key_header)) -> None:
    secret = os.environ.get("DASHBOARD_KEY")
    if not secret:
        raise HTTPException(status_code=503, detail="DASHBOARD_KEY no está configurado")
    if key is None or not secrets.compare_digest(key.encode(), secret.encode()):
        raise HTTPException(status_code=401, detail="Clave del dashboard inválida o ausente")


router = APIRouter()
api = APIRouter(prefix="/dashboard/api", dependencies=[Depends(verify_dashboard_key)])

PAGE = Path(__file__).parent / "static" / "dashboard.html"


@router.get("/dashboard", include_in_schema=False, response_class=HTMLResponse)
def dashboard_page():
    return PAGE.read_text(encoding="utf-8")


WHEN = "COALESCE(started_at, created_at)"
WINDOW = f"{WHEN} >= NOW() - make_interval(days => %s)"


def _float(value: Any, digits: int = 4) -> float | None:
    return None if value is None else round(float(value), digits)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


# ---------- Métricas ----------

def _kpis(conn, clause: str, params: tuple) -> dict:
    total, without_human, returns, transferred, avg_duration, avg_cost, sum_cost = conn.execute(
        f"""
        SELECT count(*), count(*) FILTER (WHERE NOT transferred), count(*) FILTER (WHERE return_created),
               count(*) FILTER (WHERE transferred), avg(duration_seconds), avg(cost), COALESCE(sum(cost), 0)
        FROM calls WHERE {clause}
        """,
        params,
    ).fetchone()
    return {
        "total_calls": total,
        "resolved_without_human_pct": round(100 * without_human / total, 1) if total else None,
        "transferred_pct": round(100 * transferred / total, 1) if total else None,
        "returns_created": returns,
        "avg_duration_seconds": _float(avg_duration, 1),
        "avg_cost": _float(avg_cost),
        "total_cost": _float(sum_cost),
    }


@api.get("/summary")
def summary(days: int = Query(30, ge=1, le=365)):
    with get_connection() as conn:
        current = _kpis(conn, WINDOW, (days,))
        # El periodo anterior, del mismo tamaño, para poder comparar.
        previous = _kpis(
            conn,
            f"{WHEN} >= NOW() - make_interval(days => %s) AND {WHEN} < NOW() - make_interval(days => %s)",
            (2 * days, days),
        )
        outcomes = conn.execute(
            f"SELECT COALESCE(outcome, 'unknown'), count(*) FROM calls WHERE {WINDOW} GROUP BY 1 ORDER BY 2 DESC, 1",
            (days,),
        ).fetchall()
        codes = conn.execute(
            f"SELECT last_check_code, count(*) FROM calls WHERE {WINDOW} AND last_check_code IS NOT NULL "
            "GROUP BY 1 ORDER BY 2 DESC, 1",
            (days,),
        ).fetchall()
        reasons = conn.execute(
            f"SELECT COALESCE(ended_reason, 'unknown'), count(*) FROM calls WHERE {WINDOW} GROUP BY 1 ORDER BY 2 DESC, 1",
            (days,),
        ).fetchall()
        by_day = conn.execute(
            f"SELECT ({WHEN} AT TIME ZONE 'UTC')::date, count(*) FROM calls WHERE {WINDOW} GROUP BY 1 ORDER BY 1",
            (days,),
        ).fetchall()
        pending = conn.execute("SELECT count(*) FROM calls WHERE follow_up_status = 'pending'").fetchone()[0]
    return {
        "days": days,
        **current,
        "previous": previous,
        "pending_follow_ups": pending,
        "outcomes": [{"outcome": o, "count": c} for o, c in outcomes],
        "eligibility_codes": [{"code": k, "count": c} for k, c in codes],
        "ended_reasons": [{"reason": r, "count": c} for r, c in reasons],
        "calls_by_day": [{"day": d.isoformat(), "count": c} for d, c in by_day],
    }


# ---------- Cola del operador ----------

LIST_COLUMNS = (
    "id, vapi_call_id, started_at, duration_seconds, ended_reason, cost, outcome, order_id, last_check_code, "
    "transferred, return_created, follow_up_status, follow_up_note, follow_up_updated_at"
)


def _call(row: tuple, with_transcript: bool = False) -> dict:
    keys = [k.strip() for k in LIST_COLUMNS.split(",")]
    call = dict(zip(keys, row))
    call["started_at"] = _iso(call["started_at"])
    call["follow_up_updated_at"] = _iso(call["follow_up_updated_at"])
    call["cost"] = _float(call["cost"])
    call["duration_seconds"] = _float(call["duration_seconds"], 1)
    if with_transcript:
        call["transcript"] = row[len(keys)]
    return call


@api.get("/calls")
def list_calls(
    follow_up: Literal["pending", "done", "none", "all"] = "pending",
    outcome: str | None = Query(None, max_length=40),
    order_id: int | None = Query(None, ge=1, le=2**31 - 1),
    days: int | None = Query(None, ge=1, le=365),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    where, params = [], []
    if follow_up != "all":
        where.append("follow_up_status = %s")
        params.append(follow_up)
    if outcome:
        where.append("outcome = %s")
        params.append(outcome)
    if order_id is not None:
        where.append("order_id = %s")
        params.append(order_id)
    if days is not None:
        where.append(WINDOW)
        params.append(days)
    clause = "WHERE " + " AND ".join(where) if where else ""
    with get_connection() as conn:
        rows = conn.execute(
            f"SELECT {LIST_COLUMNS} FROM calls {clause} ORDER BY {WHEN} DESC, id DESC LIMIT %s OFFSET %s",
            (*params, limit, offset),
        ).fetchall()
        total = conn.execute(f"SELECT count(*) FROM calls {clause}", params).fetchone()[0]
    return {"total": total, "calls": [_call(r) for r in rows]}


@api.get("/calls/{call_id}")
def get_call(call_id: int):
    with get_connection() as conn:
        row = conn.execute(f"SELECT {LIST_COLUMNS}, transcript FROM calls WHERE id = %s", (call_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Llamada no encontrada")
    return _call(row, with_transcript=True)


class FollowUp(BaseModel):
    status: Literal["none", "pending", "done"]
    note: str | None = Field(None, max_length=1000)


@api.patch("/calls/{call_id}/follow-up")
def update_follow_up(call_id: int, body: FollowUp):
    note = body.note.replace("\x00", "").strip() if body.note else None
    with get_connection() as conn:
        row = conn.execute(
            """
            UPDATE calls SET follow_up_status = %s, follow_up_note = %s, follow_up_updated_at = NOW()
            WHERE id = %s RETURNING id
            """,
            (body.status, note or None, call_id),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Llamada no encontrada")
    return {"id": call_id, "follow_up_status": body.status, "follow_up_note": note or None}


# ---------- Mejoras sugeridas para el agente (reglas simples, sin IA) ----------

INSIGHTS = [
    ("order_not_found", "El agente no encontró el pedido",
     "Revisar cómo capta el número de pedido y el código postal (por ejemplo, confirmar mejor lo entendido) o ofrecer "
     "otra vía cuando falla tres veces."),
    ("abandoned", "Pedido devolvible, pero el cliente no registró la devolución",
     "Mirar en la transcripción en qué punto se pierde al cliente: la elección de reembolso o cambio, el motivo "
     "o una pregunta que el agente no supo contestar."),
    ("transferred", "El cliente pidió hablar con una persona",
     "Leer los motivos: si se repiten, añadir esa respuesta al prompt o crear una herramienta para resolverlo."),
    ("no_result", "La comprobación del pedido no dio un resultado",
     "Revisar posibles fallos de la API o de la herramienta en esas llamadas."),
    ("no_request", "El cliente colgó o habló de otra cosa sin llegar a consultar un pedido",
     "Revisar el saludo y las primeras preguntas, y qué temas ajenos a las devoluciones plantean los clientes."),
    ("rejected", "El pedido no se podía devolver por la política",
     "Si son muchos, valorar explicar antes la política (30 días, sin outlet) o comunicarla mejor al comprar."),
]


@api.get("/insights")
def insights(days: int = Query(30, ge=1, le=365)):
    result = []
    with get_connection() as conn:
        for outcome, title, suggestion in INSIGHTS:
            count, ids = conn.execute(
                f"""
                SELECT count(*), COALESCE((array_agg(id ORDER BY {WHEN} DESC))[1:5], '{{}}')
                FROM calls WHERE {WINDOW} AND outcome = %s
                """,
                (days, outcome),
            ).fetchone()
            if count:
                result.append({"outcome": outcome, "title": title, "suggestion": suggestion, "count": count, "call_ids": ids})
    result.sort(key=lambda item: -item["count"])
    return {"days": days, "insights": result}
