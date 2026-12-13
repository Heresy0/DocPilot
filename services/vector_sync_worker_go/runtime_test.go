package main

import (
	"context"
	"errors"
	"strings"
	"testing"
	"time"
)

func TestRoutedVectorPollingContinuesWhileAnotherRouteFailsAndBlocks(t *testing.T) {
	registry := newVectorMetricsRegistry()
	blockedMetrics := newRoutedVectorWorkerMetrics(registry, "blocked")
	healthyMetrics := newRoutedVectorWorkerMetrics(registry, "healthy")
	blockedCleanup := make(chan struct{})
	healthyCleanup := make(chan struct{})
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	pollers := []vectorPoller{
		{
			name: "blocked", metrics: blockedMetrics,
			poll: func(context.Context) (bool, error) { return false, errors.New("private PostgreSQL error") },
			cleanup: func(ctx context.Context, _ int64) (int, error) {
				close(blockedCleanup)
				<-ctx.Done()
				return 0, ctx.Err()
			},
		},
		{
			name: "healthy", metrics: healthyMetrics,
			poll: func(ctx context.Context) (bool, error) {
				select {
				case <-blockedCleanup:
					return false, nil
				case <-ctx.Done():
					return false, ctx.Err()
				}
			},
			cleanup: func(context.Context, int64) (int, error) {
				close(healthyCleanup)
				return 0, nil
			},
		},
	}
	finished := make(chan struct{})
	go func() {
		runVectorPollers(ctx, pollers)
		close(finished)
	}()
	select {
	case <-healthyCleanup:
	case <-ctx.Done():
		t.Fatal("healthy route never reached cleanup while the other route was blocked")
	}
	cancel()
	select {
	case <-finished:
	case <-time.After(time.Second):
		t.Fatal("route pollers failed to stop after cancellation")
	}

	body := scrapeVectorMetrics(t, healthyMetrics)
	for _, want := range []string{
		`polls_total{outcome="empty",route="healthy"} 1`,
		`polls_total{outcome="error",route="blocked"} 1`,
		`last_successful_poll_timestamp_seconds{route="blocked"} 0`,
	} {
		if !strings.Contains(body, metricsNamespace+"_"+want+"\n") {
			t.Errorf("shared scrape lacks sample %s", want)
		}
	}
	if strings.Contains(body, "private PostgreSQL error") {
		t.Error("route metric labels included a backend error string")
	}
}
