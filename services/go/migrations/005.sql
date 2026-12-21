-- Retain a conservative reservation for every possibly persisted transfer.
ALTER TABLE uploads.sessions ADD COLUMN IF NOT EXISTS transfers integer NOT NULL DEFAULT 0 CHECK (transfers>=0);
UPDATE uploads.sessions SET transfers=1 WHERE object_key IS NOT NULL AND transfers=0;
