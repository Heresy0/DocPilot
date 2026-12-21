package uploads

import (
	"bufio"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"path"
	"regexp"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/google/uuid"

	"docpilot/upload/internal/platform"
)

type Store interface {
	Put(context.Context, string, io.Reader, int64) (string, error)
}

type API struct {
	Executor
	SingleEnabled, BatchEnabled bool
	BatchStreams                chan struct{}
	Limits                      *Limits
	Store                       Store
	PartsStore                  MultipartStore
	Streams                     chan struct{}
}

func (a *API) Routes(m *http.ServeMux) {
	m.HandleFunc("POST /api/uploads", a.create)
	m.HandleFunc("GET /api/uploads", a.recent)
	m.HandleFunc("POST /api/uploads/{id}/delegation", a.operation("delegate"))
	for _, action := range []string{"dispatch", "revoke", "replay"} {
		m.HandleFunc("POST /api/uploads/{id}/"+action, a.operation(action))
	}
	m.HandleFunc("GET /api/uploads/{id}/parts", a.parts)
	m.HandleFunc("PUT /api/uploads/{id}/parts/{n}", a.putPart)
	m.HandleFunc("POST /api/uploads/{id}/complete", a.complete)
	m.HandleFunc("POST /api/uploads/{id}/cancel", a.cancel)
	m.HandleFunc("POST /api/uploads/{id}/submit", a.submit)
	m.HandleFunc("GET /api/uploads/{id}", a.get)
	m.HandleFunc("PUT /api/uploads/{id}/content", a.put)
}

func equal(a, b Spec) bool {
	x, _ := json.Marshal(a)
	y, _ := json.Marshal(b)
	return string(x) == string(y)
}

var RequestKey = regexp.MustCompile("^[a-zA-Z0-9_-]{8,100}$")
var magic = map[string]string{".pdf": "%PDF-", ".docx": "PK\x03\x04"}

func (s Spec) Validate(limit int64) int {
	if s.Size > limit {
		return 413
	}
	f := s.Filename
	header := magic[strings.ToLower(path.Ext(f))]
	if strings.ContainsRune(f, '\ufffd') || header == "" || len(path.Ext(f)) == len(f) || s.Size <= int64(len(header)) || strings.TrimSpace(f) != f || utf8.RuneCountInString(f) > 240 || strings.ContainsAny(f, "/\\:") || strings.IndexFunc(f, unicode.IsControl) >= 0 {
		return 422
	}
	if s.Digest != "" {
		if _, err := hex.DecodeString(s.Digest); err != nil || len(s.Digest) != 64 {
			return 422
		}
	}
	return 0
}

func (a *API) create(w http.ResponseWriter, r *http.Request) {
	if !a.SingleEnabled {
		platform.Fail(w, 409)
		return
	}
	var spec Spec
	key := r.Header.Get("Idempotency-Key")
	if len(r.Header.Values("Idempotency-Key")) != 1 || !RequestKey.MatchString(key) || !platform.Read(w, r, &spec, 16384) || spec.History != nil || spec.Target.FromRow != "" || spec.Target.Create != nil || !spec.Target.Normalize() {
		platform.Fail(w, 422)
		return
	}
	scope, code := a.Auth.Check(r.Context(), spec.Target)
	if code == 0 {
		code = spec.Validate(scope.Limit)
	}
	if code != 0 {
		platform.Fail(w, code)
		return
	}
	if !a.Limits.Allow(scope.Tenant, false, 0) {
		platform.Fail(w, 429)
		return
	}
	s, code := a.Repo.Reserve(r.Context(), scope, key, spec)
	if code != 0 {
		platform.Fail(w, code)
		return
	}
	if code = a.current(r.Context(), &s); code != 0 {
		platform.Fail(w, code)
		return
	}
	s.MaxBytes = scope.Limit
	platform.JSON(w, 200, s)
}

func (a *API) load(w http.ResponseWriter, r *http.Request) (Session, bool) {
	id := r.PathValue("id")
	if uuid.Validate(id) != nil {
		platform.Fail(w, 404)
		return Session{}, false
	}
	s, code := a.Repo.Get(r.Context(), id)
	if code == 0 {
		code = a.check(r.Context(), s)
	}
	if code != 0 {
		platform.Fail(w, code)
		return Session{}, false
	}
	if r.Method != http.MethodGet && !a.enabled(s) {
		platform.Fail(w, 409)
		return Session{}, false
	}
	if r.Method != http.MethodGet && !a.Limits.Allow(s.tenant, s.batchRevision > 0, max(r.ContentLength, 0)) {
		platform.Fail(w, 429)
		return Session{}, false
	}
	return s, true
}
func (a *API) streams(s Session) chan struct{} {
	if s.batchRevision > 0 {
		return a.BatchStreams
	}
	return a.Streams
}

func (a *API) enabled(s Session) bool {
	if s.batchRevision > 0 {
		return a.BatchEnabled
	}
	return a.SingleEnabled
}

func (a *API) get(w http.ResponseWriter, r *http.Request) {
	if s, ok := a.load(w, r); ok {
		if s.State != "accepted" && s.batchRevision == 0 {
			// An opaque ID alone grants nothing. Only the current owner can
			// discover and revoke the grant after closing the original tab.
			if err := a.Repo.DB.QueryRow(r.Context(), `SELECT coalesce((SELECT id::text FROM uploads.delegations
                WHERE session_id=$1 AND actor=$2 AND tenant=$3 AND revoked_at IS NULL AND expires_at>clock_timestamp()),'')`,
				s.ID, s.actor, s.tenant).Scan(&s.Delegation); err != nil {
				platform.Fail(w, 503)
				return
			}
		}
		if code := a.current(r.Context(), &s); code != 0 {
			platform.Fail(w, code)
			return
		}
		platform.JSON(w, 200, s)
	}
}

func (a *API) put(w http.ResponseWriter, r *http.Request) {
	s, ok := a.load(w, r)
	if !ok {
		return
	}
	if s.State != "waiting" {
		platform.Fail(w, 409)
		return
	}
	if r.ContentLength > s.Spec.Size {
		platform.Fail(w, 413)
		return
	}
	if r.ContentLength != s.Spec.Size {
		platform.Fail(w, 422)
		return
	}
	select {
	case a.streams(s) <- struct{}{}:
		defer func() { <-a.streams(s) }()
	default:
		platform.Fail(w, 429)
		return
	}
	if code := a.Repo.claimTransfer(r.Context(), &s); code != 0 {
		platform.Fail(w, code)
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 4*time.Minute)
	defer cancel()
	previous := s.SHA
	code := a.receive(ctx, &s, http.MaxBytesReader(w, r.Body, s.Spec.Size))
	// Finish independently of the connection. A late revocation or token
	// expiry cannot leave the file staged under a stale grant.
	save, done := context.WithTimeout(context.WithoutCancel(ctx), 5*time.Second)
	defer done()
	if code == 0 {
		code = a.Repo.finishTransfer(save, &s, "staged")
	}
	if code != 0 {
		next := "waiting"
		if (s.SHA != "" || s.batchRevision > 0) && code == 422 {
			next = "rejected"
		}
		s.SHA, s.version, s.Failure = previous, "", code
		if result := a.Repo.finishTransfer(save, &s, next); result != 0 && code != 401 && code != 403 && code != 404 {
			code = result
		}
		platform.Fail(w, code)
		return
	}
	platform.JSON(w, 200, s)
}

func (a *API) receive(ctx context.Context, s *Session, body io.Reader) int {
	r := bufio.NewReader(body)
	expected := magic[strings.ToLower(path.Ext(s.Spec.Filename))]
	head, err := r.Peek(len(expected))
	if err != nil || string(head) != expected {
		return 422
	}
	h := sha256.New()
	src := &io.LimitedReader{R: io.TeeReader(r, h), N: s.Spec.Size}
	version, err := a.Store.Put(ctx, s.key, src, s.Spec.Size)
	if err != nil || src.N != 0 || version == "" || version == "null" {
		return 503
	}
	prior := s.SHA
	s.SHA = fmt.Sprintf("%x", h.Sum(nil))
	if prior != "" && prior != s.SHA {
		return 422
	}
	if s.Spec.Digest != "" && !strings.EqualFold(s.Spec.Digest, s.SHA) {
		return 422
	}
	s.version = version
	return 0
}
