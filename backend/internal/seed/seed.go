package seed

import (
	"context"
	"fmt"
	"log/slog"
	"time"
	"unicode"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgtype"
	"github.com/jackc/pgx/v5/pgxpool"

	db "github.com/LuigiEspinosa/poketracker-go/backend/internal/db/generated"
)

type Config struct {
	DryRun         bool
	CacheDir       string
	IndexLimit     int
	DatabaseURL    string
	PokeAPIBaseURL string
	RateInterval   time.Duration
	WorkerPoolSize int
}

func Run(ctx context.Context, cfg Config) error {
	start := time.Now()

	cache, err := newDiskCache(cfg.CacheDir)
	if err != nil {
		return fmt.Errorf("cache init: %w", err)
	}
	fetcher := newPokeAPIFetcher(cfg.PokeAPIBaseURL, cfg.RateInterval, cfg.WorkerPoolSize, cache)

	var details []PokeAPIPokemon
	if cfg.IndexLimit > 0 {
		details, err = fetcher.FetchAll(ctx, cfg.IndexLimit)
		if err != nil {
			return fmt.Errorf("fetch: %w", err)
		}
		slog.Info("pokeapi fetch complete", "count", len(details), "elapsed", time.Since(start).String())
	} else {
		slog.Info("pokeapi fetch skipped", "reason", "limit_is_zero")
	}

	if cfg.DryRun {
		slog.Info("dry-run: skipping DB writes", "would_upsert_pokemon", len(details))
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

	if err := runStage(ctx, pool, "upsert_cities", upsertDefaultCities); err != nil {
		return err
	}
	if err := runStage(ctx, pool, "seed_channels", seedChannelsNoop); err != nil {
		return err
	}
	if err := runStage(ctx, pool, "upsert_pokemon", func(ctx context.Context, tx pgx.Tx) error {
		return upsertPokemon(ctx, tx, details)
	}); err != nil {
		return err
	}

	slog.Info("seed complete", "elapsed", time.Since(start).String())
	return nil
}

func upsertDefaultCities(ctx context.Context, tx pgx.Tx) error {
	const stmt = `
		INSERT INTO cities (slug, display)
		VALUES ('bogota', 'Bogotá, Colombia')
		ON CONFLICT (slug) DO NOTHING
	`
	tag, err := tx.Exec(ctx, stmt)
	if err != nil {
		return fmt.Errorf("insert default city: %w", err)
	}
	slog.Info("stage upsert_cities", "rows_inserted", tag.RowsAffected())
	return nil
}

func seedChannelsNoop(ctx context.Context, tx pgx.Tx) error {
	slog.Info("stage seed_channels",
		"action", "no-op",
		"reason", "channels are user-populated via REST (docs/context/channels.md)",
	)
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

const (
	pokemonBatchSize  = 100
	pokemonBatchSleep = 50 * time.Millisecond
)

// upsertPokemon UPSERTs the PokéAPI base catalog. It filters to national-dex base
// species (§7), maps each to a row (skipping critical-field gaps, AC 3), then
// UPSERTs in batches of 100 (AC 6). Each batch runs inside a SAVEPOINT so a single
// failing batch rolls back in isolation without aborting the whole seed (AC 4).
func upsertPokemon(ctx context.Context, tx pgx.Tx, details []PokeAPIPokemon) error {
	rows := make([]db.UpsertPokemonParams, 0, len(details))
	skipped := 0
	for _, p := range details {
		if !p.IsBaseSpecies() {
			continue
		}
		row, ok := toPokemonRow(p)
		if !ok {
			skipped++
			continue
		}
		rows = append(rows, row)
	}

	if len(details) > 0 && len(rows) == 0 {
		slog.Warn("upsert_pokemon: all fetched entries filtered or skipped; nothing to upsert",
			"fetched", len(details), "skipped", skipped)
	}

	upserted := 0
	for start := 0; start < len(rows); start += pokemonBatchSize {
		end := min(start+pokemonBatchSize, len(rows))
		batch := rows[start:end]

		// pgx v5: tx.Begin on an open transaction issues a real SAVEPOINT.
		sp, err := tx.Begin(ctx)
		if err != nil {
			return fmt.Errorf("savepoint: %w", err)
		}

		var batchErr error
		res := db.New(sp).UpsertPokemon(ctx, batch)
		res.Exec(func(_ int, err error) {
			if err != nil && batchErr == nil {
				batchErr = err
			}
		})
		// res.Exec drains and closes the batch results, so the connection is clean
		// before we RELEASE (Commit) or ROLLBACK TO (Rollback) the savepoint.
		if batchErr != nil {
			if rbErr := sp.Rollback(ctx); rbErr != nil {
				return fmt.Errorf("rollback savepoint after batch error %v: %w", batchErr, rbErr)
			}
			slog.Warn("upsert_pokemon batch failed; rolled back",
				"batch_start", start, "batch_size", len(batch), "err", batchErr.Error())
			continue
		}
		if err := sp.Commit(ctx); err != nil {
			return fmt.Errorf("release savepoint: %w", err)
		}
		upserted += len(batch)

		// AC 6: brief pause between batches so the seed doesn't monopolise the
		// connection and starve the bot's 60s poll under statement_timeout = 5s.
		if end < len(rows) {
			time.Sleep(pokemonBatchSleep)
		}
	}

	slog.Info("stage upsert_pokemon",
		"rows_upserted", upserted, "skipped", skipped, "candidates", len(rows))
	return nil
}

// toPokemonRow maps a base PokéAPI species to an UpsertPokemon row. It returns
// ok=false (the caller logs a warn + skips) when a NOT NULL / critical field is
// missing, so a partial or garbage row is never inserted (AC 3, Dev Notes §4).
func toPokemonRow(p PokeAPIPokemon) (db.UpsertPokemonParams, bool) {
	if p.ID <= 0 {
		slog.Warn("seed skip: missing dex_number", "name", p.Name)
		return db.UpsertPokemonParams{}, false
	}

	name := p.DisplayName
	if name == "" {
		name = titleizeSlug(p.Name) // fallback when species names[] lacks an English entry
	}
	if name == "" {
		slog.Warn("seed skip: missing name", "dex", p.ID)
		return db.UpsertPokemonParams{}, false
	}

	type1 := typeBySlot(p, 1)
	if type1 == "" {
		slog.Warn("seed skip: missing type_1", "dex", p.ID, "name", name)
		return db.UpsertPokemonParams{}, false
	}

	if p.Sprites.FrontDefault == "" {
		slog.Warn("seed skip: missing sprite_url", "dex", p.ID, "name", name)
		return db.UpsertPokemonParams{}, false
	}

	if p.Generation == 0 {
		slog.Warn("seed skip: unresolved generation", "dex", p.ID, "name", name)
		return db.UpsertPokemonParams{}, false
	}

	return db.UpsertPokemonParams{
		DexNumber:      int32(p.ID),
		Name:           name,
		NameLower:      p.NameLower(),
		Type1:          type1,
		Type2:          optText(typeBySlot(p, 2)),
		Generation:     p.Generation,
		SpriteUrl:      p.Sprites.FrontDefault,
		ShinySpriteUrl: optText(p.Sprites.FrontShiny),
	}, true
}

func typeBySlot(p PokeAPIPokemon, slot int) string {
	for _, t := range p.Types {
		if t.Slot == slot {
			return t.Type.Name
		}
	}
	return ""
}

// optText maps an optional string to a nullable pgtype.Text: empty → SQL NULL.
func optText(s string) pgtype.Text {
	if s == "" {
		return pgtype.Text{Valid: false}
	}
	return pgtype.Text{String: s, Valid: true}
}

// titleizeSlug upper-cases the first rune of a slug as a last-resort display name
// ("mr-mime" → "Mr-mime"); the species English name (DisplayName) is preferred.
func titleizeSlug(slug string) string {
	if slug == "" {
		return ""
	}
	r := []rune(slug)
	r[0] = unicode.ToUpper(r[0])
	return string(r)
}
