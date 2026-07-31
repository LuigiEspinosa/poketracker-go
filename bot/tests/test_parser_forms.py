"""Form + costume shortcode fixtures for bot/parser.py (story 2.4).

Offline and DB-free by construction: parse_message is a pure function, so the
catalog, form and costume maps here are hand-built rather than read from
Postgres (house style, carried from 2.1/2.2/2.3).

This suite pins the only species-resolution behaviour change since 2.1: a
form/costume-qualified shortcode over a known base species now resolves to that
base (dex preserved) with a visible drift log, instead of dying as <unknown>.
"""

import logging
from dataclasses import FrozenInstanceError, fields
from datetime import datetime, timedelta, timezone

import pytest

from parser import UNKNOWN_POKEMON_NAME, ParsedSpawn, parse_message

# Hand-built base catalog. pokemon_map holds base species only - 1.1's seed
# applied a base-species filter, so a form token can only ever reach a species
# through the fall-through this story adds, never via a raichu-alola row.
POKEMON_MAP = {"gastly": 92, "raichu": 26, "pikachu": 25, "tauros": 128}

MESSAGE_URL = "https://discord.com/channels/111/222/333"

# The full community-bot spawn body (see the message format reference in project
# CLAUDE.md). It carries :cloudy_boosted:, whose stripped prefix cloudy matches
# nothing - the anti-noise pin below leans on that.
GASTLY_SPAWN = (
    ":gastly: :shiny: Gastly :male: :cloudy_boosted: BOOSTED\n"
    ":Iv: 100.00 (15/15/15) | :Lv: 35 | :Cp: 1141\n"
    ":Ms: Astonish / Sludge Bomb\n"
    "Despawns 17分後 (6:12:51)\n"
    "Bogota, Colombia"
)


def warnings_in(caplog):
    """Records at WARNING or above. A fall-through is drift, not a warning."""
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


def infos_in(caplog):
    """INFO records - the two new 02.4 events live here. The three existing
    suites filter to >= WARNING, so adding INFO breaks nothing there."""
    return [r for r in caplog.records if r.levelno == logging.INFO]


def events_in(caplog, name):
    """Records tagged with a given structured event_name, asserted structurally
    (record.event_name) rather than by substring-matching the message text."""
    return [r for r in caplog.records if getattr(r, "event_name", None) == name]


# --- (a) base species, no form token -----------------------------------


def test_a_base_species_no_form_token(caplog):
    caplog.set_level(logging.INFO)
    spawn = parse_message(":raichu: :Iv: 100.00 (15/15/15)", POKEMON_MAP)

    assert spawn.dex_number == 26
    assert spawn.form_id is None
    assert spawn.costume_id is None
    # A directly-resolved base species neither strips nor logs.
    assert infos_in(caplog) == []
    assert warnings_in(caplog) == []


# --- (b) form map hit --------------------------------------------------


def test_b_form_map_hit_populates_form_id(caplog):
    caplog.set_level(logging.INFO)
    form_map = {"raichu_alolan": 7}
    spawn = parse_message(
        ":raichu_alolan: :Iv: 100.00 (15/15/15)", POKEMON_MAP, form_map=form_map
    )

    assert spawn.form_id == 7
    assert spawn.dex_number == 26
    assert spawn.pokemon_name == "raichu"
    assert spawn.costume_id is None
    # A token the map resolved is CATALOGUED, not drift. The species still
    # reached raichu by stripping (pokemon_map is base-species-only, so it always
    # does), but there is nothing for the operator to act on - so no drift line.
    # Without this the signal is 100% noise the moment Epic 4 supplies the maps
    # (review 2026-07-31).
    assert events_in(caplog, "variant_shortcode_fell_through") == []


# --- (c) costume map hit -----------------------------------------------


def test_c_costume_map_hit_logs_costume_seen(caplog):
    caplog.set_level(logging.INFO)
    costume_map = {"pikachu_party_hat": 3}
    spawn = parse_message(
        ":pikachu_party_hat: :Iv: 100.00 (15/15/15)",
        POKEMON_MAP,
        costume_map=costume_map,
        discord_message_url=MESSAGE_URL,
    )

    assert spawn.costume_id == 3
    assert spawn.dex_number == 25
    assert spawn.form_id is None

    records = events_in(caplog, "costume_spawn_seen")
    assert len(records) == 1
    assert records[0].costume_id == 3
    assert records[0].costume_shortcode == "pikachu_party_hat"
    assert records[0].pokemon_name == "pikachu"  # AC 6 mandates this key
    assert records[0].discord_message_url == MESSAGE_URL
    # Catalogued costume token: no drift line, same rule as fixture (b).
    assert events_in(caplog, "variant_shortcode_fell_through") == []


# --- (d) fall-through, no maps supplied --------------------------------


def test_d_fallthrough_no_maps(caplog):
    caplog.set_level(logging.INFO)
    spawn = parse_message(
        ":raichu_alolan: :Iv: 100.00 (15/15/15)",
        POKEMON_MAP,
        discord_message_url=MESSAGE_URL,
    )

    assert spawn.dex_number == 26
    assert spawn.pokemon_name == "raichu"
    assert spawn.form_id is None

    records = events_in(caplog, "variant_shortcode_fell_through")
    assert len(records) == 1
    assert records[0].suffix == "alolan"
    assert records[0].shortcode == "raichu_alolan"
    assert records[0].pokemon_name == "raichu"
    # AC 11 requires BOTH events to carry discord_message_url. Asserted here
    # because the costume event was the only one pinning it (review 2026-07-31).
    assert records[0].discord_message_url == MESSAGE_URL
    # It did NOT take the <unknown> path - a fall-through is silent of warnings.
    assert warnings_in(caplog) == []


# --- (e) fall-through, multi-segment suffix, no maps -------------------


def test_e_fallthrough_multisegment_suffix_no_maps(caplog):
    caplog.set_level(logging.INFO)
    spawn = parse_message(":pikachu_party_hat: :Iv: 100.00 (15/15/15)", POKEMON_MAP)

    assert spawn.dex_number == 25
    assert spawn.costume_id is None

    records = events_in(caplog, "variant_shortcode_fell_through")
    assert len(records) == 1
    assert records[0].suffix == "party_hat"

    # With no costume_map, costume_id is None by dataclass default whatever the
    # parser does - that assertion alone is vacuous. Re-run against a map that
    # EXISTS but misses, so None proves the lookup ran (review 2026-07-31).
    missing = parse_message(
        ":pikachu_party_hat: :Iv: 100.00 (15/15/15)",
        POKEMON_MAP,
        costume_map={"pikachu_witch_hat": 5},
    )
    assert missing.costume_id is None
    assert missing.dex_number == 25


# --- (f) multi-segment strip -------------------------------------------


def test_f_multi_segment_strip_loops_more_than_once(caplog):
    caplog.set_level(logging.INFO)
    # tauros_paldea_aqua -> tauros_paldea (miss) -> tauros (hit): the loop must
    # strip more than one segment to reach the base.
    spawn = parse_message(":tauros_paldea_aqua: :Iv: 100.00 (15/15/15)", POKEMON_MAP)

    assert spawn.dex_number == 128

    records = events_in(caplog, "variant_shortcode_fell_through")
    assert len(records) == 1
    assert records[0].suffix == "paldea_aqua"


# --- (g) base + form token are one species -----------------------------


def test_g_base_and_form_token_are_one_species(caplog):
    caplog.set_level(logging.INFO)
    form_map = {"raichu_alolan": 7}
    spawn = parse_message(
        ":raichu: :raichu_alolan: :Iv: 100.00 (15/15/15)", POKEMON_MAP, form_map=form_map
    )

    # Not a false ambiguity: two tokens sharing dex 26 are one species.
    assert spawn is not None
    assert spawn.dex_number == 26
    assert spawn.pokemon_name == "raichu"
    assert spawn.form_id == 7

    # Reverse token order yields the identical pokemon_name - the strip stores
    # the base catalog key, not the raw token, so first-appearance order cannot
    # make the name order-dependent (the 2.1-review item assigned to 3-4).
    reversed_spawn = parse_message(
        ":raichu_alolan: :raichu: :Iv: 100.00 (15/15/15)", POKEMON_MAP, form_map=form_map
    )
    assert reversed_spawn.pokemon_name == spawn.pokemon_name
    assert reversed_spawn.dex_number == 26
    # form_id must be order-independent too - without this an order-dependent
    # lookup would pass the order-independence test (review 2026-07-31).
    assert reversed_spawn.form_id == 7


# --- (h) marker tokens stay silent -------------------------------------


def test_h_marker_tokens_stay_silent(caplog):
    caplog.set_level(logging.INFO)
    # GASTLY_SPAWN carries :cloudy_boosted:, which strips to cloudy and matches
    # nothing. If the drift log fired on strip attempt, every real body would log
    # a line and the signal would be worthless (AC 5, NEGCTRL-4).
    spawn = parse_message(GASTLY_SPAWN, POKEMON_MAP)

    assert spawn.dex_number == 92
    assert spawn.form_id is None
    assert spawn.costume_id is None
    assert infos_in(caplog) == []


# --- (i) branch scoping - unknown path extracts nothing ----------------


def test_i_unknown_path_extracts_no_variant_ids(caplog):
    caplog.set_level(logging.INFO)
    # kecleon is absent from POKEMON_MAP, so the token cannot fall through and the
    # :Cp: marker routes it to <unknown>. The form-map hit must NOT be read on
    # that branch - _extract_variant_ids runs inside the resolved return alone.
    form_map = {"kecleon_alolan": 9}
    spawn = parse_message(
        ":kecleon_alolan: :Cp: 1500", POKEMON_MAP, form_map=form_map, discord_message_url=MESSAGE_URL
    )

    assert spawn.pokemon_name == UNKNOWN_POKEMON_NAME
    assert spawn.dex_number is None
    assert spawn.form_id is None
    assert spawn.costume_id is None
    assert infos_in(caplog) == []
    # The existing unrecognised-species warning still fires.
    assert len(events_in(caplog, "unrecognised_pokemon_shortcode")) == 1


# --- (j) prefix-qualified token does not fall through ------------------


def test_j_prefix_qualified_token_does_not_fall_through(caplog):
    caplog.set_level(logging.INFO)
    # Stripping is right-to-left only: mega_gengar -> mega (miss), never the
    # trailing gengar. mega/gender variants are out of scope (PRD s4).
    pokemon_map = {"gengar": 94}
    spawn = parse_message(":mega_gengar: :Cp: 1500", pokemon_map)

    assert spawn.pokemon_name == UNKNOWN_POKEMON_NAME
    assert spawn.dex_number is None


# --- (k) form map miss with a base hit ---------------------------------


def test_k_form_map_miss_still_falls_through(caplog):
    caplog.set_level(logging.INFO)
    # The map exists but does not know this suffix: form_id stays None and the
    # species still falls through to the base.
    form_map = {"raichu_galarian": 8}
    spawn = parse_message(
        ":raichu_alolan: :Iv: 100.00 (15/15/15)", POKEMON_MAP, form_map=form_map
    )

    assert spawn.form_id is None
    assert spawn.dex_number == 26
    assert len(events_in(caplog, "variant_shortcode_fell_through")) == 1


# --- (l) both ids on one spawn - independent passes --------------------


def test_l_both_ids_independent_passes(caplog):
    caplog.set_level(logging.INFO)
    form_map = {"raichu_alolan": 7}
    costume_map = {"raichu_party_hat": 4}
    spawn = parse_message(
        ":raichu_alolan: :raichu_party_hat: :Iv: 100.00 (15/15/15)",
        POKEMON_MAP,
        form_map=form_map,
        costume_map=costume_map,
    )

    # Independent passes: both ids resolve on one body, one species (dex 26).
    assert spawn.form_id == 7
    assert spawn.costume_id == 4
    assert spawn.dex_number == 26


# --- (m) deliberately-colliding map (closes the 2.1-review deferral) ----


def test_m_colliding_marker_prefix_drops_message_as_ambiguous(caplog):
    # Documented hazard (deferred-work, story 2.4): a catalog name colliding with
    # a marker prefix - here cloudy, the prefix of :cloudy_boosted: - resolves as
    # a SECOND species, so suffix-stripping widens the marker/catalog collision
    # surface 2.1's review flagged and the message is dropped as ambiguous. The
    # drop is not silent - it carries a multiple_pokemon_shortcodes warning,
    # asserted below - but it IS invisible to the operator, who gets no
    # notification for a spawn that did occur. No marker deny-list is added in
    # this story; it belongs with the 02.5 embed/fixture work where real message
    # samples exist to size one against.
    pokemon_map = {"gastly": 92, "cloudy": 999}
    spawn = parse_message(
        ":gastly: :cloudy_boosted: :Iv: 100.00 (15/15/15)", pokemon_map
    )

    assert spawn is None
    assert len(events_in(caplog, "multiple_pokemon_shortcodes")) == 1


# --- (n) contract defaults + still frozen ------------------------------


def test_n_contract_defaults_and_frozen():
    spawn = ParsedSpawn(
        pokemon_name="raichu", dex_number=26, received_at=datetime.now(timezone.utc)
    )

    assert spawn.form_id is None
    assert spawn.costume_id is None
    with pytest.raises(FrozenInstanceError):
        spawn.form_id = 5

    # AC 1 states the contract goes 20 -> 22 fields, and both module docstrings
    # hardcode that count. Nothing kept it true until now: the 20-field claim
    # survived this story's own +2 until a human noticed (review 2026-07-31).
    assert len(fields(ParsedSpawn)) == 22


# --- (o) 02.2/02.3 extraction untouched on a form spawn ----------------


def test_o_extraction_untouched_on_form_spawn():
    # A form-qualified species token must not disturb any 02.2/02.3 extraction.
    pinned = datetime(2026, 7, 16, 12, 30, 45, tzinfo=timezone.utc)
    body = (
        ":raichu_alolan: :shiny: Raichu :male: :cloudy_boosted: BOOSTED\n"
        ":Iv: 100.00 (15/15/15) | :Lv: 35 | :Cp: 1141\n"
        ":Ms: Astonish / Sludge Bomb\n"
        "Despawns 17分後 (6:12:51)\n"
        "Bogota, Colombia"
    )
    spawn = parse_message(body, POKEMON_MAP, received_at=pinned)

    assert spawn.dex_number == 26
    assert spawn.pokemon_name == "raichu"
    assert spawn.iv_pct == 100.0
    assert spawn.cp == 1141
    assert spawn.is_shiny is True
    assert spawn.weather_boosted is True
    assert spawn.despawn_time == pinned + timedelta(minutes=17)


# --- (p) empty maps are not a fault ------------------------------------


def test_p_empty_maps_are_not_a_fault():
    # An empty form/costume map is the normal v1 state; it must never trip the
    # pokemon_map-only empty-catalog guard (AC 2).
    spawn = parse_message(GASTLY_SPAWN, POKEMON_MAP, form_map={}, costume_map={})

    assert spawn is not None
    assert spawn.dex_number == 92


# --- fixtures added by code review 2026-07-31 --------------------------


def test_q_full_token_lookup_precedes_suffix_strip():
    # Dev Notes 5 calls this ordering correctness rather than style, but nothing
    # tested it: NEGCTRL-5 named test_underscore_token_resolves_hyphenated_
    # catalog_key, which cannot discriminate - mr_mime strips only to mr, absent
    # from HYPHEN_MAP, so both orderings return 122 and the test stays green.
    #
    # This map does discriminate. :mr_mime: must take the underscore->hyphen
    # retry to mr-mime (122) BEFORE the strip loop ever runs; a strip-first
    # resolver would find the prefix mr (999) instead.
    pokemon_map = {"mr-mime": 122, "mr": 999}
    spawn = parse_message(":mr_mime: :Iv: 100.00 (15/15/15)", pokemon_map)

    assert spawn.dex_number == 122
    assert spawn.pokemon_name == "mr-mime"


def test_r_repeated_variant_token_logs_one_drift_record(caplog):
    caplog.set_level(logging.INFO)
    # resolved is collapsed by dex; fell_through was not, so a repeated variant
    # token emitted one identical INFO line per occurrence. Community bodies do
    # repeat the species emoji (2.1's test_repeated_shortcode_is_one_species
    # pins the shape). One species, one drift line (review 2026-07-31).
    spawn = parse_message(
        ":raichu_alolan: Raichu :raichu_alolan: :Iv: 100.00 (15/15/15)", POKEMON_MAP
    )

    assert spawn.dex_number == 26
    assert len(events_in(caplog, "variant_shortcode_fell_through")) == 1

    # Two DIFFERENT suffixes over one species stay two records - distinct drift
    # signals, so the dedupe is keyed by (dex_number, shortcode), not by dex.
    caplog.clear()
    parse_message(":raichu_alolan: :raichu_galarian: :Iv: 100.00 (15/15/15)", POKEMON_MAP)
    assert len(events_in(caplog, "variant_shortcode_fell_through")) == 2


def test_s_costume_shortcode_names_the_costume_that_won(caplog):
    caplog.set_level(logging.INFO)
    # The id was selected by VALUE (map.get) while the log re-derived the token
    # by MEMBERSHIP (token in map), so a None-valued entry desynced them: the
    # record named raichu_alolan while carrying id 4 from raichu_galarian. The
    # costume log is the operator's only v1 record of a costumed spawn, so it
    # must name the right one. _extract_variant_ids now returns the token it
    # chose (review 2026-07-31).
    costume_map = {"raichu_alolan": None, "raichu_galarian": 4}
    spawn = parse_message(
        ":raichu_alolan: :raichu_galarian: :Iv: 100.00 (15/15/15)",
        POKEMON_MAP,
        costume_map=costume_map,
    )

    assert spawn.costume_id == 4
    records = events_in(caplog, "costume_spawn_seen")
    assert len(records) == 1
    assert records[0].costume_id == 4
    assert records[0].costume_shortcode == "raichu_galarian"


def test_t_absurdly_segmented_token_is_bounded():
    # The strip loop rebuilds an O(n) join per iteration, so an absurdly
    # segmented token was quadratic on the single-threaded asyncio event loop
    # (measured 95 ms at 4000 segments). Tokens longer than the cap cannot match
    # the catalog anyway, so they resolve to <unknown> rather than being walked
    # (review 2026-07-31).
    token = "_".join(["ab"] * 400)
    spawn = parse_message(f":{token}: :Cp: 1500", POKEMON_MAP)

    assert spawn.pokemon_name == UNKNOWN_POKEMON_NAME
    assert spawn.dex_number is None

    # The cap must not reject anything real: the longest token the catalog could
    # match is a 2-segment hyphenated slug plus a 2-segment suffix.
    long_but_real = parse_message(":mr_mime_party_hat: :Cp: 1500", {"mr-mime": 122})
    assert long_but_real.dex_number == 122
