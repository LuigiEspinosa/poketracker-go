-- name: ListEnabledCities :many
SELECT *
FROM cities
WHERE enabled = true
ORDER BY id;
