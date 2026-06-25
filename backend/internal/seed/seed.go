package seed

import (
	"context"
	"fmt"
	"log/slog"
	"sort"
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
	Refresh        bool
	IndexLimit     int
	DatabaseURL    string
	PokeAPIBaseURL string
	PogoAPIBaseURL string
	RateInterval   time.Duration
	WorkerPoolSize int
}

func Run(ctx context.Context, cfg Config) error {
	start := time.Now()

	cache, err := newDiskCache(cfg.CacheDir, cfg.Refresh)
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

	// AC 4 / §8: the pogoapi files are small — always fetch them in full, regardless
	// of --limit, so the GO flags can be refreshed even on a merge-only run
	// (--limit 0) against an already-seeded catalog.
	pogo := newPogoFetcher(cfg.PogoAPIBaseURL, cfg.RateInterval, cache)
	goFlags, err := pogo.FetchGoFlags(ctx)
	if err != nil {
		return fmt.Errorf("fetch go flags: %w", err)
	}
	slog.Info("pogoapi fetch complete",
		"released", len(goFlags.Released), "shiny", len(goFlags.Shiny), "shadow", len(goFlags.Shadow),
		"pvp_great", len(goFlags.PvPGreat), "pvp_ultra", len(goFlags.PvPUltra), "pvp_master", len(goFlags.PvPMaster))

	// Curated forms + costumes snapshot (Story 1.3). Loaded once here — alongside the
	// pogo fetch and BEFORE the dry-run short-circuit so a dry-run can report the
	// would-seed counts — then injected into the two stages, the way goFlags is
	// injected into mergeGoFlags. The stages never read the embed (Dev Notes §1).
	fc, err := loadFormsCostumes()
	if err != nil {
		return fmt.Errorf("load forms/costumes snapshot: %w", err)
	}
	slog.Info("forms/costumes snapshot loaded", "forms", len(fc.forms), "costumes", len(fc.costumes))

	// §9 drift signal (lower-priority SHOULD): corroborate the curated regional forms
	// against pogoapi's Alolan/Galarian lists. Best-effort — never feeds row data,
	// never fails the run.
	pogo.corroborateRegionalForms(ctx, fc.forms)

	if cfg.DryRun {
		slog.Info("dry-run: skipping DB writes",
			"would_upsert_pokemon", len(details),
			"would_update_go_flags", len(goFlags.Released),
			"would_seed_forms", len(fc.forms),
			"would_seed_costumes", len(fc.costumes))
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
	// merge_go_flags runs AFTER upsert_pokemon: it UPDATEs the rows that stage just
	// inserted (Dev Notes §1). Ordering matters — a merge before the upsert would hit
	// an empty (or stale) catalog.
	if err := runStage(ctx, pool, "merge_go_flags", func(ctx context.Context, tx pgx.Tx) error {
		return mergeGoFlags(ctx, tx, goFlags)
	}); err != nil {
		return err
	}
	// seed_forms then seed_costumes run AFTER upsert_pokemon (they FK into pokemon)
	// and after merge_go_flags, keeping the catalog→forms→costumes savepoint ordering
	// SEED-06 asks for (Dev Notes §1).
	if err := runStage(ctx, pool, "seed_forms", func(ctx context.Context, tx pgx.Tx) error {
		return seedForms(ctx, tx, fc.forms)
	}); err != nil {
		return err
	}
	if err := runStage(ctx, pool, "seed_costumes", func(ctx context.Context, tx pgx.Tx) error {
		return seedCostumes(ctx, tx, fc.costumes)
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

// mergeGoFlags is the 01.2 sibling of upsertPokemon. It sets every one of the nine
// GO-flag columns on EVERY pokemon row each run, so a flag that disappears upstream
// flips back to false (FR-DATA-03, AC 2). It lists all catalog dex numbers, maps
// each to the full nine-flag tuple via goFlagsFor (defaulting absent data to false),
// then UPDATEs in batches of 100 inside per-batch SAVEPOINTs with a brief inter-batch
// sleep — the same discipline upsertPokemon uses so the merge never starves the bot's
// 60s poll under statement_timeout = 5s (AC 6). It writes ONLY the GO-flag columns,
// never a base column owned by 01.1 (AC 2).
func mergeGoFlags(ctx context.Context, tx pgx.Tx, data GoFlagData) error {
	dexes, err := db.New(tx).ListPokemonDexNumbers(ctx)
	if err != nil {
		return fmt.Errorf("list dex numbers: %w", err)
	}

	// SEED-08 (seed-side visibility): surface species pogoapi reports as released
	// that the catalog does not know yet, so drift shows up in logs instead of
	// vanishing. The parser-side unrecognised_pokemon_shortcode warn is Epic 02's.
	known := make(map[int32]bool, len(dexes))
	for _, d := range dexes {
		known[d] = true
	}
	releasedAbsent := make(map[int32]bool)
	for d := range data.Released {
		if !known[d] {
			releasedAbsent[d] = true
		}
	}
	if len(releasedAbsent) > 0 {
		slog.Warn("merge_go_flags: released species absent from catalog (SEED-08)",
			"count", len(releasedAbsent), "dexes", sortedDexSample(releasedAbsent, 50))
	}

	// Curated PvP relevance is hand-maintained out-of-band (Dev Notes §5), so it can
	// drift ahead of a GO release: a dex PvPoke ranks but pogoapi has not marked
	// released yet would persist pvp_*_relevant=true with available_in_go=false. The
	// flags stay independent (editorial) but we warn so the maintainer can spot the
	// drift and refresh the list. (Review decision, 2026-06-23.)
	pvpUnreleased := make(map[int32]bool)
	for _, set := range []map[int32]bool{data.PvPGreat, data.PvPUltra, data.PvPMaster} {
		for d := range set {
			if !data.Released[d] {
				pvpUnreleased[d] = true
			}
		}
	}
	if len(pvpUnreleased) > 0 {
		slog.Warn("merge_go_flags: curated PvP dex not in pogoapi released set (editorial drift)",
			"count", len(pvpUnreleased), "dexes", sortedDexSample(pvpUnreleased, 50))
	}

	rows := make([]db.UpdateGoFlagsParams, 0, len(dexes))
	for _, dex := range dexes {
		rows = append(rows, goFlagsFor(dex, data))
	}

	updated := 0
	for start := 0; start < len(rows); start += pokemonBatchSize {
		end := min(start+pokemonBatchSize, len(rows))
		batch := rows[start:end]

		// pgx v5: tx.Begin on an open transaction issues a real SAVEPOINT.
		sp, err := tx.Begin(ctx)
		if err != nil {
			return fmt.Errorf("savepoint: %w", err)
		}

		var batchErr error
		res := db.New(sp).UpdateGoFlags(ctx, batch)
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
			slog.Warn("merge_go_flags batch failed; rolled back",
				"batch_start", start, "batch_size", len(batch), "err", batchErr.Error())
			continue
		}
		if err := sp.Commit(ctx); err != nil {
			return fmt.Errorf("release savepoint: %w", err)
		}
		updated += len(batch)

		// AC 6: brief pause between batches so the merge doesn't monopolise the
		// connection and starve the bot's 60s poll under statement_timeout = 5s.
		if end < len(rows) {
			time.Sleep(pokemonBatchSleep)
		}
	}

	slog.Info("stage merge_go_flags",
		"rows_updated", updated, "candidates", len(rows),
		"released_absent", len(releasedAbsent), "pvp_unreleased", len(pvpUnreleased))
	return nil
}

// goFlagsFor computes the full nine-flag tuple for one dex from the merged
// GoFlagData. Every flag defaults to false, so a dex absent from a set clears that
// flag back to false on each run (FR-DATA-03, §2). It is pure — the same
// input-value→params shape as toPokemonRow — so it is table-testable in isolation.
func goFlagsFor(dex int32, data GoFlagData) db.UpdateGoFlagsParams {
	available := data.Released[dex]
	return db.UpdateGoFlagsParams{
		DexNumber:     dex,
		AvailableInGo: available,
		CanBeShiny:    data.Shiny[dex],
		CanBeShadow:   data.Shadow[dex],
		// §3: every released, tradeable species can become lucky; there is no clean
		// per-dex source, so approximate as availability for v1.
		CanBeLucky: available, // TODO(v2): curated lucky-exclusion list
		// §4: all released species are XXS/XXL-eligible since 2023-01-17, so the size
		// flags need no fetch — they equal availability (Magikarp 129 → t|t falls out).
		HasXxsSize:        available,
		HasXxlSize:        available,
		PvpGreatRelevant:  data.PvPGreat[dex],
		PvpUltraRelevant:  data.PvPUltra[dex],
		PvpMasterRelevant: data.PvPMaster[dex],
	}
}

// sortedDexSample returns up to max dex numbers from set, ascending — a bounded,
// deterministic sample for logging drift sets (SEED-08 / curated-PvP drift) without
// flooding the log when a whole generation is missing.
func sortedDexSample(set map[int32]bool, max int) []int32 {
	out := make([]int32, 0, len(set))
	for d := range set {
		out = append(out, d)
	}
	sort.Slice(out, func(i, j int) bool { return out[i] < out[j] })
	if len(out) > max {
		out = out[:max]
	}
	return out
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
