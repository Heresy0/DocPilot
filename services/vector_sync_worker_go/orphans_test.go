package main

import (
	"context"
	"database/sql"
	"database/sql/driver"
	"errors"
	"io"
	"slices"
	"strings"
	"testing"
)

func TestCleanupOrphansRechecksUnderLockAndDeduplicates(t *testing.T) {
	protected := strings.Repeat("1", 32)
	recentlyPublished := strings.Repeat("2", 32)
	db := &orphanTestDB{protected: protected, present: recentlyPublished}
	store := &orphanTestStore{db: db, candidates: []orphanRecord{
		orphanCandidate(protected),
		orphanCandidate(recentlyPublished),
		orphanCandidate(processTestGeneration),
		orphanCandidate(processTestGeneration),
	}}
	conn := sql.OpenDB(db)
	defer conn.Close()

	cleaned, err := cleanupOrphans(context.Background(), conn, store, 42, 1000, nil)
	if cleaned != 1 || err != nil {
		t.Fatalf("cleanupOrphans = (%d, %v)", cleaned, err)
	}
	if !slices.Equal(store.filters, []string{processTestFilter}) || !slices.Equal(store.excluded, []string{protected}) {
		t.Fatalf("unexpected filters %v or excluded generations %v", store.filters, store.excluded)
	}
	if !slices.Equal(db.events, []string{"snapshot", "list", "begin", "lock", "recheck", "commit",
		"begin", "lock", "recheck", "delete", "commit"}) {
		t.Fatalf("unexpected cleanup flow %v", db.events)
	}
}

func TestCleanupOrphansAbortsOnFailedReferenceCheck(t *testing.T) {
	db := &orphanTestDB{recheckErr: errors.New("cannot read document chunks")}
	store := &orphanTestStore{db: db, candidates: []orphanRecord{orphanCandidate(processTestGeneration)}}
	conn := sql.OpenDB(db)
	defer conn.Close()

	cleaned, err := cleanupOrphans(context.Background(), conn, store, 42, 1000, nil)
	if cleaned != 0 || !errors.Is(err, db.recheckErr) || len(store.filters) > 0 {
		t.Fatalf("cleanupOrphans = (%d, %v), filters %v", cleaned, err, store.filters)
	}
	if !slices.Equal(db.events, []string{"snapshot", "list", "begin", "lock", "recheck", "rollback"}) {
		t.Fatalf("unexpected cleanup flow %v", db.events)
	}
}

func TestCleanupOrphansRejectsMissingGeneration(t *testing.T) {
	db := &orphanTestDB{}
	store := &orphanTestStore{db: db, candidates: []orphanRecord{orphanCandidate("")}}
	conn := sql.OpenDB(db)
	defer conn.Close()

	cleaned, err := cleanupOrphans(context.Background(), conn, store, 42, 1000, nil)
	if cleaned != 0 || err == nil || len(store.filters) > 0 {
		t.Fatalf("cleanupOrphans = (%d, %v), filters %v", cleaned, err, store.filters)
	}
	if !slices.Equal(db.events, []string{"snapshot", "list"}) {
		t.Fatalf("unexpected cleanup flow %v", db.events)
	}
}

func TestCleanupOrphansRejectsUnownedScope(t *testing.T) {
	db := &orphanTestDB{}
	store := &orphanTestStore{db: db, candidates: []orphanRecord{orphanCandidate(processTestGeneration)}}
	conn := sql.OpenDB(db)
	t.Cleanup(func() { conn.Close() })
	scopes := vectorScopes{{TenantID: "00000000-0000-0000-0000-000000000001", KnowledgeBaseID: "00000000-0000-0000-0000-000000000099"}}

	cleaned, err := cleanupOrphans(context.Background(), conn, store, 42, 1000, scopes)
	if cleaned != 0 || err == nil || len(store.filters) != 0 || !slices.Equal(store.scopes, scopes) {
		t.Fatalf("cleanupOrphans = (%d, %v), filters %v, scopes %v", cleaned, err, store.filters, store.scopes)
	}
	if !slices.Equal(db.events, []string{"snapshot", "list"}) {
		t.Fatalf("unexpected cleanup flow %v", db.events)
	}
}

func orphanCandidate(generation string) orphanRecord {
	return orphanRecord{
		TenantID: "00000000-0000-0000-0000-000000000001", KnowledgeBaseID: "00000000-0000-0000-0000-000000000002",
		DocumentID: "00000000-0000-0000-0000-000000000003", Generation: generation,
	}
}

type orphanTestStore struct {
	db         *orphanTestDB
	candidates []orphanRecord
	excluded   []string
	filters    []string
	scopes     vectorScopes
}

func (store *orphanTestStore) oldRecords(_ context.Context, cutoff int64, limit int, excluded []string, scopes vectorScopes) ([]orphanRecord, error) {
	store.db.events = append(store.db.events, "list")
	if cutoff != 42 || limit != 1000 {
		return nil, errors.New("unexpected cutoff or limit")
	}
	store.excluded = excluded
	store.scopes = scopes
	return store.candidates, nil
}

func (store *orphanTestStore) delete(_ context.Context, filter string) error {
	store.db.events = append(store.db.events, "delete")
	store.filters = append(store.filters, filter)
	return nil
}

type orphanTestDB struct {
	deleteProcessTestDB
	protected  string
	present    string
	recheckErr error
}

func (db *orphanTestDB) Connect(context.Context) (driver.Conn, error) { return db, nil }

func (db *orphanTestDB) QueryContext(_ context.Context, query string, args []driver.NamedValue) (driver.Rows, error) {
	switch {
	case query == protectedGenerationsSQL:
		db.events = append(db.events, "snapshot")
		if db.protected == "" {
			return &orphanTestRow{}, nil
		}
		return &orphanTestRow{value: db.protected}, nil
	case strings.Contains(query, "FROM tenants") && strings.Contains(query, "FOR UPDATE"):
		db.events = append(db.events, "lock")
		return &orphanTestRow{value: int64(1)}, nil
	case query == generationPresentSQL && len(args) == 1:
		db.events = append(db.events, "recheck")
		if db.recheckErr != nil {
			return nil, db.recheckErr
		}
		return &orphanTestRow{value: args[0].Value == db.present}, nil
	default:
		return nil, errors.New("unexpected SQL during orphan cleanup")
	}
}

type orphanTestRow struct {
	value driver.Value
}

func (*orphanTestRow) Columns() []string { return []string{"value"} }
func (*orphanTestRow) Close() error      { return nil }
func (r *orphanTestRow) Next(dest []driver.Value) error {
	if r.value == nil {
		return io.EOF
	}
	dest[0], r.value = r.value, nil
	return nil
}
