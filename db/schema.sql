-- Clientes de la tienda
CREATE TABLE customers (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    postal_code TEXT NOT NULL
);

-- Pedidos
CREATE TABLE orders (
    id SERIAL PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    product_name TEXT NOT NULL,
    is_outlet BOOLEAN NOT NULL DEFAULT FALSE,
    order_date DATE NOT NULL
);

-- Devoluciones
-- UNIQUE en order_id: un pedido solo puede tener una devolución.
-- CHECK en status: solo se permiten estados conocidos.
CREATE TABLE returns (
    id SERIAL PRIMARY KEY,
    order_id INTEGER NOT NULL UNIQUE REFERENCES orders(id),
    reason TEXT,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected')),
    resolution TEXT CHECK (resolution IN ('refund', 'exchange')),
    created_at TIMESTAMP NOT NULL DEFAULT NOW()
);

-- Llamadas atendidas por el agente (la rellena el informe de fin de llamada de Vapi).
-- vapi_call_id UNIQUE: si el mismo informe llega dos veces, no se duplica la fila.
-- Las columnas que pueden venir vacías en el informe no llevan NOT NULL.
-- Misma definición que db/migrations/001_calls.sql y 002_call_followup.sql (esas son para bases que ya existen).
CREATE TABLE calls (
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
    -- Clasificación (la calcula la API al guardar el informe) y seguimiento del operador (dashboard).
    order_id INTEGER,
    last_check_code TEXT,
    outcome TEXT,
    follow_up_status TEXT NOT NULL DEFAULT 'none'
        CHECK (follow_up_status IN ('none', 'pending', 'done')),
    follow_up_note TEXT,
    follow_up_updated_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX calls_follow_up_idx ON calls (follow_up_status);