package contracts

import (
	"context"
	"errors"
	"io"
	"net/http"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"docpilot/upload/internal/platform"
)

type Scope struct {
	Tenant, Actor string
	Limit         int64
}

type Client struct {
	DB       *pgxpool.Pool
	Limit    int64
	retryURL string
	http     *http.Client
}

func New(db *pgxpool.Pool, limit int64, base string) *Client {
	return &Client{DB: db, Limit: limit, retryURL: base + "/api/contract-tasks/",
		http: &http.Client{Timeout: 10 * time.Second, Transport: &http.Transport{}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}}
}

// Retry is the sole HTTP dependency on Python. It never creates a task.
func (c *Client) Retry(ctx context.Context, auth, id string) int {
	if !canonicalID(id) {
		return 404
	}
	req, err := http.NewRequestWithContext(ctx, "POST", c.retryURL+id+"/retry", nil)
	if err != nil {
		return 503
	}
	req.Header.Set("Authorization", auth)
	res, err := c.http.Do(req)
	if err != nil {
		return 503
	}
	defer res.Body.Close()
	_, _ = io.Copy(io.Discard, io.LimitReader(res.Body, 8192))
	switch res.StatusCode {
	case 200, 202:
		return 0
	case 401, 403, 404, 409, 429:
		return res.StatusCode
	default:
		return 503
	}
}

type queryer interface {
	QueryRow(context.Context, string, ...any) pgx.Row
}

func writer(ctx context.Context, q queryer, lock bool) int {
	var mode string
	if err := q.QueryRow(ctx, "SELECT uploads.writer_mode($1)", lock).Scan(&mode); err != nil {
		return 503
	}
	if mode != "async" {
		return 409
	}
	return 0
}

func (c *Client) Writable(ctx context.Context) int { return writer(ctx, c.DB, false) }

// Resolve the Keycloak sub on every request. The security-definer functions
// permit SELECT FOR SHARE without giving this role any ACL editing privileges.
func scopeFor(ctx context.Context, q queryer, library string, protect bool) (Scope, int) {
	var scope Scope
	sub, ok := platform.Subject(ctx)
	if !ok {
		return scope, 401
	}
	err := q.QueryRow(ctx, "SELECT tenant::text,actor::text FROM uploads.resolve_subject($1,$2)", sub, protect).Scan(&scope.Tenant, &scope.Actor)
	if errors.Is(err, pgx.ErrNoRows) {
		return scope, 403
	}
	if err != nil {
		return scope, 503
	}
	if library != "" {
		if !canonicalID(library) {
			return scope, 422
		}
		var allowed bool
		err = q.QueryRow(ctx, "SELECT uploads.can_edit($1,$2,$3,$4)", scope.Tenant, scope.Actor, library, protect).Scan(&allowed)
		if err != nil {
			return scope, 503
		}
		if !allowed {
			return scope, 404
		}
	}
	return scope, 0
}

// Protect is called on the caller's transaction, never on a separate pool
// connection. All transfer and provider I/O must already have finished.
func Protect(ctx context.Context, tx pgx.Tx, owner Scope, library string) int {
	if code := writer(ctx, tx, true); code != 0 {
		return code
	}
	current, code := scopeFor(ctx, tx, library, true)
	if code != 0 {
		return code
	}
	if current.Tenant != owner.Tenant || current.Actor != owner.Actor {
		return 404
	}
	return 0
}

func (c *Client) Check(ctx context.Context, t Target) (Scope, int) {
	if !t.Normalize() {
		return Scope{}, 422
	}
	scope, code := scopeFor(ctx, c.DB, t.Library, false)
	if code != 0 {
		return scope, code
	}
	scope.Limit = c.Limit
	if t.Create == nil && t.FromRow == "" {
		var exists bool
		err := c.DB.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM public.contracts
 WHERE tenant_id=$1 AND knowledge_base_id=$2 AND id=$3)`, scope.Tenant, t.Library, t.Contract).Scan(&exists)
		if err != nil {
			return scope, 503
		}
		if !exists {
			return scope, 404
		}
	}
	return scope, 0
}
