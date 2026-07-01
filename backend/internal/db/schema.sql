-- ---- Cities (multi-city support) ----
CREATE TABLE cities (
  id          SERIAL PRIMARY KEY,
  slug        TEXT NOT NULL UNIQUE,           -- 'bogota'
  display     TEXT NOT NULL,                  -- 'Bogotá, Colombia'
  enabled     BOOLEAN NOT NULL DEFAULT true,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  -- * SCHEMA-02: DB backstop for slug format; POST /cities validates at 400 in Epic 5.
  -- * Tightened 2026-06-30 (code review): '[a-z0-9-]' made '-' a literal class member, so '-',
  -- * '--', '-bogota', 'bogota-' all passed. Now require alphanumeric start/end (hyphens interior
  -- * only). Deviation from AC1's literal '^[a-z0-9-]+$' approved in review; 'bogota-2' still passes.
  CHECK (slug ~ '^[a-z0-9]([a-z0-9-]*[a-z0-9])?$' AND length(slug) BETWEEN 1 AND 32)
);

-- ---- Channels - DB-driven, per-city ----
CREATE TYPE channel_type AS ENUM (
  'iv100','iv0','pvp_great','pvp_ultra','pvp_master','shiny','raids','general'
);

CREATE TABLE channels (
  id                 SERIAL PRIMARY KEY,
  discord_channel_id TEXT NOT NULL UNIQUE,
  channel_type       channel_type NOT NULL,
  city_id            INTEGER NOT NULL REFERENCES cities(id) ON DELETE RESTRICT,
  display            TEXT NOT NULL,           -- '#100iv-bogota'
  enabled            BOOLEAN NOT NULL DEFAULT true,
  created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- * Partial index keeps the bot's 60s channels poll cheap.
CREATE INDEX channels_enabled_type ON channels(channel_type) WHERE enabled = true;

-- ---- Pokémon catalog (seeded from PokéAPI + PokeMiners) ----
CREATE TABLE pokemon (
  dex_number          INTEGER PRIMARY KEY,
  name                TEXT NOT NULL,
  name_lower          TEXT NOT NULL,          -- emoji match key (guide §4.1)
  type_1              TEXT NOT NULL,
  type_2              TEXT,
  generation          SMALLINT NOT NULL,
  sprite_url          TEXT NOT NULL,
  shiny_sprite_url    TEXT,
  available_in_go     BOOLEAN NOT NULL DEFAULT false,
  can_be_shiny        BOOLEAN NOT NULL DEFAULT false,
  can_be_shadow       BOOLEAN NOT NULL DEFAULT false,
  can_be_lucky        BOOLEAN NOT NULL DEFAULT false,
  has_xxs_size        BOOLEAN NOT NULL DEFAULT false,
  has_xxl_size        BOOLEAN NOT NULL DEFAULT false,
  pvp_great_relevant  BOOLEAN NOT NULL DEFAULT false,
  pvp_ultra_relevant  BOOLEAN NOT NULL DEFAULT false,
  pvp_master_relevant BOOLEAN NOT NULL DEFAULT false
);

CREATE TABLE pokemon_forms (
  id               SERIAL PRIMARY KEY,
  dex_number       INTEGER NOT NULL REFERENCES pokemon(dex_number) ON DELETE RESTRICT,
  form_name        TEXT NOT NULL,
  form_label       TEXT NOT NULL,
  sprite_url       TEXT,
  shiny_sprite_url TEXT,
  can_be_shiny     BOOLEAN NOT NULL DEFAULT false,
  can_be_shadow    BOOLEAN NOT NULL DEFAULT false,
  available_in_go  BOOLEAN NOT NULL DEFAULT false,
  -- * SCHEMA-04: keeps the COALESCE(form_id, 0) sentinel in collection_uniq collision-proof
  -- * (SERIAL starts at 1; only an OVERRIDING SYSTEM VALUE id=0 could break it).
  CHECK (id > 0),
  UNIQUE (dex_number, form_name)
);

-- ---- Costumes ----
CREATE TABLE pokemon_costumes (
  id               SERIAL PRIMARY KEY,
  dex_number       INTEGER NOT NULL REFERENCES pokemon(dex_number) ON DELETE RESTRICT,
  costume_name     TEXT NOT NULL,
  costume_label    TEXT NOT NULL,
  event_name       TEXT,
  sprite_url       TEXT,
  shiny_sprite_url TEXT,
  can_be_shiny     BOOLEAN NOT NULL DEFAULT false,
  -- ! SEED-05: costumes that leave the curated snapshot are soft-deactivated
  -- ! (active=false), never hard-deleted, so their collection_costumes history
  -- ! survives a re-seed. A fresh seed sets active=true for every costume.
  active           BOOLEAN NOT NULL DEFAULT true,
  UNIQUE (dex_number, costume_name)
);

-- ---- User-data tables ----
CREATE TABLE collection (
  id                  SERIAL PRIMARY KEY,
  dex_number          INTEGER NOT NULL REFERENCES pokemon(dex_number) ON DELETE RESTRICT,
  form_id             INTEGER REFERENCES pokemon_forms(id) ON DELETE RESTRICT,
  caught_normal       BOOLEAN NOT NULL DEFAULT false,
  caught_shiny        BOOLEAN NOT NULL DEFAULT false,
  caught_shadow       BOOLEAN NOT NULL DEFAULT false,
  caught_shadow_shiny BOOLEAN NOT NULL DEFAULT false,
  caught_purified     BOOLEAN NOT NULL DEFAULT false,
  caught_lucky        BOOLEAN NOT NULL DEFAULT false,
  caught_hundo        BOOLEAN NOT NULL DEFAULT false,
  caught_nundo        BOOLEAN NOT NULL DEFAULT false,
  caught_lucky_hundo  BOOLEAN NOT NULL DEFAULT false,
  caught_xxs          BOOLEAN NOT NULL DEFAULT false,
  caught_xs           BOOLEAN NOT NULL DEFAULT false,
  caught_xl           BOOLEAN NOT NULL DEFAULT false,
  caught_xxl          BOOLEAN NOT NULL DEFAULT false,
  caught_shiny_xxs    BOOLEAN NOT NULL DEFAULT false,
  caught_shiny_xxl    BOOLEAN NOT NULL DEFAULT false,
  pvp_great_rank      SMALLINT,
  pvp_ultra_rank      SMALLINT,
  pvp_master_rank     SMALLINT,
  notes               TEXT,
  created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ! SCHEMA-01: NULL form_id is the base-form sentinel; index treats it as 0 so UNIQUE works.
CREATE UNIQUE INDEX collection_uniq
  ON collection (dex_number, COALESCE(form_id, 0));

CREATE TABLE collection_costumes (
  id           SERIAL PRIMARY KEY,
  costume_id   INTEGER NOT NULL REFERENCES pokemon_costumes(id) ON DELETE RESTRICT,
  caught       BOOLEAN NOT NULL DEFAULT false,
  caught_shiny BOOLEAN NOT NULL DEFAULT false,
  UNIQUE (costume_id)
);

-- ! SCHEMA-06: block caught_shiny=true when the costume has no shiny variant.
-- ! Backend handlers must catch this RAISE and return 4xx, not 500.
CREATE OR REPLACE FUNCTION enforce_costume_shiny_capability()
RETURNS TRIGGER AS $$
BEGIN
  IF NEW.caught_shiny THEN
    IF NOT EXISTS (
      SELECT 1 FROM pokemon_costumes c
      WHERE c.id = NEW.costume_id AND c.can_be_shiny = true
    ) THEN
      RAISE EXCEPTION 'caught_shiny set on costume without can_be_shiny';
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER collection_costumes_shiny_check
  BEFORE INSERT OR UPDATE ON collection_costumes
  FOR EACH ROW EXECUTE FUNCTION enforce_costume_shiny_capability();

-- ---- Watchlist ----
CREATE TABLE watchlist (
  id                         SERIAL PRIMARY KEY,
  dex_number                 INTEGER NOT NULL REFERENCES pokemon(dex_number) ON DELETE CASCADE,
  form_id                    INTEGER REFERENCES pokemon_forms(id) ON DELETE RESTRICT,  -- ! SCHEMA-05: never silently drop form-scoped rules; a form delete surfaces as 23503 (409 in REST), resolved manually. seed_forms is UPSERT-only, so inert today.
  city_id                    INTEGER REFERENCES cities(id) ON DELETE CASCADE,  -- * NULL = city-agnostic
  label                      TEXT NOT NULL,
  channel_types              channel_type[] NOT NULL DEFAULT '{general}',
  min_iv_pct                 NUMERIC(5,2),
  exact_atk                  SMALLINT,
  exact_def                  SMALLINT,
  exact_sta                  SMALLINT,
  min_cp                     INTEGER,
  min_level                  SMALLINT,
  want_shiny_only            BOOLEAN NOT NULL DEFAULT false,
  want_shadow_only           BOOLEAN NOT NULL DEFAULT false,
  want_hundo_only            BOOLEAN NOT NULL DEFAULT false,
  want_nundo_only            BOOLEAN NOT NULL DEFAULT false,
  want_xxs_only              BOOLEAN NOT NULL DEFAULT false,
  want_xxl_only              BOOLEAN NOT NULL DEFAULT false,
  max_pvp_great_rank         SMALLINT,
  max_pvp_ultra_rank         SMALLINT,
  max_pvp_master_rank        SMALLINT,
  fallback_notify_on_unknown BOOLEAN NOT NULL DEFAULT false,
  pushover_priority          SMALLINT NOT NULL DEFAULT 0,
  enabled                    BOOLEAN NOT NULL DEFAULT true,
  created_at                 TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CHECK (min_iv_pct          IS NULL OR (min_iv_pct >= 0 AND min_iv_pct <= 100)),
  CHECK (max_pvp_great_rank  IS NULL OR max_pvp_great_rank  >= 1),
  CHECK (max_pvp_ultra_rank  IS NULL OR max_pvp_ultra_rank  >= 1),
  CHECK (max_pvp_master_rank IS NULL OR max_pvp_master_rank >= 1),
  CHECK (cardinality(channel_types) >= 1),                                   -- * SCHEMA-08: reject silently-inert empty-array rules
  CHECK (exact_atk IS NULL OR exact_atk BETWEEN 0 AND 15),                   -- * SCHEMA-09
  CHECK (exact_def IS NULL OR exact_def BETWEEN 0 AND 15),                   -- * SCHEMA-09
  CHECK (exact_sta IS NULL OR exact_sta BETWEEN 0 AND 15),                   -- * SCHEMA-09
  CHECK (min_cp    IS NULL OR min_cp > 0),                                   -- * SCHEMA-10
  CHECK (min_level IS NULL OR min_level BETWEEN 1 AND 50),                   -- * SCHEMA-10
  CHECK (pushover_priority IN (-2, 0, 1, 2))                                 -- * SCHEMA-10: Pushover -1 excluded per PRD lock
);

-- * SCHEMA-04: matcher runs per spawn; partial index keeps it O(log N).
CREATE INDEX watchlist_enabled_dex
  ON watchlist(dex_number) WHERE enabled = true;

-- ---- Spawn log ----
CREATE TABLE spawn_log (
  id                   BIGSERIAL PRIMARY KEY,
  dex_number           INTEGER NOT NULL,
  pokemon_name         TEXT NOT NULL,
  city_id              INTEGER REFERENCES cities(id) ON DELETE SET NULL,
  iv_pct               NUMERIC(5,2),
  iv_atk               SMALLINT,
  iv_def               SMALLINT,
  iv_sta               SMALLINT,
  cp                   INTEGER,
  level                SMALLINT,
  is_shiny             BOOLEAN NOT NULL DEFAULT false,
  is_shadow            BOOLEAN NOT NULL DEFAULT false,
  weather_boosted      BOOLEAN NOT NULL DEFAULT false,
  size_label           TEXT,
  pvp_great_rank       SMALLINT,
  pvp_ultra_rank       SMALLINT,
  pvp_master_rank      SMALLINT,
  despawn_time         TIMESTAMPTZ,
  discord_channel      TEXT,
  discord_message_url  TEXT,
  matched_watchlist_id INTEGER REFERENCES watchlist(id) ON DELETE SET NULL,
  notified             BOOLEAN NOT NULL DEFAULT false,
  received_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  -- * SCHEMA-11: reject a parser bug's out-of-range IV; NULL (IV-less spawn) allowed.
  CHECK (iv_pct IS NULL OR (iv_pct >= 0 AND iv_pct <= 100))
);

CREATE INDEX spawn_log_recent       ON spawn_log(received_at DESC);
CREATE INDEX spawn_log_city_recent  ON spawn_log(city_id, received_at DESC);
-- * SCHEMA-07: dedupe real Discord messages; partial so many URL-less (NULL) spawns coexist.
-- * Epic 4 (4-3) targets this with INSERT ... ON CONFLICT (discord_message_url) DO NOTHING.
CREATE UNIQUE INDEX spawn_log_discord_message_url
  ON spawn_log(discord_message_url) WHERE discord_message_url IS NOT NULL;
CREATE INDEX idx_collection_missing_shiny ON collection(dex_number) WHERE caught_shiny = false;
CREATE INDEX idx_collection_missing_hundo ON collection(dex_number) WHERE caught_hundo = false;
