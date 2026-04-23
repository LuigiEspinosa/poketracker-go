package seed

import (
	"context"
	"fmt"
	"log/slog"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

type Config struct {
	DryRun					bool
	CacheDir				string
	IndexLimit			int
	DatabaseURL			string
	PokeAPIBaseURL	string
	RateInterval		time.Duration
	WorkerPoolSize	int
}

func Run(ctx context.Context, cfg Config) error {
	start := time.Now()

	cache, err := newDiskCache(cfg.CacheDir)
	if err != nil {
		return fmt.Errorf("cache init: %w", err)
	}
	fetcher := newPokeAPIFetcher(cfg.PokeAPIBaseURL, cfg.RateInterval, cfg.WorkerPoolSize, cache)

	details, err := fetcher.FetchAll(ctx, cfg.IndexLimit)
	if err != nil {
		return fmt.Errorf("fetch: %w", err)
	}
	slog.Info("pokeapi fetch complete", "count", len(details), "elapsed", time.Since(start).String())

	if cfg.DryRun {
		slog.Info("dry-run: skipping DB writes", "would_upset_pokemon", len(details))
		return nil
	}

	if cfg.DatabaseURL == "" {
		return fmt.Errorf("DATABASE_URL is empty; set it or run with --dry-run")
	}
	pool, err := pgxpool.New(ctx, cfg.DatabaseURL)
	if err != nil {
		return fmt.Errorf("db pool: %w", err)
	}
	defer pool.Close()

	if err := runStage(ctx, pool, "upsert_pokemon", func(ctx context.Context, tx pgx.Tx) error {
		slog.Info("stage upsert_pokemon", "pending_count", len(details))
		return nil
	}); err != nil {
		return err
	}

	slog.Info("seed complete", "elapsed", time.Since(start).String())
	return nil
}

func runStage(ctx context.Context, pool *pgxpool.Pool, name string, fn func(context.Context, pgx.Tx) error) error {
	tx, err := pool.BeginTx(ctx, pgx.TxOptions{})
	if err != nil {
		return fmt.Errorf("begin %s: %w", name, err)
	}
	defer tx.Rollback(ctx)

	if err := fn(ctx, tx); err != nil {
		return fmt.Errorf("%s: %w", name, err)
	}
	if err := tx.Commit(ctx); err != nil {
		return fmt.Errorf("commit %s: %w", name, err)
	}
	return nil
}
