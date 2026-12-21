package uploads

import (
	"context"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"docpilot/upload/internal/contracts"
)

// ReserveGroup runs inside the caller's batch transaction. Either all reservations
// and item links commit or none do. Batch request keys cannot come from HTTP.
func (r Repo) ReserveGroup(ctx context.Context, tx pgx.Tx, scope contracts.Scope, specs []Spec, revision int) ([]string, int) {
	if _, err := tx.Exec(ctx, "SELECT pg_advisory_xact_lock(428190)"); err != nil {
		return nil, 503
	}
	var total int64
	ids := make([]string, len(specs))
	rows := make([][]any, len(specs))
	for i, spec := range specs {
		if code := spec.Validate(scope.Limit); code != 0 {
			return nil, code
		}
		total += spec.Size
		id := uuid.New()
		ids[i] = id.String()
		rows[i] = []any{id, uuid.MustParse(scope.Tenant), uuid.MustParse(scope.Actor), "batch:" + ids[i], spec, spec.Size, revision}
	}
	if code := r.CheckBatchBudget(ctx, tx, total); code != 0 {
		return nil, code
	}
	_, err := tx.CopyFrom(ctx, pgx.Identifier{"uploads", "sessions"}, []string{"id", "tenant", "actor", "request_key", "spec", "bytes", "batch_revision"}, pgx.CopyFromRows(rows))
	if err != nil {
		return nil, 503
	}
	return ids, 0
}
