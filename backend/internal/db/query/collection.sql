-- * Stub query for 01.2. Epic 06 (variant checklist writes) extends this file.
-- ! form_id is nullable. IS NOT DISTINCT FROM treats NULL = NULL, matching
-- ! COALESCE(form_id, 0) semantics baked into the collection_uniq index.

-- name: GetCollectionEntry :one
SELECT *
FROM collection
WHERE dex_number = $1
  AND form_id IS NOT DISTINCT FROM $2;
