-- Migración 002: clasificación de cada llamada y seguimiento por un operador (dashboard).
-- Para una base que ya tiene la tabla `calls` (migración 001). Se puede ejecutar más de una vez.
ALTER TABLE calls
    ADD COLUMN IF NOT EXISTS order_id INTEGER,
    ADD COLUMN IF NOT EXISTS last_check_code TEXT,
    ADD COLUMN IF NOT EXISTS outcome TEXT,
    ADD COLUMN IF NOT EXISTS follow_up_status TEXT NOT NULL DEFAULT 'none',
    ADD COLUMN IF NOT EXISTS follow_up_note TEXT,
    ADD COLUMN IF NOT EXISTS follow_up_updated_at TIMESTAMPTZ;

ALTER TABLE calls DROP CONSTRAINT IF EXISTS calls_follow_up_status_check;
ALTER TABLE calls ADD CONSTRAINT calls_follow_up_status_check
    CHECK (follow_up_status IN ('none', 'pending', 'done'));

CREATE INDEX IF NOT EXISTS calls_follow_up_idx ON calls (follow_up_status);

-- Llamadas ya guardadas antes de esta migración: se clasifican con lo que ya sabemos.
UPDATE calls
SET outcome = CASE WHEN return_created THEN 'return_created' WHEN transferred THEN 'transferred' END,
    follow_up_status = CASE WHEN transferred THEN 'pending' ELSE follow_up_status END
WHERE outcome IS NULL;
