package main

import (
	"context"
	"encoding/json"
	"os"
	"testing"
	"time"

	"docpilot/upload/internal/broker"
	"docpilot/upload/internal/events"
	"docpilot/upload/internal/runtimecfg"
	"docpilot/upload/internal/storage"
	"docpilot/upload/internal/uploads"
)

// Stop the regular worker before running this probe in the disposable vhost.
// Consume a real delivery and end the AMQP connection between commit and ACK.
// Redelivery must return the receipt without another execution or archive PUT.
func TestIsolatedUnacked(t *testing.T) {
	if os.Getenv("DOCPILOT_ISOLATED_WORKER") != "1" {
		t.Skip("requires private synthetic upload lab")
	}
	var expected map[string]string
	if json.NewDecoder(os.Stdin).Decode(&expected) != nil || len(expected) != 2 {
		t.Fatal("expected two queued session IDs")
	}
	ctx, cancel := context.WithTimeout(t.Context(), 65*time.Second)
	defer cancel()
	p, loss := lostCommitPool(t, ctx)
	defer p.Close()
	bucket, err := storage.Archive("contract-originals:9000", runtimecfg.Secret("archive"), false, false)
	if err != nil {
		t.Fatal("archive")
	}
	originals, err := storage.OpenOriginals(runtimecfg.Required("CONTRACT_STORAGE_ROOT"), bucket)
	if err != nil {
		t.Fatal("volume")
	}
	defer originals.Close()
	worker := uploads.Executor{Repo: uploads.Repo{DB: p}, Originals: originals}
	for lane, kind := range []string{events.Single, events.Batch} {
		q := "contract.import." + kind
		var previous string
		for pass := range 2 {
			func() {
				c, err := broker.Open(ctx, runtimecfg.Secret("amqp"), q, false)
				if err != nil {
					t.Fatal("open")
				}
				defer c.Close()
				ch, err := c.Subscribe(ctx, q)
				if err != nil {
					t.Fatal("prefetch")
				}
				select {
				case d, ok := <-ch:
					if !ok || d.Redelivered != (pass == 1) || d.RoutingKey != q || d.DeliveryMode != 2 || d.ContentType != "application/json" {
						t.Fatal("redelivery properties", kind, pass)
					}
					m, err := events.Decode(d.Body, d.MessageId, kind)
					if err != nil || m.Session != expected[kind] || m.Generation != 1 {
						t.Fatal("wrong operation", kind)
					}
					if worker.Consume(ctx, m) != uploads.Acknowledge {
						t.Fatal("could not commit", kind)
					}
					if int(loss.dropped.Load()) != lane+1 {
						t.Fatal("expected one lost COMMIT per operation", kind)
					}
					var proof string
					err = p.QueryRow(ctx, `SELECT u.receipt::text||u.formal_version||d.event_id::text
      FROM uploads.sessions u JOIN uploads.dispatches d ON d.session_id=u.id
      WHERE u.id=$1 AND d.state='accepted' AND d.execution=1 AND d.generation=1 AND u.state='accepted'`, m.Session).Scan(&proof)
					if err != nil || proof == "" {
						t.Fatal("absent durable proof", err)
					}
					if pass == 1 && (previous != proof || d.Ack(false) != nil) {
						t.Fatal("changed receipt or ack failure")
					}
					previous = proof
					t.Log(kind, m.ID, "commit reply discarded, primary verified", "redelivered", d.Redelivered)
				case <-ctx.Done():
					t.Fatal("no broker delivery")
				}
			}()
		}
	}
}
