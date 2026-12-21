package uploads

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"

	"docpilot/upload/internal/platform"
	"docpilot/upload/internal/storage"
)

func (a *API) parts(w http.ResponseWriter, r *http.Request) {
	s, ok := a.load(w, r)
	if !ok {
		return
	}
	if !s.acceptsParts() {
		if s.multipart != "" && s.version != "" {
			platform.JSON(w, 200, PartList{Size: s.Spec.Size, PartBytes: s.partBytes, SHA: s.SHA, State: s.State, Parts: []storage.Part{}, Missing: []int{}})
			return
		}
		platform.Fail(w, 409)
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 10*time.Second)
	defer cancel()
	out, err := a.inspectParts(ctx, s)
	if err != nil {
		if !errors.Is(err, storage.ErrNoUpload) {
			platform.Fail(w, partCode(err))
			return
		}
		// Completion may have already consumed the handle. POST /complete will
		// locate and fully verify the pinned version; GET never finalizes writes.
		out.Parts = []storage.Part{}
		if s.State == "parts" {
			out.Missing, _ = reconcileParts(s.Spec.Size, nil, nil)
		}
	}
	if code := a.check(ctx, s); code != 0 {
		platform.Fail(w, code)
		return
	}
	platform.JSON(w, 200, out)
}

func parsePart(r *http.Request, s Session) (storage.Part, int) {
	raw := r.PathValue("n")
	n, err := strconv.Atoi(raw)
	p, ok := plan(s.Spec.Size, n)
	if err != nil || !ok || strconv.Itoa(n) != raw {
		return p, 422
	}
	if r.ContentLength > p.Size {
		return p, 413
	}
	byteRange := fmt.Sprintf("bytes %d-%d/%d", p.Start, p.Start+p.Size-1, s.Spec.Size)
	if len(r.Header.Values("Content-Range")) != 1 || r.Header.Get("Content-Range") != byteRange || r.ContentLength != p.Size || len(r.Header.Values("X-Part-SHA256")) != 1 {
		return p, 422
	}
	p.SHA = strings.ToLower(r.Header.Get("X-Part-SHA256"))
	if len(p.SHA) != 64 {
		return p, 422
	}
	return p, 0
}

func (a *API) putPart(w http.ResponseWriter, r *http.Request) {
	s, ok := a.load(w, r)
	if !ok {
		return
	}
	replay := s.multipart != "" && s.version != "" && (s.State == "accepted" || s.State == "staged" || s.State == "submitting")
	if !replay && (!s.acceptsParts() || s.State == "merging") {
		platform.Fail(w, 409)
		return
	}
	p, code := parsePart(r, s)
	if code != 0 {
		platform.Fail(w, code)
		return
	}
	select {
	case a.streams(s) <- struct{}{}:
		defer func() { <-a.streams(s) }()
	default:
		platform.Fail(w, 429)
		return
	}
	// Bound memory per transfer to one part. Validate before reserving an
	// immutable digest so a truncated HTTP body cannot poison a good retry.
	data := make([]byte, p.Size)
	_, err := io.ReadFull(http.MaxBytesReader(w, r.Body, p.Size), data)
	if err != nil || fmt.Sprintf("%x", sha256.Sum256(data)) != p.SHA {
		platform.Fail(w, 422)
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), time.Minute)
	defer cancel()
	if replay {
		records, err := a.Repo.intents(ctx, s)
		if err != nil {
			platform.Fail(w, 503)
			return
		}
		if records[p.Number] != p {
			platform.Fail(w, 409)
			return
		}
		if code = a.check(ctx, s); code != 0 {
			platform.Fail(w, code)
			return
		}
	} else if code = a.uploadPart(ctx, &s, p, data); code != 0 {
		platform.Fail(w, code)
		return
	}
	platform.JSON(w, 200, p)
}

func (a *API) complete(w http.ResponseWriter, r *http.Request) {
	s, ok := a.load(w, r)
	if !ok {
		return
	}
	if s.multipart == "" || r.ContentLength != 0 {
		platform.Fail(w, 409)
		return
	}
	if s.version != "" && s.State != "expired" && s.State != "cancelled" && s.State != "rejected" {
		if code := a.current(r.Context(), &s); code != 0 {
			platform.Fail(w, code)
			return
		}
		platform.JSON(w, 200, s)
		return
	}
	select {
	case a.streams(s) <- struct{}{}:
		defer func() { <-a.streams(s) }()
	default:
		platform.Fail(w, 429)
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 2*time.Minute)
	defer cancel()
	if code := a.merge(ctx, &s); code != 0 {
		platform.Fail(w, code)
		return
	}
	platform.JSON(w, 200, s)
}

func (a *API) cancel(w http.ResponseWriter, r *http.Request) {
	s, ok := a.load(w, r)
	if !ok {
		return
	}
	if r.ContentLength != 0 || s.batchRevision != 0 {
		platform.Fail(w, 409)
		return
	}
	ctx := r.Context()
	code := a.Repo.transferTx(ctx, &s, func(tx pgx.Tx, v *Session) int {
		if v.State == "accepted" || v.State == "cancelled" {
			return 0
		}
		switch v.State {
		case "receiving", "waiting", "parts", "merging", "staged", "submitting", "unknown", "queued", "retry", "blocked", "stopped", "dead", "paused":
		default:
			return 409
		}
		tag, err := tx.Exec(ctx, `UPDATE uploads.sessions SET state='cancelled',changed=now(),revision=revision+1
 WHERE id=$1 AND receipt IS NULL AND accepted_at IS NULL`, s.ID)
		if err != nil {
			return 503
		}
		if tag.RowsAffected() != 1 {
			return 409
		}
		if _, err = tx.Exec(ctx, `UPDATE uploads.dispatches SET state='stopped',reason='cancelled',lease_until=NULL,changed_at=clock_timestamp() WHERE session_id=$1 AND state<>'accepted'`, s.ID); err != nil {
			return 503
		}
		if _, err = tx.Exec(ctx, `UPDATE uploads.delegations SET revoked_at=clock_timestamp() WHERE session_id=$1 AND revoked_at IS NULL`, s.ID); err != nil {
			return 503
		}
		if _, err = tx.Exec(ctx, "INSERT INTO uploads.controls(session_id,actor,action,affected) VALUES($1,$2,'cancel',1)", s.ID, s.actor); err != nil {
			return 503
		}
		v.State = "cancelled"
		return 0
	})
	if code == 0 {
		code = a.current(ctx, &s)
	}
	if code != 0 {
		platform.Fail(w, code)
		return
	}
	platform.JSON(w, 200, s)
}
