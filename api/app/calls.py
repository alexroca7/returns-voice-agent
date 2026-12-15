"""Registro de llamadas: recibe el informe de fin de llamada (end-of-call-report) de Vapi."""
import json
import os
import secrets
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Security
from fastapi.security import APIKeyHeader

from app.db import get_connection

# Nombres de las herramientas en Vapi (ver docs/VAPI.md).
TRANSFER_TOOL = "transfer_call_tool"
CREATE_RETURN_TOOL = "create_return"

# Secreto propio de este endpoint, distinto de API_KEY. Vapi lo envía en esta cabecera.
# scheme_name propio: sin él, FastAPI lo llamaría "APIKeyHeader" igual que el de X-API-Key y se pisarían
# en /docs (el botón Authorize dejaría de servir para la X-API-Key).
vapi_secret_header = APIKeyHeader(name="X-Vapi-Secret", scheme_name="VapiSecret", auto_error=False)


def verify_vapi_secret(key: str | None = Security(vapi_secret_header)) -> None:
    secret = os.environ.get("VAPI_SECRET")
    if not secret:
        # Sin secreto configurado el endpoint no acepta nada (ni siquiera falla "abierto").
        raise HTTPException(status_code=503, detail="VAPI_SECRET no está configurado")
    if key is None or not secrets.compare_digest(key.encode(), secret.encode()):
        raise HTTPException(status_code=401, detail="Secreto de Vapi inválido o ausente")


router = APIRouter()


# --- Lectura tolerante del informe: cualquier campo puede faltar, ser null o venir raro. ---

def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str | None:
    # Postgres no admite el carácter NUL en un texto.
    return value.replace("\x00", "") if isinstance(value, str) else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _datetime(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _called_tools(messages: list) -> set[str]:
    """Nombres de las herramientas que aparecen en los mensajes (llamadas y resultados)."""
    names = set()
    for item in messages:
        item = _dict(item)
        tool_calls = item.get("toolCalls")
        for tool_call in tool_calls if isinstance(tool_calls, list) else []:
            name = _dict(_dict(tool_call).get("function")).get("name")
            if isinstance(name, str):
                names.add(name)
        if isinstance(item.get("toolCallId"), str) and isinstance(item.get("name"), str):
            names.add(item["name"])  # mensaje con el resultado de una herramienta
    return names


def _return_was_created(messages: list) -> bool:
    """True si algún resultado de create_return dice que la devolución quedó registrada."""
    for item in messages:
        item = _dict(item)
        if item.get("name") != CREATE_RETURN_TOOL or "result" not in item:
            continue
        result = item["result"]
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except ValueError:
                continue
        if _dict(result).get("registered") is True:
            return True
    return False


@router.post("/vapi/end-of-call", dependencies=[Depends(verify_vapi_secret)])
def end_of_call(payload: dict[str, Any] = Body(...)):
    message = _dict(payload.get("message"))
    if message.get("type") != "end-of-call-report":
        # Vapi puede enviar otros tipos de mensaje a la misma URL: se ignoran con 200.
        return {"status": "ignored"}

    call_id = _dict(message.get("call")).get("id")
    if not isinstance(call_id, str) or not call_id.strip():
        # Sin id no se puede guardar ni detectar duplicados.
        raise HTTPException(status_code=422, detail="El informe no trae call.id")

    started_at = _datetime(message.get("startedAt"))
    ended_at = _datetime(message.get("endedAt"))
    duration = None
    if started_at and ended_at and ended_at >= started_at:
        duration = (ended_at - started_at).total_seconds()

    artifact = _dict(message.get("artifact"))
    messages = artifact.get("messages")
    messages = messages if isinstance(messages, list) else []

    with get_connection() as conn:
        row = conn.execute(
            """
            INSERT INTO calls (vapi_call_id, started_at, ended_at, duration_seconds,
                               ended_reason, cost, transcript, transferred, return_created)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (vapi_call_id) DO NOTHING
            RETURNING id
            """,
            (
                _text(call_id.strip()),
                started_at,
                ended_at,
                duration,
                _text(message.get("endedReason")),
                _number(message.get("cost")),
                _text(artifact.get("transcript")),
                TRANSFER_TOOL in _called_tools(messages),
                _return_was_created(messages),
            ),
        ).fetchone()
    return {"status": "saved" if row else "duplicate"}
