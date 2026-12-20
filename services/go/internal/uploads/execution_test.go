package uploads

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"

	"docpilot/upload/internal/contracts"
	"docpilot/upload/internal/storage"
)

func TestNoExecutionWithoutVerifiedSubject(t *testing.T) {
	// A session ID or queue-like payload is not authorization.
	if result := new(Executor).Execute(t.Context(), Session{ID: uuid.NewString()}); result.Outcome != Unauthorized || result.Code != 401 || result.Session.ID != "" {
		t.Fatal("unverified subject accepted")
	}
}

func TestOperationBinding(t *testing.T) {
	n := 0
	s := Session{ID: uuid.NewString(), tenant: uuid.NewString(), actor: uuid.NewString(), requestKey: "single-abc",
		SHA: strings.Repeat("a", 64), version: "pinned", Spec: Spec{Size: 54, Filename: "x.pdf",
			Target: contracts.Target{Library: uuid.NewString(), Contract: uuid.NewString(), Expected: &n}}}
	s.key = s.prefix() + uuid.NewString()
	if !s.bound() {
		t.Fatal("single binding")
	}
	s.batchRevision = 1
	if s.bound() {
		t.Fatal("batch ID mismatch")
	}
	s.requestKey = "batch:" + s.ID
	if !s.bound() {
		t.Fatal("batch binding")
	}
	fp := s.binding()
	s.revision++
	s.State = "submitting"
	if s.binding() != fp {
		t.Fatal("transient state changed business identity")
	}
	for _, change := range []func(*Session){
		func(v *Session) { v.batchRevision++ }, func(v *Session) { v.actor = uuid.NewString() },
		func(v *Session) { v.version = "wrong" }, func(v *Session) { v.key += "other" },
		func(v *Session) { v.Spec.Size++ }, func(v *Session) { v.Spec.Target.Contract = uuid.NewString() },
		func(v *Session) { v.SHA = strings.Repeat("b", 64) }, func(v *Session) { v.requestKey = "other" },
	} {
		changed := s
		change(&changed)
		if changed.binding() == fp {
			t.Fatal("binding did not change")
		}
	}
}

func TestClaimTransitions(t *testing.T) {
	now := time.Now()
	for _, tc := range []struct {
		state string
		age   time.Duration
		want  bool
	}{
		{"waiting", 0, false}, {"receiving", 0, false}, {"expired", 0, false}, {"rejected", 0, false},
		{"submitting", 0, false}, {"submitting", staleAttempt, true}, {"staged", 0, true},
		{"unknown", 0, true}, {"quarantined", 0, false}, {"accepted", 0, false},
	} {
		s := Session{State: tc.state, Expires: now.Add(time.Minute), Changed: now.Add(-tc.age)}
		if canClaim(s, now) != tc.want {
			t.Errorf("%s", tc.state)
		}
	}
	if canClaim(Session{State: "staged", Expires: now}, now) {
		t.Fatal("expired stage")
	}
}

func TestProgress(t *testing.T) {
	for _, tc := range []struct {
		state string
		r     *contracts.Receipt
		want  Progress
	}{
		{"waiting", nil, Progress{"waiting", "pending", "none"}},
		{"submitting", nil, Progress{"staged", "submitting", "none"}},
		{"unknown", nil, Progress{"staged", "unknown", "none"}},
		{"accepted", nil, Progress{"staged", "unknown", "none"}},
		{"accepted", &contracts.Receipt{State: "ready", Task: "queued"}, Progress{"staged", "accepted", "processing"}},
		{"accepted", &contracts.Receipt{State: "ready", Task: "succeeded", Reused: true}, Progress{"staged", "accepted", "ready"}},
		{"accepted", &contracts.Receipt{State: "awaiting_review"}, Progress{"staged", "accepted", "awaiting_review"}},
		{"accepted", &contracts.Receipt{State: "pending", Task: "failed"}, Progress{"staged", "accepted", "failed"}},
	} {
		b, err := json.Marshal(Session{State: tc.state, Receipt: tc.r})
		var got Progress
		if err != nil || json.Unmarshal(b, &got) != nil || got != tc.want {
			t.Errorf("incorrect status %s %+v", tc.state, got)
		}
	}
}

func TestTransferAndRegistrationSwitchesFollowStoredType(t *testing.T) {
	for _, tc := range []struct{ single, batch bool }{{true, false}, {false, true}, {false, false}, {true, true}} {
		a := API{SingleEnabled: tc.single, BatchEnabled: tc.batch}
		if a.enabled(Session{}) != tc.single || a.enabled(Session{batchRevision: 2}) != tc.batch {
			t.Fatal(tc)
		}
	}
}

type scopedResults struct {
	t           *testing.T
	owner       contracts.Scope
	library, id string
	receipt     *contracts.Receipt
	code        int
}

func (r scopedResults) Results(_ context.Context, owner contracts.Scope, lib string, ids []string) (map[string]*contracts.Receipt, int) {
	r.t.Helper()
	if owner != r.owner || lib != r.library || len(ids) != 1 || ids[0] != r.id {
		r.t.Fatal("replay queried a different operation or authorization scope")
	}
	return map[string]*contracts.Receipt{r.id: r.receipt}, r.code
}

func TestAcceptedReplayRefreshesDocumentStatusWithinOwnerScope(t *testing.T) {
	for _, batch := range []bool{false, true} {
		s := Session{ID: uuid.NewString(), actor: uuid.NewString(), tenant: uuid.NewString(), requestKey: "request-key",
			State: "accepted", Receipt: &contracts.Receipt{Task: "queued", State: "pending"}}
		s.Spec.Target.Library = uuid.NewString()
		if batch {
			s.requestKey = "batch:" + s.ID
			s.batchRevision = 2
		}
		s.fingerprint = s.binding()
		result := scopedResults{t: t, owner: s.owner(), library: s.Spec.Target.Library, id: s.ID}
		a := Executor{Results: result}
		if a.current(t.Context(), &s) != 503 {
			t.Fatal("missing task was silently accepted")
		}
		result.code = 404
		a.Results = result
		if a.current(t.Context(), &s) != 404 {
			t.Fatal("denied result did not propagate")
		}
		result.code = 0
		result.receipt = &contracts.Receipt{State: "ready", Task: "succeeded", Current: false, Reused: true}
		a.Results = result
		if a.current(t.Context(), &s) != 0 || s.Receipt != result.receipt || Status(s.State, s.Receipt).Document != "ready" || s.Receipt.Current {
			t.Fatal("stale document status or changed published pointer")
		}
		// Neither an old row revision nor altered metadata can select an earlier result.
		if batch {
			s.batchRevision--
		} else {
			s.Spec.Size++
		}
		a.Results = nil
		if a.current(t.Context(), &s) != 409 {
			t.Fatal("unbound result")
		}
	}
}

func TestArchiveFailuresDoNotPromoteAReceipt(t *testing.T) {
	for _, tc := range []struct {
		err     error
		code    int
		state   string
		outcome Outcome
	}{
		{storage.ErrStageMissing, 409, "waiting", Conflict},
		{storage.ErrDocument, 422, "rejected", Rejected},
		{storage.ErrIntegrity, 503, "quarantined", Quarantined},
		{context.DeadlineExceeded, 503, "staged", Retryable},
	} {
		code, state := storageFailure(fmt.Errorf("archive: %w", tc.err))
		if code != tc.code || state != tc.state || stopped(code, state).Outcome != tc.outcome {
			t.Errorf("%v: got %d %s", tc.err, code, state)
		}
	}
}

func TestFailureOutcomes(t *testing.T) {
	for _, test := range []struct {
		code   int
		state  string
		wanted Outcome
	}{
		{503, "unknown", Uncertain}, {409, "submitting", Uncertain},
		{409, "rejected", Conflict}, {422, "rejected", Rejected},
		{503, "staged", Retryable}, {503, "quarantined", Quarantined},
		{404, "unknown", Unauthorized}, {401, "accepted", Unauthorized},
	} {
		result := stopped(test.code, test.state)
		if result.Outcome != test.wanted || result.Code != test.code || result.Session.ID != "" {
			t.Fatal(test, result.Outcome)
		}
	}
}
