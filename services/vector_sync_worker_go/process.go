package main

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"log"
	"time"
)

const (
	maxVectorAttempts = 10

	vectorSucceededSQL = `
UPDATE vector_sync_jobs
SET status = 'succeeded',
	attempt_count = attempt_count + 1,
	payload = '{}'::json,
	last_error = NULL,
	updated_at = now()
WHERE id = $1::uuid AND operation = $2 AND status = 'queued'`

	vectorFailedSQL = `
UPDATE vector_sync_jobs
SET status = $3,
	attempt_count = attempt_count + 1,
	last_error = $4,
	available_at = now() + $5::int * interval '1 second',
	updated_at = now()
WHERE id = $1::uuid AND operation = $2 AND status = 'queued'`
)

type vectorJobOperations struct {
	delete        func(context.Context, string) error
	upsert        func(context.Context, []vectorRecord) error
	recordAttempt func(operation, outcome string, elapsed time.Duration)
	scopes        vectorScopes
}

// processOnce keeps the queue row locked through the Milvus attempt and commit.
// Both operations can be replayed if the remote write succeeds before a rollback.
func processOnce(ctx context.Context, db *sql.DB, operations vectorJobOperations, deleteTimeout time.Duration) (bool, error) {
	if operations.delete == nil || deleteTimeout <= 0 {
		return false, errors.New("vector deletion requires a client and a positive timeout")
	}

	tx, err := db.BeginTx(ctx, nil)
	if err != nil {
		return false, fmt.Errorf("begin vector sync transaction: %w", err)
	}
	defer tx.Rollback()

	job, found, err := claimVectorJob(ctx, tx, operations.upsert != nil, operations.scopes)
	if err != nil || !found {
		return false, err
	}
	started := time.Now()
	if err := ctx.Err(); err != nil {
		return false, err
	}

	errorKind := ""
	switch job.Operation {
	case "delete":
		errorKind = processDelete(ctx, job.deleteJob, operations.delete, deleteTimeout)
	case "upsert":
		if operations.upsert == nil {
			return false, errors.New("claimed an upsert in delete-only mode")
		}
		errorKind, err = processUpsert(ctx, tx, job, operations.upsert)
		if err != nil {
			return false, err
		}
	default:
		return false, errors.New("claimed an unsupported vector sync operation")
	}
	// A request timeout can be recorded using the still-active transaction.
	// A canceled transaction must roll back and allow the job to be replayed.
	if err := ctx.Err(); err != nil {
		return false, err
	}

	var result sql.Result
	status := "succeeded"
	attempt := job.AttemptCount + 1
	updateCtx, cancel := context.WithTimeout(ctx, databaseTimeout)
	defer cancel()
	if errorKind == "" {
		result, err = tx.ExecContext(updateCtx, vectorSucceededSQL, job.ID, job.Operation)
	} else {
		status = "queued"
		if attempt >= maxVectorAttempts {
			status = "failed"
		}
		retrySeconds := min(60, attempt*5)
		result, err = tx.ExecContext(updateCtx, vectorFailedSQL, job.ID, job.Operation, status, errorKind, retrySeconds)
	}
	if err != nil {
		return false, fmt.Errorf("update vector sync job state: %w", err)
	}
	updated, err := result.RowsAffected()
	if err != nil {
		return false, fmt.Errorf("read vector sync job update count: %w", err)
	}
	if updated != 1 {
		return false, errors.New("claimed vector sync job state was not updated")
	}
	if err := tx.Commit(); err != nil {
		return false, fmt.Errorf("commit vector sync transaction: %w", err)
	}

	if operations.recordAttempt != nil {
		outcome := status
		if status == "queued" {
			outcome = "retry"
		}
		operations.recordAttempt(job.Operation, outcome, time.Since(started))
	}
	if errorKind != "" {
		log.Printf("event=vector_sync.%s_failure job=%s status=%s attempt=%d error_type=%s",
			job.Operation, job.ID, status, attempt, errorKind)
	}
	return true, nil
}

func processDelete(ctx context.Context, job deleteJob, deleteVectors func(context.Context, string) error, timeout time.Duration) string {
	filter, err := job.filter()
	if err != nil {
		return "InvalidDeleteJob"
	}
	attemptCtx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	err = deleteVectors(attemptCtx, filter)
	if errors.Is(attemptCtx.Err(), context.DeadlineExceeded) || errors.Is(err, context.DeadlineExceeded) {
		return "MilvusDeleteTimeout"
	}
	if err != nil {
		return "MilvusDeleteFailed"
	}
	return ""
}
