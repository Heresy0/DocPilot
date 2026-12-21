package uploads

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
)

// An ID or an arbitrary operation shape must never select the execution lane.
// Ownership, revision binding, consent expiry and actual content are verified
// under PostgreSQL locks by the isolated dispatch and authorization fixtures.
func TestOperationShape(t *testing.T) {
	id, batch, delegation := uuid.NewString(), uuid.NewString(), uuid.NewString()
	sha := strings.Repeat("8f", 32)
	for _, b := range []string{"", batch} {
		for _, action := range []string{"delegate", "dispatch", "revoke", "replay"} {
			op := Operation{ID: id, Delegation: delegation}
			req := Request{Confirm: action == "delegate" || action == "replay"}
			if b != "" {
				op.Revision = 2
				req.Digest = sha
			}
			if action == "delegate" {
				op.SHA = sha
				op.Delegation = ""
			}
			req.Items = []Operation{op}
			if !req.valid(action, b) {
				t.Fatalf("%s rejected", action)
			}
			for _, mutate := range []func(*Request){
				func(r *Request) { r.Items = nil },
				func(r *Request) { r.Items = append(r.Items, op) },
				func(r *Request) { r.Items[0].ID = uuid.Nil.String() },
				func(r *Request) { r.Items[0].Revision = -1 },
				func(r *Request) { r.Items[0].SHA = strings.Repeat("z", 64) },
				func(r *Request) { r.Items[0].Delegation = "other" },
				func(r *Request) { r.Confirm = !r.Confirm },
				func(r *Request) { r.Digest = strings.Repeat("/", 64) },
			} {
				copy := req
				copy.Items = []Operation{op}
				mutate(&copy)
				if copy.valid(action, b) {
					t.Fatalf("accepted invalid %+v for %s", copy, action)
				}
			}
			if req.valid("priority", b) || req.valid(action, "not-a-batch") {
				t.Fatal("bad source")
			}
			other := batch
			if b != "" {
				other = ""
			}
			if req.valid(action, other) {
				t.Fatal("cross-lane operation")
			}
		}
	}
	var rows []Operation
	for i := 0; i < 101; i++ {
		rows = append(rows, Operation{ID: uuid.NewString(), Revision: 1, Delegation: uuid.NewString()})
	}
	r := Request{Items: rows, Digest: sha}
	if r.valid("dispatch", batch) {
		t.Fatal("oversize batch accepted")
	}
	r.Items = r.Items[:100]
	if !r.valid("dispatch", batch) {
		t.Fatal("full manifest refused")
	}
}

func TestAsyncStatesAndRetryBudget(t *testing.T) {
	for _, state := range []string{"queued", "blocked", "submitting", "retry", "paused", "stopped", "dead", "unknown", "quarantined", "rejected"} {
		if got := Status(state, nil); got != (Progress{Transfer: "staged", Registration: state, Document: "none"}) {
			t.Fatalf("uncommitted %+v", got)
		}
	}
	for attempt, seconds := range map[int]int{-1: 1, 0: 1, 1: 1, 2: 2, 3: 4, 7: 64, 50: 64} {
		got := backoff(attempt)
		base := time.Duration(seconds) * time.Second
		if got < base || got >= base+500*time.Millisecond {
			t.Fatalf("backoff %d: %v", attempt, got)
		}
	}
}

func TestNoSynchronousFallback(t *testing.T) {
	mux := http.NewServeMux()
	(&API{SingleEnabled: true, BatchEnabled: true}).Routes(mux)
	for _, body := range []string{"", `{"priority":"single"}`} {
		rec := httptest.NewRecorder()
		mux.ServeHTTP(rec, httptest.NewRequest("POST", "/api/uploads/"+uuid.NewString()+"/submit", strings.NewReader(body)))
		if rec.Code != 409 || strings.Contains(rec.Body.String(), "receipt") {
			t.Fatal("sync fallback")
		}
	}
}

func TestLimitsSeparateTenantAndSource(t *testing.T) {
	l := new(Limits)
	// Byte cap is far above what can regenerate between the two checks.
	if l.Allow("t", true, -1) || l.Allow("t", false, (50<<20)+1) {
		t.Fatal("out-of-range bytes")
	}
	if !l.Allow("t", true, 50<<20) || l.Allow("t", true, 50<<20) {
		t.Fatal("batch burst")
	}
	if !l.Allow("t", false, 50<<20) || !l.Allow("other", true, 50<<20) {
		t.Fatal("shared burst")
	}
	a := API{Streams: make(chan struct{}, 1), BatchStreams: make(chan struct{}, 1)}
	a.streams(Session{batchRevision: 1}) <- struct{}{}
	select {
	case a.streams(Session{}) <- struct{}{}:
	default:
		t.Fatal("single slot unavailable")
	}
	select {
	case a.streams(Session{batchRevision: 3}) <- struct{}{}:
		t.Fatal("batch borrowed slot")
	default:
	}
}
