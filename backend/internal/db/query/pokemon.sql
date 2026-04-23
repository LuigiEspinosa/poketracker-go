-- * Stub query for 01.2. Epic 02 will extend with list + filter queries.

-- name: GetPokemonByDex :one
SELECT *
FROM pokemon
WHERE dex_number = $1;
