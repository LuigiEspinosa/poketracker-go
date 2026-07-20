"""IV / CP / level / variant-flag extraction fixtures for bot/parser.py (story 2.2).

Offline and DB-free by construction, mirroring test_parser_pokemon.py: the
catalog is hand-built because parse_message is a pure function. Every fixture
routes through a resolved :gastly: species so extraction runs on the
known-species return - the only branch 02.2 populates.

Each fixture asserts every field it exercises (house style, Epic 1 review
finding). The nundo and independence fixtures are the PARSE-05 / PARSE-04 pins,
proven non-vacuous by the negative controls in the story Verification section.
"""

import logging

import pytest

from parser import parse_message

# Hand-built catalog standing in for SELECT name_lower, dex_number FROM pokemon.
POKEMON_MAP = {"gastly": 92, "dragonite": 149, "raichu": 26}

# A full spawn body in the community bot format, reused from 02.1's suite shape
# for the realistic full-body fixture (i).
GASTLY_SPAWN = (
    ":gastly: :shiny: Gastly :male: :cloudy_boosted: BOOSTED\n"
    ":Iv: 100.00 (15/15/15) | :Lv: 35 | :Cp: 1141\n"
    ":Ms: Astonish / Sludge Bomb\n"
    "Despawns 17分後 (6:12:51)\n"
    "Bogota, Colombia"
)


def warnings_in(caplog):
    """Records at WARNING or above. AC 8 requires extraction to be silent."""
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


# --- (a) hundo ---------------------------------------------------------


def test_a_hundo_iv_and_stats(caplog):
    spawn = parse_message(
        ":gastly: :Iv: 100.00 (15/15/15) | :Lv: 35 | :Cp: 1141", POKEMON_MAP
    )

    assert spawn.iv_pct == 100.0
    assert spawn.iv_atk == 15
    assert spawn.iv_def == 15
    assert spawn.iv_sta == 15
    assert spawn.cp == 1141
    assert spawn.level == 35
    assert warnings_in(caplog) == []


# --- (b) nundo (PARSE-05) ----------------------------------------------


def test_b_nundo_is_a_value_not_a_miss(caplog):
    # Zero IV is a legitimate value. A truthiness guard on the number would
    # swallow it back to None; guarding on the match object keeps it. The
    # explicit is-not-None assertions catch that bug directly.
    spawn = parse_message(":gastly: :Iv: 0.00 (0/0/0)", POKEMON_MAP)

    assert spawn.iv_pct == 0.0
    assert spawn.iv_pct is not None
    assert spawn.iv_atk == 0
    assert spawn.iv_def == 0
    assert spawn.iv_sta == 0
    assert spawn.iv_atk is not None
    assert spawn.iv_def is not None
    assert spawn.iv_sta is not None
    assert warnings_in(caplog) == []


# --- (c) no-IV / CP-only (PARSE-03) ------------------------------------


def test_c_missing_iv_line_leaves_iv_none_cp_populated(caplog):
    # A CP-only spawn parses fine: the four IV fields stay None, no exception,
    # and CP is independent of them.
    spawn = parse_message(":gastly: :Cp: 1141", POKEMON_MAP)

    assert spawn.iv_pct is None
    assert spawn.iv_atk is None
    assert spawn.iv_def is None
    assert spawn.iv_sta is None
    assert spawn.cp == 1141
    assert spawn.level is None
    assert warnings_in(caplog) == []


# --- (d) all three variant flags at once (PARSE-04) --------------------


def test_d_shiny_shadow_boosted_are_independent(caplog):
    # The failure mode this guards is an if/elif chain or an early return after
    # the first flag - all three must set from their own pass.
    spawn = parse_message(":gastly: :cloudy_boosted: :shiny: :shadow:", POKEMON_MAP)

    assert spawn.is_shiny is True
    assert spawn.is_shadow is True
    assert spawn.weather_boosted is True
    assert warnings_in(caplog) == []


# --- (e) BOOSTED text form (PARSE-10) ----------------------------------


def test_e_bare_boosted_word_flips_weather(caplog):
    # The only weather signal is the literal uppercase word BOOSTED, no
    # :*_boosted: shortcode present.
    spawn = parse_message(":gastly: :Cp: 1141 BOOSTED", POKEMON_MAP)

    assert spawn.weather_boosted is True
    assert warnings_in(caplog) == []


def test_e_lowercase_boosted_prose_does_not_flip_weather(caplog):
    # BOOSTED is upper-only on purpose: the word boosted in ordinary prose must
    # not misfire the flag (why _WEATHER_RE carries no IGNORECASE).
    spawn = parse_message(":gastly: :Cp: 1141 already boosted earlier", POKEMON_MAP)

    assert spawn.weather_boosted is False
    assert warnings_in(caplog) == []


# --- (f) size labels, lowercase output, None when absent (PARSE-14) ----


@pytest.mark.parametrize(
    "shortcode,expected",
    [
        (":XXS:", "xxs"),
        (":XS:", "xs"),
        (":XL:", "xl"),
        (":XXL:", "xxl"),
    ],
)
def test_f_size_label_is_lowercased(caplog, shortcode, expected):
    spawn = parse_message(f":gastly: {shortcode} :Cp: 1141", POKEMON_MAP)

    assert spawn.size_label == expected
    assert warnings_in(caplog) == []


def test_f_no_size_label_is_none_not_normal(caplog):
    # Missing size is None, never a normal sentinel (2.1 locked size_label
    # nullable and rejected the guide's pre-pivot normal default).
    spawn = parse_message(":gastly: :Cp: 1141", POKEMON_MAP)

    assert spawn.size_label is None
    assert warnings_in(caplog) == []


# --- (g) shiny + size combo (PARSE-14) ---------------------------------


def test_g_size_and_shiny_are_independent(caplog):
    spawn = parse_message(":gastly: :XXL: :shiny:", POKEMON_MAP)

    assert spawn.size_label == "xxl"
    assert spawn.is_shiny is True
    assert warnings_in(caplog) == []


# --- (h) case-insensitive extraction on a known species (AC 1) ---------


def test_h_drifted_case_markers_still_extract(caplog):
    # A known species carrying drifted upper-case markers resolves as a spawn
    # (2.1's marker probe is case-insensitive), so its IV/CP/level must extract
    # too - the asymmetry AC 1 closes.
    spawn = parse_message(
        ":gastly: :IV: 100.00 (15/15/15) | :CP: 1141 | :LV: 35", POKEMON_MAP
    )

    assert spawn.iv_pct == 100.0
    assert spawn.iv_atk == 15
    assert spawn.iv_def == 15
    assert spawn.iv_sta == 15
    assert spawn.cp == 1141
    assert spawn.level == 35
    assert warnings_in(caplog) == []


# --- (i) full realistic body + scope ceiling ---------------------------


def test_i_full_body_extracts_02_2_and_leaves_02_3_default(caplog):
    spawn = parse_message(GASTLY_SPAWN, POKEMON_MAP)

    # 02.2 fields populated.
    assert spawn.iv_pct == 100.0
    assert spawn.iv_atk == 15
    assert spawn.iv_def == 15
    assert spawn.iv_sta == 15
    assert spawn.cp == 1141
    assert spawn.level == 35
    assert spawn.is_shiny is True
    assert spawn.weather_boosted is True
    # GASTLY_SPAWN has no PvP line, so the three ranks stay None (02.3 populates
    # despawn_time off the Despawns line; that positive coverage lives in
    # test_parser_despawn.py, so it is not asserted here).
    assert spawn.pvp_great_rank is None
    assert spawn.pvp_ultra_rank is None
    assert spawn.pvp_master_rank is None
    # Extraction is silent (AC 8).
    assert warnings_in(caplog) == []


# --- (j) every weather shortcode (PARSE-10) ----------------------------


@pytest.mark.parametrize(
    "shortcode",
    [
        ":cloudy_boosted:",
        ":rainy_boosted:",
        ":sunny_boosted:",
        ":windy_boosted:",
        ":foggy_boosted:",
        ":snowy_boosted:",
    ],
)
def test_j_each_weather_shortcode_flips_boosted(caplog, shortcode):
    spawn = parse_message(f":gastly: {shortcode} :Cp: 1141", POKEMON_MAP)

    assert spawn.weather_boosted is True
    assert warnings_in(caplog) == []


# --- extra: default is_shadow when absent, and shadow alone -------------


def test_absent_variant_flags_stay_false(caplog):
    # A plain species with no variant markers keeps every flag False and size
    # None - the flags are not defaulted True by an over-eager pass.
    spawn = parse_message(":gastly: :Iv: 50.00 (10/10/10)", POKEMON_MAP)

    assert spawn.is_shiny is False
    assert spawn.is_shadow is False
    assert spawn.weather_boosted is False
    assert spawn.size_label is None
    assert warnings_in(caplog) == []


# --- extra (review): a matched-but-garbled IV percent does not crash ---


def test_malformed_iv_percent_yields_none_not_crash(caplog):
    # [\d.]+ can capture a multi-dot run that still satisfies the parens. The
    # conversion is guarded, so iv_pct is None and parse_message returns rather
    # than raising a ValueError on a spawn it otherwise recognised. The valid
    # digit stats still parse.
    spawn = parse_message(":gastly: :Iv: 1.2.3 (15/15/15)", POKEMON_MAP)

    assert spawn.iv_pct is None
    assert spawn.iv_atk == 15
    assert spawn.iv_def == 15
    assert spawn.iv_sta == 15
    assert warnings_in(caplog) == []


# --- extra (review): BOOSTED flips only as a standalone token ----------


def test_boosted_substring_does_not_flip_weather(caplog):
    # The bare-word weather arm is \b-anchored, so an uppercase token merely
    # containing BOOSTED does not misfire the flag.
    spawn = parse_message(":gastly: :Cp: 1141 UNBOOSTED", POKEMON_MAP)

    assert spawn.weather_boosted is False
    assert warnings_in(caplog) == []
