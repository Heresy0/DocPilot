package relay

import (
	"context"
	"log/slog"

	"github.com/jackc/pgx/v5"
)

// Only compiled-in names can be selected. The leases on the legacy import
// and shared tables have the same semantics.
func (c claim) table() string {
	if c.shared {
		return "public.outbox_events"
	}
	return "uploads.outbox"
}

// A read through a union cannot use FOR UPDATE. Lock the physical row
// conditionally instead. Two replicas selecting the same event cannot both
// acquire the same generation. No pool connection is held for the confirm.
func (c claim) acquire(ctx context.Context, tx pgx.Tx) (bool, error) {
	tag, err := tx.Exec(ctx, `UPDATE `+c.table()+` SET claim=claim+1,attempts=attempts+1,
    lease_until=observed.ts+interval '15 seconds'
    FROM (SELECT clock_timestamp() AS ts) observed
    WHERE event_id=$1 AND claim=$2 AND published_at IS NULL AND isolated_at IS NULL
    AND available_at<=observed.ts AND (lease_until IS NULL OR lease_until<=observed.ts)`, c.ID, c.number-1)
	return tag.RowsAffected() == 1, err
}

func (c claim) isolate(ctx context.Context, tx pgx.Tx) error {
	tag, err := tx.Exec(ctx, `UPDATE `+c.table()+` SET isolated_at=clock_timestamp(),lease_until=NULL,last_error='invalid_event'
   WHERE event_id=$1 AND claim=$2 AND published_at IS NULL AND isolated_at IS NULL
   AND (lease_until IS NULL OR lease_until<=now())`, c.ID, c.number-1)
	if err != nil {
		return err
	}
	if err = tx.Commit(ctx); err == nil && tag.RowsAffected() != 0 {
		slog.Error("isolated invalid event", "event", c.ID)
	}
	return err
}

// Unsupported schemas or types cannot select a publishing lane. Quarantine
// them independently of AMQP availability or pauses in the valid lanes.
func (s Service) IsolateUnsupported(ctx context.Context) error {
	rows, err := s.DB.Query(ctx, `WITH bad AS (
    SELECT event_id FROM public.outbox_events
     WHERE published_at IS NULL AND isolated_at IS NULL
       AND (schema_version<>1 OR event_type NOT IN ('single','batch','document'))
       AND (lease_until IS NULL OR lease_until<=now())
     ORDER BY event_id LIMIT 32 FOR UPDATE SKIP LOCKED)
   UPDATE public.outbox_events o SET isolated_at=clock_timestamp(),lease_until=NULL,last_error='invalid_event'
   FROM bad b WHERE o.event_id=b.event_id RETURNING o.event_id::text`)
	if err != nil {
		return err
	}
	ids, err := pgx.CollectRows(rows, pgx.RowTo[string])
	if err != nil {
		return err
	}
	for _, id := range ids {
		slog.Error("isolated unsupported event", "event", id)
	}
	return nil
}
