package main

import (
	"encoding/json"
	"io"
	"os"
	"testing"

	"docpilot/upload/internal/platform"
	"docpilot/upload/internal/runtimecfg"
	"docpilot/upload/internal/uploads"
)

// Exercises the real core directly with verified Keycloak identities from a
// disposable lab. No HTTP adapter, fake subject, or administrative DB session.
func TestIsolatedExecution(t *testing.T) {
	if os.Getenv("DOC_PILOT_EXECUTION_LAB") != "1" {
		t.Skip("requires synthetic lab sessions and credentials on stdin")
	}
	var input struct {
		Token string
		Cases []struct {
			ID string
		}
	}
	if json.NewDecoder(io.LimitReader(os.Stdin, 64<<10)).Decode(&input) != nil || len(input.Cases) == 0 {
		t.Fatal("missing lab inputs")
	}
	auth := platform.NewAuthenticator(runtimecfg.Required("CONTRACT_OIDC_ISSUER"), runtimecfg.Required("CONTRACT_OIDC_AUDIENCE"), runtimecfg.Required("CONTRACT_OIDC_JWKS_URL"))
	ctx, ok := auth.Verify(t.Context(), input.Token)
	input.Token = ""
	if !ok {
		t.Fatal("subject validation")
	}
	pool := runtimecfg.Database(ctx)
	defer pool.Close()
	exec := uploads.Executor{Repo: uploads.Repo{DB: pool}}
	for _, test := range input.Cases {
		session, code := exec.Repo.Get(ctx, test.ID)
		if code != 0 {
			t.Fatalf("session load: %d", code)
		}
		if result := exec.Execute(ctx, session); result.Outcome != uploads.Unauthorized || result.Session.ID != "" || result.Session.Receipt != nil {
			t.Fatal("a subject without a durable worker ticket must not register")
		}
	}
}
