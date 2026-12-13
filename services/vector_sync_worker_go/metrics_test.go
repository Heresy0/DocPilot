package main

import (
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestVectorWorkerMetrics(t *testing.T) {
	m := newVectorWorkerMetrics()
	if got := metricLine(t, m, "last_successful_poll_timestamp_seconds"); got != "0" {
		t.Fatalf("initial poll timestamp = %s, want zero", got)
	}

	m.recordPoll(false, nil)
	m.recordPoll(true, nil)
	lastPoll := metricLine(t, m, "last_successful_poll_timestamp_seconds")
	if lastPoll == "0" {
		t.Fatal("successful polling did not update the timestamp")
	}
	m.recordPoll(false, errors.New("sensitive DB error detail"))
	if got := metricLine(t, m, "last_successful_poll_timestamp_seconds"); got != lastPoll {
		t.Fatalf("failed polling moved the timestamp from %s to %s", lastPoll, got)
	}
	m.recordAttempt("delete", "succeeded", 200*time.Millisecond)
	m.recordAttempt("upsert", "retry", time.Second)
	m.recordAttempt("upsert", "failed", 2*time.Second)
	m.recordCleanup(4, errors.New("sensitive Milvus error detail"))
	m.recordCleanup(1, nil)

	body := scrapeVectorMetrics(t, m)
	for _, sample := range []string{
		`polls_total{outcome="empty"} 1`,
		`polls_total{outcome="processed"} 1`,
		`polls_total{outcome="error"} 1`,
		`job_attempts_total{operation="delete",outcome="succeeded"} 1`,
		`job_attempts_total{operation="upsert",outcome="retry"} 1`,
		`job_attempts_total{operation="upsert",outcome="failed"} 1`,
		`job_attempt_duration_seconds_count{operation="upsert"} 2`,
		`job_attempt_duration_seconds_sum{operation="upsert"} 3`,
		`orphan_cleanup_runs_total{outcome="error"} 1`,
		`orphan_cleanup_runs_total{outcome="success"} 1`,
		`orphan_generations_deleted_total 5`,
	} {
		if !strings.Contains(body, metricsNamespace+"_"+sample+"\n") {
			t.Errorf("scrape missing sample %s", sample)
		}
	}
	if strings.Contains(body, "sensitive") {
		t.Error("scrape includes internal error details")
	}
	response := httptest.NewRecorder()
	m.handler().ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/", nil))
	if response.Code != http.StatusNotFound {
		t.Errorf("GET / returned status %d", response.Code)
	}
}

func metricLine(t *testing.T, m *vectorWorkerMetrics, name string) string {
	t.Helper()
	prefix := metricsNamespace + "_" + name + " "
	for _, line := range strings.Split(scrapeVectorMetrics(t, m), "\n") {
		if value, found := strings.CutPrefix(line, prefix); found {
			return value
		}
	}
	t.Fatalf("scrape missing metric %s", name)
	return ""
}

func scrapeVectorMetrics(t *testing.T, m *vectorWorkerMetrics) string {
	t.Helper()
	response := httptest.NewRecorder()
	m.handler().ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/metrics", nil))
	if response.Code != http.StatusOK {
		t.Fatalf("GET /metrics returned status %d", response.Code)
	}
	return response.Body.String()
}
