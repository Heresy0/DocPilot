package broker

import (
	"context"
	"errors"
	"os"
	"testing"
	"time"

	"github.com/google/uuid"
	amqp "github.com/rabbitmq/amqp091-go"

	"docpilot/upload/internal/events"
	"docpilot/upload/internal/runtimecfg"
)

func TestConfirmAndReturn(t *testing.T) {
	for _, tc := range []struct {
		name, returned string
		seq            uint64
		ack            bool
		want           error
	}{
		{"success", "", 4, true, nil}, {"nack", "", 4, false, ErrNack}, {"wrong tag", "", 5, true, ErrLost},
		{"return then ack", "event", 4, true, ErrReturn}, {"other return", "old", 4, true, ErrLost},
	} {
		t.Run(tc.name, func(t *testing.T) {
			for range 100 {
				returns := make(chan amqp.Return, 1)
				acks := make(chan amqp.Confirmation, 1)
				if tc.returned != "" {
					returns <- amqp.Return{MessageId: tc.returned}
				}
				acks <- amqp.Confirmation{DeliveryTag: tc.seq, Ack: tc.ack}
				if err := confirmed(t.Context(), returns, acks, "event", 4); !errors.Is(err, tc.want) {
					t.Fatal(err)
				}
			}
		})
	}
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if confirmed(ctx, nil, nil, "id", 1) != ErrLost {
		t.Fatal("cancelled confirmation")
	}
	closed := make(chan amqp.Confirmation)
	close(closed)
	if confirmed(t.Context(), nil, closed, "id", 1) != ErrLost {
		t.Fatal("closed confirmation")
	}
}

// Only a private, disposable vhost. No queue on the business path is read.
// An exclusive one-message queue forces a real basic.nack on the second send.
func TestLabBroker(t *testing.T) {
	if os.Getenv("DOCPILOT_ISOLATED_AMQP") != "1" {
		t.Skip("private MQ lab only")
	}
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Second)
	defer cancel()
	c, err := Open(ctx, runtimecfg.Secret("amqp"), "contract.import.single", true)
	if err != nil {
		t.Fatal("dial")
	}
	defer c.Close()
	q, err := c.channel.QueueDeclare("", false, true, true, false, amqp.Table{"x-max-length": int32(1), "x-overflow": "reject-publish"})
	if err != nil {
		t.Fatal("queue")
	}
	e := events.Envelope{ID: uuid.NewString(), RoutingKey: q.Name, Body: []byte("{}")}
	if c.Publish(ctx, e) != nil {
		t.Fatal("confirmation")
	}
	e.ID = uuid.NewString()
	if c.Publish(ctx, e) != ErrNack {
		t.Fatal("expected negative confirm")
	}
	t.Log("real ack and negative confirm")
	// Fresh channel after a failed publication. AMQP returns an unroutable
	// mandatory message before a positive publisher confirmation.
	unroutable, err := Open(ctx, runtimecfg.Secret("amqp"), "contract.import.batch", true)
	if err != nil {
		t.Fatal("dial")
	}
	defer unroutable.Close()
	e.RoutingKey = "lab.missing." + uuid.NewString()
	if unroutable.Publish(ctx, e) != ErrReturn {
		t.Fatal("mandatory return")
	}
	select {
	case confirm, ok := <-unroutable.confirms:
		if !ok || !confirm.Ack {
			t.Fatal("expected ack after return")
		}
	case <-time.After(100 * time.Millisecond):
		// confirmed may already have consumed the ack and drained basic.return.
	}
	t.Log("unroutable with publisher confirms")
}
