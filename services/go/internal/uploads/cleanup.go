package uploads

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"time"

	"github.com/jackc/pgx/v5"
)

type CleanupReport struct {
	Scope    string `json:"scope"`
	Sessions int    `json:"sessions"`
	Objects  int    `json:"objects"`
	Bytes    int64  `json:"bytes"`
	Scanned  int    `json:"scanned"`
	Skipped  int    `json:"skipped"`
}

type cleanupCandidate struct {
	Session
	at    time.Time
	bytes int64
}

// One container handles one bounded batch. The host bounds the number of batches.
// Use a dedicated connection so loss of the advisory lock also stops finalization.
func (r Repo) Clean(ctx context.Context, b Sweeper, apply bool, expected string) (CleanupReport, error) {
	var stats CleanupReport
	conn, err := r.DB.Acquire(ctx)
	if err != nil {
		return stats, err
	}
	// This is a one-shot process. Never return a session lock to the pool.
	defer func() { _ = conn.Hijack().Close(context.Background()) }()
	var locked bool
	if err = conn.QueryRow(ctx, "SELECT pg_try_advisory_lock(428191)").Scan(&locked); err != nil {
		return stats, err
	}
	if !locked {
		return stats, errors.New("staging cleanup already running")
	}
	rows, err := conn.Query(ctx, `SELECT id::text,tenant::text,revision,changed,coalesce(object_key,''),reserved_bytes
 FROM uploads.cleanup_candidates ORDER BY expires,id LIMIT 500`)
	if err != nil {
		return stats, err
	}
	sessions, err := pgx.CollectRows(rows, func(row pgx.CollectableRow) (cleanupCandidate, error) {
		var c cleanupCandidate
		err := row.Scan(&c.ID, &c.tenant, &c.revision, &c.at, &c.key, &c.bytes)
		return c, err
	})
	if err != nil {
		return stats, err
	}
	stats.Scanned = len(sessions)
	digest := sha256.New()
	for _, c := range sessions {
		fmt.Fprintln(digest, c.ID, c.tenant, c.revision, c.at.UnixMicro(), c.key, c.bytes)
	}
	stats.Scope = fmt.Sprintf("%x", digest.Sum(nil))
	if expected != "" && expected != stats.Scope {
		return stats, errors.New("reviewed cleanup scope changed")
	}
	for _, c := range sessions {
		if c.key != "" && !c.validKey() {
			return stats, errors.New("untrusted session storage key")
		}
		step := func(finish bool) (bool, error) {
			var revision *int64
			err := conn.QueryRow(ctx, "SELECT uploads.cleanup_step($1,$2,$3,NULLIF($4::text,''),$5)", c.ID, c.revision, c.at, c.key, finish).Scan(&revision)
			if err != nil || revision == nil {
				return false, err
			}
			c.revision = *revision
			return true, nil
		}
		if apply {
			ok, err := step(false)
			if err != nil {
				return stats, err
			}
			if !ok {
				stats.Skipped++
				continue
			}
		}
		n, err := b.Sweep(ctx, c.prefix(), c.key, apply)
		if err != nil {
			return stats, err
		}
		if apply {
			// Never release a reservation after a partial delete or incomplete listing.
			remaining, err := b.Sweep(ctx, c.prefix(), c.key, false)
			if err != nil {
				return stats, err
			}
			if remaining != 0 {
				return stats, errors.New("staging verification incomplete")
			}
			ok, err := step(true)
			if err != nil {
				return stats, err
			}
			if !ok {
				stats.Skipped++
				continue
			}
		}
		stats.Sessions++
		stats.Bytes += c.bytes
		stats.Objects += n
	}
	return stats, nil
}
