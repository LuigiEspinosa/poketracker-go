package seed

import (
	"reflect"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgtype"

	db "github.com/LuigiEspinosa/poketracker-go/backend/internal/db/generated"
)

// gastly returns a fully-populated base species (dex 92) used as the happy-path
// fixture; tests mutate copies of it to exercise individual branches.
func gastly() PokeAPIPokemon {
	p := PokeAPIPokemon{
		ID:          92,
		Name:        "gastly",
		IsDefault:   true,
		Generation:  1,
		DisplayName: "Gastly",
		Types: []PokeAPIType{
			{Slot: 1, Type: PokeAPINamed{Name: "ghost"}},
			{Slot: 2, Type: PokeAPINamed{Name: "poison"}},
		},
	}
	p.Sprites.FrontDefault = "https://img/92.png"
	p.Sprites.FrontShiny = "https://img/shiny/92.png"
	return p
}

func TestToPokemonRow_FullMapping(t *testing.T) {
	row, ok := toPokemonRow(gastly())
	if !ok {
		t.Fatal("expected ok=true for a complete species")
	}
	want := db.UpsertPokemonParams{
		DexNumber:      92,
		Name:           "Gastly",
		NameLower:      "gastly",
		Type1:          "ghost",
		Type2:          pgtype.Text{String: "poison", Valid: true},
		Generation:     1,
		SpriteUrl:      "https://img/92.png",
		ShinySpriteUrl: pgtype.Text{String: "https://img/shiny/92.png", Valid: true},
	}
	if !reflect.DeepEqual(row, want) {
		t.Fatalf("row mismatch:\n got %+v\nwant %+v", row, want)
	}
}

func TestToPokemonRow_OptionalFieldsBecomeNull(t *testing.T) {
	p := gastly()
	p.Types = []PokeAPIType{{Slot: 1, Type: PokeAPINamed{Name: "normal"}}} // single-type, no slot 2
	p.Sprites.FrontShiny = ""                                              // no shiny sprite

	row, ok := toPokemonRow(p)
	if !ok {
		t.Fatal("expected ok=true")
	}
	if row.Type2.Valid {
		t.Errorf("type_2 should be NULL, got %+v", row.Type2)
	}
	if row.ShinySpriteUrl.Valid {
		t.Errorf("shiny_sprite_url should be NULL, got %+v", row.ShinySpriteUrl)
	}
}

func TestToPokemonRow_SkipsCriticalFieldGaps(t *testing.T) {
	cases := map[string]func(*PokeAPIPokemon){
		"missing dex_number": func(p *PokeAPIPokemon) { p.ID = 0 },
		"missing name":       func(p *PokeAPIPokemon) { p.Name = ""; p.DisplayName = "" },
		"missing type_1":     func(p *PokeAPIPokemon) { p.Types = nil },
		"missing sprite_url": func(p *PokeAPIPokemon) { p.Sprites.FrontDefault = "" },
		"unresolved gen":     func(p *PokeAPIPokemon) { p.Generation = 0 },
	}
	for name, mutate := range cases {
		t.Run(name, func(t *testing.T) {
			p := gastly()
			mutate(&p)
			if _, ok := toPokemonRow(p); ok {
				t.Errorf("expected ok=false when %s", name)
			}
		})
	}
}

func TestToPokemonRow_NameFallsBackToSlug(t *testing.T) {
	p := gastly()
	p.DisplayName = "" // force the title-cased-slug fallback

	row, ok := toPokemonRow(p)
	if !ok {
		t.Fatal("expected ok=true with slug fallback")
	}
	if row.Name != "Gastly" {
		t.Errorf("fallback name = %q, want %q", row.Name, "Gastly")
	}
	if row.NameLower != "gastly" {
		t.Errorf("name_lower = %q, want %q", row.NameLower, "gastly")
	}
}

func TestMapGeneration(t *testing.T) {
	cases := map[string]int16{
		"generation-i":   1,
		"generation-iv":  4,
		"generation-ix":  9,
		"generation-x":   0, // future gen not yet mapped → 0 (caller skips)
		"":               0,
		"not-a-gen-slug": 0,
	}
	for in, want := range cases {
		if got := mapGeneration(in); got != want {
			t.Errorf("mapGeneration(%q) = %d, want %d", in, got, want)
		}
	}
}

func TestIsBaseSpecies(t *testing.T) {
	cases := []struct {
		name string
		p    PokeAPIPokemon
		want bool
	}{
		{"base default", PokeAPIPokemon{ID: 92, IsDefault: true}, true},
		{"alternate form by id", PokeAPIPokemon{ID: 10001, IsDefault: true}, false},
		{"non-default species", PokeAPIPokemon{ID: 92, IsDefault: false}, false},
		{"zero id", PokeAPIPokemon{ID: 0, IsDefault: true}, false},
	}
	for _, c := range cases {
		if got := c.p.IsBaseSpecies(); got != c.want {
			t.Errorf("%s: IsBaseSpecies() = %v, want %v", c.name, got, c.want)
		}
	}
}

func TestEnglishName(t *testing.T) {
	s := PokeAPISpecies{Names: []PokeAPIName{
		{Name: "ゲンガー", Language: PokeAPINamed{Name: "ja"}},
		{Name: "Gastly", Language: PokeAPINamed{Name: "en"}},
	}}
	if got := s.EnglishName(); got != "Gastly" {
		t.Errorf("EnglishName() = %q, want %q", got, "Gastly")
	}

	var none PokeAPISpecies
	if got := none.EnglishName(); got != "" {
		t.Errorf("EnglishName() with no names = %q, want empty", got)
	}
}

func TestRetryAfter(t *testing.T) {
	if got := retryAfter("3"); got != 3*time.Second {
		t.Errorf("retryAfter(\"3\") = %v, want 3s", got)
	}
	if got := retryAfter(""); got != 0 {
		t.Errorf("retryAfter(\"\") = %v, want 0", got)
	}
	if got := retryAfter("Wed, 21 Oct 2026 07:28:00 GMT"); got != 0 {
		t.Errorf("retryAfter(http-date) = %v, want 0 (delta-seconds only)", got)
	}
}
