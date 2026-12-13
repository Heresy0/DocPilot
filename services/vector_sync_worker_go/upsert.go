package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"time"
)

const (
	vectorEmbeddingDimension = 1024

	lockVectorTenantSQL = `
SELECT 1
FROM tenants
WHERE id = $1::uuid
FOR UPDATE`

	checkUpsertGenerationSQL = `
SELECT 1
FROM document_chunks
WHERE tenant_id = $1::uuid
	AND knowledge_base_id = $2::uuid
	AND document_id = $3::uuid
	AND vector_generation = $4
LIMIT 1`
)

type vectorRecord struct {
	ID              string    `json:"id"`
	ChunkID         string    `json:"chunk_id"`
	TenantID        string    `json:"tenant_id"`
	KnowledgeBaseID string    `json:"knowledge_base_id"`
	DocumentID      string    `json:"document_id"`
	Generation      string    `json:"generation"`
	Embedding       []float64 `json:"embedding"`
	CreatedAt       int64     `json:"created_at"`
}

// The tenant lock orders these writes with Python's index publication. It is
// held by the caller's transaction even after the query context is canceled.
func lockVectorTenant(ctx context.Context, tx *sql.Tx, tenantID string) error {
	queryCtx, cancel := context.WithTimeout(ctx, databaseTimeout)
	defer cancel()

	var one int
	err := tx.QueryRowContext(queryCtx, lockVectorTenantSQL, tenantID).Scan(&one)
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		return fmt.Errorf("lock vector tenant: %w", err)
	}
	return nil
}

func processUpsert(ctx context.Context, tx *sql.Tx, job claimedVectorJob, writeVectors func(context.Context, []vectorRecord) error) (errorKind string, err error) {
	if writeVectors == nil {
		return "", errors.New("Milvus upsert client is required")
	}
	records, err := decodeVectorImport(job.deleteJob, time.Now().Unix())
	if err != nil {
		return "InvalidUpsertJob", nil
	}
	if len(records) == 0 {
		return "", nil
	}
	if err := lockVectorTenant(ctx, tx, job.TenantID); err != nil {
		return "", err
	}

	queryCtx, cancel := context.WithTimeout(ctx, databaseTimeout)
	var one int
	err = tx.QueryRowContext(queryCtx, checkUpsertGenerationSQL,
		job.TenantID, job.KnowledgeBaseID, job.DocumentID, records[0].Generation,
	).Scan(&one)
	cancel()
	if errors.Is(err, sql.ErrNoRows) {
		// This durable import can outlive its SQL generation after reindexing.
		return "", nil
	}
	if err != nil {
		return "", fmt.Errorf("check upsert vector generation: %w", err)
	}
	if err := ctx.Err(); err != nil {
		return "", err
	}
	writeErr := writeVectors(ctx, records)
	if err := ctx.Err(); err != nil {
		return "", err
	}
	if errors.Is(writeErr, context.DeadlineExceeded) {
		return "MilvusUpsertTimeout", nil
	}
	if writeErr != nil {
		return "MilvusUpsertFailed", nil
	}
	return "", nil
}

func decodeVectorImport(job deleteJob, now int64) ([]vectorRecord, error) {
	// Read these two fields separately to distinguish a missing migrated
	// timestamp from null and to reject null as an embedding component.
	var payload struct {
		Records []struct {
			vectorRecord
			RawEmbedding json.RawMessage `json:"embedding"`
			RawCreatedAt json.RawMessage `json:"created_at"`
		} `json:"records"`
	}
	if err := json.Unmarshal(job.Payload, &payload); err != nil || payload.Records == nil {
		return nil, errors.New("invalid vector import payload")
	}
	records := make([]vectorRecord, 0, len(payload.Records))
	for _, raw := range payload.Records {
		record := raw.vectorRecord
		if record.TenantID != job.TenantID || record.KnowledgeBaseID != job.KnowledgeBaseID ||
			record.DocumentID != job.DocumentID {
			return nil, errors.New("vector import scope does not match the job")
		}
		if bytes.Contains(raw.RawEmbedding, []byte("null")) ||
			json.Unmarshal(raw.RawEmbedding, &record.Embedding) != nil {
			return nil, errors.New("invalid vector import embedding")
		}
		record.CreatedAt = now
		if len(raw.RawCreatedAt) != 0 {
			if bytes.Equal(raw.RawCreatedAt, []byte("null")) ||
				json.Unmarshal(raw.RawCreatedAt, &record.CreatedAt) != nil {
				return nil, errors.New("invalid vector import timestamp")
			}
		}
		record.ID = vectorRecordID(record.ChunkID, record.Generation)
		records = append(records, record)
	}
	if err := validateVectorRecords(records); err != nil {
		return nil, err
	}
	return records, nil
}

func vectorRecordID(chunkID, generation string) string {
	digest := sha256.Sum256([]byte(chunkID + ":" + generation))
	return hex.EncodeToString(digest[:])
}

func validateVectorRecords(records []vectorRecord) error {
	if len(records) == 0 {
		return nil
	}
	first := records[0]
	if !vectorUUIDPattern.MatchString(first.TenantID) ||
		!vectorUUIDPattern.MatchString(first.KnowledgeBaseID) ||
		!vectorUUIDPattern.MatchString(first.DocumentID) ||
		!generationPattern.MatchString(first.Generation) {
		return errors.New("invalid vector import scope or generation")
	}

	seen := make(map[string]struct{}, len(records))
	for _, record := range records {
		if record.TenantID != first.TenantID || record.KnowledgeBaseID != first.KnowledgeBaseID ||
			record.DocumentID != first.DocumentID || record.Generation != first.Generation {
			return errors.New("vector import rows must belong to one document generation")
		}
		if _, duplicate := seen[record.ChunkID]; duplicate {
			return errors.New("duplicate vector chunk ID")
		}
		seen[record.ChunkID] = struct{}{}
		if record.ChunkID == "" || len(record.ChunkID) > 64 ||
			record.ID != vectorRecordID(record.ChunkID, record.Generation) {
			return errors.New("invalid vector record ID")
		}
		if len(record.Embedding) != vectorEmbeddingDimension {
			return errors.New("invalid vector embedding dimension")
		}
		for _, coordinate := range record.Embedding {
			if math.IsNaN(coordinate) || math.IsInf(coordinate, 0) {
				return errors.New("invalid vector embedding coordinate")
			}
		}
	}
	return nil
}
