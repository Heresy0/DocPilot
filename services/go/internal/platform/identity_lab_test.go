package platform

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"sync/atomic"
	"testing"
)

// Use real public keys and a short-lived access token from the synthetic lab.
// Only the transient JWKS failure is simulated. No bearer data goes on disk.
func TestIsolatedJWKSRecovery(t *testing.T) {
	if os.Getenv("DOC_PILOT_IDENTITY_LAB") != "1" {
		t.Skip("requires isolated Keycloak inputs on stdin")
	}
	var in struct {
		Subject, Token string
		Keys           json.RawMessage
	}
	if json.NewDecoder(io.LimitReader(os.Stdin, 128<<10)).Decode(&in) != nil ||
		in.Subject == "" || in.Token == "" || len(in.Keys) == 0 {
		t.Fatal("missing isolated identity inputs")
	}
	var available atomic.Bool
	var lookups atomic.Int32
	keys := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		lookups.Add(1)
		if r.Method != http.MethodGet || r.Header.Get("Authorization") != "" {
			t.Error("unexpected JWKS request")
		}
		if !available.Load() {
			w.WriteHeader(http.StatusServiceUnavailable)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write(in.Keys)
	}))
	defer keys.Close()

	auth := NewAuthenticator("http://127.0.0.1:31843/realms/contracts", "contract-workspace", keys.URL)
	calls := 0
	handler := auth.Authenticate(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if sub, ok := Subject(r.Context()); !ok || sub != in.Subject {
			t.Error("wrong recovered subject")
		}
		calls++
		w.WriteHeader(http.StatusNoContent)
	}))
	for i, want := range []int{http.StatusUnauthorized, http.StatusNoContent} {
		available.Store(i == 1)
		req := httptest.NewRequest(http.MethodPost, "/api/uploads/check/submit", nil)
		req.Header.Set("Authorization", "Bearer "+in.Token)
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, req)
		if w.Code != want || calls != i || lookups.Load() != int32(i+1) {
			t.Fatalf("request %d returned %d, downstream calls %d, JWKS reads %d", i, w.Code, calls, lookups.Load())
		}
	}
}
