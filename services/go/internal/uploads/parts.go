package uploads

import (
	"bytes"
	"context"
	"errors"
	"path"
	"slices"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"docpilot/upload/internal/storage"
)

type MultipartStore interface {
	BeginParts(context.Context, string, string) (string, error)
	WritePart(context.Context, string, string, int, []byte) error
	Parts(context.Context, string, string) ([]storage.Part, error)
	MergeParts(context.Context, string, string, []storage.Part) (string, error)
	FindMerge(context.Context, string, string) (string, error)
	VerifyMerge(context.Context, string, string, string, int64) error
}

// One immutable plan per provider upload. Rows are written before PUT so
// ListParts can resolve a lost reply without trusting unrecorded parts.
func plan(size int64, n int) (storage.Part, bool) {
	if size <= 0 || size > 50<<20 || n < 1 || n > 10 {
		return storage.Part{}, false
	}
	start := int64(n-1) * storage.PartBytes
	if start >= size {
		return storage.Part{}, false
	}
	return storage.Part{Number: n, Start: start, Size: min(size-start, storage.PartBytes)}, true
}

func (s Session) acceptsParts() bool {
	return s.Spec.Digest != "" && (s.SHA == "" || strings.EqualFold(s.Spec.Digest, s.SHA)) &&
		(s.State == "waiting" || s.State == "parts" || s.State == "merging") &&
		(s.State == "waiting" || s.validKey() && s.partBytes == storage.PartBytes && s.multipart != "")
}

func (r Repo) reservePart(ctx context.Context, s *Session, p storage.Part, validHeader bool) int {
	return r.transferTx(ctx, s, func(tx pgx.Tx, v *Session) int {
		if !v.acceptsParts() || v.State == "merging" {
			return 409
		}
		if v.State == "waiting" {
			if v.transfers > 0 {
				if _, err := tx.Exec(ctx, "SELECT pg_advisory_xact_lock(428190)"); err != nil {
					return 503
				}
				if code := r.checkAttempt(ctx, tx, *v); code != 0 {
					return code
				}
			}
			if v.key == "" {
				v.key = v.prefix() + uuid.NewString()
			}
			if !v.validKey() {
				return 409
			}
			v.multipart = uuid.NewString()
			v.partBytes = storage.PartBytes
			v.handle, v.merged, v.State = "", "", "parts"
			tag, err := tx.Exec(ctx, `UPDATE uploads.sessions SET multipart=$2,object_key=$3,provider_id=NULL,merged_version=NULL,part_bytes=$4,
 state='parts',transfers=transfers+1,revision=revision+1,failure=0,changed=now()
 WHERE id=$1 AND NOT cleaned AND receipt IS NULL AND expires>clock_timestamp()`, v.ID, v.multipart, v.key, v.partBytes)
			if err != nil {
				return 503
			}
			if tag.RowsAffected() != 1 {
				return 409
			}
			v.revision++
		} else if _, err := tx.Exec(ctx, "UPDATE uploads.sessions SET changed=now() WHERE id=$1", v.ID); err != nil {
			return 503
		}
		tag, err := tx.Exec(ctx, `INSERT INTO uploads.parts(session_id,attempt,part_no,byte_start,bytes,sha) VALUES($1,$2,$3,$4,$5,$6)
 ON CONFLICT DO NOTHING`, v.ID, v.multipart, p.Number, p.Start, p.Size, p.SHA)
		if err != nil {
			return 503
		}
		if tag.RowsAffected() == 0 {
			var same bool
			if tx.QueryRow(ctx, `SELECT byte_start=$4 AND bytes=$5 AND sha=$6 FROM uploads.parts
 WHERE session_id=$1 AND attempt=$2 AND part_no=$3`, v.ID, v.multipart, p.Number, p.Start, p.Size, p.SHA).Scan(&same) != nil {
				return 503
			}
			if !same {
				return 409
			}
		}
		// A validly transmitted file with a bad signature must be repairable
		// through the same revision mechanism as a rejected whole upload.
		if !validHeader {
			if _, err := tx.Exec(ctx, `UPDATE uploads.sessions SET state='rejected',failure=422,changed=now(),revision=revision+1 WHERE id=$1`, v.ID); err != nil {
				return 503
			}
			v.State = "rejected"
		}
		return 0
	})
}

func (r Repo) attach(ctx context.Context, s *Session, id string) int {
	return r.transferTx(ctx, s, func(tx pgx.Tx, v *Session) int {
		if v.State != "parts" || v.multipart != s.multipart || id == "" {
			return 409
		}
		// Racing first parts may create an extra empty handle. Only the winner
		// ever receives bytes. Cleanup enumerates every handle under the exact key.
		if v.handle != "" {
			return 0
		}
		_, err := tx.Exec(ctx, "UPDATE uploads.sessions SET provider_id=$2 WHERE id=$1", v.ID, id)
		if err != nil {
			return 503
		}
		v.handle = id
		return 0
	})
}

func (r Repo) intents(ctx context.Context, s Session) (map[int]storage.Part, error) {
	rows, err := r.DB.Query(ctx, "SELECT part_no,byte_start,bytes,sha FROM uploads.parts WHERE session_id=$1 AND attempt=$2", s.ID, s.multipart)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	recorded := map[int]storage.Part{}
	for rows.Next() {
		var p storage.Part
		if err = rows.Scan(&p.Number, &p.Start, &p.Size, &p.SHA); err != nil {
			return nil, err
		}
		recorded[p.Number] = p
	}
	return recorded, rows.Err()
}

func reconcileParts(size int64, recorded map[int]storage.Part, remote []storage.Part) ([]int, error) {
	seen := map[int]bool{}
	for _, p := range remote {
		wanted, ok := plan(size, p.Number)
		wanted.SHA = recorded[p.Number].SHA
		p.ETag = ""
		if !ok || wanted.SHA == "" || seen[p.Number] || wanted != p || recorded[p.Number] != p {
			return nil, storage.ErrIntegrity
		}
		seen[p.Number] = true
	}
	missing := []int{}
	for i := 1; int64(i-1)*storage.PartBytes < size; i++ {
		if !seen[i] {
			missing = append(missing, i)
		}
	}
	return missing, nil
}

type PartList struct {
	Size      int64          `json:"size"`
	PartBytes int64          `json:"part_bytes"`
	SHA       string         `json:"sha256"`
	State     string         `json:"state"`
	Parts     []storage.Part `json:"parts"`
	Missing   []int          `json:"missing"`
}

// Query storage before the intent rows. No part can exist before its intent
// commits. A part still being written may briefly show as missing.
func (a *API) inspectParts(ctx context.Context, s Session) (PartList, error) {
	out := PartList{Size: s.Spec.Size, PartBytes: storage.PartBytes, SHA: s.Spec.Digest, State: s.State, Parts: []storage.Part{}, Missing: []int{}}
	var err error
	if s.State != "waiting" && s.handle != "" {
		out.Parts, err = a.PartsStore.Parts(ctx, s.key, s.handle)
		if err != nil {
			return out, err
		}
	}
	var recorded map[int]storage.Part
	if len(out.Parts) > 0 {
		recorded, err = a.Repo.intents(ctx, s)
		if err != nil {
			return out, err
		}
	}
	out.Missing, err = reconcileParts(s.Spec.Size, recorded, out.Parts)
	return out, err
}

func (a *API) uploadPart(ctx context.Context, s *Session, p storage.Part, data []byte) int {
	validHeader := p.Number != 1 || bytes.HasPrefix(data, []byte(magic[strings.ToLower(path.Ext(s.Spec.Filename))]))
	if code := a.Repo.reservePart(ctx, s, p, validHeader); code != 0 {
		return code
	}
	if !validHeader {
		return 422
	}
	if s.handle == "" {
		id, err := a.PartsStore.BeginParts(ctx, s.key, s.multipart)
		if err != nil {
			return 503
		}
		if code := a.Repo.attach(ctx, s, id); code != 0 {
			return code
		}
	}
	view, err := a.inspectParts(ctx, *s)
	if errors.Is(err, storage.ErrNoUpload) {
		// If the provider expired an incomplete upload, restart that handle
		// only. Never do this for a consumed handle in the merging state.
		if code := a.replaceHandle(ctx, s); code != 0 {
			return code
		}
		view, err = a.inspectParts(ctx, *s)
	}
	if err != nil {
		return partCode(err)
	}
	if slices.Contains(view.Missing, p.Number) {
		if err = a.PartsStore.WritePart(ctx, s.key, s.handle, p.Number, data); err != nil {
			return partCode(err)
		}
	}
	// No ACL snapshots are carried across a network transfer.
	return a.Repo.transferTx(ctx, s, func(_ pgx.Tx, v *Session) int {
		if v.multipart != s.multipart || v.State != "parts" {
			return 409
		}
		return 0
	})
}

func (a *API) replaceHandle(ctx context.Context, s *Session) int {
	next, err := a.PartsStore.BeginParts(ctx, s.key, s.multipart)
	if err != nil || next == "" {
		return 503
	}
	return a.Repo.transferTx(ctx, s, func(tx pgx.Tx, v *Session) int {
		if v.State != "parts" || v.multipart != s.multipart {
			return 409
		}
		if v.handle != s.handle {
			return 0
		}
		if _, err := tx.Exec(ctx, "UPDATE uploads.sessions SET provider_id=$2,revision=revision+1,changed=now() WHERE id=$1", v.ID, next); err != nil {
			return 503
		}
		v.handle = next
		v.revision++
		return 0
	})
}

func partCode(err error) int {
	if errors.Is(err, storage.ErrIntegrity) || errors.Is(err, storage.ErrNoUpload) {
		return 409
	}
	return 503
}

const mergeLease = 30 * time.Second

func (r Repo) claimMerge(ctx context.Context, s *Session) int {
	return r.transferTx(ctx, s, func(tx pgx.Tx, v *Session) int {
		if !v.acceptsParts() || v.multipart != s.multipart || s.handle == "" || v.handle != s.handle || v.revision != s.revision {
			return 409
		}
		tag, err := tx.Exec(ctx, `UPDATE uploads.sessions SET state='merging',revision=revision+1,changed=clock_timestamp()
 WHERE id=$1 AND expires>clock_timestamp() AND NOT cleaned AND merged_version IS NULL
 AND (state='parts' OR (state='merging' AND changed<=clock_timestamp()-$2::interval))`, v.ID, mergeLease)
		if err != nil {
			return 503
		}
		if tag.RowsAffected() != 1 {
			return 409
		}
		v.State = "merging"
		v.revision++
		return 0
	})
}

// Both the provider handle and the merged object were missing. Fence the
// old merge by revision and attempt, but keep the same upload, key, quota
// and immutable part digests. A concurrent pin does not bump revision.
func (r Repo) reopenParts(ctx context.Context, s *Session) int {
	return r.transferTx(ctx, s, func(tx pgx.Tx, v *Session) int {
		if v.State != "merging" || v.revision != s.revision || v.multipart != s.multipart ||
			v.handle != s.handle || v.key != s.key || v.merged != "" {
			return 409
		}
		next := uuid.NewString()
		tag, err := tx.Exec(ctx, `UPDATE uploads.sessions SET state='parts',provider_id=NULL,multipart=$2,
 revision=revision+1,changed=clock_timestamp()
 WHERE id=$1 AND merged_version IS NULL AND version_id IS NULL AND receipt IS NULL AND NOT cleaned
 AND expires>clock_timestamp() AND changed<=clock_timestamp()-$3::interval`, v.ID, next, mergeLease)
		if err != nil {
			return 503
		}
		if tag.RowsAffected() != 1 {
			return 409
		}
		tag, err = tx.Exec(ctx, `INSERT INTO uploads.parts(session_id,attempt,part_no,byte_start,bytes,sha)
 SELECT session_id,$3,part_no,byte_start,bytes,sha FROM uploads.parts WHERE session_id=$1 AND attempt=$2`,
			v.ID, v.multipart, next)
		if err != nil {
			return 503
		}
		if tag.RowsAffected() != (v.Spec.Size+storage.PartBytes-1)/storage.PartBytes {
			return 409
		}
		v.State, v.handle, v.multipart = "parts", "", next
		v.revision++
		return 0
	})
}

func (r Repo) finishMerge(ctx context.Context, s *Session, version string, valid bool) int {
	return r.transferTx(ctx, s, func(tx pgx.Tx, v *Session) int {
		if v.State == "staged" && v.version == version {
			return 0
		}
		if v.State != "merging" || v.revision != s.revision || v.multipart != s.multipart || v.merged != version || version == "" {
			return 409
		}
		v.State, v.version, v.SHA, v.Failure = "staged", version, strings.ToLower(v.Spec.Digest), 0
		if !valid {
			v.State, v.version, v.SHA, v.Failure = "rejected", "", "", 422
		}
		tag, err := tx.Exec(ctx, `UPDATE uploads.sessions SET state=$2,version_id=nullif($3,''),sha=nullif($4,''),failure=$5,
 revision=revision+1,changed=now() WHERE id=$1 AND expires>clock_timestamp() AND NOT cleaned`, v.ID, v.State, v.version, v.SHA, v.Failure)
		if err != nil {
			return 503
		}
		if tag.RowsAffected() != 1 {
			return 409
		}
		return 0
	})
}

func (a *API) merge(ctx context.Context, s *Session) int {
	if !s.acceptsParts() || s.handle == "" {
		return 409
	}
	version := s.merged
	if version == "" {
		view, err := a.inspectParts(ctx, *s)
		switch {
		case errors.Is(err, storage.ErrNoUpload) && s.State == "merging":
			version, err = a.PartsStore.FindMerge(ctx, s.key, s.multipart)
			if errors.Is(err, storage.ErrMergeMissing) {
				if code := a.Repo.reopenParts(ctx, s); code != 0 {
					return code
				}
				// The file is not staged. Ask the client to re-read this session.
				return 409
			}
		case err != nil:
			return partCode(err)
		case len(view.Missing) > 0:
			return 409
		default:
			if code := a.Repo.claimMerge(ctx, s); code != 0 {
				return code
			}
			mergeCtx, cancel := context.WithTimeout(ctx, mergeLease-5*time.Second)
			defer cancel()
			version, err = a.PartsStore.MergeParts(mergeCtx, s.key, s.handle, view.Parts)
		}
		if err != nil {
			return partCode(err)
		}
		if version == "" || version == "null" {
			return 503
		}
		// Pin separately. A crash before this write is resolved from the exact
		// attempt, and a crash after it can never substitute a newer object.
		tag, err := a.Repo.DB.Exec(ctx, `UPDATE uploads.sessions SET merged_version=$3 WHERE id=$1 AND revision=$2
 AND state='merging' AND (merged_version IS NULL OR merged_version=$3)`, s.ID, s.revision, version)
		if err != nil {
			return 503
		}
		if tag.RowsAffected() != 1 {
			return 409
		}
	}
	err := a.PartsStore.VerifyMerge(ctx, s.key, version, strings.ToLower(s.Spec.Digest), s.Spec.Size)
	if err != nil && !errors.Is(err, storage.ErrIntegrity) {
		return 503
	}
	if code := a.Repo.finishMerge(ctx, s, version, err == nil); code != 0 {
		return code
	}
	if err != nil {
		return 422
	}
	return 0
}
