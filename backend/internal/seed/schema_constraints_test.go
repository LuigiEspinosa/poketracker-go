package seed

import (
	"context"
	"errors"
	"os"
	"testing"

	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgxpool"
)

// TestSchemaConstraints_RejectBadInput is the Story 1.4 constraint-rejection
// integration test. Against an ephemeral Postgres 16 (TEST_DATABASE_URL) it applies
// the project schema.sql via resetSchema, preseeds one FK-parent species, then asserts
// every hardening constraint added in 1.4 rejects malformed / out-of-range input with
// the expected SQLSTATE and accepts the valid boundary values. It complements — does
// not replace — the story's psql verification block; the exhaustive idempotency /
// table-hash suite and scripts/spot-check.sh remain Story 1.5's scope.
//
// It reuses the same ephemeral-Postgres setup as the merge/variants integration tests
// (resetSchema + preseedPokemon in this package) and skips without TEST_DATABASE_URL,
// so `go test ./...` stays green on a machine without a database.
//
// Note (SCHEMA-11): iv_pct is NUMERIC(5,2), so a value >999.99 (e.g. 1000) overflows
// the type with 22003 BEFORE the 0..100 CHECK is reached — the type is a tighter
// backstop for that magnitude. The CHECK itself is proven by the in-type-range 101 and
// -1 cases (23514). Both layers reject the bad IV; only the SQLSTATE differs.
func TestSchemaConstraints_RejectBadInput(t *testing.T) {
	dsn := os.Getenv("TEST_DATABASE_URL")
	if dsn == "" {
		t.Skip("set TEST_DATABASE_URL to a Postgres 16 DSN to run the schema-constraints integration test")
	}
	ctx := context.Background()

	pool, err := pgxpool.New(ctx, dsn)
	if err != nil {
		t.Fatalf("connect TEST_DATABASE_URL: %v", err)
	}
	defer pool.Close()

	resetSchema(t, ctx, pool)
	// dex 1 is the FK parent for the watchlist and pokemon_forms rows exercised below.
	// dex 2 is a childless species used only by the AC6 dex_number-CASCADE case at the end.
	preseedPokemon(t, ctx, pool, []preseedRow{{1, "Bulbasaur"}, {2, "Ivysaur"}})

	// sqlstate runs one statement and returns its SQLSTATE ("" on success). A non-server
	// error fails the test outright — it means the statement never reached Postgres.
	sqlstate := func(sql string) string {
		_, err := pool.Exec(ctx, sql)
		if err == nil {
			return ""
		}
		var pgErr *pgconn.PgError
		if errors.As(err, &pgErr) {
			return pgErr.Code
		}
		t.Fatalf("non-Postgres error for %q: %v", sql, err)
		return ""
	}

	// Ordered: the AC3 dedupe and AC6 RESTRICT cases depend on rows inserted by the
	// success cases just above them, so the sequence is load-bearing.
	cases := []struct {
		name string
		sql  string
		want string // expected SQLSTATE; "" means expect success
	}{
		// AC1 cities.slug format CHECK (SCHEMA-02)
		{"slug uppercase rejected", `INSERT INTO cities (slug,display) VALUES ('NOPE','x')`, "23514"},
		{"slug empty rejected", `INSERT INTO cities (slug,display) VALUES ('','x')`, "23514"},
		{"slug trailing space rejected", `INSERT INTO cities (slug,display) VALUES ('bogota ','x')`, "23514"},
		{"slug hyphen+digit accepted", `INSERT INTO cities (slug,display) VALUES ('bogota-2','x')`, ""},
		{"slug bogota accepted", `INSERT INTO cities (slug,display) VALUES ('bogota','x')`, ""},
		// tightened 2026-06-30 (code review): alphanumeric start/end; hyphens interior-only
		{"slug leading hyphen rejected", `INSERT INTO cities (slug,display) VALUES ('-bogota','x')`, "23514"},
		{"slug trailing hyphen rejected", `INSERT INTO cities (slug,display) VALUES ('bogota-','x')`, "23514"},
		{"slug hyphen-only rejected", `INSERT INTO cities (slug,display) VALUES ('-','x')`, "23514"},
		{"slug double-hyphen rejected", `INSERT INTO cities (slug,display) VALUES ('--','x')`, "23514"},
		{"slug single char accepted", `INSERT INTO cities (slug,display) VALUES ('b','x')`, ""},
		{"slug 32 chars accepted", `INSERT INTO cities (slug,display) VALUES (repeat('a',32),'x')`, ""},
		{"slug 33 chars rejected", `INSERT INTO cities (slug,display) VALUES (repeat('a',33),'x')`, "23514"},

		// AC2 pokemon_forms.id > 0 CHECK (SCHEMA-04)
		{"form id=0 rejected", `INSERT INTO pokemon_forms (id,dex_number,form_name,form_label) OVERRIDING SYSTEM VALUE VALUES (0,1,'zero','Zero')`, "23514"},
		{"form SERIAL id accepted", `INSERT INTO pokemon_forms (dex_number,form_name,form_label) VALUES (1,'okform','OkForm')`, ""},

		// AC4 spawn_log.iv_pct 0..100 CHECK (SCHEMA-11)
		{"iv_pct 101 rejected (CHECK)", `INSERT INTO spawn_log (dex_number,pokemon_name,iv_pct) VALUES (1,'x',101)`, "23514"},
		{"iv_pct -1 rejected (CHECK)", `INSERT INTO spawn_log (dex_number,pokemon_name,iv_pct) VALUES (1,'x',-1)`, "23514"},
		{"iv_pct 1000 rejected (type overflow)", `INSERT INTO spawn_log (dex_number,pokemon_name,iv_pct) VALUES (1,'x',1000)`, "22003"},
		{"iv_pct 100 accepted", `INSERT INTO spawn_log (dex_number,pokemon_name,iv_pct) VALUES (1,'x',100)`, ""},
		{"iv_pct 0 accepted (nundo)", `INSERT INTO spawn_log (dex_number,pokemon_name,iv_pct) VALUES (1,'x',0)`, ""},
		{"iv_pct NULL accepted", `INSERT INTO spawn_log (dex_number,pokemon_name,iv_pct) VALUES (1,'x',NULL)`, ""},

		// AC3 spawn_log dedupe partial unique index (SCHEMA-07)
		{"first discord url accepted", `INSERT INTO spawn_log (dex_number,pokemon_name,discord_message_url) VALUES (1,'x','https://d/1')`, ""},
		{"duplicate discord url rejected", `INSERT INTO spawn_log (dex_number,pokemon_name,discord_message_url) VALUES (1,'x','https://d/1')`, "23505"},
		{"first NULL url accepted", `INSERT INTO spawn_log (dex_number,pokemon_name,discord_message_url) VALUES (1,'x',NULL)`, ""},
		{"second NULL url accepted (partial)", `INSERT INTO spawn_log (dex_number,pokemon_name,discord_message_url) VALUES (1,'x',NULL)`, ""},

		// AC5 watchlist range + cardinality CHECKs (SCHEMA-08/09/10)
		{"empty channel_types rejected", `INSERT INTO watchlist (dex_number,label,channel_types) VALUES (1,'t','{}')`, "23514"},
		{"exact_atk 99 rejected", `INSERT INTO watchlist (dex_number,label,channel_types,exact_atk) VALUES (1,'t','{iv100}',99)`, "23514"},
		{"exact_def -1 rejected", `INSERT INTO watchlist (dex_number,label,channel_types,exact_def) VALUES (1,'t','{iv100}',-1)`, "23514"},
		{"pushover_priority -1 rejected", `INSERT INTO watchlist (dex_number,label,channel_types,pushover_priority) VALUES (1,'t','{iv100}',-1)`, "23514"},
		{"min_level 51 rejected", `INSERT INTO watchlist (dex_number,label,channel_types,min_level) VALUES (1,'t','{iv100}',51)`, "23514"},
		{"min_level 0 rejected", `INSERT INTO watchlist (dex_number,label,channel_types,min_level) VALUES (1,'t','{iv100}',0)`, "23514"},
		{"min_cp 0 rejected", `INSERT INTO watchlist (dex_number,label,channel_types,min_cp) VALUES (1,'t','{iv100}',0)`, "23514"},
		{"valid boundary row accepted", `INSERT INTO watchlist (dex_number,label,channel_types,pushover_priority,min_level,min_cp,exact_atk,exact_def,exact_sta) VALUES (1,'t','{iv100}',2,50,1,15,0,15)`, ""},
		{"pushover_priority -2 accepted", `INSERT INTO watchlist (dex_number,label,channel_types,pushover_priority) VALUES (1,'t','{iv100}',-2)`, ""},
		{"pushover_priority 1 accepted", `INSERT INTO watchlist (dex_number,label,channel_types,pushover_priority) VALUES (1,'t','{iv100}',1)`, ""},
		{"min_level 1 accepted", `INSERT INTO watchlist (dex_number,label,channel_types,min_level) VALUES (1,'t','{iv100}',1)`, ""},
		{"exact_atk 16 rejected (upper boundary)", `INSERT INTO watchlist (dex_number,label,channel_types,exact_atk) VALUES (1,'t','{iv100}',16)`, "23514"},
		{"exact_sta 16 rejected", `INSERT INTO watchlist (dex_number,label,channel_types,exact_sta) VALUES (1,'t','{iv100}',16)`, "23514"},

		// AC6 watchlist.form_id ON DELETE RESTRICT (SCHEMA-05)
		{"form for RESTRICT accepted", `INSERT INTO pokemon_forms (dex_number,form_name,form_label) VALUES (1,'alolan','Alolan')`, ""},
		{"form-scoped rule accepted", `INSERT INTO watchlist (dex_number,form_id,label,channel_types) SELECT 1,id,'form-rule','{iv100}' FROM pokemon_forms WHERE form_name='alolan'`, ""},
		{"delete referenced form rejected", `DELETE FROM pokemon_forms WHERE form_name='alolan'`, "23503"},

		// AC6 sibling: watchlist.dex_number stays ON DELETE CASCADE (unchanged by 1.4). dex 2 has
		// no forms/collection, so deleting the species cascade-drops its watchlist rule cleanly.
		{"species-scoped rule on dex 2 accepted", `INSERT INTO watchlist (dex_number,label,channel_types) VALUES (2,'sp','{iv100}')`, ""},
		{"delete species cascades its watchlist rule", `DELETE FROM pokemon WHERE dex_number=2`, ""},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if got := sqlstate(tc.sql); got != tc.want {
				t.Errorf("SQLSTATE = %q, want %q\n  stmt: %s", got, tc.want, tc.sql)
			}
		})
	}
}
