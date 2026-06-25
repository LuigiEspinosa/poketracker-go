package seed

import (
	"context"
	_ "embed"
	"encoding/json"
	"fmt"
	"log/slog"
	"strings"
	"time"
	"unicode"

	"github.com/jackc/pgx/v5"

	db "github.com/LuigiEspinosa/poketracker-go/backend/internal/db/generated"
)

//go:embed data/forms_costumes.json
var formsCostumesJSON []byte

// formRow / costumeRow are the typed shapes of the curated snapshot's two arrays.
// Row data is authoritative from this committed file (Dev Notes §3); the seed never
// constructs sprite URLs — it copies them straight through (a blank URL → SQL NULL).
type formRow struct {
	DexNumber      int32  `json:"dex_number"`
	FormName       string `json:"form_name"`
	FormLabel      string `json:"form_label"`
	SpriteURL      string `json:"sprite_url"`
	ShinySpriteURL string `json:"shiny_sprite_url"`
	CanBeShiny     bool   `json:"can_be_shiny"`
	CanBeShadow    bool   `json:"can_be_shadow"`
	AvailableInGo  bool   `json:"available_in_go"`
}

type costumeRow struct {
	DexNumber      int32  `json:"dex_number"`
	CostumeName    string `json:"costume_name"`
	CostumeLabel   string `json:"costume_label"`
	EventName      string `json:"event_name"`
	SpriteURL      string `json:"sprite_url"`
	ShinySpriteURL string `json:"shiny_sprite_url"`
	CanBeShiny     bool   `json:"can_be_shiny"`
}

// formsCostumes is the parsed snapshot Run() injects into the two stages, the same
// way Run injects GoFlagData into mergeGoFlags — the stages never read the embed.
type formsCostumes struct {
	forms    []formRow
	costumes []costumeRow
}

// loadFormsCostumes parses the embedded curated snapshot. A malformed embed is a
// build/dev error, so it returns a wrapped error rather than degrading silently
// (mirrors loadPvPRelevance). Every form_name / costume_name is normalised on load
// so the stored ids are canonical lowercase-snake (§6); the stages re-normalise
// defensively for callers that inject rows directly (the integration test).
func loadFormsCostumes() (formsCostumes, error) {
	return parseFormsCostumes(formsCostumesJSON)
}

// parseFormsCostumes unmarshals, normalises, and validates a snapshot. Split out from
// loadFormsCostumes so the empty-snapshot guard is unit-testable without the embed.
func parseFormsCostumes(data []byte) (formsCostumes, error) {
	var raw struct {
		Forms    []formRow    `json:"forms"`
		Costumes []costumeRow `json:"costumes"`
	}
	if err := json.Unmarshal(data, &raw); err != nil {
		return formsCostumes{}, fmt.Errorf("parse forms_costumes.json: %w", err)
	}
	// A valid-but-empty snapshot is a build/dev error, not a no-op: an empty costumes
	// array makes the reconcile classify every existing costume as a disappearance and
	// soft-deactivate the whole catalog. Refuse it loudly, the way a malformed embed is.
	if len(raw.Forms) == 0 || len(raw.Costumes) == 0 {
		return formsCostumes{}, fmt.Errorf("forms_costumes.json: empty snapshot (forms=%d costumes=%d)", len(raw.Forms), len(raw.Costumes))
	}
	for i := range raw.Forms {
		raw.Forms[i].FormName = normalizeName(raw.Forms[i].FormName)
	}
	for i := range raw.Costumes {
		raw.Costumes[i].CostumeName = normalizeName(raw.Costumes[i].CostumeName)
	}
	return formsCostumes{forms: raw.Forms, costumes: raw.Costumes}, nil
}

// normalizeName canonicalises a form/costume identifier to lowercase-snake, the
// stable id the UPSERT keys on and the rename detector compares (SCHEMA-COSTUME-01,
// Dev Notes §6). It splits camelCase and letter↔digit boundaries before lowercasing
// so a PokeMiners-style "PartyHat2024" and a hand-typed "party_hat_2024" collapse to
// the same id. It is a fixed point on already-normalised input (idempotent), which is
// what keeps a re-seed from spuriously detecting renames.
func normalizeName(s string) string {
	var b strings.Builder
	b.Grow(len(s) + 4)
	runes := []rune(s)
	for i, r := range runes {
		if i > 0 {
			prev := runes[i-1]
			switch {
			// (1a) lower/digit followed by an upper: "yH" → "y_H"
			case unicode.IsUpper(r) && (unicode.IsLower(prev) || unicode.IsDigit(prev)):
				b.WriteByte('_')
			// (1b) letter↔digit boundary either way: "t2" → "t_2", "5t" → "5_t"
			case unicode.IsDigit(r) && unicode.IsLetter(prev):
				b.WriteByte('_')
			case unicode.IsLetter(r) && unicode.IsDigit(prev):
				b.WriteByte('_')
			}
		}
		if unicode.IsLetter(r) || unicode.IsDigit(r) {
			b.WriteRune(unicode.ToLower(r)) // (3) lowercase
		} else {
			b.WriteByte('_') // (2) any non-alphanumeric run → underscore
		}
	}
	// (2)+(4) collapse repeated underscores, then trim the ends.
	return strings.Trim(collapseUnderscores(b.String()), "_")
}

// collapseUnderscores reduces every run of '_' to a single '_'.
func collapseUnderscores(s string) string {
	var b strings.Builder
	b.Grow(len(s))
	prevUnderscore := false
	for _, r := range s {
		if r == '_' {
			if !prevUnderscore {
				b.WriteByte('_')
			}
			prevUnderscore = true
			continue
		}
		b.WriteRune(r)
		prevUnderscore = false
	}
	return b.String()
}

// toFormRow / toCostumeRow are the pure input-value→params mappers, the same shape
// as toPokemonRow / goFlagsFor so they unit-test in isolation. A blank sprite/event
// string maps to SQL NULL via optText (seed.go).
func toFormRow(f formRow) db.UpsertPokemonFormParams {
	return db.UpsertPokemonFormParams{
		DexNumber:      f.DexNumber,
		FormName:       f.FormName,
		FormLabel:      f.FormLabel,
		SpriteUrl:      optText(f.SpriteURL),
		ShinySpriteUrl: optText(f.ShinySpriteURL),
		CanBeShiny:     f.CanBeShiny,
		CanBeShadow:    f.CanBeShadow,
		AvailableInGo:  f.AvailableInGo,
	}
}

func toCostumeRow(c costumeRow) db.UpsertPokemonCostumeParams {
	// active is not a snapshot field — the UPSERT query forces it true (AC 2); the
	// reconcile owns the false transition (SetCostumeActive).
	return db.UpsertPokemonCostumeParams{
		DexNumber:      c.DexNumber,
		CostumeName:    c.CostumeName,
		CostumeLabel:   c.CostumeLabel,
		EventName:      optText(c.EventName),
		SpriteUrl:      optText(c.SpriteURL),
		ShinySpriteUrl: optText(c.ShinySpriteURL),
		CanBeShiny:     c.CanBeShiny,
	}
}

// costumeKey is the (dex_number, costume_name) UPSERT/identity key.
type costumeKey struct {
	dex  int32
	name string
}

// costumeRename records one casing/format rename (SCHEMA-COSTUME-01): the old row's
// id and the normalised name of the incoming costume its history must migrate onto.
type costumeRename struct {
	oldID   int32
	dex     int32
	oldName string
	newName string
}

// costumePlan is the pure classification of the §5(c)/(d) reconcile: which existing
// rows are renames (migrate history, then delete the old row) and which are genuine
// disappearances (soft-deactivate). It deliberately carries no ids resolved after the
// UPSERT — the stage resolves repoint targets from the post-upsert re-read.
type costumePlan struct {
	renames     []costumeRename
	disappeared []int32
}

// planCostumeReconcile classifies every existing costume row not present in the
// incoming snapshot as either a rename (its normalised name matches an incoming
// costume on the same dex) or a disappearance. It is pure over (incoming, existing)
// so the rename-vs-disappear logic is table-testable without a DB (Dev Notes §11).
// incoming names are assumed already normalised (the loader and the stage both do
// this); existing names are normalised here, since legacy rows may predate it.
func planCostumeReconcile(incoming []costumeRow, existing []db.ListAllCostumesRow) costumePlan {
	inKey := make(map[costumeKey]bool, len(incoming))
	for _, c := range incoming {
		inKey[costumeKey{c.DexNumber, c.CostumeName}] = true
	}
	var plan costumePlan
	for _, e := range existing {
		if inKey[costumeKey{e.DexNumber, e.CostumeName}] {
			continue // still present — the UPSERT refreshed it
		}
		norm := normalizeName(e.CostumeName)
		if norm != e.CostumeName && inKey[costumeKey{e.DexNumber, norm}] {
			plan.renames = append(plan.renames, costumeRename{
				oldID: e.ID, dex: e.DexNumber, oldName: e.CostumeName, newName: norm,
			})
			continue
		}
		plan.disappeared = append(plan.disappeared, e.ID)
	}
	return plan
}

// collectionShinyToClear returns the collection_costumes ids whose caught_shiny must
// be cleared because their costume is now non-shiny (AC 5 / SCHEMA-03). Pure, so it
// is unit-testable; setting caught_shiny=false never trips the shiny trigger.
func collectionShinyToClear(collection []db.CollectionCostume, canBeShinyByID map[int32]bool) []int32 {
	var ids []int32
	for _, c := range collection {
		if c.CaughtShiny && !canBeShinyByID[c.CostumeID] {
			ids = append(ids, c.ID)
		}
	}
	return ids
}

// batchResult is the common surface of every generated :batchexec result type, so a
// single batch loop can drive all of them.
type batchResult interface {
	Exec(f func(int, error))
}

// runBatched generalises the upsertPokemon savepoint-batch template (seed.go:170-207):
// it sends rows in pokemonBatchSize chunks, each inside a per-batch SAVEPOINT so one
// failing batch rolls back in isolation (logged, skipped) instead of aborting the
// stage, with pokemonBatchSleep between batches so the seed never starves the bot's
// 60s poll under statement_timeout. Returns the count actually applied.
func runBatched[T any](ctx context.Context, tx pgx.Tx, stage string, rows []T, send func(*db.Queries, []T) batchResult) (int, error) {
	done := 0
	for start := 0; start < len(rows); start += pokemonBatchSize {
		end := min(start+pokemonBatchSize, len(rows))
		batch := rows[start:end]

		// pgx v5: tx.Begin on an open transaction issues a real SAVEPOINT.
		sp, err := tx.Begin(ctx)
		if err != nil {
			return done, fmt.Errorf("savepoint: %w", err)
		}

		var batchErr error
		send(db.New(sp), batch).Exec(func(_ int, err error) {
			if err != nil && batchErr == nil {
				batchErr = err
			}
		})
		// Exec drains and closes the batch results, so the connection is clean before
		// we RELEASE (Commit) or ROLLBACK TO (Rollback) the savepoint.
		if batchErr != nil {
			if rbErr := sp.Rollback(ctx); rbErr != nil {
				return done, fmt.Errorf("rollback savepoint after batch error %v: %w", batchErr, rbErr)
			}
			slog.Warn(stage+" batch failed; rolled back",
				"batch_start", start, "batch_size", len(batch), "err", batchErr.Error())
			continue
		}
		if err := sp.Commit(ctx); err != nil {
			return done, fmt.Errorf("release savepoint: %w", err)
		}
		done += len(batch)

		if end < len(rows) {
			time.Sleep(pokemonBatchSleep)
		}
	}
	return done, nil
}

// seedForms is the AC 1 stage: a pure UPSERT of every regional/alternate form in the
// snapshot, keyed (dex_number, form_name). No soft-delete, no rename handling — forms
// have no `active` column and are never removed (epic Non-goals). Unknown-dex rows are
// skipped + warned (SEED-08) because an absent FK target would 23503-abort the batch.
func seedForms(ctx context.Context, tx pgx.Tx, forms []formRow) error {
	q := db.New(tx)
	dexes, err := q.ListPokemonDexNumbers(ctx)
	if err != nil {
		return fmt.Errorf("list dex numbers: %w", err)
	}
	known := intSet(dexes)

	rows := make([]db.UpsertPokemonFormParams, 0, len(forms))
	skipped := 0
	for _, f := range forms {
		if !known[f.DexNumber] {
			slog.Warn("seed_forms skip: unknown dex (SEED-08)", "dex", f.DexNumber, "form", f.FormName)
			skipped++
			continue
		}
		rows = append(rows, toFormRow(f))
	}

	upserted, err := runBatched(ctx, tx, "seed_forms", rows,
		func(q *db.Queries, b []db.UpsertPokemonFormParams) batchResult {
			return q.UpsertPokemonForm(ctx, b)
		})
	if err != nil {
		return err
	}

	slog.Info("stage seed_forms", "rows_upserted", upserted, "skipped", skipped, "candidates", len(rows))
	return nil
}

// seedCostumes is the heart of the story (AC 2,3,4,5) — the ordered reconcile of
// Dev Notes §5. On a fresh DB steps (c)/(d)/(e) are no-ops (the table is empty); they
// only fire on a re-seed after the snapshot changes. Order is load-bearing: UPSERT
// before repoint (so the target exists with its final can_be_shiny), repoint with the
// shiny-guard before delete (so the trigger never RAISEs and ON DELETE RESTRICT is
// satisfied), clear residual caught_shiny last.
func seedCostumes(ctx context.Context, tx pgx.Tx, costumes []costumeRow) error {
	q := db.New(tx)

	// §6 defensive: normalise incoming names regardless of caller (the loader already
	// does this for the committed snapshot; a test may inject raw rows).
	for i := range costumes {
		costumes[i].CostumeName = normalizeName(costumes[i].CostumeName)
	}

	dexes, err := q.ListPokemonDexNumbers(ctx)
	if err != nil {
		return fmt.Errorf("list dex numbers: %w", err)
	}
	known := intSet(dexes)

	// (a) FK guard: drop unknown-dex costumes (an absent FK target 23503-aborts the
	// batch) — same visibility SEED-08 motivates for the merge.
	incoming := make([]costumeRow, 0, len(costumes))
	skipped := 0
	for _, c := range costumes {
		if c.CostumeName == "" {
			// An all-symbol name normalises to "" — never insert a blank id (it would
			// collide on UNIQUE(dex_number, '')). Skip+warn like the FK guard.
			slog.Warn("seed_costumes skip: empty costume_name after normalise", "dex", c.DexNumber)
			skipped++
			continue
		}
		if !known[c.DexNumber] {
			slog.Warn("seed_costumes skip: unknown dex (SEED-08)", "dex", c.DexNumber, "costume", c.CostumeName)
			skipped++
			continue
		}
		incoming = append(incoming, c)
	}

	// Snapshot the pre-upsert rows so renames/disappearances classify against the
	// state the new snapshot is replacing (§5).
	existing, err := q.ListAllCostumes(ctx)
	if err != nil {
		return fmt.Errorf("list costumes (pre-upsert): %w", err)
	}

	// (b) UPSERT survivors (sets active=true). Batched + savepointed like upsertPokemon.
	rows := make([]db.UpsertPokemonCostumeParams, len(incoming))
	for i, c := range incoming {
		rows[i] = toCostumeRow(c)
	}
	upserted, err := runBatched(ctx, tx, "seed_costumes", rows,
		func(q *db.Queries, b []db.UpsertPokemonCostumeParams) batchResult {
			return q.UpsertPokemonCostume(ctx, b)
		})
	if err != nil {
		return err
	}

	// Re-read post-upsert for fresh ids + the now-current can_be_shiny per costume.
	after, err := q.ListAllCostumes(ctx)
	if err != nil {
		return fmt.Errorf("list costumes (post-upsert): %w", err)
	}
	newByKey := make(map[costumeKey]db.ListAllCostumesRow, len(after))
	canBeShinyByID := make(map[int32]bool, len(after))
	for _, r := range after {
		newByKey[costumeKey{r.DexNumber, r.CostumeName}] = r
		canBeShinyByID[r.ID] = r.CanBeShiny
	}

	// User-data history, keyed by the costume it points at (UNIQUE(costume_id)).
	col, err := q.ListCollectionCostumes(ctx)
	if err != nil {
		return fmt.Errorf("list collection costumes: %w", err)
	}
	colByCostumeID := make(map[int32]db.CollectionCostume, len(col))
	for _, c := range col {
		colByCostumeID[c.CostumeID] = c
	}

	plan := planCostumeReconcile(incoming, existing)

	// (c) Rename migration: move history off the old row, then delete the old row.
	// Reconcile errors abort the stage (runStage rolls back) rather than risk
	// corrupting user history — this touches collection_costumes for the first time.
	renamedMerged := 0
	for _, r := range plan.renames {
		target, ok := newByKey[costumeKey{r.dex, r.newName}]
		if !ok {
			// (b) just upserted this key, so a miss is a real bug; fail loud rather
			// than delete the old row with nowhere to repoint its history.
			return fmt.Errorf("seed_costumes: rename target missing for dex %d costume %q", r.dex, r.newName)
		}
		if oldHist, hasOld := colByCostumeID[r.oldID]; hasOld {
			if tgtHist, hasTarget := colByCostumeID[target.ID]; hasTarget {
				// Both rows carry history → OR the flags onto the target, drop the old
				// collection row (a plain repoint would violate UNIQUE(costume_id)).
				if err := q.MergeCollectionCostume(ctx, db.MergeCollectionCostumeParams{
					OldCaught:        oldHist.Caught,
					OldCaughtShiny:   oldHist.CaughtShiny,
					TargetCanBeShiny: target.CanBeShiny,
					TargetCostumeID:  target.ID,
				}); err != nil {
					return fmt.Errorf("merge collection costume dex %d %q: %w", r.dex, r.newName, err)
				}
				if err := q.DeleteCollectionCostumeByCostumeID(ctx, r.oldID); err != nil {
					return fmt.Errorf("delete merged collection costume (old id %d): %w", r.oldID, err)
				}
				// Mirror the merge into the in-memory map (same flag math as the query)
				// so a later rename onto this same target also merges, not repoints.
				tgtHist.Caught = tgtHist.Caught || oldHist.Caught
				tgtHist.CaughtShiny = (tgtHist.CaughtShiny || oldHist.CaughtShiny) && target.CanBeShiny
				colByCostumeID[target.ID] = tgtHist
			} else {
				// Common path: repoint with the shiny-guard so the trigger never RAISEs.
				if err := q.RepointCollectionCostume(ctx, db.RepointCollectionCostumeParams{
					NewCostumeID:     target.ID,
					TargetCanBeShiny: target.CanBeShiny,
					OldCostumeID:     r.oldID,
				}); err != nil {
					return fmt.Errorf("repoint collection costume %d→%d: %w", r.oldID, target.ID, err)
				}
				// The old row's history now lives on the target — record that so a *second*
				// existing row renaming onto the same target merges instead of issuing a
				// duplicate repoint (which would violate UNIQUE(costume_id)).
				oldHist.CostumeID = target.ID
				oldHist.CaughtShiny = oldHist.CaughtShiny && target.CanBeShiny
				colByCostumeID[target.ID] = oldHist
			}
			// The old costume_id no longer has a collection row pointing at it.
			delete(colByCostumeID, r.oldID)
		}
		// History is now off the old row → ON DELETE RESTRICT is satisfied.
		if err := q.DeleteCostume(ctx, r.oldID); err != nil {
			return fmt.Errorf("delete renamed costume (old id %d): %w", r.oldID, err)
		}
		renamedMerged++
	}

	// (d) Soft-deactivate genuine disappearances (never DELETE) — SEED-05.
	deactivated := 0
	if len(plan.disappeared) > 0 {
		actRows := make([]db.SetCostumeActiveParams, len(plan.disappeared))
		for i, id := range plan.disappeared {
			actRows[i] = db.SetCostumeActiveParams{Active: false, ID: id}
		}
		deactivated, err = runBatched(ctx, tx, "seed_costumes_deactivate", actRows,
			func(q *db.Queries, b []db.SetCostumeActiveParams) batchResult {
				return q.SetCostumeActive(ctx, b)
			})
		if err != nil {
			return err
		}
	}

	// (e) AC 5 / SCHEMA-03: clear caught_shiny where the costume is now non-shiny.
	// Re-read collection rows so repointed costume_ids are current. This also covers a
	// plain shiny-capability flip with no rename.
	colAfter, err := q.ListCollectionCostumes(ctx)
	if err != nil {
		return fmt.Errorf("list collection costumes (post-reconcile): %w", err)
	}
	clearIDs := collectionShinyToClear(colAfter, canBeShinyByID)
	shinyCleared := 0
	if len(clearIDs) > 0 {
		shinyCleared, err = runBatched(ctx, tx, "seed_costumes_clear_shiny", clearIDs,
			func(q *db.Queries, b []int32) batchResult {
				return q.ClearCollectionCostumeShiny(ctx, b)
			})
		if err != nil {
			return err
		}
	}

	slog.Info("stage seed_costumes",
		"rows_upserted", upserted, "deactivated", deactivated,
		"renamed_merged", renamedMerged, "shiny_cleared", shinyCleared, "skipped", skipped)
	return nil
}
