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
		dryRun   = flag.Bool("dry-run", false, "print counts only; skip DB writes")
		cacheDir = flag.String("cache-dir", "./.cache/pokeapi", "on-disk cache for PokeAPI JSON")
		limit    = flag.Int("limit", 2000, "PokeAPI index page size (cap on Pokemon fetched); 0 = skip fetch, run bootstrap stages only")
		refresh  bool
	)
	flag.BoolVar(&refresh, "refresh", false, "bypass the on-disk cache and refetch all upstream JSON (PokeAPI + pogoapi); use to pick up a GO update")
	flag.BoolVar(&refresh, "no-cache", false, "alias for --refresh")
	flag.Parse()

	slog.SetDefault(slog.New(slog.NewJSONHandler(os.Stderr,
		&slog.HandlerOptions{Level: slog.LevelInfo})))

	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()

	cfg := seed.Config{
		DryRun:         *dryRun,
		CacheDir:       *cacheDir,
		Refresh:        refresh,
		IndexLimit:     *limit,
		DatabaseURL:    os.Getenv("DATABASE_URL"),
		PokeAPIBaseURL: "https://pokeapi.co/api/v2",
		PogoAPIBaseURL: "https://pogoapi.net/api/v1",
		RateInterval:   700 * time.Millisecond,
		WorkerPoolSize: 4,
	}

	if err := seed.Run(ctx, cfg); err != nil {
		slog.Error("seed failed", "err", err.Error())
		os.Exit(1)
	}
}
