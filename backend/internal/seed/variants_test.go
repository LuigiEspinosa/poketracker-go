package seed

import (
	"reflect"
	"sort"
	"testing"

	db "github.com/LuigiEspinosa/poketracker-go/backend/internal/db/generated"
)

// TestNormalizeName pins the canonical SCHEMA-COSTUME-01 cases (Dev Notes §6) plus
// the camelCase / letter↔digit / non-alnum / trim branches, and proves the function
// is a fixed point on already-normalised input (idempotency — what stops a re-seed
// from detecting phantom renames).
func TestNormalizeName(t *testing.T) {
	cases := map[string]string{
		// §6 canonical cases
		"PartyHat2024":      "party_hat_2024",
		"ALOLA":             "alola",
		"Galarian_Standard": "galarian_standard",
		"party_hat":         "party_hat",
		// branch coverage
		"WitchHat":         "witch_hat",
		"5th_anniv":        "5_th_anniv",
		"  Spaced  Name ":  "spaced_name",
		"gofest-2020":      "gofest_2020",
		"already_snake_99": "already_snake_99",
		"":                 "",
	}
	for in, want := range cases {
		t.Run(in, func(t *testing.T) {
			got := normalizeName(in)
			if got != want {
				t.Fatalf("normalizeName(%q) = %q, want %q", in, got, want)
			}
			// Idempotency: normalising the output again must not change it.
			if again := normalizeName(got); again != got {
				t.Errorf("normalizeName not idempotent: %q → %q", got, again)
			}
		})
	}
}

// TestLoadFormsCostumes enforces the AC 1/2 hard invariants the seed spot-checks
// depend on, and that every name in the committed snapshot is already normalised.
func TestLoadFormsCostumes(t *testing.T) {
	fc, err := loadFormsCostumes()
	if err != nil {
		t.Fatalf("loadFormsCostumes: %v", err)
	}
	if len(fc.forms) == 0 || len(fc.costumes) == 0 {
		t.Fatalf("expected non-empty forms+costumes, got forms=%d costumes=%d", len(fc.forms), len(fc.costumes))
	}

	if !hasForm(fc.forms, 26, "alolan") {
		t.Error("expected dex 26 to carry an 'alolan' form (Alolan Raichu spot-check)")
	}
	if !hasForm(fc.forms, 100, "hisuian") {
		t.Error("expected dex 100 to carry a 'hisuian' form (Hisuian Voltorb spot-check)")
	}
	if !hasCostume(fc.costumes, 25, "party_hat") {
		t.Error("expected dex 25 to carry a 'party_hat' costume")
	}
	if !hasCostume(fc.costumes, 25, "witch_hat") {
		t.Error("expected dex 25 to carry a 'witch_hat' costume")
	}

	for _, f := range fc.forms {
		if n := normalizeName(f.FormName); n != f.FormName {
			t.Errorf("form_name %q is not normalised (want %q)", f.FormName, n)
		}
	}
	for _, c := range fc.costumes {
		if n := normalizeName(c.CostumeName); n != c.CostumeName {
			t.Errorf("costume_name %q is not normalised (want %q)", c.CostumeName, n)
		}
	}
}

func hasForm(forms []formRow, dex int32, name string) bool {
	for _, f := range forms {
		if f.DexNumber == dex && f.FormName == name {
			return true
		}
	}
	return false
}

func hasCostume(costumes []costumeRow, dex int32, name string) bool {
	for _, c := range costumes {
		if c.DexNumber == dex && c.CostumeName == name {
			return true
		}
	}
	return false
}

// TestPlanCostumeReconcile is the DB-free classification test (Dev Notes §11): an
// unchanged costume is left alone, a casing/format rename is migrated, and a genuine
// disappearance is soft-deactivated.
func TestPlanCostumeReconcile(t *testing.T) {
	incoming := []costumeRow{
		{DexNumber: 25, CostumeName: "party_hat"},
		{DexNumber: 25, CostumeName: "witch_hat"},
		{DexNumber: 94, CostumeName: "witch_hat"},
	}
	existing := []db.ListAllCostumesRow{
		{ID: 1, DexNumber: 25, CostumeName: "party_hat", CanBeShiny: true},  // unchanged
		{ID: 2, DexNumber: 25, CostumeName: "WitchHat", CanBeShiny: true},   // rename → witch_hat
		{ID: 3, DexNumber: 25, CostumeName: "santa_hat", CanBeShiny: true},  // disappeared
		{ID: 4, DexNumber: 94, CostumeName: "witch_hat", CanBeShiny: false}, // unchanged
	}

	plan := planCostumeReconcile(incoming, existing)

	wantRenames := []costumeRename{{oldID: 2, dex: 25, oldName: "WitchHat", newName: "witch_hat"}}
	if !reflect.DeepEqual(plan.renames, wantRenames) {
		t.Errorf("renames = %+v, want %+v", plan.renames, wantRenames)
	}
	if !reflect.DeepEqual(plan.disappeared, []int32{3}) {
		t.Errorf("disappeared = %+v, want [3]", plan.disappeared)
	}
}

// TestPlanCostumeReconcile_FreshAndIdempotent proves a fresh DB (no existing rows)
// produces an empty plan, and a steady-state re-seed (existing == incoming) does too.
func TestPlanCostumeReconcile_FreshAndIdempotent(t *testing.T) {
	incoming := []costumeRow{{DexNumber: 25, CostumeName: "party_hat"}}

	if plan := planCostumeReconcile(incoming, nil); len(plan.renames) != 0 || len(plan.disappeared) != 0 {
		t.Errorf("fresh DB should yield an empty plan, got %+v", plan)
	}

	steady := []db.ListAllCostumesRow{{ID: 1, DexNumber: 25, CostumeName: "party_hat", CanBeShiny: true}}
	if plan := planCostumeReconcile(incoming, steady); len(plan.renames) != 0 || len(plan.disappeared) != 0 {
		t.Errorf("steady-state re-seed should yield an empty plan, got %+v", plan)
	}
}

// TestCollectionShinyToClear proves AC 5 selection: only a caught-shiny row on a
// now-non-shiny costume is flagged.
func TestCollectionShinyToClear(t *testing.T) {
	collection := []db.CollectionCostume{
		{ID: 10, CostumeID: 1, CaughtShiny: true},  // costume still shiny → keep
		{ID: 11, CostumeID: 2, CaughtShiny: true},  // costume now non-shiny → clear
		{ID: 12, CostumeID: 3, CaughtShiny: false}, // not caught shiny → keep
	}
	canBeShinyByID := map[int32]bool{1: true, 2: false, 3: false}

	got := collectionShinyToClear(collection, canBeShinyByID)
	sort.Slice(got, func(i, j int) bool { return got[i] < got[j] })
	if !reflect.DeepEqual(got, []int32{11}) {
		t.Errorf("collectionShinyToClear = %+v, want [11]", got)
	}
}

// TestParseFormsCostumes_RejectsEmptySnapshot pins the guard that a valid-but-empty
// snapshot is refused (an empty costumes array would mass-soft-deactivate the catalog),
// and that a non-empty snapshot still parses and normalises its names.
func TestParseFormsCostumes_RejectsEmptySnapshot(t *testing.T) {
	for _, in := range []string{
		`{}`,
		`{"forms":[],"costumes":[]}`,
		`{"forms":[{"dex_number":26,"form_name":"alolan"}],"costumes":[]}`,
		`{"forms":[],"costumes":[{"dex_number":25,"costume_name":"party_hat"}]}`,
	} {
		if _, err := parseFormsCostumes([]byte(in)); err == nil {
			t.Errorf("parseFormsCostumes(%q) = nil error, want non-nil (empty snapshot must be refused)", in)
		}
	}

	fc, err := parseFormsCostumes([]byte(
		`{"forms":[{"dex_number":26,"form_name":"Alolan"}],"costumes":[{"dex_number":25,"costume_name":"PartyHat"}]}`))
	if err != nil {
		t.Fatalf("non-empty snapshot: unexpected error %v", err)
	}
	if fc.forms[0].FormName != "alolan" {
		t.Errorf("form_name = %q, want normalised %q", fc.forms[0].FormName, "alolan")
	}
	if fc.costumes[0].CostumeName != "party_hat" {
		t.Errorf("costume_name = %q, want normalised %q", fc.costumes[0].CostumeName, "party_hat")
	}
}
