-- ---- Seeded tables ----

CREATE TABLE pokemon (
  dex_number           INTEGER PRIMARY KEY,
  name                 TEXT NOT NULL,
  type_1               TEXT NOT NULL,
  type_2               TEXT,
  generation           SMALLINT NOT NULL,
  sprite_url           TEXT NOT NULL,
  shiny_sprite_url     TEXT,
  available_in_go      BOOLEAN NOT NULL DEFAULT false,
  can_be_shiny         BOOLEAN NOT NULL DEFAULT false,
  can_be_shadow        BOOLEAN NOT NULL DEFAULT false,
  can_be_lucky         BOOLEAN NOT NULL DEFAULT false,
  has_xxs_size         BOOLEAN NOT NULL DEFAULT false,
  has_xxl_size         BOOLEAN NOT NULL DEFAULT false,
  pvp_great_relevant   BOOLEAN NOT NULL DEFAULT false,
  pvp_ultra_relevant   BOOLEAN NOT NULL DEFAULT false,
  pvp_master_relevant  BOOLEAN NOT NULL DEFAULT false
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
  UNIQUE (dex_number, form_name)
);

CREATE TABLE pokemon_costumes (
  id               SERIAL PRIMARY KEY,
  dex_number       INTEGER NOT NULL REFERENCES pokemon(dex_number) ON DELETE RESTRICT,
  costume_name     TEXT NOT NULL,
  costume_label    TEXT NOT NULL,
  event_name       TEXT,
  sprite_url       TEXT,
  shiny_sprite_url TEXT,
  can_be_shiny     BOOLEAN NOT NULL DEFAULT false,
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

-- ! SCHEMA-01: treat NULL form_id as the base-form sentinel so UNIQUE works.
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
-- * Trigger, not CHECK, because CHECK cannot reference another table.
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

CREATE TABLE watchlist (
  id                         SERIAL PRIMARY KEY,
  dex_number                 INTEGER NOT NULL REFERENCES pokemon(dex_number) ON DELETE CASCADE,
  form_id                    INTEGER REFERENCES pokemon_forms(id) ON DELETE CASCADE,
  label                      TEXT,
  min_iv_pct                 SMALLINT,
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
  CHECK (min_iv_pct          IS NULL OR (min_iv_pct BETWEEN 0 AND 100)),
  CHECK (max_pvp_great_rank  IS NULL OR max_pvp_great_rank  >= 1),
  CHECK (max_pvp_ultra_rank  IS NULL OR max_pvp_ultra_rank  >= 1),
  CHECK (max_pvp_master_rank IS NULL OR max_pvp_master_rank >= 1)
);

-- * SCHEMA-04: matcher runs per spawn; partial index keeps it O(log N).
CREATE INDEX watchlist_enabled_dex
  ON watchlist(dex_number) WHERE enabled = true;

CREATE TABLE spawn_log (
  id                   BIGSERIAL PRIMARY KEY,
  encounter_id         TEXT NOT NULL UNIQUE,
  dex_number           INTEGER NOT NULL,
  form_id              INTEGER,
  latitude             DOUBLE PRECISION NOT NULL,
  longitude            DOUBLE PRECISION NOT NULL,
  iv_atk               SMALLINT,
  iv_def               SMALLINT,
  iv_sta               SMALLINT,
  iv_pct               NUMERIC(5,2),
  cp                   INTEGER,
  level                SMALLINT,
  size                 SMALLINT,
  pvp_great_rank       SMALLINT,
  pvp_ultra_rank       SMALLINT,
  pvp_master_rank      SMALLINT,
  is_shiny             BOOLEAN NOT NULL DEFAULT false,
  is_shadow            BOOLEAN NOT NULL DEFAULT false,
  weather_boosted      BOOLEAN NOT NULL DEFAULT false,
  despawn_time         TIMESTAMPTZ,
  matched_watchlist_id INTEGER REFERENCES watchlist(id) ON DELETE SET NULL,
  notified             BOOLEAN NOT NULL DEFAULT false,
  received_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX spawn_log_recent
  ON spawn_log(received_at DESC);
CREATE INDEX idx_collection_missing_shiny
  ON collection(dex_number) WHERE caught_shiny = false;
CREATE INDEX idx_collection_missing_hundo
  ON collection(dex_number) WHERE caught_hundo = false;
  