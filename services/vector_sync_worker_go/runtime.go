package main

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"log"
	"os"
	"strings"
	"sync"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/stdlib"
)

type vectorPoller struct {
	name    string
	metrics *vectorWorkerMetrics
	poll    func(context.Context) (bool, error)
	cleanup func(context.Context, int64) (int, error)
}

func runRoutedVectorWorker(ctx context.Context, routes []vectorWorkerRoute) error {
	registry := newVectorMetricsRegistry()
	pollers := make([]vectorPoller, 0, len(routes))
	for _, route := range routes {
		client, err := newMilvusClient(route.milvusURI, route.collection, route.milvusToken, deleteTimeout)
		if err != nil {
			return fmt.Errorf("vector sync route %s has invalid Milvus configuration", route.name)
		}
		db := openRoutedVectorDatabase(route)
		defer db.Close()
		operations := vectorJobOperations{delete: client.delete, upsert: client.upsert, scopes: route.scopes}
		metrics := newRoutedVectorWorkerMetrics(registry, route.name)
		pollers = append(pollers, newVectorPoller(route.name, db, client, operations, metrics))
	}

	if address := strings.TrimSpace(os.Getenv("VECTOR_SYNC_METRICS_ADDR")); address != "" {
		stop, err := startMetricsServer(address, vectorMetricsHandler(registry))
		if err != nil {
			return err
		}
		defer stop()
	}
	runVectorPollers(ctx, pollers)
	return nil
}

func openRoutedVectorDatabase(route vectorWorkerRoute) *sql.DB {
	// Every table that drives claims and orphan cleanup must resolve to the same
	// schema. A declared primary schema also distinguishes queues in one database.
	return sql.OpenDB(stdlib.GetConnector(*route.database, stdlib.OptionAfterConnect(func(ctx context.Context, conn *pgx.Conn) error {
		queryCtx, cancel := context.WithTimeout(ctx, databaseTimeout)
		defer cancel()
		var schema string
		err := conn.QueryRow(queryCtx, `SELECT min(ns.nspname::text)
FROM (VALUES ('vector_sync_jobs'), ('document_chunks'), ('tenants')) AS required(relation)
JOIN pg_catalog.pg_class c ON c.oid = pg_catalog.to_regclass(required.relation)
JOIN pg_catalog.pg_namespace ns ON ns.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p')
HAVING count(*) = 3 AND count(DISTINCT ns.nspname) = 1`).Scan(&schema)
		if err != nil || (route.queueSchema != "" && schema != route.queueSchema) {
			return errors.New("vector sync tables must resolve to a single PostgreSQL route schema")
		}
		return nil
	})))
}

func newVectorPoller(name string, db *sql.DB, client *milvusClient, operations vectorJobOperations, metrics *vectorWorkerMetrics) vectorPoller {
	operations.recordAttempt = metrics.recordAttempt
	poller := vectorPoller{name: name, metrics: metrics}
	poller.poll = func(ctx context.Context) (bool, error) {
		// Full-mode imports can span several requests. Each request and SQL
		// query is bounded while the entire transaction remains cancellable.
		if operations.upsert != nil {
			return processOnce(ctx, db, operations, deleteTimeout)
		}
		jobCtx, cancel := context.WithTimeout(ctx, jobTimeout)
		defer cancel()
		return processOnce(jobCtx, db, operations, deleteTimeout)
	}
	if operations.upsert != nil {
		poller.cleanup = func(ctx context.Context, cutoff int64) (int, error) {
			return cleanupOrphans(ctx, db, client, cutoff, orphanLimit, operations.scopes)
		}
	}
	return poller
}

func runVectorPollers(ctx context.Context, pollers []vectorPoller) {
	var workers sync.WaitGroup
	for _, poller := range pollers {
		workers.Go(func() { poller.run(ctx) })
	}
	workers.Wait()
}

func (p vectorPoller) run(ctx context.Context) {
	route := ""
	if p.name != "" {
		route = " route=" + p.name
	}
	log.Printf("vector sync worker started all_operations=%t%s", p.cleanup != nil, route)
	var nextCleanup time.Time
	for ctx.Err() == nil {
		processed, err := p.poll(ctx)
		if ctx.Err() != nil {
			break
		}
		p.metrics.recordPoll(processed, err)
		if err != nil {
			if p.name == "" {
				log.Printf("vector sync iteration: %v", err)
			} else {
				log.Printf("event=vector_sync.route_poll_failed%s", route)
			}
		}
		now := time.Now()
		if p.cleanup != nil && !now.Before(nextCleanup) {
			nextCleanup = now.Add(orphanInterval)
			count, err := p.cleanup(ctx, now.Add(-orphanRetention).Unix())
			p.metrics.recordCleanup(count, err)
			if err != nil && ctx.Err() == nil {
				if p.name == "" {
					log.Printf("event=vector_sync.orphan_cleanup_failed cleaned=%d error=%v", count, err)
				} else {
					log.Printf("event=vector_sync.orphan_cleanup_failed cleaned=%d%s", count, route)
				}
			} else if count > 0 {
				log.Printf("event=vector_sync.orphan_cleanup cleaned=%d%s", count, route)
			}
		}
		if processed && err == nil {
			continue
		}
		select {
		case <-ctx.Done():
		case <-time.After(pollInterval):
		}
	}
	log.Printf("vector sync worker stopped%s", route)
}
