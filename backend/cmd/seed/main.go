// * Seed binary. 01.3 ships the fetch + cache + tx scaffold. 01.4 fills in the
// * PokeMiners merge and per-table UPSERTs.
package main

import (
	"context"
	"flag"
	"log/slog"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/LuigiEspinosa/poketracker-go/backend/internal/seed"
)

func main() {
	var (
		dryRun 		= flag.Bool("dry-run", false, "print counts only; skip DB writes")
		cacheDir 	= flag.String("cache-dir", "./.cache/pokeapi", "on-disk cache for PokeAPI JSON")
		limit			= flag.Int("limit", 2000, "PokeAPI index page size (cap on Pokemon fetched)")
	)
	flag.Parse()

	slog.SetDefault(slog.New(slog.NewJSONHandler(os.Stderr,
		&slog.HandlerOptions{Level: slog.LevelInfo})))

	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()

	cfg := seed.Config{
		DryRun:					*dryRun,
		CacheDir:				*cacheDir,
		IndexLimit:			*limit,
		DatabaseURL:		os.Getenv("DATABASE_URL"),
		PokeAPIBaseURL:	"http://pokeapi.co/api/v2",
		RateInterval:		700 * time.Millisecond,
		WorkerPoolSize:	4,
	}

	if err := seed.Run(ctx, cfg); err != nil {
		slog.Error("seed failed", "err", err.Error())
		os.Exit(1)
	}
}
