package main

import (
	"context"
	"database/sql"
	"fmt"
)

const protectedGenerationsSQL = "SELECT DISTINCT vector_generation FROM document_chunks"
const generationPresentSQL = "SELECT EXISTS (SELECT 1 FROM document_chunks WHERE vector_generation = $1)"

type orphanVectorStore interface {
	oldRecords(ctx context.Context, cutoff int64, limit int, excludeGenerations []string, scopes vectorScopes) ([]orphanRecord, error)
	delete(ctx context.Context, filter string) error
}

func cleanupOrphans(ctx context.Context, db *sql.DB, store orphanVectorStore, cutoff int64, limit int, scopes vectorScopes) (int, error) {
	if scopes != nil && len(scopes) == 0 {
		return 0, nil
	}
	protected, err := protectedVectorGenerations(ctx, db)
	if err != nil {
		return 0, fmt.Errorf("read protected vector generations: %w", err)
	}
	excluded := make([]string, 0, len(protected))
	for generation := range protected {
		excluded = append(excluded, generation)
	}
	candidates, err := store.oldRecords(ctx, cutoff, limit, excluded, scopes)
	if err != nil {
		return 0, fmt.Errorf("scan old Milvus vectors: %w", err)
	}

	cleaned := 0
	seen := make(map[orphanRecord]bool, len(candidates))
	for _, candidate := range candidates {
		if !scopes.contains(candidate.TenantID, candidate.KnowledgeBaseID) {
			return cleaned, fmt.Errorf("orphan vector candidate is outside the configured route")
		}
		if protected[candidate.Generation] || seen[candidate] {
			continue
		}
		seen[candidate] = true
		deleted, err := cleanupOrphanGeneration(ctx, db, store, candidate)
		if err != nil {
			return cleaned, err
		}
		if deleted {
			cleaned++
		}
	}
	return cleaned, nil
}

func protectedVectorGenerations(ctx context.Context, db *sql.DB) (map[string]bool, error) {
	ctx, cancel := context.WithTimeout(ctx, databaseTimeout)
	defer cancel()
	rows, err := db.QueryContext(ctx, protectedGenerationsSQL)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	protected := make(map[string]bool)
	for rows.Next() {
		var generation string
		if err := rows.Scan(&generation); err != nil {
			return nil, err
		}
		protected[generation] = true
	}
	return protected, rows.Err()
}

func cleanupOrphanGeneration(ctx context.Context, db *sql.DB, store orphanVectorStore, candidate orphanRecord) (bool, error) {
	scope := deleteJob{TenantID: candidate.TenantID, KnowledgeBaseID: candidate.KnowledgeBaseID, DocumentID: candidate.DocumentID}
	filter, err := scope.filterForGeneration(&candidate.Generation)
	if err != nil {
		return false, fmt.Errorf("invalid orphan candidate: %w", err)
	}

	tx, err := db.BeginTx(ctx, nil)
	if err != nil {
		return false, fmt.Errorf("begin orphan check: %w", err)
	}
	defer tx.Rollback()

	// Publishing and importing use the same tenant lock. Recheck under it
	// because the generation may have become visible since the Milvus scan.
	if err := lockVectorTenant(ctx, tx, candidate.TenantID); err != nil {
		return false, err
	}
	queryCtx, cancel := context.WithTimeout(ctx, databaseTimeout)
	defer cancel()
	var present bool
	if err := tx.QueryRowContext(queryCtx, generationPresentSQL, candidate.Generation).Scan(&present); err != nil {
		return false, fmt.Errorf("recheck orphan generation: %w", err)
	}
	if !present {
		if err := store.delete(ctx, filter); err != nil {
			return false, fmt.Errorf("delete orphan generation: %w", err)
		}
	}
	if err := tx.Commit(); err != nil {
		return false, fmt.Errorf("commit orphan check: %w", err)
	}
	return !present, nil
}
