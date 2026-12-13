package main

import (
	"context"
	"database/sql"
	"database/sql/driver"
	"errors"
	"io"
	"slices"
	"testing"
	"time"
)

const (
	processTestJobID      = "00000000-0000-0000-0000-000000000004"
	processTestGeneration = "0123456789abcdef0123456789abcdef"
	processTestPayload    = `{"generation":"` + processTestGeneration + `"}`
	processTestFilter     = `tenant_id == "00000000-0000-0000-0000-000000000001" and knowledge_base_id in ["00000000-0000-0000-0000-000000000002"] and document_id == "00000000-0000-0000-0000-000000000003" and generation == "` + processTestGeneration + `"`
)

func TestProcessOnceUpdatesDeleteJobState(t *testing.T) {
	privateError := errors.New("private remote response")
	tests := []struct {
		name          string
		payload       string
		attemptCount  int64
		remoteErr     error
		waitForExpiry bool
		wantStatus    string
		wantOutcome   string
		wantErrorKind string
		wantDelay     int64
	}{
		{name: "success", payload: processTestPayload, wantStatus: "succeeded", wantOutcome: "succeeded"},
		{
			name: "retry", payload: processTestPayload, remoteErr: privateError,
			wantStatus: "queued", wantOutcome: "retry", wantErrorKind: "MilvusDeleteFailed", wantDelay: 5,
		},
		{
			name: "attempt timeout still records a retry", payload: processTestPayload, attemptCount: 1, waitForExpiry: true,
			wantStatus: "queued", wantOutcome: "retry", wantErrorKind: "MilvusDeleteTimeout", wantDelay: 10,
		},
		{
			name: "invalid filter never reaches Milvus", payload: `{}`, attemptCount: 2,
			wantStatus: "queued", wantOutcome: "retry", wantErrorKind: "InvalidDeleteJob", wantDelay: 15,
		},
		{
			name: "tentative attempt ten exhausts retries", payload: processTestPayload, attemptCount: 9, remoteErr: privateError,
			wantStatus: "failed", wantOutcome: "failed", wantErrorKind: "MilvusDeleteFailed", wantDelay: 50,
		},
		{
			name: "legacy attempts cap retry delay", payload: processTestPayload, attemptCount: 12, remoteErr: privateError,
			wantStatus: "failed", wantOutcome: "failed", wantErrorKind: "MilvusDeleteFailed", wantDelay: 60,
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			session := newDeleteProcessTestDB(tt.payload, tt.attemptCount)
			database := sql.OpenDB(session)
			t.Cleanup(func() { database.Close() })

			deleteTimeout := time.Second
			if tt.waitForExpiry {
				deleteTimeout = time.Millisecond
			}
			operations := vectorJobOperations{
				delete: func(ctx context.Context, filter string) error {
					session.events = append(session.events, "delete")
					if filter != processTestFilter {
						t.Errorf("delete filter = %q", filter)
					}
					if _, ok := ctx.Deadline(); !ok {
						t.Error("Milvus attempt had no deadline")
					}
					if tt.waitForExpiry {
						<-ctx.Done()
						return ctx.Err()
					}
					return tt.remoteErr
				},
				recordAttempt: func(operation, outcome string, elapsed time.Duration) {
					session.events = append(session.events, "record")
					if operation != "delete" || outcome != tt.wantOutcome {
						t.Errorf("recorded attempt = (%q, %q), want (delete, %q)", operation, outcome, tt.wantOutcome)
					}
					if elapsed < 0 || (tt.waitForExpiry && elapsed < deleteTimeout) {
						t.Errorf("recorded attempt duration %v did not include the Milvus attempt", elapsed)
					}
				},
			}
			done, err := processOnce(context.Background(), database, operations, deleteTimeout)
			if err != nil || !done {
				t.Fatalf("processOnce = (%t, %v)", done, err)
			}

			wantEvents := []string{"begin", "claim", "delete", "update", "commit", "record"}
			if tt.wantErrorKind == "InvalidDeleteJob" {
				wantEvents = []string{"begin", "claim", "update", "commit", "record"}
			}
			if !slices.Equal(session.events, wantEvents) {
				t.Fatalf("events = %v, want %v", session.events, wantEvents)
			}
			wantSQL := vectorSucceededSQL
			wantArgs := []any{processTestJobID, "delete"}
			if tt.wantStatus != "succeeded" {
				wantSQL = vectorFailedSQL
				wantArgs = append(wantArgs, tt.wantStatus, tt.wantErrorKind, tt.wantDelay)
			}
			if session.updateSQL != wantSQL || !slices.Equal(session.updateArgs, wantArgs) {
				t.Errorf("state update = (%q, %v), want (%q, %v)", session.updateSQL, session.updateArgs, wantSQL, wantArgs)
			}
		})
	}
}

func TestProcessOnceRollsBackWithoutUpdatingWhenNoJobIsClaimed(t *testing.T) {
	session := newDeleteProcessTestDB(processTestPayload, 0)
	session.row = nil
	database := sql.OpenDB(session)
	t.Cleanup(func() { database.Close() })

	done, err := processOnce(context.Background(), database, vectorJobOperations{delete: func(context.Context, string) error {
		t.Error("Milvus was called without a claimed job")
		return nil
	}}, time.Second)
	if done || err != nil || !slices.Equal(session.events, []string{"begin", "claim", "rollback"}) {
		t.Fatalf("processOnce = (%t, %v), events %v", done, err, session.events)
	}
}

func TestProcessOnceRejectsClaimFromAnotherRoute(t *testing.T) {
	session := newDeleteProcessTestDB(processTestPayload, 0)
	session.scopeArgument = `[{"tenant_id":"00000000-0000-0000-0000-000000000001","knowledge_base_id":"00000000-0000-0000-0000-000000000099"}]`
	database := sql.OpenDB(session)
	t.Cleanup(func() { database.Close() })

	done, err := processOnce(context.Background(), database, vectorJobOperations{
		delete: func(context.Context, string) error {
			t.Fatal("called Milvus for a job from an unowned route")
			return nil
		},
		scopes: vectorScopes{{TenantID: "00000000-0000-0000-0000-000000000001", KnowledgeBaseID: "00000000-0000-0000-0000-000000000099"}},
	}, time.Second)
	if done || err == nil || err.Error() != "claimed a vector job outside the configured route" {
		t.Fatalf("processOnce = (%t, %v), want out-of-route rejection", done, err)
	}
	if want := []string{"begin", "claim", "rollback"}; !slices.Equal(session.events, want) {
		t.Fatalf("events = %v, want %v", session.events, want)
	}
}

func TestProcessOnceDoesNotReportUncommittedDelete(t *testing.T) {
	for _, tt := range []struct {
		name       string
		affected   int64
		commitErr  error
		finalEvent string
	}{
		{name: "missing update", affected: 0, finalEvent: "rollback"},
		{name: "failed commit", affected: 1, commitErr: errors.New("commit failed"), finalEvent: "commit"},
	} {
		t.Run(tt.name, func(t *testing.T) {
			session := newDeleteProcessTestDB(processTestPayload, 0)
			session.affected = tt.affected
			session.commitErr = tt.commitErr
			database := sql.OpenDB(session)
			t.Cleanup(func() { database.Close() })

			operations := vectorJobOperations{
				delete: func(context.Context, string) error {
					session.events = append(session.events, "delete")
					return nil
				},
				recordAttempt: func(operation, outcome string, _ time.Duration) {
					t.Errorf("recorded an uncommitted %s attempt as %s", operation, outcome)
				},
			}
			done, err := processOnce(context.Background(), database, operations, time.Second)
			wantEvents := []string{"begin", "claim", "delete", "update", tt.finalEvent}
			if done || err == nil || !slices.Equal(session.events, wantEvents) {
				t.Fatalf("processOnce = (%t, %v), events %v, want %v", done, err, session.events, wantEvents)
			}
		})
	}
}

func TestProcessOnceRollsBackWhenOuterContextIsCanceled(t *testing.T) {
	session := newDeleteProcessTestDB(processTestPayload, 0)
	session.rolledBack = make(chan struct{})
	database := sql.OpenDB(session)
	t.Cleanup(func() { database.Close() })
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	done, err := processOnce(ctx, database, vectorJobOperations{delete: func(context.Context, string) error {
		session.events = append(session.events, "delete")
		cancel()
		return nil
	}}, time.Second)
	if done || !errors.Is(err, context.Canceled) {
		t.Fatalf("processOnce = (%t, %v), want cancellation", done, err)
	}
	select {
	case <-session.rolledBack:
	case <-time.After(time.Second):
		t.Fatal("transaction was not rolled back")
	}
	if want := []string{"begin", "claim", "delete", "rollback"}; !slices.Equal(session.events, want) {
		t.Fatalf("events = %v, want %v", session.events, want)
	}
}

// deleteProcessTestDB implements just the database/sql protocol used by the
// delete consumer. It records the transaction flow without a database service.
type deleteProcessTestDB struct {
	row           []driver.Value
	events        []string
	scopeArgument string
	updateSQL     string
	updateArgs    []any
	affected      int64
	commitErr     error
	rolledBack    chan struct{}
}

func newDeleteProcessTestDB(payload string, attemptCount int64) *deleteProcessTestDB {
	return &deleteProcessTestDB{
		row: []driver.Value{
			processTestJobID,
			"00000000-0000-0000-0000-000000000001",
			"00000000-0000-0000-0000-000000000002",
			"00000000-0000-0000-0000-000000000003",
			payload,
			attemptCount,
			"delete",
		},
		affected: 1,
	}
}

func (db *deleteProcessTestDB) Connect(context.Context) (driver.Conn, error) { return db, nil }
func (db *deleteProcessTestDB) Driver() driver.Driver                        { return db }
func (db *deleteProcessTestDB) Open(string) (driver.Conn, error)             { return db, nil }
func (db *deleteProcessTestDB) Close() error                                 { return nil }

func (db *deleteProcessTestDB) Prepare(string) (driver.Stmt, error) {
	return nil, errors.New("unexpected prepare")
}

func (db *deleteProcessTestDB) Begin() (driver.Tx, error) {
	db.events = append(db.events, "begin")
	return db, nil
}

func (db *deleteProcessTestDB) Commit() error {
	db.events = append(db.events, "commit")
	return db.commitErr
}

func (db *deleteProcessTestDB) Rollback() error {
	db.events = append(db.events, "rollback")
	if db.rolledBack != nil {
		close(db.rolledBack)
	}
	return nil
}

func (db *deleteProcessTestDB) QueryContext(_ context.Context, query string, args []driver.NamedValue) (driver.Rows, error) {
	db.events = append(db.events, "claim")
	wantQuery, wantArgs := claimVectorSQL, []driver.NamedValue{{Ordinal: 1, Value: false}}
	if db.scopeArgument != "" {
		wantQuery = claimScopedVectorSQL
		wantArgs = append(wantArgs, driver.NamedValue{Ordinal: 2, Value: db.scopeArgument})
	}
	if query != wantQuery || !slices.Equal(args, wantArgs) {
		return nil, errors.New("unexpected claim query")
	}
	return &deleteProcessTestRows{row: db.row}, nil
}

func (db *deleteProcessTestDB) ExecContext(_ context.Context, query string, args []driver.NamedValue) (driver.Result, error) {
	db.events = append(db.events, "update")
	db.updateSQL = query
	for _, arg := range args {
		db.updateArgs = append(db.updateArgs, arg.Value)
	}
	return driver.RowsAffected(db.affected), nil
}

type deleteProcessTestRows struct {
	row []driver.Value
}

func (*deleteProcessTestRows) Columns() []string {
	return []string{"id", "tenant_id", "knowledge_base_id", "document_id", "payload", "attempt_count", "operation"}
}

func (*deleteProcessTestRows) Close() error { return nil }

func (rows *deleteProcessTestRows) Next(dest []driver.Value) error {
	if rows.row == nil {
		return io.EOF
	}
	copy(dest, rows.row)
	rows.row = nil
	return nil
}
