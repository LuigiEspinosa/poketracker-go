-- * Catalog queries. 01.1 adds the PokéAPI base UPSERT; Epic 02 will extend with list + filter queries.

-- name: GetPokemonByDex :one
SELECT *
FROM pokemon
WHERE dex_number = $1;

-- name: UpsertPokemon :batchexec
-- ! 01.1 owns ONLY the PokéAPI base columns. The GO-flag columns
-- ! (available_in_go, can_be_*, has_*_size, pvp_*_relevant) are owned by 01.2
-- ! (PokeMiners merge) — they MUST NOT appear in DO UPDATE, or a full re-seed
-- ! (1.1 runs before 1.2) would reset them to DEFAULT false every run, breaking
-- ! idempotency (Dev Notes §3). On a fresh INSERT they take their schema DEFAULT.
INSERT INTO pokemon (
  dex_number, name, name_lower, type_1, type_2, generation, sprite_url, shiny_sprite_url
) VALUES (
  $1, $2, $3, $4, $5, $6, $7, $8
)
ON CONFLICT (dex_number) DO UPDATE SET
  name             = EXCLUDED.name,
  name_lower       = EXCLUDED.name_lower,
  type_1           = EXCLUDED.type_1,
  type_2           = EXCLUDED.type_2,
  generation       = EXCLUDED.generation,
  sprite_url       = EXCLUDED.sprite_url,
  shiny_sprite_url = EXCLUDED.shiny_sprite_url;
