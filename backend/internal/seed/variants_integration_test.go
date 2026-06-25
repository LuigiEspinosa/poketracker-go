package seed

import (
	"context"
	"errors"
	"os"
	"strconv"
	"testing"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

// variantDB opens TEST_DATABASE_URL (skipping when unset, so `go test ./...` stays
// green without a database) and hands back a freshly reset schema the test owns.
// Mirrors merge_integration_test.go; reuses resetSchema/preseedPokemon (same package).
// Run against an ephemeral `docker run … postgres:16` (project memory).
func variantDB(t *testing.T) (context.Context, *pgxpool.Pool) {
	t.Helper()
	dsn := os.Getenv("TEST_DATABASE_URL")
	if dsn == "" {
		t.Skip("set TEST_DATABASE_URL to a Postgres 16 DSN to run the variants integration test")
	}
	ctx := context.Background()
	pool, err := pgxpool.New(ctx, dsn)
	if err != nil {
		t.Fatalf("connect TEST_DATABASE_URL: %v", err)
	}
	t.Cleanup(pool.Close)
	resetSchema(t, ctx, pool)
	return ctx, pool
}

func runFormStage(t *testing.T, ctx context.Context, pool *pgxpool.Pool, forms []formRow) {
	t.Helper()
	if err := runStage(ctx, pool, "seed_forms", func(ctx context.Context, tx pgx.Tx) error {
		return seedForms(ctx, tx, forms)
	}); err != nil {
		t.Fatalf("seed_forms: %v", err)
	}
}

func runCostumeStage(t *testing.T, ctx context.Context, pool *pgxpool.Pool, costumes []costumeRow) {
	t.Helper()
	if err := runStage(ctx, pool, "seed_costumes", func(ctx context.Context, tx pgx.Tx) error {
		return seedCostumes(ctx, tx, costumes)
	}); err != nil {
		t.Fatalf("seed_costumes: %v", err)
	}
}

func scalarInt(t *testing.T, ctx context.Context, pool *pgxpool.Pool, sql string, args ...any) int {
	t.Helper()
	var n int
	if err := pool.QueryRow(ctx, sql, args...).Scan(&n); err != nil {
		t.Fatalf("query %q: %v", sql, err)
	}
	return n
}

// costumeActive returns (active, exists) for one costume row.
func costumeActive(t *testing.T, ctx context.Context, pool *pgxpool.Pool, dex int32, name string) (active, exists bool) {
	t.Helper()
	err := pool.QueryRow(ctx,
		`SELECT active FROM pokemon_costumes WHERE dex_number=$1 AND costume_name=$2`, dex, name).Scan(&active)
	if errors.Is(err, pgx.ErrNoRows) {
		return false, false
	}
	if err != nil {
		t.Fatalf("costumeActive dex %d %q: %v", dex, name, err)
	}
	return active, true
}

// TestSeedForms_SpotChecksAndIdempotent covers AC 1: the Alolan-Raichu / Hisuian-
// Voltorb spot-checks land as their own rows, and a second identical run is a no-op
// (UPSERT, no growth).
func TestSeedForms_SpotChecksAndIdempotent(t *testing.T) {
	ctx, pool := variantDB(t)
	preseedPokemon(t, ctx, pool, []preseedRow{{26, "Raichu"}, {100, "Voltorb"}})

	forms := []formRow{
		{DexNumber: 26, FormName: "alolan", FormLabel: "Alolan", SpriteURL: "https://img/26_61.png", CanBeShiny: true, AvailableInGo: true},
		{DexNumber: 100, FormName: "hisuian", FormLabel: "Hisuian", CanBeShiny: true, AvailableInGo: true},
	}

	runFormStage(t, ctx, pool, forms)
	if n := scalarInt(t, ctx, pool, `SELECT count(*) FROM pokemon_forms WHERE form_name='alolan' AND dex_number=26`); n != 1 {
		t.Errorf("Alolan Raichu rows = %d, want 1", n)
	}
	if n := scalarInt(t, ctx, pool, `SELECT count(*) FROM pokemon_forms WHERE form_name='hisuian' AND dex_number=100`); n != 1 {
		t.Errorf("Hisuian Voltorb rows = %d, want 1", n)
	}
	// A NULL sprite came through for the Hisuian row (blank → SQL NULL via optText).
	if n := scalarInt(t, ctx, pool, `SELECT count(*) FROM pokemon_forms WHERE dex_number=100 AND sprite_url IS NULL`); n != 1 {
		t.Errorf("expected the blank Hisuian sprite to be SQL NULL")
	}

	runFormStage(t, ctx, pool, forms) // re-run
	if n := scalarInt(t, ctx, pool, `SELECT count(*) FROM pokemon_forms`); n != 2 {
		t.Errorf("after re-seed pokemon_forms count = %d, want 2 (UPSERT, no growth)", n)
	}
}

// TestSeedCostumes_SoftDeletePreservesHistory covers AC 3 / SEED-05: a costume that
// leaves the snapshot is flipped active=false (never deleted) and the user's
// collection_costumes row on it survives intact.
func TestSeedCostumes_SoftDeletePreservesHistory(t *testing.T) {
	ctx, pool := variantDB(t)
	preseedPokemon(t, ctx, pool, []preseedRow{{25, "Pikachu"}})

	// Snapshot A: Pikachu has party_hat. Seed it, then the user catches it.
	runCostumeStage(t, ctx, pool, []costumeRow{
		{DexNumber: 25, CostumeName: "party_hat", CostumeLabel: "Party Hat", CanBeShiny: true},
	})
	var partyID int32
	if err := pool.QueryRow(ctx,
		`SELECT id FROM pokemon_costumes WHERE dex_number=25 AND costume_name='party_hat'`).Scan(&partyID); err != nil {
		t.Fatalf("get party_hat id: %v", err)
	}
	if _, err := pool.Exec(ctx,
		`INSERT INTO collection_costumes (costume_id, caught, caught_shiny) VALUES ($1, true, true)`, partyID); err != nil {
		t.Fatalf("catch party_hat: %v", err)
	}

	// Snapshot B drops party_hat (offers a different costume instead).
	runCostumeStage(t, ctx, pool, []costumeRow{
		{DexNumber: 25, CostumeName: "santa_hat", CostumeLabel: "Santa Hat", CanBeShiny: true},
	})

	active, exists := costumeActive(t, ctx, pool, 25, "party_hat")
	if !exists {
		t.Fatal("party_hat row was hard-deleted; SEED-05 requires soft-delete")
	}
	if active {
		t.Error("party_hat should be active=false after leaving the snapshot")
	}
	// History intact: the collection row still exists and still points at party_hat.
	if n := scalarInt(t, ctx, pool, `SELECT count(*) FROM collection_costumes WHERE costume_id=$1`, partyID); n != 1 {
		t.Errorf("collection_costumes row on party_hat = %d, want 1 (history must survive)", n)
	}
}

// TestSeedCostumes_RenameMigratesHistory covers AC 4 / SCHEMA-COSTUME-01: a legacy
// non-normalised costume row whose normalised name matches an incoming costume has its
// collection history repointed onto the new row, then the stale row is deleted.
func TestSeedCostumes_RenameMigratesHistory(t *testing.T) {
	ctx, pool := variantDB(t)
	preseedPokemon(t, ctx, pool, []preseedRow{{25, "Pikachu"}})

	// A legacy row written before normalisation existed, with caught history on it.
	if _, err := pool.Exec(ctx,
		`INSERT INTO pokemon_costumes (dex_number, costume_name, costume_label, can_be_shiny, active)
		 VALUES (25, 'WitchHat', 'Witch Hat', true, true)`); err != nil {
		t.Fatalf("insert legacy costume: %v", err)
	}
	var oldID int32
	if err := pool.QueryRow(ctx,
		`SELECT id FROM pokemon_costumes WHERE dex_number=25 AND costume_name='WitchHat'`).Scan(&oldID); err != nil {
		t.Fatalf("get legacy id: %v", err)
	}
	if _, err := pool.Exec(ctx,
		`INSERT INTO collection_costumes (costume_id, caught, caught_shiny) VALUES ($1, true, true)`, oldID); err != nil {
		t.Fatalf("catch legacy costume: %v", err)
	}

	// The snapshot now carries the normalised name. seedCostumes must migrate, not drop.
	runCostumeStage(t, ctx, pool, []costumeRow{
		{DexNumber: 25, CostumeName: "witch_hat", CostumeLabel: "Witch Hat", CanBeShiny: true},
	})

	// Stale row gone, normalised row present.
	if n := scalarInt(t, ctx, pool, `SELECT count(*) FROM pokemon_costumes WHERE costume_name='WitchHat'`); n != 0 {
		t.Errorf("stale 'WitchHat' rows = %d, want 0 (deleted after repoint)", n)
	}
	var newID int32
	if err := pool.QueryRow(ctx,
		`SELECT id FROM pokemon_costumes WHERE dex_number=25 AND costume_name='witch_hat'`).Scan(&newID); err != nil {
		t.Fatalf("get normalised id: %v", err)
	}
	// History migrated: exactly one collection row, now pointing at the new id, flags intact.
	if n := scalarInt(t, ctx, pool, `SELECT count(*) FROM collection_costumes`); n != 1 {
		t.Errorf("collection_costumes rows = %d, want 1 (migrated, not duplicated/lost)", n)
	}
	var caught, caughtShiny bool
	if err := pool.QueryRow(ctx,
		`SELECT caught, caught_shiny FROM collection_costumes WHERE costume_id=$1`, newID).Scan(&caught, &caughtShiny); err != nil {
		t.Fatalf("history not repointed onto new id %d: %v", newID, err)
	}
	if !caught || !caughtShiny {
		t.Errorf("migrated history = caught:%v shiny:%v, want both true (target is shiny-capable)", caught, caughtShiny)
	}
}

// TestSeedCostumes_DoubleRenameToOneTarget is the regression for the stale-colByCostumeID
// bug: two legacy rows on one dex that normalise to the SAME incoming costume, BOTH with
// collection history, where the target row is brand new (no prior history). The first
// rename repoints onto the target; the second must MERGE onto it — a second plain repoint
// would violate UNIQUE(costume_id). The in-memory colByCostumeID must track the DB inside
// the loop for this to hold.
func TestSeedCostumes_DoubleRenameToOneTarget(t *testing.T) {
	ctx, pool := variantDB(t)
	preseedPokemon(t, ctx, pool, []preseedRow{{25, "Pikachu"}})

	// Two legacy rows, different raw casing, both normalising to "witch_hat", each caught.
	legacy := func(name string) int32 {
		if _, err := pool.Exec(ctx,
			`INSERT INTO pokemon_costumes (dex_number, costume_name, costume_label, can_be_shiny, active)
			 VALUES (25, $1, 'Witch Hat', true, true)`, name); err != nil {
			t.Fatalf("insert legacy %q: %v", name, err)
		}
		var id int32
		if err := pool.QueryRow(ctx,
			`SELECT id FROM pokemon_costumes WHERE dex_number=25 AND costume_name=$1`, name).Scan(&id); err != nil {
			t.Fatalf("get legacy id %q: %v", name, err)
		}
		if _, err := pool.Exec(ctx,
			`INSERT INTO collection_costumes (costume_id, caught, caught_shiny) VALUES ($1, true, true)`, id); err != nil {
			t.Fatalf("catch legacy %q: %v", name, err)
		}
		return id
	}
	oldA := legacy("WitchHat")  // → witch_hat
	oldB := legacy("Witch_Hat") // → witch_hat

	// Incoming snapshot carries the single normalised costume; both legacy rows rename onto it.
	runCostumeStage(t, ctx, pool, []costumeRow{
		{DexNumber: 25, CostumeName: "witch_hat", CostumeLabel: "Witch Hat", CanBeShiny: true},
	})

	// Both legacy rows gone; exactly the one normalised target remains.
	if n := scalarInt(t, ctx, pool, `SELECT count(*) FROM pokemon_costumes WHERE dex_number=25`); n != 1 {
		t.Errorf("pokemon_costumes(dex 25) = %d, want 1 (both legacy rows deleted, one target remains)", n)
	}
	var newID int32
	if err := pool.QueryRow(ctx,
		`SELECT id FROM pokemon_costumes WHERE dex_number=25 AND costume_name='witch_hat'`).Scan(&newID); err != nil {
		t.Fatalf("normalised target missing: %v", err)
	}
	if newID == oldA || newID == oldB {
		t.Fatalf("target should be a freshly-inserted row, got id %d (oldA=%d oldB=%d)", newID, oldA, oldB)
	}
	// Both histories merged onto the single target — one collection row, no UNIQUE violation, no loss.
	if n := scalarInt(t, ctx, pool, `SELECT count(*) FROM collection_costumes`); n != 1 {
		t.Errorf("collection_costumes rows = %d, want 1 (both histories merged onto the target)", n)
	}
	var caught, caughtShiny bool
	if err := pool.QueryRow(ctx,
		`SELECT caught, caught_shiny FROM collection_costumes WHERE costume_id=$1`, newID).Scan(&caught, &caughtShiny); err != nil {
		t.Fatalf("merged history not on target id %d: %v", newID, err)
	}
	if !caught || !caughtShiny {
		t.Errorf("merged history = caught:%v shiny:%v, want both true", caught, caughtShiny)
	}
}

// TestSeedCostumes_ShinyRevalidationClears covers AC 5 / SCHEMA-03: when a costume's
// shiny capability flips to false on re-seed, a caught_shiny row on it is cleared (and
// the clear itself never trips the enforce_costume_shiny_capability trigger).
func TestSeedCostumes_ShinyRevalidationClears(t *testing.T) {
	ctx, pool := variantDB(t)
	preseedPokemon(t, ctx, pool, []preseedRow{{25, "Pikachu"}})

	// Seed a shiny-capable costume and catch it shiny.
	runCostumeStage(t, ctx, pool, []costumeRow{
		{DexNumber: 25, CostumeName: "party_hat", CostumeLabel: "Party Hat", CanBeShiny: true},
	})
	var id int32
	if err := pool.QueryRow(ctx,
		`SELECT id FROM pokemon_costumes WHERE dex_number=25 AND costume_name='party_hat'`).Scan(&id); err != nil {
		t.Fatalf("get id: %v", err)
	}
	if _, err := pool.Exec(ctx,
		`INSERT INTO collection_costumes (costume_id, caught, caught_shiny) VALUES ($1, true, true)`, id); err != nil {
		t.Fatalf("catch shiny: %v", err)
	}

	// Re-seed with shiny capability removed (same name → no rename, a plain flip).
	runCostumeStage(t, ctx, pool, []costumeRow{
		{DexNumber: 25, CostumeName: "party_hat", CostumeLabel: "Party Hat", CanBeShiny: false},
	})

	var caught, caughtShiny bool
	if err := pool.QueryRow(ctx,
		`SELECT caught, caught_shiny FROM collection_costumes WHERE costume_id=$1`, id).Scan(&caught, &caughtShiny); err != nil {
		t.Fatalf("collection row vanished: %v", err)
	}
	if caughtShiny {
		t.Error("caught_shiny should have been cleared once the costume became non-shiny (AC 5)")
	}
	if !caught {
		t.Error("caught (non-shiny) must be preserved — only caught_shiny is revalidated")
	}
}

// TestSeedCostumes_Idempotent covers the idempotency verification bullet: two identical
// runs leave the costume catalog byte-identical and do not grow the table.
func TestSeedCostumes_Idempotent(t *testing.T) {
	ctx, pool := variantDB(t)
	preseedPokemon(t, ctx, pool, []preseedRow{{25, "Pikachu"}, {94, "Gengar"}})

	snapshot := []costumeRow{
		{DexNumber: 25, CostumeName: "party_hat", CostumeLabel: "Party Hat", EventName: "Anniversary", CanBeShiny: true},
		{DexNumber: 25, CostumeName: "witch_hat", CostumeLabel: "Witch Hat", EventName: "Halloween", CanBeShiny: true},
		{DexNumber: 94, CostumeName: "witch_hat", CostumeLabel: "Witch Hat", EventName: "Halloween", CanBeShiny: false},
	}

	dump := func() string {
		rows, err := pool.Query(ctx,
			`SELECT dex_number, costume_name, costume_label, can_be_shiny, active
			 FROM pokemon_costumes ORDER BY dex_number, costume_name`)
		if err != nil {
			t.Fatalf("dump: %v", err)
		}
		defer rows.Close()
		var sb string
		for rows.Next() {
			var dex int32
			var name, label string
			var shiny, active bool
			if err := rows.Scan(&dex, &name, &label, &shiny, &active); err != nil {
				t.Fatalf("scan: %v", err)
			}
			sb += strconv.Itoa(int(dex)) + "|" + name + "|" + label + "|" +
				boolStr(shiny) + "|" + boolStr(active) + "\n"
		}
		return sb
	}

	runCostumeStage(t, ctx, pool, snapshot)
	first := dump()
	runCostumeStage(t, ctx, pool, snapshot)
	second := dump()

	if first != second {
		t.Errorf("costume catalog not idempotent:\n run1=\n%s\n run2=\n%s", first, second)
	}
	if n := scalarInt(t, ctx, pool, `SELECT count(*) FROM pokemon_costumes`); n != 3 {
		t.Errorf("pokemon_costumes count = %d, want 3 (no growth across runs)", n)
	}
	// All active on a fresh, steady-state seed.
	if n := scalarInt(t, ctx, pool, `SELECT count(*) FROM pokemon_costumes WHERE active = false`); n != 0 {
		t.Errorf("inactive costumes = %d, want 0 on a steady-state seed", n)
	}
}

func boolStr(b bool) string {
	if b {
		return "t"
	}
	return "f"
}
