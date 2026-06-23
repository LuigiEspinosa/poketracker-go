package seed

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"

	"golang.org/x/sync/errgroup"
	"golang.org/x/time/rate"
)

// PokeAPINamed is the ubiquitous {"name": "..."} reference shape PokéAPI uses.
type PokeAPINamed struct {
	Name string `json:"name"`
}

// PokeAPIType is one entry of /pokemon.types[].
type PokeAPIType struct {
	Slot int          `json:"slot"`
	Type PokeAPINamed `json:"type"`
}

type PokeAPIPokemon struct {
	ID        int           `json:"id"`
	Name      string        `json:"name"`
	IsDefault bool          `json:"is_default"`
	Order     int           `json:"order"`
	Height    int           `json:"height"`
	Weight    int           `json:"weight"`
	Types     []PokeAPIType `json:"types"`
	Sprites   struct {
		FrontDefault string `json:"front_default"`
		FrontShiny   string `json:"front_shiny"`
	} `json:"sprites"`
	Species struct {
		Name string `json:"name"`
		URL  string `json:"url"`
	} `json:"species"`

	// Resolved from /pokemon-species (01.1) — these are NOT part of the /pokemon
	// payload, so json:"-" keeps them out of the cached detail JSON. FetchAll
	// populates them after the detail fetch.
	Generation  int16  `json:"-"`
	DisplayName string `json:"-"`
}

// IsBaseSpecies reports whether this entry is a national-dex base/default species
// rather than an alternate form. PokéAPI lists forms as separate /pokemon entries
// with id >= 10001; only base default species belong in the `pokemon` table —
// forms are Story 1.3's pokemon_forms. (Dev Notes §7.)
func (p PokeAPIPokemon) IsBaseSpecies() bool {
	return p.ID > 0 && p.ID <= 10000 && p.IsDefault
}

// NameLower returns the raw lowercase slug — the emoji match key (guide §4.1).
func (p PokeAPIPokemon) NameLower() string {
	return strings.ToLower(p.Name)
}

// PokeAPIName is one entry of /pokemon-species.names[].
type PokeAPIName struct {
	Name     string       `json:"name"`
	Language PokeAPINamed `json:"language"`
}

// PokeAPISpecies is the subset of /pokemon-species/{id} we need: the generation
// (NOT carried by /pokemon) and the localized display names. (Dev Notes §2.)
type PokeAPISpecies struct {
	Generation PokeAPINamed  `json:"generation"`
	Names      []PokeAPIName `json:"names"`
}

// EnglishName returns the display name from the English names[] entry
// ("Gastly", not the slug "gastly"), or "" when absent.
func (s PokeAPISpecies) EnglishName() string {
	for _, n := range s.Names {
		if n.Language.Name == "en" {
			return n.Name
		}
	}
	return ""
}

// mapGeneration maps PokéAPI generation slugs to the SMALLINT the schema stores.
// Unknown slugs return 0 so the caller can warn + skip rather than store garbage
// (e.g. when a new generation ships before this map is updated).
func mapGeneration(name string) int16 {
	switch name {
	case "generation-i":
		return 1
	case "generation-ii":
		return 2
	case "generation-iii":
		return 3
	case "generation-iv":
		return 4
	case "generation-v":
		return 5
	case "generation-vi":
		return 6
	case "generation-vii":
		return 7
	case "generation-viii":
		return 8
	case "generation-ix":
		return 9
	default:
		return 0
	}
}

type pokeAPIIndex struct {
	Count   int `json:"count"`
	Results []struct {
		Name string `json:"name"`
		URL  string `json:"url"`
	} `json:"results"`
}

type pokeAPIFetcher struct {
	baseURL string
	client  *http.Client
	limiter *rate.Limiter
	workers int
	cache   *diskCache
}

func newPokeAPIFetcher(baseURL string, interval time.Duration, workers int, cache *diskCache) *pokeAPIFetcher {
	return &pokeAPIFetcher{
		baseURL: strings.TrimRight(baseURL, "/"),
		client:  &http.Client{Timeout: 30 * time.Second},
		limiter: rate.NewLimiter(rate.Every(interval), 1),
		workers: workers,
		cache:   cache,
	}
}

func (f *pokeAPIFetcher) FetchAll(ctx context.Context, limit int) ([]PokeAPIPokemon, error) {
	idx, err := f.fetchIndex(ctx, limit)
	if err != nil {
		return nil, err
	}
	slog.Info("pokeapi index fetched", "total", idx.Count, "returned", len(idx.Results))

	results := make([]PokeAPIPokemon, len(idx.Results))
	var mu sync.Mutex

	g, gctx := errgroup.WithContext(ctx)
	g.SetLimit(f.workers)

	for i, entry := range idx.Results {
		i, entry := i, entry
		g.Go(func() error {
			p, err := f.fetchDetail(gctx, entry.Name, entry.URL)
			if err != nil {
				return fmt.Errorf("detail %s: %w", entry.Name, err)
			}
			// Resolve generation + display name from /pokemon-species, but only for
			// base species: alternate forms are filtered out before UPSERT (§7), so
			// fetching their species would waste API budget under the rate limiter.
			if p.IsBaseSpecies() {
				sp, err := f.fetchSpecies(gctx, p.Species.Name, p.Species.URL)
				if err != nil {
					return fmt.Errorf("species %s: %w", entry.Name, err)
				}
				p.Generation = mapGeneration(sp.Generation.Name)
				p.DisplayName = sp.EnglishName()
			}
			mu.Lock()
			results[i] = p
			mu.Unlock()
			return nil
		})
	}
	if err := g.Wait(); err != nil {
		return nil, err
	}
	return results, nil
}

func (f *pokeAPIFetcher) fetchIndex(ctx context.Context, limit int) (*pokeAPIIndex, error) {
	key := fmt.Sprintf("index_%d.json", limit)
	var idx pokeAPIIndex

	if ok, err := f.cache.Get(key, &idx); err != nil {
		return nil, err
	} else if ok {
		return &idx, nil
	}

	url := fmt.Sprintf("%s/pokemon?limit=%d", f.baseURL, limit)
	if err := f.get(ctx, url, &idx); err != nil {
		return nil, err
	}
	if err := f.cache.Put(key, idx); err != nil {
		// ! Cache write failures are warn-only; the data is still in memory for this run
		slog.Warn("cache write failed", "key", key, "err", err.Error())
	}
	return &idx, nil
}

func (f *pokeAPIFetcher) fetchDetail(ctx context.Context, name, url string) (PokeAPIPokemon, error) {
	key := filepath.Join("pokemon", name+".json")
	var p PokeAPIPokemon

	if ok, err := f.cache.Get(key, &p); err != nil {
		return PokeAPIPokemon{}, err
	} else if ok {
		return p, nil
	}

	if err := f.get(ctx, url, &p); err != nil {
		return PokeAPIPokemon{}, err
	}
	if err := f.cache.Put(key, p); err != nil {
		slog.Warn("cache write failed", "key", key, "err", err.Error())
	}
	return p, nil
}

// fetchSpecies pulls /pokemon-species/{id}, cached under species/{name}.json the
// same way fetchDetail caches /pokemon. (Dev Notes §2.)
func (f *pokeAPIFetcher) fetchSpecies(ctx context.Context, name, url string) (PokeAPISpecies, error) {
	key := filepath.Join("species", name+".json")
	var s PokeAPISpecies

	if ok, err := f.cache.Get(key, &s); err != nil {
		return PokeAPISpecies{}, err
	} else if ok {
		return s, nil
	}

	if err := f.get(ctx, url, &s); err != nil {
		return PokeAPISpecies{}, err
	}
	if err := f.cache.Put(key, s); err != nil {
		slog.Warn("cache write failed", "key", key, "err", err.Error())
	}
	return s, nil
}

const (
	maxGetAttempts = 5
	baseBackoff    = 500 * time.Millisecond
)

func (f *pokeAPIFetcher) get(ctx context.Context, url string, out any) error {
	return getJSON(ctx, f.client, f.limiter, "pokeapi", url, out)
}

// getJSON performs a rate-limited GET and decodes the JSON body into out. It
// retries HTTP 429 with exponential backoff, honouring Retry-After when present
// (AC 2). source labels the upstream in errors and logs ("pokeapi", "pogoapi");
// lifting it to a package helper keeps that retry logic in exactly one place so
// the pogoapi fetcher (01.2) reuses it instead of duplicating it (Dev Notes §8).
func getJSON(ctx context.Context, client *http.Client, limiter *rate.Limiter, source, url string, out any) error {
	backoff := baseBackoff
	for attempt := 1; ; attempt++ {
		if err := limiter.Wait(ctx); err != nil {
			return err
		}
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
		if err != nil {
			return err
		}
		resp, err := client.Do(req)
		if err != nil {
			return err
		}

		// AC 2: exponential backoff on 429, honouring Retry-After when present.
		if resp.StatusCode == http.StatusTooManyRequests {
			wait := backoff
			if ra := retryAfter(resp.Header.Get("Retry-After")); ra > 0 {
				wait = ra
			}
			resp.Body.Close()
			if attempt >= maxGetAttempts {
				return fmt.Errorf("%s %s: status 429 after %d attempts", source, url, attempt)
			}
			slog.Warn("rate limited; backing off",
				"source", source, "url", url, "attempt", attempt, "wait", wait.String())
			select {
			case <-time.After(wait):
			case <-ctx.Done():
				return ctx.Err()
			}
			backoff *= 2
			continue
		}

		if resp.StatusCode != http.StatusOK {
			body, _ := io.ReadAll(io.LimitReader(resp.Body, 1024))
			resp.Body.Close()
			return fmt.Errorf("%s %s: status %d: %s", source, url, resp.StatusCode, body)
		}

		err = json.NewDecoder(resp.Body).Decode(out)
		resp.Body.Close()
		return err
	}
}

// retryAfter parses a Retry-After header expressed in delta-seconds (the form
// PokéAPI uses). It ignores the HTTP-date form and returns 0 when unparseable.
func retryAfter(v string) time.Duration {
	if v == "" {
		return 0
	}
	if secs, err := strconv.Atoi(strings.TrimSpace(v)); err == nil && secs >= 0 {
		return time.Duration(secs) * time.Second
	}
	return 0
}
