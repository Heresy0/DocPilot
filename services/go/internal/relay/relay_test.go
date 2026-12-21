package relay

import (
	"context"
	"errors"
	"os"
	"testing"
	"time"

	"github.com/google/uuid"

	"docpilot/upload/internal/broker"
	"docpilot/upload/internal/events"
	"docpilot/upload/internal/runtimecfg"
)

func TestReason(t *testing.T) {
	for err, want := range map[error]string{nil: "", broker.ErrReturn: "returned", broker.ErrNack: "nack", context.DeadlineExceeded: "unconfirmed", errors.New("do not store raw error"): "unconfirmed"} {
		if reason(err) != want {
			t.Fatal("unbounded error persisted")
		}
	}
}

type publishFunc func(context.Context, events.Envelope) error

func (f publishFunc) Publish(ctx context.Context, e events.Envelope) error { return f(ctx, e) }

// The gated disposable project must contain exactly one pending, due event
// per source with both subscriptions and the regular relay stopped. No broker
// secret or document payload is provided by the host test process.
func TestLabOutbox(t *testing.T) {
	if os.Getenv("DOCPILOT_ISOLATED_RELAY") != "1" {
		t.Skip("private isolated DB and AMQP only")
	}
	db := runtimecfg.Database(t.Context())
	t.Cleanup(db.Close)
	s := Service{DB: db}
	for _, kind := range []string{events.Single, events.Batch, events.Document} {
		t.Run(kind, func(t *testing.T) {
			t.Parallel()
			ctx := t.Context()
			var id string
			var leased bool
			table, col := "uploads.outbox", "event_id"
			if kind == events.Document {
				table, col = "public.contract_outbox", "id"
			}
			var shared bool
			if err := db.QueryRow(ctx, "SELECT EXISTS(SELECT FROM public.outbox_events WHERE event_type=$1 AND published_at IS NULL AND isolated_at IS NULL)", kind).Scan(&shared); err != nil {
				t.Fatal(err)
			}
			if shared {
				table, col = "public.outbox_events", "event_id"
			}
			leased = table != "public.contract_outbox"
			where := " WHERE published_at IS NULL"
			if shared {
				where += " AND event_type='" + kind + "' AND isolated_at IS NULL"
			} else if leased {
				where += " AND kind='" + kind + "'"
			}
			if err := db.QueryRow(ctx, "SELECT "+col+"::text FROM "+table+where+" ORDER BY available_at LIMIT 1").Scan(&id); err != nil {
				t.Fatal("pending event", err)
			}
			q := "contract.import." + kind
			if kind == events.Document {
				q = "contract.documents"
			}
			var late claim
			for _, fault := range []string{"returned", "nack", "lost-confirm", "lost-write", "success"} {
				c, err := broker.Open(ctx, runtimecfg.Secret("amqp"), q, true)
				if err != nil {
					t.Fatal("dial")
				}
				request, cancel := context.WithCancel(ctx)
				delivered := false
				pub := publishFunc(func(pctx context.Context, e events.Envelope) error {
					if e.ID != id || e.RoutingKey != q {
						t.Fatalf("event changed: %s", kind)
					}
					delivered = true
					if fault == "returned" {
						// A different replica may poll during the network round-trip.
						peer := Service{DB: db}
						duplicate := publishFunc(func(context.Context, events.Envelope) error {
							t.Fatalf("two simultaneous owners for %s", kind)
							return nil
						})
						if sent, err := peer.Send(ctx, kind, duplicate); sent || err != nil {
							t.Fatalf("peer claimed an in-flight event: sent=%t err=%v", sent, err)
						}
					}
					switch fault {
					case "returned":
						e.RoutingKey = "missing." + uuid.NewString()
					case "nack":
						return broker.ErrNack // the broker adapter separately forces reject-publish
					}
					if err := c.Publish(pctx, e); err != nil {
						return err
					}
					if fault == "lost-confirm" {
						return broker.ErrLost
					}
					if fault == "lost-write" {
						cancel()
					}
					return nil
				})
				end := time.Now().Add(28 * time.Second)
				for time.Now().Before(end) {
					_, err = s.Send(request, kind, pub)
					if delivered || err != nil {
						break
					}
					broker.Pause(ctx, 120*time.Millisecond)
				}
				cancel()
				c.Close()
				if !delivered || (err == nil) != (fault == "success") {
					t.Fatalf("%s delivered=%t err=%v", fault, delivered, err)
				}
				var marked bool
				if err = db.QueryRow(ctx, "SELECT published_at IS NOT NULL FROM "+table+" WHERE "+col+"=$1", id).Scan(&marked); err != nil || marked != (fault == "success") {
					t.Fatal("incorrect confirmation state", fault, err)
				}
				if leased && fault == "lost-write" {
					late.ID = id
					late.shared = shared
					if err = db.QueryRow(ctx, "SELECT claim FROM "+table+" WHERE event_id=$1", id).Scan(&late.number); err != nil {
						t.Fatal(err)
					}
					// Model a backwards primary clock without touching the
					// host clock or committing changes to the real event.
					tx, err := db.Begin(ctx)
					if err != nil {
						t.Fatal(err)
					}
					defer tx.Rollback(ctx)
					tag, err := tx.Exec(ctx, `UPDATE `+table+` SET available_at=clock_timestamp()+interval '1 minute',
                      lease_until=clock_timestamp()+interval '2 minutes' WHERE event_id=$1 AND claim=$2`, id, late.number)
					if err != nil || tag.RowsAffected() != 1 {
						t.Fatal("clock fixture", err)
					}
					for _, outcome := range []error{nil, broker.ErrLost} {
						if err = late.mark(ctx, tx, outcome); !errors.Is(err, ErrLate) {
							t.Fatal("backdated result", err)
						}
					}
					if err = tx.Rollback(ctx); err != nil {
						t.Fatal(err)
					}
					t.Log(kind, "clock regression fenced")
				}
				t.Log(kind, fault, id, "marked", marked)
			}
			if leased {
				if err := late.mark(ctx, db, nil); !errors.Is(err, ErrLate) {
					t.Fatal("stale confirm was not fenced", err)
				}
			}
		})
	}
}
