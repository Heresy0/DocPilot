package platform

import (
	"crypto/rand"
	"crypto/rsa"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/go-jose/go-jose/v4"
	"github.com/go-jose/go-jose/v4/jwt"
)

func TestVerifiedSubjectOnly(t *testing.T) {
	key, err := rsa.GenerateKey(rand.Reader, 2048)
	if err != nil {
		t.Fatal(err)
	}
	signer, err := jose.NewSigner(jose.SigningKey{Algorithm: jose.RS256, Key: key}, (&jose.SignerOptions{}).WithHeader("kid", "lab"))
	if err != nil {
		t.Fatal(err)
	}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(jose.JSONWebKeySet{Keys: []jose.JSONWebKey{{Key: &key.PublicKey, KeyID: "lab", Algorithm: "RS256", Use: "sig"}}})
	}))
	defer server.Close()
	auth := NewAuthenticator(server.URL, "api", server.URL)
	protected := auth.Authenticate(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if sub, ok := Subject(r.Context()); !ok || sub != "known" {
			t.Error("invalid binding")
		}
		w.WriteHeader(http.StatusNoContent)
	}))
	now := time.Now()
	facts := map[string]any{"iss": server.URL, "aud": []string{"api", "account"}, "sub": "known", "iat": now.Unix(), "exp": now.Add(time.Minute).Unix(), "role": "admin"}
	for _, tt := range []struct {
		k     string
		value any
		want  int
	}{
		{"iss", server.URL, 204}, {"iss", "wrong", 401}, {"aud", "elsewhere", 401}, {"sub", " ", 401}, {"iat", nil, 401},
		{"iat", now.Add(time.Minute).Unix(), 401}, {"nbf", now.Add(time.Minute).Unix(), 401}, {"exp", now.Add(-time.Minute).Unix(), 401},
	} {
		old := facts[tt.k]
		facts[tt.k] = tt.value
		raw, err := jwt.Signed(signer).Claims(facts).Serialize()
		if err != nil {
			t.Fatal(err)
		}
		r := httptest.NewRequest("GET", "/api/uploads", nil)
		r.Header.Set("Authorization", "Bearer "+raw)
		w := httptest.NewRecorder()
		protected.ServeHTTP(w, r)
		if w.Code != tt.want {
			t.Errorf("%s got %d want %d", tt.k, w.Code, tt.want)
		}
		facts[tt.k] = old
	}
}
