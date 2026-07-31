"""Species-resolution fixtures for bot/parser.py (story 2.1).

Offline and DB-free by construction: parse_message is a pure function, so
the catalog here is hand-built rather than read from Postgres.
"""

import logging
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone

import pytest

from parser import UNKNOWN_POKEMON_NAME, ParsedSpawn, parse_message

# Hand-built catalog standing in for SELECT name_lower, dex_number FROM pokemon.
POKEMON_MAP = {"gastly": 92, "dragonite": 149, "raichu": 26}

# Hyphenated slugs, as name_lower actually stores them. A Discord custom emoji
# name cannot contain a hyphen, so these are reachable only via the underscore
# form of the token.
HYPHEN_MAP = {"mr-mime": 122, "ho-oh": 250, "gastly": 92}

MESSAGE_URL = "https://discord.com/channels/111/222/333"

# A full spawn body in the community bot format (see the message format
# reference in project CLAUDE.md). It deliberately carries shiny, boosted,
# IV, Lv, Cp and despawn markers so the scope-boundary assertions below have
# something real to prove.
GASTLY_SPAWN = (
    ":gastly: :shiny: Gastly :male: :cloudy_boosted: BOOSTED\n"
    ":Iv: 100.00 (15/15/15) | :Lv: 35 | :Cp: 1141\n"
    ":Ms: Astonish / Sludge Bomb\n"
    "Despawns 17分後 (6:12:51)\n"
    "Bogota, Colombia"
)


def warnings_in(caplog):
    """Records at WARNING or above. AC 6 requires the non-spawn path to be silent here."""
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


# --- (a) one shortcode -------------------------------------------------


def test_a_single_shortcode_resolves_species(caplog):
    spawn = parse_message(GASTLY_SPAWN, POKEMON_MAP)

    assert spawn is not None
    assert spawn.pokemon_name == "gastly"
    assert spawn.dex_number == 92
    assert warnings_in(caplog) == []


def test_a_no_pvp_line_body_keeps_ranks_none():
    # GASTLY_SPAWN carries a Despawns line but NO :gl:/:ul:/:ml: line. 02.3 now
    # populates despawn_time off that line (positive coverage lives in
    # test_parser_despawn.py with a pinned received_at, so it is not asserted
    # here), but with no PvP line the three ranks must still stay None - the last
    # scope invariant left after 02.3 fills despawn.
    spawn = parse_message(GASTLY_SPAWN, POKEMON_MAP)

    assert spawn.pvp_great_rank is None
    assert spawn.pvp_ultra_rank is None
    assert spawn.pvp_master_rank is None


# --- (b) zero shortcodes, plain text -----------------------------------


@pytest.mark.parametrize(
    "content",
    [
        "gm everyone, raid at 5",
        "anyone still doing the community day?",
        "Despawns 17分後 (6:12:51)",
    ],
)
def test_b_plain_text_is_not_a_spawn(caplog, content):
    assert parse_message(content, POKEMON_MAP) is None
    assert warnings_in(caplog) == []


# --- (c) zero shortcodes but a structured marker ------------------------


@pytest.mark.parametrize(
    "content",
    [
        ":kecleon: :Iv: 100.00 (15/15/15) | :Lv: 35 | :Cp: 1141",
        ":kecleon: :iv: 100.00 (15/15/15)",
        ":kecleon: :IV: 100.00 (15/15/15)",
        ":kecleon: :Cp: 1141",
        ":kecleon: :CP: 1141",
    ],
)
def test_c_unrecognised_species_with_marker_yields_unknown_spawn(caplog, content):
    spawn = parse_message(content, POKEMON_MAP, discord_message_url=MESSAGE_URL)

    assert spawn is not None
    assert spawn.dex_number is None
    assert spawn.pokemon_name == UNKNOWN_POKEMON_NAME
    # Context is still populated on the unknown path.
    assert spawn.discord_message_url == MESSAGE_URL
    # This story extracts nothing, unknown species included.
    assert spawn.iv_pct is None
    assert spawn.cp is None


def test_c_unrecognised_species_warns_with_message_url(caplog):
    content = ":kecleon: :Iv: 100.00 (15/15/15) | :Cp: 1141"
    parse_message(content, POKEMON_MAP, discord_message_url=MESSAGE_URL)

    records = warnings_in(caplog)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].event_name == "unrecognised_pokemon_shortcode"
    assert records[0].discord_message_url == MESSAGE_URL


# --- (d) two distinct shortcodes ---------------------------------------


def test_d_two_distinct_species_rejected(caplog):
    content = ":gastly: :shiny: Gastly :male:\n:dragonite: :shiny: Dragonite :female:"

    assert parse_message(content, POKEMON_MAP, discord_message_url=MESSAGE_URL) is None


def test_d_two_distinct_species_warns_with_resolved_names(caplog):
    # Dragonite is named first but is the higher dex (149 vs 92), so only
    # first-appearance order can produce the expectation below - a dex-sorted
    # implementation would invert it. Ordering the fixture the other way would
    # make the two indistinguishable and the assertion vacuous.
    content = ":dragonite: :shiny: Dragonite :female:\n:gastly: :shiny: Gastly :male:"
    parse_message(content, POKEMON_MAP, discord_message_url=MESSAGE_URL)

    records = warnings_in(caplog)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].event_name == "multiple_pokemon_shortcodes"
    assert records[0].discord_message_url == MESSAGE_URL
    # Pins first-appearance order (AC 3).
    assert records[0].pokemon_names == ["dragonite", "gastly"]


def test_d_multi_species_wins_over_unknown_escape_hatch(caplog):
    # A structured marker must not downgrade a two-species message to an
    # unknown spawn. Ambiguity is rejected outright.
    content = ":gastly: :dragonite: :Iv: 100.00 (15/15/15) | :Cp: 1141"

    assert parse_message(content, POKEMON_MAP) is None

    records = warnings_in(caplog)
    assert len(records) == 1
    assert records[0].event_name == "multiple_pokemon_shortcodes"


# --- (e) gender emojis --------------------------------------------------


@pytest.mark.parametrize("content", [":male:", ":female:", ":genderless:"])
def test_e_gender_only_message_is_ignored(caplog, content):
    assert parse_message(content, POKEMON_MAP) is None
    assert warnings_in(caplog) == []


def test_e_gender_emoji_does_not_disturb_species_resolution(caplog):
    spawn = parse_message(":gastly: :male: Gastly", POKEMON_MAP)

    assert spawn is not None
    assert spawn.pokemon_name == "gastly"
    assert spawn.dex_number == 92
    assert warnings_in(caplog) == []


# --- decisions (a)-(e) would not catch ---------------------------------


def test_repeated_shortcode_is_one_species(caplog):
    content = ":gastly: :shiny: Gastly :male:\nmore text :gastly: trailing"
    spawn = parse_message(content, POKEMON_MAP)

    assert spawn is not None
    assert spawn.pokemon_name == "gastly"
    assert spawn.dex_number == 92
    assert warnings_in(caplog) == []


def test_dedupe_is_by_dex_number_not_by_token(caplog):
    # Two distinct tokens resolving to the same dex are one species, not an
    # ambiguous message.
    alias_map = {"gastly": 92, "gastly_shadow": 92}
    spawn = parse_message(":gastly: :gastly_shadow: Gastly", alias_map)

    assert spawn is not None
    assert spawn.dex_number == 92
    assert warnings_in(caplog) == []


def test_empty_string_is_not_a_spawn(caplog):
    assert parse_message("", POKEMON_MAP) is None
    assert warnings_in(caplog) == []


# --- hyphenated catalog keys (review) ----------------------------------


def test_underscore_token_resolves_hyphenated_catalog_key(caplog):
    # name_lower is the raw PokeAPI slug, so ~100 keys are hyphenated. A Discord
    # custom emoji name cannot contain a hyphen, so the underscore form is the
    # only shape those species can arrive in and it must still resolve.
    spawn = parse_message(":mr_mime: :Iv: 100.00 (15/15/15)", HYPHEN_MAP)

    assert spawn is not None
    assert spawn.dex_number == 122
    # The catalog key is reported rather than the raw token, keeping
    # pokemon_name a valid name_lower whichever form the message carried.
    assert spawn.pokemon_name == "mr-mime"
    assert warnings_in(caplog) == []


def test_hyphenated_token_still_resolves(caplog):
    # The direct form must keep working - normalisation is a fallback, not a
    # replacement.
    spawn = parse_message(":ho-oh: :Iv: 100.00 (15/15/15)", HYPHEN_MAP)

    assert spawn is not None
    assert spawn.dex_number == 250
    assert spawn.pokemon_name == "ho-oh"
    assert warnings_in(caplog) == []


def test_underscore_and_hyphen_forms_are_one_species(caplog):
    # Mixed spellings collapse to one species rather than a false ambiguity.
    # Note what carries this test: the pokemon_name assertion, not the dex one.
    # Dropping normalisation still passes here (the underscore form simply never
    # resolves, leaving one species either way) - what goes red is storing the
    # raw token instead of the catalog key. Proven by negative control.
    spawn = parse_message(":mr_mime: :mr-mime: Mr. Mime", HYPHEN_MAP)

    assert spawn is not None
    assert spawn.dex_number == 122
    assert spawn.pokemon_name == "mr-mime"
    assert warnings_in(caplog) == []


def test_unseeded_form_suffix_falls_through_to_base_species(caplog):
    # Retro Decision 2 (2026-07-06) reverses 2.1's original stance here: an
    # unseeded Galarian form no longer stays <unknown>. 02.4 strips the trailing
    # _galar segment right-to-left, the mr_mime prefix takes the
    # underscore->hyphen retry to mr-mime (dex 122), and the spawn resolves as
    # the base species with one visible drift log - species preserved, drift
    # visible. This is the single 2.1 assertion 02.4 deliberately inverts.
    caplog.set_level(logging.INFO)
    spawn = parse_message(":mr_mime_galar: :Iv: 100.00", HYPHEN_MAP)

    assert spawn is not None
    assert spawn.dex_number == 122
    assert spawn.pokemon_name == "mr-mime"
    assert spawn.form_id is None

    fell_through = [
        r for r in caplog.records
        if getattr(r, "event_name", None) == "variant_shortcode_fell_through"
    ]
    assert len(fell_through) == 1
    assert fell_through[0].suffix == "galar"
    assert fell_through[0].shortcode == "mr_mime_galar"
    assert fell_through[0].pokemon_name == "mr-mime"
    # A fall-through is expected drift, not an error: no WARNING is emitted.
    assert warnings_in(caplog) == []


# --- caller-fault guards (review) --------------------------------------


def test_none_content_is_not_a_spawn(caplog):
    # 02.5 walks the embed, where description, field values and footer text are
    # all optional and can arrive as None. An AttributeError here would kill the
    # on_message handler rather than drop one message.
    assert parse_message(None, POKEMON_MAP) is None
    assert warnings_in(caplog) == []


@pytest.mark.parametrize("catalog", [{}, None])
def test_unloaded_catalog_is_never_a_spawn(caplog, catalog):
    # An empty map is a bot fault, not an unknown species (the bot outrunning
    # Postgres at start-up). Labelling every real spawn unknown would invert the
    # escape hatch into the alert storm it exists to avoid, so it drops silently
    # and leaves sustained breakage to the hourly no-parse alarm (ADR-012).
    assert parse_message(GASTLY_SPAWN, catalog) is None
    assert warnings_in(caplog) == []


def test_naive_received_at_passes_through_unchanged():
    # AC 2 forbids the parser deriving, validating or reformatting a context
    # param, and AC 9 requires an injected value back unchanged - so a naive
    # datetime is returned exactly as handed in. Pinned because 02.3 compares
    # despawn_time against received_at and must know which it gets.
    naive = datetime(2026, 7, 16, 12, 30, 45)
    spawn = parse_message(GASTLY_SPAWN, POKEMON_MAP, received_at=naive)

    assert spawn.received_at == naive
    assert spawn.received_at.tzinfo is None


def test_injected_received_at_is_returned_unchanged():
    pinned = datetime(2026, 7, 16, 12, 30, 45, tzinfo=timezone.utc)
    spawn = parse_message(GASTLY_SPAWN, POKEMON_MAP, received_at=pinned)

    assert spawn.received_at == pinned
    assert spawn.received_at.tzinfo is not None
    assert spawn.received_at.utcoffset() == timedelta(0)


def test_injected_received_at_reaches_the_unknown_path():
    # 02.3 pins received_at to make its rollover fixtures deterministic; the
    # unknown path must be just as injectable.
    pinned = datetime(2026, 7, 16, 12, 30, 45, tzinfo=timezone.utc)
    spawn = parse_message(":kecleon: :Iv: 100.00", POKEMON_MAP, received_at=pinned)

    assert spawn.received_at == pinned


def test_default_received_at_is_timezone_aware_utc():
    before = datetime.now(timezone.utc)
    spawn = parse_message(GASTLY_SPAWN, POKEMON_MAP)
    after = datetime.now(timezone.utc)

    assert spawn.received_at.tzinfo is not None
    assert spawn.received_at.utcoffset() == timedelta(0)
    assert before <= spawn.received_at <= after


def test_context_params_pass_through_untouched():
    spawn = parse_message(
        GASTLY_SPAWN,
        POKEMON_MAP,
        discord_channel="100iv-bogota",
        discord_message_url=MESSAGE_URL,
        city="Bogota",
    )

    assert spawn.discord_channel == "100iv-bogota"
    assert spawn.discord_message_url == MESSAGE_URL
    assert spawn.city == "Bogota"


def test_context_params_default_to_none():
    spawn = parse_message(GASTLY_SPAWN, POKEMON_MAP)

    assert spawn.discord_channel is None
    assert spawn.discord_message_url is None
    assert spawn.city is None


def test_city_is_not_parsed_from_the_body():
    # The body ends with Bogota, Colombia. City authority is the channel map
    # (ADR-005), so the parser must not lift it out of the text.
    spawn = parse_message(GASTLY_SPAWN, POKEMON_MAP)

    assert spawn.city is None


def test_parsed_spawn_is_frozen():
    spawn = parse_message(GASTLY_SPAWN, POKEMON_MAP)

    with pytest.raises(FrozenInstanceError):
        spawn.pokemon_name = "dragonite"


def test_parsed_spawn_requires_keyword_construction():
    with pytest.raises(TypeError):
        ParsedSpawn("gastly", 92, received_at=datetime.now(timezone.utc))
