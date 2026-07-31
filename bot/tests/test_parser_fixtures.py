"""Fixture-corpus sweep for bot/parser.py (story 2.5, FR-BOT-02).

The corpus under tests/fixtures/ is the evidence for FR-BOT-02: one documented
message shape per .txt file, swept here against a hand-written expectation
table. When the community bot changes its format, a fixture reddens instead of
the operator noticing three quiet days.

Honesty note carried from the story: **zero real messages have ever been
captured**. Every body here is authored from the documented format reference in
the project CLAUDE.md and the epic's own examples. That is why this story adds
no marker deny-list and does not touch _WEATHER_RE - sizing either against
invented data would bake guesses into the tokenizer that real traffic then
contradicts (deferred-work, 02.5).

The corpus proves the parse, not the notification: produce no Pushover is
structural in v1 rather than asserted here - there is no notifier module yet,
and a None return is the drop at dispatch step 5 (channels.md). Claiming
notification coverage from these files would be claiming a test that does not
exist.
"""

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from parser import parse_message

# One shared catalog for the whole sweep, deliberately tiny - the corpus sticks
# to four species so a single hand-built map serves every file, mirroring the
# existing suites' POKEMON_MAP.
POKEMON_MAP = {"gastly": 92, "raichu": 26, "pikachu": 25, "medicham": 308}

FIXTURES_DIR = Path(__file__).parent / "fixtures"

# Pinned clock: every relative-despawn expectation below is anchored to it.
PINNED = datetime(2026, 7, 31, 12, 0, 0, tzinfo=timezone.utc)
# Late-evening clock for the midnight-rollover body, whose absolute (00:12:51)
# lands on the following day.
PINNED_LATE = datetime(2026, 7, 31, 23, 50, 0, tzinfo=timezone.utc)

MIN_CORPUS_FILES = 25


def load_fixture(path: Path) -> str:
    """Read one fixture body.

    encoding is explicit because it is load-bearing, not boilerplate: this box
    reports locale.getencoding() == cp1252 with sys.flags.utf8_mode == 0 under
    the pinned Python 3.14.5 (PEP 686's UTF-8 default lands in 3.15, not 3.14).
    A default-encoding read of the despawn fixtures does not raise - it silently
    returns mojibake in which the 分 marker is destroyed, _DESPAWN_MIN_RE misses,
    the body falls through to the absolute HMS path and the despawn time comes
    out WRONG rather than erroring. Silent wrong beats loud broken only in the
    worst way.

    Line endings are normalised so a Windows checkout parses identically to the
    Fedora/VPS runtime whatever core.autocrlf did on the way in (Epic 1 retro
    records it biting once), and without touching the staged .gitattributes.
    That normalisation is done by read_text itself: it opens in text mode with
    newline=None, so universal-newline translation folds CRLF and a lone CR to
    \\n before this function sees the string. 02.5 review removed an explicit
    .replace("\\r\\n", "\\n") that followed it - it could never match, and the
    test covering it passed identically with the replace deleted, so the
    guarantee was being credited to dead code.

    utf-8-sig rather than utf-8: it is a strict superset for BOM-less files and
    additionally strips a UTF-8 BOM, which plain utf-8 decodes into a literal
    U+FEFF at the head of the body. Nothing is anchored with ^ today so a BOM was
    harmless, but the corpus is 27 hand-edited .txt files on a box whose editors
    default to BOM-on-save, and NFKC does not remove U+FEFF (02.5 review).
    """
    return path.read_text(encoding="utf-8-sig")


def fixture_files(subdir: str) -> list[Path]:
    """Every .txt body in one corpus directory, in a stable sorted order."""
    return sorted((FIXTURES_DIR / subdir).glob("*.txt"))


def fixture_id(path: Path) -> str:
    return path.name


def warnings_in(caplog):
    """Records at WARNING or above (house style, carried from 2.1-2.4)."""
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


# --- expectation table --------------------------------------------------
#
# One entry per file in fixtures/spawns/. Keys are ParsedSpawn field names;
# received_at is the injected clock and is not itself asserted. Every field a
# body exercises is listed, including the ones it must leave alone - a shiny
# fixture that does not pin is_shadow False proves half of what it looks like.

SPAWN_EXPECTATIONS: dict[str, dict] = {
    "hundo_gastly.txt": {
        "pokemon_name": "gastly", "dex_number": 92,
        "iv_pct": 100.0, "iv_atk": 15, "iv_def": 15, "iv_sta": 15,
        "cp": 1141, "level": 35,
        "is_shiny": False, "is_shadow": False, "weather_boosted": True,
        "size_label": None,
        "pvp_great_rank": None, "pvp_ultra_rank": None, "pvp_master_rank": None,
        "despawn_time": PINNED + timedelta(minutes=17),
    },
    "nundo_pikachu.txt": {
        "pokemon_name": "pikachu", "dex_number": 25,
        # Nundo is a value, not a miss (PARSE-05): 0.00 must survive as 0.0.
        "iv_pct": 0.0, "iv_atk": 0, "iv_def": 0, "iv_sta": 0,
        "cp": 149, "level": 12,
        "is_shiny": False, "is_shadow": False, "weather_boosted": False,
        "size_label": None,
        "pvp_great_rank": None, "pvp_ultra_rank": None, "pvp_master_rank": None,
        "despawn_time": PINNED + timedelta(minutes=22),
    },
    "shiny_gastly.txt": {
        "pokemon_name": "gastly", "dex_number": 92,
        "iv_pct": 93.33, "iv_atk": 14, "iv_def": 14, "iv_sta": 14,
        "cp": 987, "level": 30,
        "is_shiny": True, "is_shadow": False, "weather_boosted": False,
        "size_label": None,
        "pvp_great_rank": None, "pvp_ultra_rank": None, "pvp_master_rank": None,
        "despawn_time": PINNED + timedelta(minutes=12),
    },
    "shadow_raichu.txt": {
        "pokemon_name": "raichu", "dex_number": 26,
        "iv_pct": 86.67, "iv_atk": 13, "iv_def": 13, "iv_sta": 13,
        "cp": 1402, "level": 25,
        "is_shiny": False, "is_shadow": True, "weather_boosted": False,
        "size_label": None,
        "pvp_great_rank": None, "pvp_ultra_rank": None, "pvp_master_rank": None,
        "despawn_time": PINNED + timedelta(minutes=9),
    },
    "shiny_shadow_gastly.txt": {
        # The independence pin (PARSE-04): four variant signals, no elif chain,
        # so shiny and shadow both land on one body.
        "pokemon_name": "gastly", "dex_number": 92,
        "iv_pct": 97.78, "iv_atk": 15, "iv_def": 15, "iv_sta": 14,
        "cp": 1098, "level": 31,
        "is_shiny": True, "is_shadow": True, "weather_boosted": False,
        "size_label": None,
        "pvp_great_rank": None, "pvp_ultra_rank": None, "pvp_master_rank": None,
        "despawn_time": PINNED + timedelta(minutes=19),
    },
    "weather_shortcode_medicham.txt": {
        # Boost via the shortcode arm alone - no bare BOOSTED word in this body.
        "pokemon_name": "medicham", "dex_number": 308,
        "iv_pct": 91.11, "iv_atk": 14, "iv_def": 14, "iv_sta": 13,
        "cp": 1180, "level": 28,
        "is_shiny": False, "is_shadow": False, "weather_boosted": True,
        "size_label": None,
        "pvp_great_rank": None, "pvp_ultra_rank": None, "pvp_master_rank": None,
        "despawn_time": PINNED + timedelta(minutes=14),
    },
    "weather_bare_word_raichu.txt": {
        # Boost via the bare uppercase word alone - the safety net for a weather
        # shortcode the six-name alternation does not know (deferred-work, 2.2).
        "pokemon_name": "raichu", "dex_number": 26,
        "iv_pct": 95.56, "iv_atk": 15, "iv_def": 14, "iv_sta": 14,
        "cp": 1521, "level": 33,
        "is_shiny": False, "is_shadow": False, "weather_boosted": True,
        "size_label": None,
        "pvp_great_rank": None, "pvp_ultra_rank": None, "pvp_master_rank": None,
        "despawn_time": PINNED + timedelta(minutes=11),
    },
    "size_xxs_pikachu.txt": {
        "pokemon_name": "pikachu", "dex_number": 25,
        "iv_pct": 82.22, "iv_atk": 12, "iv_def": 13, "iv_sta": 12,
        "cp": 421, "level": 18,
        "size_label": "xxs", "is_shiny": False, "is_shadow": False,
        "weather_boosted": False,
        "pvp_great_rank": None, "pvp_ultra_rank": None, "pvp_master_rank": None,
        "despawn_time": PINNED + timedelta(minutes=25),
    },
    "size_xxl_pikachu.txt": {
        "pokemon_name": "pikachu", "dex_number": 25,
        "iv_pct": 77.78, "iv_atk": 11, "iv_def": 12, "iv_sta": 12,
        "cp": 512, "level": 21,
        "size_label": "xxl", "is_shiny": False, "is_shadow": False,
        "weather_boosted": False,
        "pvp_great_rank": None, "pvp_ultra_rank": None, "pvp_master_rank": None,
        "despawn_time": PINNED + timedelta(minutes=16),
    },
    "pvp_great_medicham.txt": {
        "pokemon_name": "medicham", "dex_number": 308,
        "iv_pct": 74.44, "iv_atk": 10, "iv_def": 15, "iv_sta": 14,
        "cp": 1431, "level": 20,
        # The digit-only capture stops before the (CP 1431) parenthetical, and
        # the other two leagues stay None - each league is its own search.
        "pvp_great_rank": 1, "pvp_ultra_rank": None, "pvp_master_rank": None,
        "is_shiny": False, "is_shadow": False, "weather_boosted": False,
        "size_label": None,
        "despawn_time": PINNED + timedelta(minutes=8),
    },
    "pvp_ultra_gastly.txt": {
        "pokemon_name": "gastly", "dex_number": 92,
        "iv_pct": 68.89, "iv_atk": 9, "iv_def": 12, "iv_sta": 10,
        "cp": 2498, "level": 40,
        "pvp_great_rank": None, "pvp_ultra_rank": 3, "pvp_master_rank": None,
        "is_shiny": False, "is_shadow": False, "weather_boosted": False,
        "size_label": None,
        "despawn_time": PINNED + timedelta(minutes=13),
    },
    "pvp_master_raichu.txt": {
        "pokemon_name": "raichu", "dex_number": 26,
        "iv_pct": 100.0, "iv_atk": 15, "iv_def": 15, "iv_sta": 15,
        "cp": 2182, "level": 40,
        "pvp_great_rank": None, "pvp_ultra_rank": None, "pvp_master_rank": 12,
        "is_shiny": False, "is_shadow": False, "weather_boosted": False,
        "size_label": None,
        "despawn_time": PINNED + timedelta(minutes=7),
    },
    "pvp_cp_combo_medicham.txt": {
        "pokemon_name": "medicham", "dex_number": 308,
        "iv_pct": 71.11, "iv_atk": 10, "iv_def": 14, "iv_sta": 12,
        "cp": 1498, "level": 22,
        # Two leagues on one line, each with its own trailing CP parenthetical:
        # the ranks must not swap and the CP must come from the :Cp: field.
        "pvp_great_rank": 2, "pvp_ultra_rank": 7, "pvp_master_rank": None,
        "weather_boosted": True,
        "is_shiny": False, "is_shadow": False, "size_label": None,
        "despawn_time": PINNED + timedelta(minutes=21),
    },
    "despawn_midnight_rollover_gastly.txt": {
        # No 分 token, so the absolute HH:MM:SS fallback runs; 00:12:51 is before
        # the 23:50 receive time and rolls one day forward (PARSE-08).
        "received_at": PINNED_LATE,
        "pokemon_name": "gastly", "dex_number": 92,
        "iv_pct": 88.89, "iv_atk": 13, "iv_def": 14, "iv_sta": 13,
        "cp": 1013, "level": 27,
        "is_shiny": False, "is_shadow": False, "weather_boosted": False,
        "size_label": None,
        "pvp_great_rank": None, "pvp_ultra_rank": None, "pvp_master_rank": None,
        "despawn_time": datetime(2026, 8, 1, 0, 12, 51, tzinfo=timezone.utc),
    },
    "despawn_fullwidth_digits_gastly.txt": {
        # Full-width １７ folds to 17 at the single NFKC pass (PARSE-06). This is
        # also the fixture NEGCTRL-7 targets: read without encoding="utf-8" on a
        # cp1252 box the 分 marker is destroyed and the despawn silently changes.
        "pokemon_name": "gastly", "dex_number": 92,
        "iv_pct": 100.0, "iv_atk": 15, "iv_def": 15, "iv_sta": 15,
        "cp": 1141, "level": 35,
        "weather_boosted": True,
        "is_shiny": False, "is_shadow": False, "size_label": None,
        "pvp_great_rank": None, "pvp_ultra_rank": None, "pvp_master_rank": None,
        "despawn_time": PINNED + timedelta(minutes=17),
    },
}


# --- the loader ---------------------------------------------------------


def test_loader_reads_utf8_and_normalises_crlf(tmp_path):
    # The things the loader is responsible for, asserted directly rather than
    # only through the sweep. CRLF folding comes from read_text's universal
    # newlines, not from an explicit replace - the point is that the loader's
    # OUTPUT carries no \r, whoever provides that guarantee.
    body = tmp_path / "sample.txt"
    body.write_bytes("Despawns 17分後\r\nBogota\r\n".encode("utf-8"))

    text = load_fixture(body)

    assert "分" in text
    assert "\r" not in text
    assert text == "Despawns 17分後\nBogota\n"


def test_loader_folds_a_lone_cr_too(tmp_path):
    # A mangled autocrlf=input round trip can leave CR-only endings. Without
    # folding, every line-oriented regex would see one giant line.
    body = tmp_path / "cr_only.txt"
    body.write_bytes(b"Despawns 17\xe5\x88\x86\xe5\xbe\x8c\rBogota\r")

    text = load_fixture(body)

    assert "\r" not in text
    assert text == "Despawns 17分後\nBogota\n"


def test_loader_strips_a_utf8_bom(tmp_path):
    # utf-8 (not -sig) leaves a literal U+FEFF at the head of the body, which
    # survives NFKC and would defeat any future ^-anchored pattern.
    body = tmp_path / "bom.txt"
    body.write_bytes(b"\xef\xbb\xbf" + "Despawns 17分後".encode("utf-8"))

    text = load_fixture(body)

    assert not text.startswith("﻿")
    assert text == "Despawns 17分後"


def test_corpus_size_guard():
    # FR-BOT-02's evidence must not quietly shrink: a future deletion reddens
    # here rather than passing unnoticed. The two per-directory floors are the
    # binding ones - they sum to MIN_CORPUS_FILES exactly, so asserting the
    # total as well could never fail independently and was dropped at 02.5
    # review rather than left reading as a third, real guard.
    spawns = fixture_files("spawns")
    non_spawns = fixture_files("non_spawns")

    assert len(spawns) >= 15
    assert len(non_spawns) >= 10
    assert len(spawns) + len(non_spawns) >= MIN_CORPUS_FILES


def test_expectation_table_covers_every_spawn_fixture():
    # A fixture added without an expectation would otherwise be swept with an
    # empty assertion set and prove nothing.
    on_disk = {path.name for path in fixture_files("spawns")}

    assert on_disk == set(SPAWN_EXPECTATIONS)


def test_every_expectation_pins_the_full_field_surface():
    # The coverage guard above only checks that a KEY exists, so an entry of {}
    # satisfied it and then asserted nothing - the exact outcome its comment
    # says it prevents. Each body must pin identity, the full variant surface
    # and every PvP league, so that a parser change leaking a flag onto an
    # unrelated body reddens on that body rather than on whichever fixture
    # happened to be thorough (02.5 review; 2.4's under-assertion lesson).
    required = {
        "pokemon_name", "dex_number",
        "iv_pct", "iv_atk", "iv_def", "iv_sta", "cp", "level",
        "is_shiny", "is_shadow", "weather_boosted", "size_label",
        "pvp_great_rank", "pvp_ultra_rank", "pvp_master_rank",
        "despawn_time",
    }

    for name, expected in SPAWN_EXPECTATIONS.items():
        assert required <= set(expected), f"{name} is missing {sorted(required - set(expected))}"


# --- the spawn sweep ----------------------------------------------------


@pytest.mark.parametrize("path", fixture_files("spawns"), ids=fixture_id)
def test_spawn_fixture_parses_as_expected(path, caplog):
    expected = dict(SPAWN_EXPECTATIONS[path.name])
    received_at = expected.pop("received_at", PINNED)

    spawn = parse_message(load_fixture(path), POKEMON_MAP, received_at=received_at)

    assert spawn is not None
    for field, value in expected.items():
        assert getattr(spawn, field) == value, field
    # Booleans are compared by identity too: == would let a 1 pass for True.
    for field in ("is_shiny", "is_shadow", "weather_boosted"):
        if field in expected:
            assert getattr(spawn, field) is expected[field]
    assert spawn.received_at == received_at
    # v1 passes no form/costume map, so both ids stay None on every body.
    assert spawn.form_id is None
    assert spawn.costume_id is None
    # A documented shape must parse silently - a warning here means the parser
    # took the ambiguity or unrecognised-species path instead.
    assert warnings_in(caplog) == []


# --- the non-spawn sweep ------------------------------------------------


@pytest.mark.parametrize("path", fixture_files("non_spawns"), ids=fixture_id)
def test_non_spawn_fixture_returns_none(path, caplog):
    # None is the drop. There is no notifier module in v1, so produce no
    # Pushover is structural rather than asserted: dispatch step 5 never runs.
    assert parse_message(load_fixture(path), POKEMON_MAP) is None
    # And it drops silently - the non-spawn path is the high-volume normal one,
    # so a warn per message would flood Sentry.
    assert warnings_in(caplog) == []


@pytest.mark.parametrize("path", fixture_files("non_spawns"), ids=fixture_id)
def test_non_spawn_fixture_avoids_both_traps(path):
    body = load_fixture(path).lower()

    # Trap 1: a :Iv:/:Cp: marker mints an <unknown> spawn via the structured
    # probe, not None. Trap 2: any token the catalog resolves mints a full spawn
    # via the ungated known-species path (deferred-work 2.1 review, :73-88).
    assert ":iv:" not in body and ":cp:" not in body
    for name in POKEMON_MAP:
        assert f":{name}" not in body


# --- the documented gap -------------------------------------------------


def test_announcement_with_a_catalog_species_resolves_as_a_spawn(caplog):
    # NOT one of the ten. This pins a KNOWN GAP rather than desired behaviour:
    # the known-species path has no structured-marker gate, so a spawn-bot
    # announcement merely mentioning a species emoji mints a full ParsedSpawn
    # with no IV, CP or despawn. Deferred by Cuatro at the 2.1 review with cause
    # (deferred-work.md:73-88) - gating the resolved path on :Iv:/:Cp: would risk
    # dropping real shiny-channel spawns that carry no IV line, a worse failure
    # than this one - and revisited in 3-1-match-watchlist-core, where the
    # matcher has nothing to match on and drops it anyway.
    #
    # It is pinned here, in the corpus suite, because this is exactly where a
    # future reader will go looking for why an announcement is not in
    # fixtures/non_spawns/.
    spawn = parse_message("Community Day: :pikachu: featured!", POKEMON_MAP, received_at=PINNED)

    assert spawn is not None
    assert spawn.dex_number == 25
    assert spawn.iv_pct is None
    assert spawn.cp is None
    assert spawn.despawn_time is None
    assert warnings_in(caplog) == []


# --- embeds meet the corpus ---------------------------------------------


def test_corpus_body_parses_identically_from_an_embed(caplog):
    # The corpus is authored as message content, but the same body arriving as
    # an embed description must produce the same spawn - otherwise the embed
    # walk is a second, untested parse path (BOT-12).
    class Proxy:
        def __init__(self, **attrs):
            self.__dict__.update(attrs)

        def __getattr__(self, name):
            return None

    body = load_fixture(FIXTURES_DIR / "spawns" / "hundo_gastly.txt")
    from_content = parse_message(body, POKEMON_MAP, received_at=PINNED)
    from_embed = parse_message("", POKEMON_MAP, embeds=[Proxy(description=body)], received_at=PINNED)

    assert from_embed == from_content
    assert warnings_in(caplog) == []
