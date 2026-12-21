// Package broker provides bounded AMQP I/O. One subscription and one
// outstanding confirmation per channel. No business logic or file content.
package broker

import (
	"context"
	"errors"
	"net"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"

	"docpilot/upload/internal/events"
)

var (
	ErrReturn = errors.New("unroutable")
	ErrNack   = errors.New("negative confirm")
	ErrLost   = errors.New("unconfirmed")
)

type Connection struct {
	conn     *amqp.Connection
	raw      net.Conn
	channel  *amqp.Channel
	returned <-chan amqp.Return
	confirms <-chan amqp.Confirmation
}

func Open(ctx context.Context, url, queue string, publisher bool) (*Connection, error) {
	c := new(Connection)
	conn, err := amqp.DialConfig(url, amqp.Config{Heartbeat: 10 * time.Second, Dial: func(network, addr string) (net.Conn, error) {
		dial := net.Dialer{Timeout: 4 * time.Second}
		s, err := dial.DialContext(ctx, network, addr)
		if err == nil {
			c.raw = s
			_ = s.SetDeadline(time.Now().Add(6 * time.Second))
		}
		return s, err
	}})
	if err != nil {
		if c.raw != nil {
			c.raw.Close()
		}
		return nil, ErrLost
	}
	c.conn = conn
	_ = c.raw.SetDeadline(time.Now().Add(6 * time.Second))
	if c.channel, err = conn.Channel(); err == nil {
		err = c.Declare(queue)
	}
	if err == nil && publisher {
		_ = c.raw.SetDeadline(time.Now().Add(6 * time.Second))
		err = c.channel.Confirm(false)
		c.returned = c.channel.NotifyReturn(make(chan amqp.Return, 1))
		c.confirms = c.channel.NotifyPublish(make(chan amqp.Confirmation, 1))
	}
	if err != nil {
		c.Close()
		return nil, ErrLost
	}
	_ = c.raw.SetDeadline(time.Time{})
	return c, nil
}
func (c *Connection) Declare(q string) error {
	if q == "" {
		return events.ErrEnvelope
	}
	_ = c.raw.SetDeadline(time.Now().Add(6 * time.Second))
	defer c.raw.SetDeadline(time.Time{})
	if _, err := c.channel.QueueDeclare(q+".dead", true, false, false, false, nil); err != nil {
		return err
	}
	_, err := c.channel.QueueDeclare(q, true, false, false, false, amqp.Table{"x-dead-letter-exchange": "", "x-dead-letter-routing-key": q + ".dead"})
	return err
}
func (c *Connection) Close() {
	if c == nil {
		return
	}
	_ = c.conn.CloseDeadline(time.Now().Add(time.Second))
	_ = c.raw.Close()
}
func (c *Connection) Subscribe(ctx context.Context, q string) (<-chan amqp.Delivery, error) {
	_ = c.raw.SetDeadline(time.Now().Add(6 * time.Second))
	defer c.raw.SetDeadline(time.Time{})
	if err := c.channel.Qos(1, 0, false); err != nil {
		return nil, err
	}
	return c.channel.ConsumeWithContext(ctx, q, "", false, false, false, false, nil)
}

func (c *Connection) Publish(ctx context.Context, event events.Envelope) error {
	ctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	if ctx.Err() != nil {
		return ErrLost
	}
	deadline, _ := ctx.Deadline()
	// PublishWithContext alone cannot bound the socket write.
	_ = c.raw.SetWriteDeadline(deadline)
	defer c.raw.SetWriteDeadline(time.Time{})
	seq := c.channel.GetNextPublishSeqNo()
	err := c.channel.PublishWithContext(ctx, "", event.RoutingKey, true, false, amqp.Publishing{
		MessageId: event.ID, ContentType: "application/json", DeliveryMode: amqp.Persistent, Body: event.Body,
	})
	if err != nil {
		return ErrLost
	}
	return confirmed(ctx, c.returned, c.confirms, event.ID, seq)
}

func confirmed(ctx context.Context, returns <-chan amqp.Return, acks <-chan amqp.Confirmation, id string, seq uint64) error {
	// The library handles basic.return before the corresponding basic.ack.
	// Both buffered channels may be readable by the time this goroutine runs.
	returned := func(r amqp.Return, ok bool) error {
		if ok && r.MessageId == id {
			return ErrReturn
		}
		return ErrLost
	}
	select {
	case <-ctx.Done():
		return ErrLost
	case r, ok := <-returns:
		return returned(r, ok)
	case ack, ok := <-acks:
		if !ok || ack.DeliveryTag != seq {
			return ErrLost
		}
		if !ack.Ack {
			return ErrNack
		}
		select {
		case r, ok := <-returns:
			return returned(r, ok)
		case <-ctx.Done():
			return ErrLost
		default:
			return nil
		}
	}
}
