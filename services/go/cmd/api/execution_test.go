package main

import (
	"encoding/json"
	"io"
	"os"
	"testing"

	"docpilot/upload/internal/contracts"
	"docpilot/upload/internal/platform"
	"docpilot/upload/internal/storage"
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
			ID   string
			Want uploads.Outcome
		}
	}
	if json.NewDecoder(io.LimitReader(os.Stdin, 64<<10)).Decode(&input) != nil || len(input.Cases) == 0 {
		t.Fatal("missing lab inputs")
	}
	auth := platform.NewAuthenticator(required("CONTRACT_OIDC_ISSUER"), required("CONTRACT_OIDC_AUDIENCE"), required("CONTRACT_OIDC_JWKS_URL"))
	ctx, ok := auth.Verify(t.Context(), input.Token)
	input.Token = ""
	if !ok {
		t.Fatal("subject validation")
	}
	pool := database(ctx)
	defer pool.Close()
	archive, err := storage.Archive("contract-originals:9000", secret("archive"), false, false)
	if err != nil {
		t.Fatal("storage")
	}
	originals, err := storage.OpenOriginals(required("CONTRACT_STORAGE_ROOT"), archive)
	if err != nil {
		t.Fatal("originals")
	}
	defer originals.Close()
	client := contracts.New(pool, 20<<20, "")
	exec := uploads.Executor{Repo: uploads.Repo{DB: pool}, Originals: originals, Auth: client, Results: client}
	for _, test := range input.Cases {
		session, code := exec.Repo.Get(ctx, test.ID)
		if code != 0 {
			t.Fatalf("session load: %d", code)
		}
		first := exec.Execute(ctx, session)
		// Deliberately use the original snapshot. A lost response cannot
		// require a caller to supply new session data or a fresh key.
		again := exec.Execute(ctx, session)
		if first.Outcome != test.Want || again.Outcome != test.Want {
			t.Fatalf("wanted %s, got %s (%d) and %s (%d)", test.Want, first.Outcome, first.Code, again.Outcome, again.Code)
		}
		if test.Want != uploads.Accepted && test.Want != uploads.Reused {
			if first.Session.ID != "" || again.Session.Receipt != nil {
				t.Fatal("denial leaked session")
			}
			continue
		}
		a, b := first.Session.Receipt, again.Session.Receipt
		if first.Code != 0 || again.Code != 0 || a == nil || b == nil || a.Version != b.Version || a.TaskID != b.TaskID || a.Contract != b.Contract || a.Number != b.Number || first.Session.ID != session.ID || again.Session.ID != session.ID {
			t.Fatal("unverified or unstable result")
		}
	}
}
