-- Run via psql -v target=paused, then -v target=go or -v target=legacy.
-- A paused interval is mandatory. A transfer may finish staging while paused.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SELECT mode FROM uploads.writer WHERE singleton FOR UPDATE;
SELECT set_config('uploads.target', :'target', true);
DO $$
DECLARE requested text := current_setting('uploads.target');
BEGIN
  IF requested NOT IN ('go','paused','legacy') THEN RAISE EXCEPTION 'invalid writer'; END IF;
  IF requested <> 'paused' THEN
    IF (SELECT mode FROM uploads.writer WHERE singleton) NOT IN ('paused',requested)
      THEN RAISE EXCEPTION 'pause writes first'; END IF;
    IF EXISTS (SELECT 1 FROM uploads.sessions WHERE state IN ('receiving','submitting','unknown','legacy_pending'))
      THEN RAISE EXCEPTION 'resolve in-flight operations first'; END IF;
  END IF;
  UPDATE uploads.writer SET mode=requested WHERE singleton;
END
$$;
COMMIT;
