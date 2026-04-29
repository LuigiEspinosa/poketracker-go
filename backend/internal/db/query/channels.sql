-- name: ListEnabledChannelsByType :many
SELECT *
FROM channels
WHERE channel_type = $1
  AND enabled = true
ORDER BY id;

-- name: ListEnabledChannelsByCity :many
SELECT *
FROM channels
WHERE city_id = $1
  AND enabled = true
ORDER BY id;
