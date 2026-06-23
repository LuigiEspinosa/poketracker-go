package seed

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
)

type diskCache struct {
	dir string
	// refresh, when true, makes Get always report a miss so the fetchers re-download
	// upstream JSON (PokéAPI + pogoapi) instead of serving a possibly-stale file.
	// Writes still happen, so the refreshed data repopulates the cache. Set from the
	// seed's --refresh/--no-cache flag.
	refresh bool
}

func newDiskCache(dir string, refresh bool) (*diskCache, error) {
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return nil, fmt.Errorf("mkdir cache: %w", err)
	}
	return &diskCache{dir: dir, refresh: refresh}, nil
}

func (c *diskCache) path(key string) string {
	return filepath.Join(c.dir, key)
}

func (c *diskCache) Get(key string, out any) (bool, error) {
	if c.refresh {
		// --refresh/--no-cache: force a re-download by reporting a cache miss.
		return false, nil
	}
	data, err := os.ReadFile(c.path(key))
	if errors.Is(err, fs.ErrNotExist) {
		return false, nil
	}
	if err != nil {
		return false, fmt.Errorf("cache read: %w", err)
	}
	if err := json.Unmarshal(data, out); err != nil {
		// * Corrupt cache file: treat as miss so the fetcher re-downloads
		return false, nil
	}
	return true, nil
}

func (c *diskCache) Put(key string, v any) error {
	p := c.path(key)
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		return err
	}
	data, err := json.MarshalIndent(v, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(p, data, 0o644)
}
