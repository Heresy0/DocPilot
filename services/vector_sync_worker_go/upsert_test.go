package main

import (
	"context"
	"database/sql"
	"database/sql/driver"
	"encoding/json"
	"errors"
	"io"
	"math"
	"slices"
	"testing"
)

const (
	importTestTenantID   = "00000000-0000-0000-0000-000000000001"
	importTestKBID       = "00000000-0000-0000-0000-000000000002"
	importTestDocumentID = "00000000-0000-0000-0000-000000000003"
	importTestGeneration = "0123456789abcdef0123456789abcdef"
)

func TestDecodeVectorImportFromMigration(t *testing.T) {
	first := migrationVectorRow("chunk-a")
	second := migrationVectorRow("chunk-b")
	second["created_at"] = int64(159)
	second["id"] = "ignored-migration-value"
	job := importTestJob(t, first, second)

	records, err := decodeVectorImport(job.deleteJob, 800)
	if err != nil {
		t.Fatal(err)
	}
	if len(records) != 2 || records[0].ID != "a242ff96ae2ad51176e4a3a8aceeb25cb25ad5fcbd7c1e408fa4614ad5643860" ||
		records[0].CreatedAt != 800 || records[1].CreatedAt != 159 ||
		records[1].ID != vectorRecordID("chunk-b", importTestGeneration) ||
		len(records[0].Embedding) != vectorEmbeddingDimension || records[0].Embedding[0] != 0.125 {
		t.Fatal("migration import did not preserve the vector data and normalize its identifiers or timestamps")
	}
}

func TestDecodeVectorImportRejectsInvalidRecords(t *testing.T) {
	invalidCoordinate := func(value any) []any {
		values := make([]any, vectorEmbeddingDimension)
		for i := range values {
			values[i] = 0
		}
		values[0] = value
		return values
	}
	tests := []struct {
		name    string
		field   string
		value   any
		chunkID string
	}{
		{name: "cross tenant", field: "tenant_id", value: importTestDocumentID},
		{name: "cross knowledge base", field: "knowledge_base_id", value: importTestDocumentID},
		{name: "cross document", field: "document_id", value: importTestTenantID},
		{name: "invalid generation", field: "generation", value: "short"},
		{name: "multiple generations", field: "generation", value: "ffffffffffffffffffffffffffffffff"},
		{name: "duplicate chunk", chunkID: "chunk-a"},
		{name: "embedding dimension", field: "embedding", value: []float64{1}},
		{name: "null embedding coordinate", field: "embedding", value: invalidCoordinate(nil)},
		{name: "boolean embedding coordinate", field: "embedding", value: invalidCoordinate(true)},
		{name: "unrepresentable coordinate", field: "embedding", value: invalidCoordinate(json.Number("1e10000"))},
		{name: "null timestamp", field: "created_at", value: nil},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			chunkID := tt.chunkID
			if chunkID == "" {
				chunkID = "chunk-b"
			}
			row := migrationVectorRow(chunkID)
			if tt.field != "" {
				row[tt.field] = tt.value
			}
			job := importTestJob(t, migrationVectorRow("chunk-a"), row)
			if _, err := decodeVectorImport(job.deleteJob, 800); err == nil {
				t.Fatal("accepted invalid vector import")
			}
		})
	}
}

func TestValidateVectorRecordsRejectsNonfiniteAndUnboundValues(t *testing.T) {
	job := importTestJob(t, migrationVectorRow("chunk-a"))
	records, err := decodeVectorImport(job.deleteJob, 800)
	if err != nil {
		t.Fatal(err)
	}
	for _, bad := range []float64{math.NaN(), math.Inf(1), math.Inf(-1)} {
		records[0].Embedding[0] = bad
		if err := validateVectorRecords(records); err == nil {
			t.Fatal("accepted nonfinite coordinate")
		}
	}
	records[0].Embedding[0] = 0
	records[0].ID = "wrong"
	if err := validateVectorRecords(records); err == nil {
		t.Fatal("accepted mismatched vector record ID")
	}
}

func TestProcessUpsertChecksGenerationUnderTenantLock(t *testing.T) {
	sqlFailure := errors.New("simulated SQL failure")
	writeFailure := errors.New("private remote response")
	tests := []struct {
		name            string
		noTenant        bool
		noGeneration    bool
		lockError       error
		generationError error
		writeError      error
		cancelOnWrite   bool
		empty           bool
		invalid         bool
		wantQueries     []string
		wantWrites      int
		wantKind        string
		wantErr         error
	}{
		{
			name: "active generation", wantQueries: []string{lockVectorTenantSQL, checkUpsertGenerationSQL}, wantWrites: 1,
		},
		{
			name: "no tenant row is ignored", noTenant: true, noGeneration: true,
			wantQueries: []string{lockVectorTenantSQL, checkUpsertGenerationSQL},
		},
		{
			name: "obsolete generation succeeds without Milvus", noGeneration: true,
			wantQueries: []string{lockVectorTenantSQL, checkUpsertGenerationSQL},
		},
		{
			name: "lock error rolls back upstream", lockError: sqlFailure,
			wantQueries: []string{lockVectorTenantSQL}, wantErr: sqlFailure,
		},
		{
			name: "generation lookup error rolls back upstream", generationError: sqlFailure,
			wantQueries: []string{lockVectorTenantSQL, checkUpsertGenerationSQL}, wantErr: sqlFailure,
		},
		{
			name: "remote retry", writeError: writeFailure,
			wantQueries: []string{lockVectorTenantSQL, checkUpsertGenerationSQL}, wantWrites: 1, wantKind: "MilvusUpsertFailed",
		},
		{
			name: "remote timeout can be recorded", writeError: context.DeadlineExceeded,
			wantQueries: []string{lockVectorTenantSQL, checkUpsertGenerationSQL}, wantWrites: 1, wantKind: "MilvusUpsertTimeout",
		},
		{
			name: "service cancellation rolls back upstream", cancelOnWrite: true,
			wantQueries: []string{lockVectorTenantSQL, checkUpsertGenerationSQL}, wantWrites: 1, wantErr: context.Canceled,
		},
		{name: "empty import", empty: true},
		{name: "invalid payload", invalid: true, wantKind: "InvalidUpsertJob"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			databaseDriver := &upsertProcessTestDB{
				t: t, noTenant: tt.noTenant, noGeneration: tt.noGeneration,
				lockError: tt.lockError, generationError: tt.generationError,
			}
			db := sql.OpenDB(databaseDriver)
			t.Cleanup(func() { db.Close() })
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			tx, err := db.BeginTx(ctx, nil)
			if err != nil {
				t.Fatal(err)
			}
			defer tx.Rollback()

			job := importTestJob(t, migrationVectorRow("chunk-a"))
			if tt.empty {
				job.Payload = []byte(`{"records":[]}`)
			}
			if tt.invalid {
				job.Payload = []byte(`{"records":null}`)
			}
			writes := 0
			kind, err := processUpsert(ctx, tx, job, func(writeCtx context.Context, records []vectorRecord) error {
				writes++
				if _, hasDeadline := writeCtx.Deadline(); hasDeadline {
					t.Error("remote batch inherited the short SQL deadline")
				}
				if len(records) != 1 || records[0].ChunkID != "chunk-a" {
					t.Fatal("unexpected records handed to Milvus")
				}
				if !slices.Equal(databaseDriver.queries, []string{lockVectorTenantSQL, checkUpsertGenerationSQL}) {
					t.Fatal("Milvus was called before tenant lock and generation verification")
				}
				if tt.cancelOnWrite {
					cancel()
				}
				return tt.writeError
			})
			if kind != tt.wantKind || !errors.Is(err, tt.wantErr) {
				t.Fatalf("processUpsert = (%q, %v), want (%q, %v)", kind, err, tt.wantKind, tt.wantErr)
			}
			if writes != tt.wantWrites || !slices.Equal(databaseDriver.queries, tt.wantQueries) {
				t.Fatalf("writes=%d, SQL queries=%v", writes, databaseDriver.queries)
			}
		})
	}
}

func migrationVectorRow(chunkID string) map[string]any {
	embedding := make([]float64, vectorEmbeddingDimension)
	embedding[0] = 0.125
	return map[string]any{
		"chunk_id": chunkID, "tenant_id": importTestTenantID, "knowledge_base_id": importTestKBID,
		"document_id": importTestDocumentID, "generation": importTestGeneration, "embedding": embedding,
	}
}

func importTestJob(t *testing.T, rows ...map[string]any) claimedVectorJob {
	t.Helper()
	payload, err := json.Marshal(map[string]any{"records": rows})
	if err != nil {
		t.Fatal(err)
	}
	return claimedVectorJob{
		Operation: "upsert",
		deleteJob: deleteJob{
			TenantID: importTestTenantID, KnowledgeBaseID: importTestKBID, DocumentID: importTestDocumentID,
			Payload: payload,
		},
	}
}

type upsertProcessTestDB struct {
	t               *testing.T
	queries         []string
	noTenant        bool
	noGeneration    bool
	lockError       error
	generationError error
}

func (db *upsertProcessTestDB) Connect(context.Context) (driver.Conn, error) { return db, nil }
func (db *upsertProcessTestDB) Driver() driver.Driver                        { return db }
func (db *upsertProcessTestDB) Open(string) (driver.Conn, error)             { return db, nil }
func (*upsertProcessTestDB) Close() error                                    { return nil }
func (*upsertProcessTestDB) Prepare(string) (driver.Stmt, error) {
	return nil, errors.New("unexpected prepare")
}
func (db *upsertProcessTestDB) Begin() (driver.Tx, error) { return db, nil }
func (*upsertProcessTestDB) Commit() error                { return nil }
func (*upsertProcessTestDB) Rollback() error              { return nil }

func (db *upsertProcessTestDB) QueryContext(ctx context.Context, query string, args []driver.NamedValue) (driver.Rows, error) {
	if _, bounded := ctx.Deadline(); !bounded {
		db.t.Error("unbounded SQL query")
	}
	db.queries = append(db.queries, query)
	var got []string
	for _, arg := range args {
		value, ok := arg.Value.(string)
		if !ok {
			db.t.Fatalf("unexpected query arg type: %T", arg.Value)
		}
		got = append(got, value)
	}
	switch query {
	case lockVectorTenantSQL:
		if !slices.Equal(got, []string{importTestTenantID}) {
			db.t.Errorf("tenant lock scope: %v", got)
		}
		return &upsertProcessTestRows{present: !db.noTenant}, db.lockError
	case checkUpsertGenerationSQL:
		if !slices.Equal(got, []string{importTestTenantID, importTestKBID, importTestDocumentID, importTestGeneration}) {
			db.t.Errorf("generation lookup scope: %v", got)
		}
		return &upsertProcessTestRows{present: !db.noGeneration}, db.generationError
	default:
		return nil, errors.New("unexpected query")
	}
}

type upsertProcessTestRows struct {
	present bool
}

func (*upsertProcessTestRows) Columns() []string { return []string{"present"} }
func (*upsertProcessTestRows) Close() error      { return nil }

func (rows *upsertProcessTestRows) Next(dest []driver.Value) error {
	if !rows.present {
		return io.EOF
	}
	rows.present = false
	dest[0] = int64(1)
	return nil
}
