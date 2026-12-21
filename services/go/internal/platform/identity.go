package platform

import (
	"context"
	"net/http"
	"strings"
	"time"

	"github.com/coreos/go-oidc/v3/oidc"
)

// Only the verified subject and expiry survive authentication. No token is
// persisted; the original Authorization header is used only for task retry.
type identityKey struct{}
type identity struct {
	subject string
	expires time.Time
}

func Subject(ctx context.Context) (string, bool) {
	i, ok := ctx.Value(identityKey{}).(identity)
	return i.subject, ok && i.expires.After(time.Now())
}

type Authenticator struct{ verifier *oidc.IDTokenVerifier }

func NewAuthenticator(issuer, audience, jwks string) *Authenticator {
	client := &http.Client{Timeout: 4 * time.Second, Transport: &http.Transport{MaxIdleConnsPerHost: 2}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	ctx := oidc.ClientContext(context.Background(), client)
	keys := oidc.NewRemoteKeySet(ctx, jwks)
	return &Authenticator{oidc.NewVerifier(strings.TrimRight(issuer, "/"), keys, &oidc.Config{
		ClientID: audience, SupportedSigningAlgs: []string{"RS256"},
	})}
}

func (a *Authenticator) Authenticate(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		scheme, token, ok := strings.Cut(r.Header.Get("Authorization"), " ")
		if !ok || !strings.EqualFold(scheme, "Bearer") || token == "" || len(r.Header.Values("Authorization")) != 1 {
			Fail(w, 401)
			return
		}
		ctx, verified := a.Verify(r.Context(), token)
		if !verified {
			Fail(w, 401)
			return
		}
		next.ServeHTTP(w, r.WithContext(ctx))
	})
}

// Verify binds only a checked Keycloak subject and expiry to the operation.
// The caller must discard the bearer token after request processing.
func (a *Authenticator) Verify(ctx context.Context, token string) (context.Context, bool) {
	claims, err := a.verifier.Verify(ctx, token)
	if err != nil || claims.IssuedAt.IsZero() || claims.IssuedAt.After(time.Now()) || !claims.Expiry.After(time.Now()) || strings.TrimSpace(claims.Subject) == "" {
		return ctx, false
	}
	// The OIDC library allows clock skew for nbf. Match the Python verifier's
	// strict not-before check for access tokens.
	var raw struct {
		NBF int64 `json:"nbf"`
	}
	if claims.Claims(&raw) != nil || raw.NBF > time.Now().Unix() || strings.ContainsRune(claims.Subject, 0) {
		return ctx, false
	}
	return context.WithValue(ctx, identityKey{}, identity{claims.Subject, claims.Expiry}), true
}
