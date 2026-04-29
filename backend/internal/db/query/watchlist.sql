-- * Stub query for 01.2. Epic 03 (matcher) extends this file.
-- * Filter on enabled=true hits the watchlist_enabled_dex partial index.

-- name: ListEnabledWatchlistForDex :many
SELECT *
FROM watchlist
WHERE dex_number = $1
  AND enabled = true;

-- name: ListEnabledWatchlistByCityAndDex :many
SELECT *
FROM watchlist
WHERE dex_number = $1
  AND enabled    = true
  AND (city_id IS NULL OR city_id = $2)
  AND channel_types && $3::channel_type[];
