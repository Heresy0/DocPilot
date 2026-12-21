package broker

import (
	"context"
	"log/slog"
	"math/rand/v2"
	"time"
)

// Reconnect resets both the channel and its sequence numbers after *any*
// uncertain AMQP result. Backoff is independent for each subscription.
func Reconnect(ctx context.Context, source string, run func() error) {
	var failures int
	for ctx.Err() == nil {
		started := time.Now()
		err := run()
		if ctx.Err() != nil {
			return
		}
		if time.Since(started) > 30*time.Second || err == nil {
			failures = 0
		}
		delay := time.Second
		if err != nil {
			delay = time.Second<<min(5, failures) + time.Duration(rand.Int64N(int64(500*time.Millisecond)))
			failures++
			slog.Warn("broker reconnect", "source", source, "delay_ms", delay.Milliseconds())
		}
		Pause(ctx, delay)
	}
}
func Pause(ctx context.Context, d time.Duration) {
	select {
	case <-ctx.Done():
	case <-time.After(d):
	}
}
