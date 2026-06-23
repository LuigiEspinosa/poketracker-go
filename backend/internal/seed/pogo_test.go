package seed

import (
	"encoding/json"
	"testing"

	db "github.com/LuigiEspinosa/poketracker-go/backend/internal/db/generated"
)

// goFlagTestData is a small, hand-built GoFlagData exercising every branch of
// goFlagsFor: a fully-flagged species (92), PvP-only entries (280 great, 150
// master), shadow members (92, 150), a released-but-plain species (16), and — by
// omission — a non-released dex that must come back all-false.
func goFlagTestData() GoFlagData {
	return GoFlagData{
		Released:  map[int32]bool{16: true, 92: true, 129: true, 150: true, 280: true},
		Shiny:     map[int32]bool{92: true},
		Shadow:    map[int32]bool{92: true, 150: true},
		PvPGreat:  map[int32]bool{280: true},
		PvPUltra:  map[int32]bool{},
		PvPMaster: map[int32]bool{150: true},
	}
}

func TestGoFlagsFor(t *testing.T) {
	data := goFlagTestData()
	cases := []struct {
		name string
		dex  int32
		want db.UpdateGoFlagsParams
	}{
		{
			name: "gastly 92 → shiny+shadow, available sizes/lucky",
			dex:  92,
			want: db.UpdateGoFlagsParams{
				DexNumber: 92, AvailableInGo: true, CanBeShiny: true, CanBeShadow: true,
				CanBeLucky: true, HasXxsSize: true, HasXxlSize: true,
			},
		},
		{
			name: "ralts 280 → great only",
			dex:  280,
			want: db.UpdateGoFlagsParams{
				DexNumber: 280, AvailableInGo: true, CanBeLucky: true,
				HasXxsSize: true, HasXxlSize: true, PvpGreatRelevant: true,
			},
		},
		{
			name: "magikarp 129 → sizes equal availability",
			dex:  129,
			want: db.UpdateGoFlagsParams{
				DexNumber: 129, AvailableInGo: true, CanBeLucky: true,
				HasXxsSize: true, HasXxlSize: true,
			},
		},
		{
			name: "mewtwo 150 → master+shadow",
			dex:  150,
			want: db.UpdateGoFlagsParams{
				DexNumber: 150, AvailableInGo: true, CanBeShadow: true,
				CanBeLucky: true, HasXxsSize: true, HasXxlSize: true, PvpMasterRelevant: true,
			},
		},
		{
			name: "released-but-plain 16 → no shiny/shadow/pvp",
			dex:  16,
			want: db.UpdateGoFlagsParams{
				DexNumber: 16, AvailableInGo: true, CanBeLucky: true,
				HasXxsSize: true, HasXxlSize: true,
			},
		},
		{
			// The "clear to false" default (FR-DATA-03): a dex absent from every set
			// must produce all nine flags false so a dropped flag flips back.
			name: "non-released 9999 → all nine false",
			dex:  9999,
			want: db.UpdateGoFlagsParams{DexNumber: 9999},
		},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			if got := goFlagsFor(c.dex, data); got != c.want {
				t.Errorf("goFlagsFor(%d):\n got %+v\nwant %+v", c.dex, got, c.want)
			}
		})
	}
}

// TestGoFlagsFor_NilSetsAreFalse guards the merge-only / partial-data path: a
// GoFlagData with nil sets must not panic and must yield all-false flags.
func TestGoFlagsFor_NilSetsAreFalse(t *testing.T) {
	got := goFlagsFor(92, GoFlagData{})
	if got != (db.UpdateGoFlagsParams{DexNumber: 92}) {
		t.Errorf("nil-set goFlagsFor(92) = %+v, want all-false", got)
	}
}

// TestDexSetFromRaw_SkipsMalformed proves SEED-04 guarded access: malformed entries
// are skipped (no panic) while well-formed ones are collected.
func TestDexSetFromRaw_SkipsMalformed(t *testing.T) {
	raw := map[string]json.RawMessage{
		"92":      json.RawMessage(`{"id":92,"name":"Gastly"}`),
		"150":     json.RawMessage(`{"id":150,"name":"Mewtwo","extra":"ignored"}`), // extra field tolerated
		"badtype": json.RawMessage(`{"id":"not-a-number"}`),                        // wrong type → skip
		"zero":    json.RawMessage(`{"id":0,"name":"Missingno"}`),                  // non-positive → skip
		"noid":    json.RawMessage(`{"name":"NoId"}`),                              // missing id → skip
		"broken":  json.RawMessage(`{`),                                            // malformed JSON → skip
		"huge":    json.RawMessage(`{"id":4294967297}`),                            // overflows int32 → skip
	}

	got := dexSetFromRaw("/test.json", raw)

	want := map[int32]bool{92: true, 150: true}
	if len(got) != len(want) {
		t.Fatalf("set = %v, want exactly %v", got, want)
	}
	for dex := range want {
		if !got[dex] {
			t.Errorf("expected dex %d in set", dex)
		}
	}
	if got[0] {
		t.Error("dex 0 should never be admitted")
	}
	if got[1] {
		t.Error("dex 1 should never be admitted via an int32-overflowing id (4294967297 wraps to 1)")
	}
}

// TestLoadPvPRelevance enforces the AC 5 hard invariants on the committed list.
func TestLoadPvPRelevance(t *testing.T) {
	pvp, err := loadPvPRelevance()
	if err != nil {
		t.Fatalf("loadPvPRelevance: %v", err)
	}
	if !pvp.great[280] {
		t.Error("expected 280 (Ralts) in great-league set")
	}
	if !pvp.master[150] {
		t.Error("expected 150 (Mewtwo) in master-league set")
	}
	if len(pvp.great) == 0 || len(pvp.ultra) == 0 || len(pvp.master) == 0 {
		t.Errorf("expected non-empty league sets, got great=%d ultra=%d master=%d",
			len(pvp.great), len(pvp.ultra), len(pvp.master))
	}
}
