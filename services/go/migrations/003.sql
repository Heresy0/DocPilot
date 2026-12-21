CREATE TABLE IF NOT EXISTS uploads.batches (
 id uuid PRIMARY KEY, tenant uuid NOT NULL, actor uuid NOT NULL, library uuid NOT NULL,
 request_key text NOT NULL, digest text NOT NULL, created timestamptz NOT NULL DEFAULT now(),
 confirmed timestamptz, UNIQUE(tenant,actor,request_key)
);
CREATE TABLE IF NOT EXISTS uploads.items (
 batch uuid REFERENCES uploads.batches(id), row_key text, ordinal integer NOT NULL,
 spec jsonb NOT NULL, issue text NOT NULL, session_id uuid UNIQUE REFERENCES uploads.sessions(id),
 revision int NOT NULL DEFAULT 1, PRIMARY KEY(batch,row_key), UNIQUE(batch,ordinal)
);
CREATE TABLE IF NOT EXISTS uploads.revisions(
 batch uuid, row_key text, revision integer, original uuid REFERENCES uploads.sessions(id),
 PRIMARY KEY(batch,row_key,revision), FOREIGN KEY(batch,row_key) REFERENCES uploads.items(batch,row_key)
);
