-- * Forms + costumes seed queries (Story 1.3). The seeder owns these tables the
-- * same way 01.1/01.2 own `pokemon`: forms are pure UPSERT (no delete — epic
-- * Non-goals), costumes UPSERT then reconcile (soft-delete on disappearance,
-- * history-preserving rename migration). Generated Go is NEVER edited.

-- name: UpsertPokemonForm :batchexec
-- AC 1: UPSERT-only on (dex_number, form_name). Forms have no `active` column and
-- are never deleted (a form that vanishes upstream is simply left in place).
INSERT INTO pokemon_forms (
  dex_number, form_name, form_label, sprite_url, shiny_sprite_url, can_be_shiny, can_be_shadow, available_in_go
) VALUES (
  $1, $2, $3, $4, $5, $6, $7, $8
)
ON CONFLICT (dex_number, form_name) DO UPDATE SET
  form_label       = EXCLUDED.form_label,
  sprite_url       = EXCLUDED.sprite_url,
  shiny_sprite_url = EXCLUDED.shiny_sprite_url,
  can_be_shiny     = EXCLUDED.can_be_shiny,
  can_be_shadow    = EXCLUDED.can_be_shadow,
  available_in_go  = EXCLUDED.available_in_go;

-- name: UpsertPokemonCostume :batchexec
-- AC 2: UPSERT on (dex_number, costume_name). `active` is forced back to true on a
-- conflict so a returning costume reactivates. `active` is NOT a snapshot field —
-- it is owned by the reconcile (SetCostumeActive), so the UPSERT only ever sets it
-- true, never false. There is NO `available_in_go` column on costumes (Dev Notes §10).
INSERT INTO pokemon_costumes (
  dex_number, costume_name, costume_label, event_name, sprite_url, shiny_sprite_url, can_be_shiny, active
) VALUES (
  $1, $2, $3, $4, $5, $6, $7, true
)
ON CONFLICT (dex_number, costume_name) DO UPDATE SET
  costume_label    = EXCLUDED.costume_label,
  event_name       = EXCLUDED.event_name,
  sprite_url       = EXCLUDED.sprite_url,
  shiny_sprite_url = EXCLUDED.shiny_sprite_url,
  can_be_shiny     = EXCLUDED.can_be_shiny,
  active           = true;

-- name: ListAllCostumes :many
-- Reconcile driver: the current costume rows (id + key + post-upsert shiny axis)
-- used to classify renames/disappearances and to resolve repoint targets (§5).
SELECT id, dex_number, costume_name, can_be_shiny FROM pokemon_costumes;

-- name: ListCollectionCostumes :many
-- The user-data rows whose costume_id the reconcile may repoint (rename) or whose
-- caught_shiny it may clear (AC 5). Selects every column of collection_costumes.
SELECT id, costume_id, caught, caught_shiny FROM collection_costumes;

-- name: SetCostumeActive :batchexec
-- SEED-05 soft-delete: flip a disappeared costume to active=false (never DELETE),
-- so its collection_costumes history survives the re-seed.
UPDATE pokemon_costumes SET active = @active WHERE id = @id;

-- name: DeleteCostume :exec
-- The ONLY costume hard-delete, and only for a renamed row AFTER its
-- collection_costumes history has been repointed off it (SCHEMA-COSTUME-01, §5).
DELETE FROM pokemon_costumes WHERE id = @id;

-- name: RepointCollectionCostume :exec
-- AC 4 rename migration (common path): move a user's costume history from the old
-- row onto the renamed row. @target_can_be_shiny clears caught_shiny in the SAME
-- UPDATE when the target costume cannot be shiny, so the enforce_costume_shiny_capability
-- trigger never RAISEs while moving history onto a non-shiny costume (Dev Notes §2, §5).
UPDATE collection_costumes
SET costume_id   = @new_costume_id,
    caught_shiny = caught_shiny AND @target_can_be_shiny
WHERE costume_id = @old_costume_id;

-- name: GetCollectionCostumeByCostumeID :one
-- Used only on the rare rename path where BOTH the old and the renamed costume
-- already carry history and a plain repoint would violate UNIQUE(costume_id) (§5(c)).
SELECT id, costume_id, caught, caught_shiny FROM collection_costumes WHERE costume_id = @costume_id;

-- name: MergeCollectionCostume :exec
-- Rare both-have-history merge: OR the old row's flags onto the target's existing
-- collection row, clamping caught_shiny to the target's shiny capability so the
-- trigger never RAISEs. The old collection row is then DELETEd by costume_id.
UPDATE collection_costumes
SET caught       = caught OR @old_caught,
    caught_shiny = (caught_shiny OR @old_caught_shiny) AND @target_can_be_shiny
WHERE costume_id = @target_costume_id;

-- name: DeleteCollectionCostumeByCostumeID :exec
-- Removes the old collection row after its flags were merged onto the target (§5(c)),
-- so the subsequent DeleteCostume on the old row no longer hits ON DELETE RESTRICT.
DELETE FROM collection_costumes WHERE costume_id = @costume_id;

-- name: ClearCollectionCostumeShiny :batchexec
-- AC 5 / SCHEMA-03: clear caught_shiny on a collection row whose costume is now
-- non-shiny. Setting caught_shiny=false never trips the shiny-capability trigger.
UPDATE collection_costumes SET caught_shiny = false WHERE id = @id;
