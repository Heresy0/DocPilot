package main

import (
	"context"
	"database/sql"
	"errors"
	"flag"
	"fmt"
	"log"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/stdlib"
)

const (
	previewTimeout  = 5 * time.Second
	deleteTimeout   = 10 * time.Second
	jobTimeout      = 20 * time.Second
	pollInterval    = time.Second
	orphanInterval  = time.Hour
	orphanRetention = 24 * time.Hour
	orphanLimit     = 1000
)

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	if err := run(ctx, os.Args[1:]); err != nil {
		stop()
		log.Fatal(err)
	}
	stop()
}

func run(ctx context.Context, args []string) error {
	flags := flag.NewFlagSet("vector-sync-worker", flag.ContinueOnError)
	once := flags.Bool("once", false, "preview one due delete job")
	deleteTest := flags.Bool("delete-test", false, "consume one delete job using test configuration")
	continuous := flags.Bool("run", false, "continuously consume delete jobs using service configuration")
	allOperations := flags.Bool("all-operations", false, "also consume upserts and reclaim orphan vectors")
	if err := flags.Parse(args); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return nil
		}
		return err
	}
	if flags.NArg() != 0 || *once == *continuous || (*continuous && *deleteTest) || (*allOperations && !*continuous) {
		return errors.New("use --once [--delete-test] or --run [--all-operations]")
	}
	if path := strings.TrimSpace(os.Getenv("WORKER_ROUTES_FILE")); path != "" {
		if !*continuous || !*allOperations {
			return errors.New("WORKER_ROUTES_FILE requires --run --all-operations")
		}
		routes, err := loadVectorWorkerRoutes(path)
		if err != nil {
			return err
		}
		return runRoutedVectorWorker(ctx, routes)
	}

	settings, err := loadWorkerSettings(*continuous, *deleteTest)
	if err != nil {
		return err
	}
	dbConfig, err := pgx.ParseConfig(settings.databaseURL)
	if err != nil {
		return errors.New("invalid PostgreSQL connection configuration")
	}
	if dbConfig.ConnectTimeout == 0 {
		dbConfig.ConnectTimeout = databaseTimeout
	}
	db := sql.OpenDB(stdlib.GetConnector(*dbConfig))
	defer db.Close()

	if !*continuous && !*deleteTest {
		previewCtx, cancel := context.WithTimeout(ctx, previewTimeout)
		defer cancel()
		return previewOnce(previewCtx, db)
	}

	milvus, err := newMilvusClient(settings.milvusURI, settings.milvusCollection, settings.milvusToken, deleteTimeout)
	if err != nil {
		return err
	}
	operations := vectorJobOperations{delete: milvus.delete}
	if *allOperations {
		operations.upsert = milvus.upsert
	}
	if *deleteTest {
		jobCtx, cancel := context.WithTimeout(ctx, jobTimeout)
		defer cancel()
		processed, err := processOnce(jobCtx, db, operations, deleteTimeout)
		if err == nil && !processed {
			fmt.Println("no due delete job")
		}
		return err
	}

	metrics := newVectorWorkerMetrics()
	if address := strings.TrimSpace(os.Getenv("VECTOR_SYNC_METRICS_ADDR")); address != "" {
		stopMetrics, err := startMetricsServer(address, metrics.handler())
		if err != nil {
			return err
		}
		defer stopMetrics()
	}
	newVectorPoller("", db, milvus, operations, metrics).run(ctx)
	return nil
}

func previewOnce(ctx context.Context, db *sql.DB) error {
	tx, err := db.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("begin claim transaction: %w", err)
	}
	defer tx.Rollback()

	job, found, err := claimVectorJob(ctx, tx, false, nil)
	if err != nil {
		return err
	}
	if !found {
		fmt.Println("no due delete job")
		return nil
	}

	filter, err := job.filter()
	if err != nil {
		return fmt.Errorf("invalid job %s: %w", job.ID, err)
	}

	fmt.Printf("job=%s attempts=%d\nfilter=%s\n", job.ID, job.AttemptCount, filter)
	return nil
}
