package main

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"time"
)

const databaseTimeout = 10 * time.Second

const dueVectorJobsSQL = `
SELECT id::text, tenant_id::text, knowledge_base_id::text,
	document_id::text, payload::text, attempt_count, operation
FROM vector_sync_jobs
WHERE (operation = 'delete' OR ($1::boolean AND operation = 'upsert'))
	AND status = 'queued'
	AND available_at <= now()`

const lockNextVectorJobSQL = `
ORDER BY created_at, id
LIMIT 1
FOR UPDATE SKIP LOCKED`

const claimVectorSQL = dueVectorJobsSQL + lockNextVectorJobSQL

const claimScopedVectorSQL = dueVectorJobsSQL + `
	AND (tenant_id, knowledge_base_id) IN (
		SELECT tenant_id, knowledge_base_id
		FROM jsonb_to_recordset($2::jsonb) AS scope(tenant_id uuid, knowledge_base_id uuid)
	)` + lockNextVectorJobSQL

type claimedVectorJob struct {
	ID           string
	Operation    string
	AttemptCount int
	deleteJob
}

func claimVectorJob(ctx context.Context, tx *sql.Tx, includeUpserts bool, scopes vectorScopes) (claimedVectorJob, bool, error) {
	if scopes != nil && len(scopes) == 0 {
		return claimedVectorJob{}, false, nil
	}
	query, args := claimVectorSQL, []any{includeUpserts}
	if scopes != nil {
		encoded, err := json.Marshal(scopes)
		if err != nil {
			return claimedVectorJob{}, false, errors.New("cannot encode vector job scopes")
		}
		query, args = claimScopedVectorSQL, append(args, string(encoded))
	}
	ctx, cancel := context.WithTimeout(ctx, databaseTimeout)
	defer cancel()
	var job claimedVectorJob
	var payload string

	err := tx.QueryRowContext(ctx, query, args...).Scan(
		&job.ID, &job.TenantID, &job.KnowledgeBaseID,
		&job.DocumentID, &payload, &job.AttemptCount, &job.Operation,
	)
	if errors.Is(err, sql.ErrNoRows) {
		return claimedVectorJob{}, false, nil
	}
	if err != nil {
		return claimedVectorJob{}, false, fmt.Errorf("claim vector sync job: %w", err)
	}
	if !scopes.contains(job.TenantID, job.KnowledgeBaseID) {
		return claimedVectorJob{}, false, errors.New("claimed a vector job outside the configured route")
	}

	job.Payload = []byte(payload)
	return job, true, nil
}
