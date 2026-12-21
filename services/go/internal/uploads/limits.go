package uploads

import (
	"context"
	"sync"
	"time"

	"github.com/jackc/pgx/v5"
	"golang.org/x/time/rate"
)

// Reserve a quarter of staging capacity for independent uploads. Enforce
// both checks under the existing advisory lock, including replacement rows.
func (r Repo) CheckBatchBudget(ctx context.Context, tx pgx.Tx, n int64) int {
	var used int64
	if tx.QueryRow(ctx, usageSQL+" AND batch_revision IS NOT NULL").Scan(&used) != nil {
		return 503
	}
	if n > r.Budget-r.Budget/4-used {
		return quotaDenied(ctx)
	}
	return r.CheckBudget(ctx, tx, n)
}
func (r Repo) checkAttempt(ctx context.Context, tx pgx.Tx, s Session) int {
	if s.batchRevision > 0 {
		return r.CheckBatchBudget(ctx, tx, s.Spec.Size)
	}
	return r.CheckBudget(ctx, tx, s.Spec.Size)
}

type allowance struct {
	count, bytes *rate.Limiter
	last         time.Time
}
type Limits struct {
	mu      sync.Mutex
	tenants map[string]*allowance
}

// Only authenticated tenant IDs enter the map. The two classes never share
// a limiter. Byte bursts permit a single maximum-size original.
func (l *Limits) Allow(tenant string, batch bool, size int64) bool {
	if l == nil {
		return true
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.tenants == nil {
		l.tenants = make(map[string]*allowance)
	}
	key := tenant + "/single"
	requests, bandwidth := 40, 32<<20
	if batch {
		key = tenant + "/batch"
		requests, bandwidth = 25, 8<<20
	}
	now := time.Now()
	a := l.tenants[key]
	if a == nil {
		if len(l.tenants) > 2048 {
			for k, v := range l.tenants {
				if now.Sub(v.last) > time.Minute {
					delete(l.tenants, k)
				}
			}
			if len(l.tenants) > 2048 {
				return false
			}
		}
		a = &allowance{count: rate.NewLimiter(rate.Limit(requests), requests*2), bytes: rate.NewLimiter(rate.Limit(bandwidth), 50<<20)}
		l.tenants[key] = a
	}
	a.last = now
	return size >= 0 && size <= 50<<20 && a.count.AllowN(now, 1) && a.bytes.AllowN(now, int(size))
}
