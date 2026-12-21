ALTER TABLE uploads.sessions ADD COLUMN IF NOT EXISTS receipt jsonb;
ALTER TABLE uploads.sessions ADD COLUMN IF NOT EXISTS failure integer NOT NULL DEFAULT 0;
