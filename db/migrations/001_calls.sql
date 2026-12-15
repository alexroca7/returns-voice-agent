-- Migración 001: registro de llamadas (informe de fin de llamada de Vapi).
-- Para una base que ya existe. Se puede ejecutar más de una vez sin problema.
-- (Una base nueva ya la trae en schema.sql.)
CREATE TABLE IF NOT EXISTS calls (
    id SERIAL PRIMARY KEY,
    vapi_call_id TEXT NOT NULL UNIQUE,
    started_at TIMESTAMPTZ,
    ended_at TIMESTAMPTZ,
    duration_seconds DOUBLE PRECISION,
    ended_reason TEXT,
    cost NUMERIC(12, 6),
    transcript TEXT,
    transferred BOOLEAN NOT NULL DEFAULT FALSE,
    return_created BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
