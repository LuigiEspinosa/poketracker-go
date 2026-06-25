package seed

import (
	"context"
	_ "embed"
	"encoding/json"
	"fmt"
	"log/slog"
	"math"
	"net/http"
	"path/filepath"
	"strings"
	"time"
	"unicode/utf8"

	"golang.org/x/time/rate"
)

// GoFlagData holds the GO-availability membership sets that merge_go_flags writes
// onto pokemon rows. Released/Shiny/Shadow come from pogoapi.net (Dev Notes §3);
// the three PvP sets come from the curated in-repo list (§5). Every set is keyed
// by dex_number; absence from a set means the corresponding flag is false.
type GoFlagData struct {
	Released  map[int32]bool
	Shiny     map[int32]bool
	Shadow    map[int32]bool
	PvPGreat  map[int32]bool
	PvPUltra  map[int32]bool
	PvPMaster map[int32]bool
}

// pogoapi endpoint paths (relative to PogoAPIBaseURL) and their on-disk cache keys.
const (
	pogoReleasedPath = "/released_pokemon.json"
	pogoShinyPath    = "/shiny_pokemon.json"
	pogoShadowPath   = "/shadow_pokemon.json"
	// §9 corroboration only: pogoapi has clean per-dex lists for Alolan + Galarian,
	// but NO hisuian/paldea/costume endpoints (Latest-tech notes). These never feed
	// row data — they only surface drift against the curated forms snapshot.
	pogoAlolanPath   = "/alolan_pokemon.json"
	pogoGalarianPath = "/galarian_pokemon.json"
)

// pogoFetcher pulls the small, dex-id-keyed JSON files pogoapi.net derives from the
// PokeMiners game master. It owns its own baseURL/limiter/cache but reuses the
// shared getJSON 429-backoff helper so the retry logic is not duplicated (§8).
type pogoFetcher struct {
	baseURL string
	client  *http.Client
	limiter *rate.Limiter
	cache   *diskCache
}

func newPogoFetcher(baseURL string, interval time.Duration, cache *diskCache) *pogoFetcher {
	return &pogoFetcher{
		baseURL: strings.TrimRight(baseURL, "/"),
		client:  &http.Client{Timeout: 30 * time.Second},
		limiter: rate.NewLimiter(rate.Every(interval), 1),
		cache:   cache,
	}
}

// FetchGoFlags assembles the full GoFlagData: the three pogoapi membership sets
// plus the curated PvP sets from the embedded list. A whole-endpoint fetch/parse
// failure aborts with a wrapped error so the operator sees it; a single malformed
// entry only warns and is skipped (AC 3, §6).
func (f *pogoFetcher) FetchGoFlags(ctx context.Context) (GoFlagData, error) {
	released, err := f.fetchDexSet(ctx, pogoReleasedPath, "released.json")
	if err != nil {
		return GoFlagData{}, err
	}
	shiny, err := f.fetchDexSet(ctx, pogoShinyPath, "shiny.json")
	if err != nil {
		return GoFlagData{}, err
	}
	shadow, err := f.fetchDexSet(ctx, pogoShadowPath, "shadow.json")
	if err != nil {
		return GoFlagData{}, err
	}
	pvp, err := loadPvPRelevance()
	if err != nil {
		return GoFlagData{}, err
	}
	return GoFlagData{
		Released:  released,
		Shiny:     shiny,
		Shadow:    shadow,
		PvPGreat:  pvp.great,
		PvPUltra:  pvp.ultra,
		PvPMaster: pvp.master,
	}, nil
}

// fetchDexSet GETs one pogoapi endpoint (cached under pogo/<cacheKey>, mirroring
// the PokéAPI cache layout) and reduces it to the set of dex numbers present. The
// body is decoded into a tolerant map[string]json.RawMessage first, so a whole-
// endpoint decode failure surfaces as a wrapped error while individual malformed
// entries are warned and skipped by dexSetFromRaw (AC 3, §6).
func (f *pogoFetcher) fetchDexSet(ctx context.Context, endpoint, cacheKey string) (map[int32]bool, error) {
	key := filepath.Join("pogo", cacheKey)

	var raw map[string]json.RawMessage
	if ok, err := f.cache.Get(key, &raw); err != nil {
		return nil, err
	} else if !ok {
		url := f.baseURL + endpoint
		if err := getJSON(ctx, f.client, f.limiter, "pogoapi", url, &raw); err != nil {
			return nil, fmt.Errorf("pogoapi fetch %s: %w", endpoint, err)
		}
		if err := f.cache.Put(key, raw); err != nil {
			// ! Cache write failures are warn-only; the data is still in memory for this run.
			slog.Warn("cache write failed", "key", key, "err", err.Error())
		}
	}
	return dexSetFromRaw(endpoint, raw), nil
}

// dexSetFromRaw extracts the positive integer `id` from each value of a pogoapi
// id-keyed object. An entry that does not decode to a positive int is logged and
// skipped (SEED-04, §6) — it never panics and never sinks the run. Pure, so it is
// unit-testable without a network or a server.
func dexSetFromRaw(endpoint string, raw map[string]json.RawMessage) map[int32]bool {
	set := make(map[int32]bool, len(raw))
	for k, msg := range raw {
		var entry struct {
			ID int `json:"id"`
		}
		if err := json.Unmarshal(msg, &entry); err != nil || entry.ID <= 0 || entry.ID > math.MaxInt32 {
			slog.Warn("pogoapi skip: malformed entry",
				"endpoint", endpoint, "key", k, "raw", truncate(string(msg), 120))
			continue
		}
		set[int32(entry.ID)] = true
	}
	return set
}

// truncate caps a string at n bytes for safe logging of untrusted upstream
// payloads, backing off to a rune boundary so a multibyte rune is never split
// (which would emit invalid UTF-8 into the logs).
func truncate(s string, n int) string {
	if len(s) <= n {
		return s
	}
	for n > 0 && !utf8.RuneStart(s[n]) {
		n--
	}
	return s[:n] + "…"
}

//go:embed data/pvp_relevance.json
var pvpRelevanceJSON []byte

// pvpRelevance holds the three league membership sets parsed from the embedded
// curated list. PvP relevance is editorial (not in any upstream boolean), so the
// list is a committed snapshot to refresh when the meta shifts — the same
// maintenance posture ADR-006 accepts for the costume catalog (§5).
type pvpRelevance struct {
	great  map[int32]bool
	ultra  map[int32]bool
	master map[int32]bool
}

// loadPvPRelevance parses the embedded curated PvP list into membership sets. A
// malformed embedded file is a build/dev error, so it returns a wrapped error
// rather than degrading silently.
func loadPvPRelevance() (pvpRelevance, error) {
	var raw struct {
		Great  []int32 `json:"great"`
		Ultra  []int32 `json:"ultra"`
		Master []int32 `json:"master"`
	}
	if err := json.Unmarshal(pvpRelevanceJSON, &raw); err != nil {
		return pvpRelevance{}, fmt.Errorf("parse pvp_relevance.json: %w", err)
	}
	return pvpRelevance{
		great:  intSet(raw.Great),
		ultra:  intSet(raw.Ultra),
		master: intSet(raw.Master),
	}, nil
}

// intSet builds a membership set from a slice of dex numbers.
func intSet(xs []int32) map[int32]bool {
	m := make(map[int32]bool, len(xs))
	for _, x := range xs {
		m[x] = true
	}
	return m
}

// corroborateRegionalForms is the lower-priority SHOULD of Dev Notes §9: a drift
// signal only. It pulls pogoapi's Alolan + Galarian dex lists and warns when the
// curated forms snapshot's regional membership diverges from them. It NEVER feeds row
// data and NEVER fails the seed — any fetch error is logged and that comparison is
// skipped (the existing merge fixture server, which 404s these endpoints, must stay
// green). Hisuian and Paldea have no pogoapi endpoint, so they are curated-only.
func (f *pogoFetcher) corroborateRegionalForms(ctx context.Context, forms []formRow) {
	curated := func(formName string) map[int32]bool {
		set := make(map[int32]bool)
		for _, fr := range forms {
			if fr.FormName == formName {
				set[fr.DexNumber] = true
			}
		}
		return set
	}
	check := func(formName, endpoint, cacheKey string) {
		pogoSet, err := f.fetchDexSet(ctx, endpoint, cacheKey)
		if err != nil {
			slog.Warn("regional-form corroboration skipped (fetch failed)",
				"form", formName, "err", err.Error())
			return
		}
		diff := symmetricDiff(curated(formName), pogoSet)
		if len(diff) > 0 {
			slog.Warn("regional-form drift vs pogoapi",
				"form", formName, "divergence", len(diff), "dexes", sortedDexSample(diff, 50))
		}
	}
	check("alolan", pogoAlolanPath, "alolan.json")
	check("galarian", pogoGalarianPath, "galarian.json")
	slog.Info("regional-form corroboration complete",
		"note", "hisuian/paldea are curated-only (no pogoapi endpoint)")
}

// symmetricDiff returns the dexes present in exactly one of a, b — the drift set
// between the curated snapshot and a pogoapi regional list.
func symmetricDiff(a, b map[int32]bool) map[int32]bool {
	out := make(map[int32]bool)
	for k := range a {
		if !b[k] {
			out[k] = true
		}
	}
	for k := range b {
		if !a[k] {
			out[k] = true
		}
	}
	return out
}
