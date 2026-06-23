package seed

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	db "github.com/LuigiEspinosa/poketracker-go/backend/internal/db/generated"
)

// TestMergeGoFlags_IdempotentAgainstFixture is the AC 7 fixture-pinned integration
// test. It serves the committed pogoapi snapshot from an httptest.Server, runs the
// merge_go_flags stage TWICE against an ephemeral Postgres, and asserts the catalog
// is byte-identical across runs (idempotency / SEED-02) plus the four story
// spot-checks and the clear-to-false default.
//
// It needs a Postgres 16: set TEST_DATABASE_URL (e.g. the ephemeral docker DB in
// project memory) to run it. Without that env var it skips, so `go test ./...`
// stays green on a machine without a database. The exhaustive multi-table
// table-hash idempotency suite is Story 1.5's scope, not this test's.
func TestMergeGoFlags_IdempotentAgainstFixture(t *testing.T) {
	dsn := os.Getenv("TEST_DATABASE_URL")
	if dsn == "" {
		t.Skip("set TEST_DATABASE_URL to a Postgres 16 DSN to run the merge integration test")
	}
	ctx := context.Background()

	// Serve the committed snapshot, routing each request to the matching endpoint.
	srv := newPogoFixtureServer(t)
	defer srv.Close()

	pool, err := pgxpool.New(ctx, dsn)
	if err != nil {
		t.Fatalf("connect TEST_DATABASE_URL: %v", err)
	}
	defer pool.Close()

	resetSchema(t, ctx, pool)
	preseedPokemon(t, ctx, pool, []preseedRow{
		{16, "Pidgey"}, {92, "Gastly"}, {129, "Magikarp"},
		{150, "Mewtwo"}, {280, "Ralts"},
		{19, "Rattata"}, // control: never released → must stay all-false
	})

	// Fetch GO flags from the fixture server (released/shiny/shadow) plus the
	// embedded curated PvP list. A fresh temp cache keeps the test self-contained.
	cache, err := newDiskCache(t.TempDir(), false)
	if err != nil {
		t.Fatalf("cache: %v", err)
	}
	data, err := newPogoFetcher(srv.URL, time.Millisecond, cache).FetchGoFlags(ctx)
	if err != nil {
		t.Fatalf("FetchGoFlags: %v", err)
	}

	runMerge := func(label string) map[int32]db.UpdateGoFlagsParams {
		if err := runStage(ctx, pool, "merge_go_flags", func(ctx context.Context, tx pgx.Tx) error {
			return mergeGoFlags(ctx, tx, data)
		}); err != nil {
			t.Fatalf("%s: merge_go_flags: %v", label, err)
		}
		return dumpFlags(t, ctx, pool)
	}

	first := runMerge("run 1")
	second := runMerge("run 2")

	// Idempotency: the catalog flag state is identical across the two runs.
	if !reflect.DeepEqual(first, second) {
		t.Fatalf("merge not idempotent:\n run1=%+v\n run2=%+v", first, second)
	}

	// The four story spot-checks (FR-DATA-02), evaluated on the post-merge state.
	assertFlag(t, second, 92, "can_be_shiny", func(p db.UpdateGoFlagsParams) bool { return p.CanBeShiny })
	assertFlag(t, second, 92, "can_be_shadow", func(p db.UpdateGoFlagsParams) bool { return p.CanBeShadow })
	assertFlag(t, second, 280, "pvp_great_relevant", func(p db.UpdateGoFlagsParams) bool { return p.PvpGreatRelevant })
	assertFlag(t, second, 129, "has_xxs_size", func(p db.UpdateGoFlagsParams) bool { return p.HasXxsSize })
	assertFlag(t, second, 129, "has_xxl_size", func(p db.UpdateGoFlagsParams) bool { return p.HasXxlSize })
	assertFlag(t, second, 150, "pvp_master_relevant", func(p db.UpdateGoFlagsParams) bool { return p.PvpMasterRelevant })
	assertFlag(t, second, 150, "can_be_shadow", func(p db.UpdateGoFlagsParams) bool { return p.CanBeShadow })

	// Clear-to-false (FR-DATA-03): a never-released species keeps every flag false.
	if ctrl := second[19]; ctrl != (db.UpdateGoFlagsParams{DexNumber: 19}) {
		t.Errorf("control dex 19 should have all nine flags false, got %+v", ctrl)
	}
}

// newPogoFixtureServer serves the consolidated snapshot, returning each top-level
// section at /<endpoint-filename> so the pogoFetcher hits it like the real API.
func newPogoFixtureServer(t *testing.T) *httptest.Server {
	t.Helper()
	blob, err := os.ReadFile(filepath.Join("..", "..", "cmd", "seed", "fixtures", "pokeminers-2026-04-snapshot.json"))
	if err != nil {
		t.Fatalf("read fixture: %v", err)
	}
	var snapshot map[string]json.RawMessage
	if err := json.Unmarshal(blob, &snapshot); err != nil {
		t.Fatalf("parse fixture: %v", err)
	}
	return httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, ok := snapshot[strings.TrimPrefix(r.URL.Path, "/")]
		if !ok {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write(body)
	}))
}

// resetSchema drops and recreates the public schema, then applies the project
// schema.sql — a clean slate the test fully owns. Runs as a single simple-protocol
// Exec (no args) so all statements execute on one connection.
func resetSchema(t *testing.T, ctx context.Context, pool *pgxpool.Pool) {
	t.Helper()
	schemaSQL, err := os.ReadFile(filepath.Join("..", "db", "schema.sql"))
	if err != nil {
		t.Fatalf("read schema.sql: %v", err)
	}
	stmt := "DROP SCHEMA IF EXISTS public CASCADE;\nCREATE SCHEMA public;\n" + string(schemaSQL)
	if _, err := pool.Exec(ctx, stmt); err != nil {
		t.Fatalf("reset schema: %v", err)
	}
}

type preseedRow struct {
	dex  int32
	name string
}

// preseedPokemon inserts minimal base rows (1.1's columns) so the merge has rows to
// UPDATE; the nine GO-flag columns take their schema DEFAULT false.
func preseedPokemon(t *testing.T, ctx context.Context, pool *pgxpool.Pool, rows []preseedRow) {
	t.Helper()
	for _, r := range rows {
		_, err := pool.Exec(ctx,
			`INSERT INTO pokemon (dex_number, name, name_lower, type_1, generation, sprite_url)
			 VALUES ($1, $2, $3, $4, $5, $6)`,
			r.dex, r.name, strings.ToLower(r.name), "normal", int16(1), "https://example/sprite.png")
		if err != nil {
			t.Fatalf("preseed dex %d: %v", r.dex, err)
		}
	}
}

// dumpFlags reads every catalog row's nine GO flags back via the generated query,
// keyed by dex — so the comparison reflects what was actually persisted.
func dumpFlags(t *testing.T, ctx context.Context, pool *pgxpool.Pool) map[int32]db.UpdateGoFlagsParams {
	t.Helper()
	q := db.New(pool)
	dexes, err := q.ListPokemonDexNumbers(ctx)
	if err != nil {
		t.Fatalf("list dex numbers: %v", err)
	}
	out := make(map[int32]db.UpdateGoFlagsParams, len(dexes))
	for _, dex := range dexes {
		p, err := q.GetPokemonByDex(ctx, dex)
		if err != nil {
			t.Fatalf("get dex %d: %v", dex, err)
		}
		out[dex] = db.UpdateGoFlagsParams{
			DexNumber:         p.DexNumber,
			AvailableInGo:     p.AvailableInGo,
			CanBeShiny:        p.CanBeShiny,
			CanBeShadow:       p.CanBeShadow,
			CanBeLucky:        p.CanBeLucky,
			HasXxsSize:        p.HasXxsSize,
			HasXxlSize:        p.HasXxlSize,
			PvpGreatRelevant:  p.PvpGreatRelevant,
			PvpUltraRelevant:  p.PvpUltraRelevant,
			PvpMasterRelevant: p.PvpMasterRelevant,
		}
	}
	return out
}

func assertFlag(t *testing.T, m map[int32]db.UpdateGoFlagsParams, dex int32, name string, get func(db.UpdateGoFlagsParams) bool) {
	t.Helper()
	p, ok := m[dex]
	if !ok {
		t.Fatalf("dex %d missing from catalog dump", dex)
	}
	if !get(p) {
		t.Errorf("dex %d: expected %s = true, got false", dex, name)
	}
}
