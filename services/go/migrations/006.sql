-- Existing specs and fingerprints are unchanged. All new JSON fields use omitempty.
ALTER TABLE uploads.sessions
  ADD COLUMN IF NOT EXISTS multipart uuid,
  ADD COLUMN IF NOT EXISTS part_bytes integer CHECK(part_bytes=5242880),
  ADD COLUMN IF NOT EXISTS provider_id text,
  ADD COLUMN IF NOT EXISTS merged_version text;
CREATE TABLE IF NOT EXISTS uploads.parts (
  session_id uuid NOT NULL REFERENCES uploads.sessions(id),
  attempt uuid NOT NULL, part_no int NOT NULL CHECK(part_no BETWEEN 1 AND 10),
  byte_start bigint NOT NULL CHECK(byte_start=(part_no-1)*5242880),
  bytes int NOT NULL CHECK(bytes BETWEEN 1 AND 5242880),
  sha text NOT NULL CHECK(sha ~ '^[a-f0-9]{64}$'),
  created timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(session_id, attempt, part_no)
);
ALTER TABLE uploads.batches ADD COLUMN IF NOT EXISTS status text NOT NULL DEFAULT 'active'
  CHECK(status IN ('active','paused','cancelled'));
CREATE TABLE IF NOT EXISTS uploads.controls (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  batch uuid REFERENCES uploads.batches(id), session_id uuid REFERENCES uploads.sessions(id),
  actor uuid NOT NULL, action text NOT NULL CHECK(action IN ('pause','resume','cancel')),
  affected int NOT NULL, created timestamptz NOT NULL DEFAULT now(),
  CHECK(num_nonnulls(batch,session_id)=1)
);
