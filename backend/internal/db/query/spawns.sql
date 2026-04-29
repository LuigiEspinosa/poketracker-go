-- * Stub query for 01.2. Epic 03 (webhook handler) extends this file with
-- * InsertSpawn (dedupe via encounter_id) and matched-rule updates.

-- name: GetRecentSpawns :many
SELECT *
FROM spawn_log
WHERE sqlc.narg('city_id')::int IS NULL
  OR city_id = sqlc.narg('city_id')
ORDER BY received_at DESC
LIMIT sqlc.arg('lim');
