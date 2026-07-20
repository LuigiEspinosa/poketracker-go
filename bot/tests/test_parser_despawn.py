"""PvP rank + despawn-time / TZ fixtures for bot/parser.py (story 2.3).

Offline and DB-free by construction, mirroring test_parser_pokemon.py and
test_parser_iv.py: the catalog is hand-built because parse_message is pure.
Every despawn assertion pins received_at with a fixed tz-aware UTC datetime so
the rollover/clamp arithmetic is deterministic (2.1 made received_at injectable
for exactly this). Each fixture asserts every field it exercises (house style),
including the independence of the two unexercised leagues and the tz-awareness
of a populated despawn. The negative controls in the story Verification section
prove these assertions are non-vacuous.
"""

import logging
from datetime import datetime, timedelta, timezone

import pytest

from parser import UNKNOWN_POKEMON_NAME, parse_message

# Hand-built catalog standing in for SELECT name_lower, dex_number FROM pokemon.
POKEMON_MAP = {"gastly": 92, "dragonite": 149, "raichu": 26}

# Pinned so the minutes/rollover/clamp fixtures assert an exact instant.
RECEIVED_AT = datetime(2026, 7, 20, 6, 12, 51, tzinfo=timezone.utc)
# A late-evening pin so the absolute-form fixture actually crosses midnight.
RECEIVED_AT_LATE = datetime(2026, 7, 20, 23, 55, 0, tzinfo=timezone.utc)

# GASTLY_SPAWN reused from 02.1/02.2 shape, with a :gl: line added, for the
# realistic full-body fixture (o).
GASTLY_SPAWN_WITH_PVP = (
    ":gastly: :shiny: Gastly :male: :cloudy_boosted: BOOSTED\n"
    ":Iv: 100.00 (15/15/15) | :Lv: 35 | :Cp: 1141\n"
    ":gl: 1 (CP 1500)\n"
    ":Ms: Astonish / Sludge Bomb\n"
    "Despawns 17分後 (6:12:51)\n"
    "Bogota, Colombia"
)


def warnings_in(caplog):
    """Records at WARNING or above. AC 8 requires 02.3 extraction to be silent."""
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


# --- (a) single PvP rank -----------------------------------------------


def test_a_gl_rank_extracts_and_other_leagues_stay_none(caplog):
    spawn = parse_message(":gastly: :gl: 1", POKEMON_MAP, received_at=RECEIVED_AT)

    assert spawn.pvp_great_rank == 1
    assert spawn.pvp_ultra_rank is None
    assert spawn.pvp_master_rank is None
    assert warnings_in(caplog) == []


# --- (b) trailing parenthetical does not break the digit group (PARSE-15) ---


def test_b_parenthetical_after_rank_does_not_leak():
    spawn = parse_message(":gastly: :gl: 1 (CP 1500)", POKEMON_MAP, received_at=RECEIVED_AT)

    assert spawn.pvp_great_rank == 1


# --- (c) range gate: zero and out-of-range are absent (PARSE-09) --------


@pytest.mark.parametrize(
    "rank_text, expected",
    [
        ("0", None),  # zero is illegal-but-possible; treated as absent
        ("4097", None),  # above the ceiling -> drift, None
        ("4096", 4096),  # boundary kept
    ],
)
def test_c_pvp_rank_range_gate(rank_text, expected):
    spawn = parse_message(
        f":gastly: :gl: {rank_text}", POKEMON_MAP, received_at=RECEIVED_AT
    )

    assert spawn.pvp_great_rank == expected


# --- (d) minutes form wins, exact instant ------------------------------


def test_d_minutes_form_computes_despawn():
    spawn = parse_message(
        ":gastly:\nDespawns 17分後 (6:12:51)", POKEMON_MAP, received_at=RECEIVED_AT
    )

    assert spawn.despawn_time == RECEIVED_AT + timedelta(minutes=17)


# --- (e) full-width digits normalise via NFKC (PARSE-06) ----------------


def test_e_fullwidth_minutes_normalise():
    spawn = parse_message(
        ":gastly:\nDespawns １７分後", POKEMON_MAP, received_at=RECEIVED_AT
    )

    assert spawn.despawn_time == RECEIVED_AT + timedelta(minutes=17)


# --- (f) already-passed 0分後 clamps to received_at (PARSE-07) -----------


def test_f_zero_minutes_clamps_to_received_at():
    spawn = parse_message(
        ":gastly:\nDespawns 0分後 (00:00:00)", POKEMON_MAP, received_at=RECEIVED_AT
    )

    assert spawn.despawn_time is not None
    assert spawn.despawn_time == RECEIVED_AT


# --- (g) absolute form rolls across midnight (PARSE-08) -----------------


def test_g_absolute_form_midnight_rollover():
    # No 分 token, so the absolute HH:MM:SS fallback is used. 00:14 is before the
    # 23:55 received_at, so it must roll to the next day.
    spawn = parse_message(
        ":gastly:\nDespawns (00:14:00)", POKEMON_MAP, received_at=RECEIVED_AT_LATE
    )

    assert spawn.despawn_time == datetime(2026, 7, 21, 0, 14, 0, tzinfo=timezone.utc)
    assert spawn.despawn_time.day == 21  # the day advanced, not just the time


# --- (h) no despawn line -> None (PARSE-16) ----------------------------


def test_h_no_despawn_line_is_none():
    spawn = parse_message(":gastly: Gastly", POKEMON_MAP, received_at=RECEIVED_AT)

    assert spawn is not None
    assert spawn.despawn_time is None


# --- (i) leagues are independent ---------------------------------------


@pytest.mark.parametrize(
    "marker, field",
    [
        ("gl", "pvp_great_rank"),
        ("ul", "pvp_ultra_rank"),
        ("ml", "pvp_master_rank"),
    ],
)
def test_i_leagues_are_independent(marker, field):
    spawn = parse_message(f":gastly: :{marker}: 2", POKEMON_MAP, received_at=RECEIVED_AT)

    all_fields = {"pvp_great_rank", "pvp_ultra_rank", "pvp_master_rank"}
    assert getattr(spawn, field) == 2
    for other in all_fields - {field}:
        assert getattr(spawn, other) is None


# --- (j) case-insensitive PvP marker (AC 1) ----------------------------


def test_j_case_insensitive_pvp_marker():
    spawn = parse_message(":gastly: :GL: 1", POKEMON_MAP, received_at=RECEIVED_AT)

    assert spawn.pvp_great_rank == 1


# --- (k) populated despawn is tz-aware UTC ------------------------------


def test_k_despawn_is_timezone_aware_utc():
    spawn = parse_message(
        ":gastly:\nDespawns 17分後 (6:12:51)", POKEMON_MAP, received_at=RECEIVED_AT
    )

    assert spawn.despawn_time.tzinfo is not None
    assert spawn.despawn_time.utcoffset() == timedelta(0)


# --- (l) garbled absolute wall-clock does not crash --------------------


def test_l_garbled_hms_yields_none_without_raising():
    # 25:00:00 is out of range; range-guard before .replace means None, never a
    # ValueError propagating out of parse_message (2.2's _safe_float precedent).
    spawn = parse_message(
        ":gastly:\nDespawns (25:00:00)", POKEMON_MAP, received_at=RECEIVED_AT
    )

    assert spawn is not None  # the message still parses as a spawn
    assert spawn.despawn_time is None


# --- (m) despawn regex does not false-positive on parentheticals (AC 4) --


def test_m_parentheticals_are_not_despawns():
    # (15/15/15) and (CP 1500) are parentheticals, not despawns; with no
    # Despawns line the despawn stays None.
    spawn = parse_message(
        ":gastly: :Iv: 100.00 (15/15/15)\n:Cp: 1141\n:gl: 1 (CP 1500)",
        POKEMON_MAP,
        received_at=RECEIVED_AT,
    )

    assert spawn.despawn_time is None


# --- (n) branch scoping: unknown path extracts nothing (AC 6) -----------


def test_n_unknown_path_extracts_no_pvp_or_despawn():
    # Unknown species (kecleon absent) but structured via :Cp:, so it takes the
    # <unknown> return. That return must keep pvp/despawn at their defaults - the
    # live pin that extraction is wired into the resolved branch alone.
    spawn = parse_message(
        ":kecleon: :Cp: 1500 :gl: 1\nDespawns 17分後 (6:12:51)",
        POKEMON_MAP,
        received_at=RECEIVED_AT,
    )

    assert spawn.dex_number is None
    assert spawn.pokemon_name == UNKNOWN_POKEMON_NAME
    assert spawn.pvp_great_rank is None
    assert spawn.despawn_time is None


# --- (o) full realistic body: 02.3 fields + 02.2 undisturbed by NFKC ----


def test_o_full_body_extracts_pvp_despawn_and_keeps_02_2(caplog):
    spawn = parse_message(
        GASTLY_SPAWN_WITH_PVP, POKEMON_MAP, received_at=RECEIVED_AT
    )

    # 02.3 fields.
    assert spawn.pvp_great_rank == 1
    assert spawn.pvp_ultra_rank is None
    assert spawn.pvp_master_rank is None
    assert spawn.despawn_time == RECEIVED_AT + timedelta(minutes=17)
    # 02.2 fields still populated - NFKC did not disturb _extract_stats.
    assert spawn.iv_pct == 100.0
    assert spawn.cp == 1141
    assert spawn.is_shiny is True
    assert spawn.weather_boosted is True
    # Extraction is silent (AC 8).
    assert warnings_in(caplog) == []


# --- (p) code-review regression: absurd minutes value does not crash --------


def test_p_overflowing_minutes_yields_none_without_raising():
    # A garbled upstream minutes count overflows timedelta; it must be swallowed
    # to None, never raise OverflowError out of parse_message (the never-crash
    # posture the range guards uphold everywhere else). Code review 2026-07-20.
    spawn = parse_message(
        ":gastly:\nDespawns 999999999999999分後", POKEMON_MAP, received_at=RECEIVED_AT
    )

    assert spawn is not None  # the message still parses as a spawn
    assert spawn.despawn_time is None


# --- (q) code-review regression: sub-second received_at no false rollover ----


def test_q_absolute_form_same_second_does_not_roll_a_day():
    # Absolute HH:MM:SS matching received_at's wall-clock second, with a
    # sub-second received_at (as datetime.now(utc) always carries). The despawn
    # must land on the same day, not roll ~24h forward off the truncated
    # microseconds. Code review 2026-07-20.
    received_at = datetime(2026, 7, 20, 6, 12, 51, 500000, tzinfo=timezone.utc)
    spawn = parse_message(
        ":gastly:\nDespawns (06:12:51)", POKEMON_MAP, received_at=received_at
    )

    assert spawn.despawn_time == datetime(2026, 7, 20, 6, 12, 51, tzinfo=timezone.utc)
    assert spawn.despawn_time.day == 20  # same day, not rolled forward
