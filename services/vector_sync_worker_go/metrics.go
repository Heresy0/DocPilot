package main

import (
	"context"
	"errors"
	"fmt"
	"log"
	"net"
	"net/http"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/collectors"
	"github.com/prometheus/client_golang/prometheus/promhttp"
)

const metricsNamespace = "enterprise_vector_sync_worker"

type vectorWorkerMetrics struct {
	registry       *prometheus.Registry
	polls          *prometheus.CounterVec
	lastPoll       prometheus.Gauge
	jobAttempts    *prometheus.CounterVec
	jobDuration    *prometheus.HistogramVec
	orphanRuns     *prometheus.CounterVec
	orphansDeleted prometheus.Counter
}

func newVectorWorkerMetrics() *vectorWorkerMetrics {
	registry := newVectorMetricsRegistry()
	return registerVectorWorkerMetrics(registry, registry)
}

func newVectorMetricsRegistry() *prometheus.Registry {
	registry := prometheus.NewRegistry()
	registry.MustRegister(collectors.NewGoCollector(), collectors.NewProcessCollector(collectors.ProcessCollectorOpts{}))
	return registry
}

func newRoutedVectorWorkerMetrics(registry *prometheus.Registry, name string) *vectorWorkerMetrics {
	return registerVectorWorkerMetrics(registry, prometheus.WrapRegistererWith(prometheus.Labels{"route": name}, registry))
}

func registerVectorWorkerMetrics(registry *prometheus.Registry, registerer prometheus.Registerer) *vectorWorkerMetrics {
	m := &vectorWorkerMetrics{
		registry: registry,
		polls: prometheus.NewCounterVec(prometheus.CounterOpts{
			Namespace: metricsNamespace, Name: "polls_total",
			Help: "Queue polling iterations by outcome.",
		}, []string{"outcome"}),
		lastPoll: prometheus.NewGauge(prometheus.GaugeOpts{
			Namespace: metricsNamespace, Name: "last_successful_poll_timestamp_seconds",
			Help: "Unix timestamp of the last completed queue poll without a transaction error.",
		}),
		jobAttempts: prometheus.NewCounterVec(prometheus.CounterOpts{
			Namespace: metricsNamespace, Name: "job_attempts_total",
			Help: "Committed job attempts by operation and persisted outcome.",
		}, []string{"operation", "outcome"}),
		jobDuration: prometheus.NewHistogramVec(prometheus.HistogramOpts{
			Namespace: metricsNamespace, Name: "job_attempt_duration_seconds",
			Help:    "Elapsed time from job claim to committed job state.",
			Buckets: []float64{0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 60},
		}, []string{"operation"}),
		orphanRuns: prometheus.NewCounterVec(prometheus.CounterOpts{
			Namespace: metricsNamespace, Name: "orphan_cleanup_runs_total",
			Help: "Orphan vector cleanup runs by outcome.",
		}, []string{"outcome"}),
		orphansDeleted: prometheus.NewCounter(prometheus.CounterOpts{
			Namespace: metricsNamespace, Name: "orphan_generations_deleted_total",
			Help: "Orphan vector generations deleted, including work completed before a cleanup error.",
		}),
	}
	registerer.MustRegister(m.polls, m.lastPoll, m.jobAttempts, m.jobDuration, m.orphanRuns, m.orphansDeleted)

	for _, outcome := range []string{"processed", "empty", "error"} {
		m.polls.WithLabelValues(outcome)
	}
	for _, operation := range []string{"delete", "upsert"} {
		for _, outcome := range []string{"succeeded", "retry", "failed"} {
			m.jobAttempts.WithLabelValues(operation, outcome)
		}
		m.jobDuration.WithLabelValues(operation)
	}
	for _, outcome := range []string{"success", "error"} {
		m.orphanRuns.WithLabelValues(outcome)
	}
	return m
}

func (m *vectorWorkerMetrics) recordPoll(processed bool, err error) {
	if err != nil {
		m.polls.WithLabelValues("error").Inc()
		return
	}
	outcome := "empty"
	if processed {
		outcome = "processed"
	}
	m.polls.WithLabelValues(outcome).Inc()
	m.lastPoll.SetToCurrentTime()
}

func (m *vectorWorkerMetrics) recordAttempt(operation, outcome string, elapsed time.Duration) {
	m.jobAttempts.WithLabelValues(operation, outcome).Inc()
	m.jobDuration.WithLabelValues(operation).Observe(elapsed.Seconds())
}

func (m *vectorWorkerMetrics) recordCleanup(deleted int, err error) {
	outcome := "success"
	if err != nil {
		outcome = "error"
	}
	m.orphanRuns.WithLabelValues(outcome).Inc()
	m.orphansDeleted.Add(float64(deleted))
}

func (m *vectorWorkerMetrics) handler() http.Handler {
	return vectorMetricsHandler(m.registry)
}

func vectorMetricsHandler(registry *prometheus.Registry) http.Handler {
	mux := http.NewServeMux()
	mux.Handle("GET /metrics", promhttp.HandlerFor(registry, promhttp.HandlerOpts{}))
	return mux
}

func startMetricsServer(address string, handler http.Handler) (func(), error) {
	listener, err := net.Listen("tcp", address)
	if err != nil {
		return nil, fmt.Errorf("listen for vector worker metrics: %w", err)
	}
	server := &http.Server{
		Handler:           handler,
		ReadHeaderTimeout: 5 * time.Second,
		WriteTimeout:      10 * time.Second,
		IdleTimeout:       30 * time.Second,
	}
	go func() {
		if err := server.Serve(listener); err != nil && !errors.Is(err, http.ErrServerClosed) {
			log.Printf("vector worker metrics server: %v", err)
		}
	}()
	return func() {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		if err := server.Shutdown(ctx); err != nil {
			server.Close()
		}
	}, nil
}
