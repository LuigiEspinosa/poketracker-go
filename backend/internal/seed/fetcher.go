package seed

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"golang.org/x/sync/errgroup"
	"golang.org/x/time/rate"
)

type PokeAPIPokemon struct {
	ID 			int			`json:"id"`
	Name 		string	`json:"name"`
	Order		int			`json:"order"`
	Height	int			`json:"height"`
	Weight	int			`json:"weight"`
	Types		[]struct {
		Slot	int			`json:"slot"`
		Type struct {
			Name string	`json:"name"`
		} `json:"type"`
	} `json:"types"`
	Sprites struct {
		FrontDefault string `json:"front_default"`
		FrontShiny	 string `json:"front_shiny"`
	} `json:"sprites"`
	Species struct {
		Name string `json:"name"`
		URL  string `json:"url"`
	} `json:"species"`
}

type pokeAPIIndex struct {
	Count		int		`json:"count"`
	Results	[]struct {
		Name string `json:"name"`
		URL  string	`json:"url"`
	} `json:"results"`
}

type pokeAPIFetcher struct {
	baseURL		string
	client 		*http.Client
	limiter 	*rate.Limiter
	workers 	int
	cache 		*diskCache
}

func newPokeAPIFetcher(baseURL string, interval time.Duration, workers int, cache *diskCache) *pokeAPIFetcher {
	return &pokeAPIFetcher{
		baseURL: strings.TrimRight(baseURL, "/"),
		client: &http.Client{Timeout: 30 * time.Second},
		limiter: rate.NewLimiter(rate.Every(interval), 1),
		workers: workers,
		cache: cache,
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

func (f *pokeAPIFetcher) get(ctx context.Context, url string, out any) error {
	if err := f.limiter.Wait(ctx); err != nil {
		return err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return err
	}
	resp, err := f.client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		body, _ := io.ReadAll(io.LimitReader(resp.Body, 1024))
		return fmt.Errorf("pokeapi %s: status %d: %s", url, resp.StatusCode, body)
	}
	return json.NewDecoder(resp.Body).Decode(out)
}

func (p PokeAPIPokemon) NameLower() string {
	return strings.ToLower(p.Name)
}
