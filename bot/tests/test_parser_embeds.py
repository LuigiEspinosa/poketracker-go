"""Embed text extraction fixtures for bot/parser.py (story 2.5).

Offline and DB-free by construction, like 2.1-2.4: the catalog is hand-built and
the embeds are hand-built doubles. No discord import here either - the point of
the duck-typed walk is that the parser and its suite never need one.

The doubles mimic discord.py 2.6.4's EmbedProxy, whose __getattr__ returns None
for any missing attribute (embeds.py:52-53). A types.SimpleNamespace would raise
AttributeError where production returns None, so a suite built on one would pass
while production crashed - see Dev Notes 6.
"""

import logging

from parser import extract_message_text, parse_message

POKEMON_MAP = {"gastly": 92, "raichu": 26, "pikachu": 25, "medicham": 308}

MESSAGE_URL = "https://discord.com/channels/111/222/333"

GASTLY_SPAWN = (
    ":gastly: :shiny: Gastly :male: :cloudy_boosted: BOOSTED\n"
    ":Iv: 100.00 (15/15/15) | :Lv: 35 | :Cp: 1141\n"
    ":Ms: Astonish / Sludge Bomb\n"
    "Despawns 17分後 (6:12:51)\n"
    "Bogota, Colombia"
)


def warnings_in(caplog):
    """Records at WARNING or above (house style, carried from 2.1-2.4)."""
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


class Proxy:
    """Stand-in for discord.py's EmbedProxy: any attribute never set reads None.

    Set attributes land in __dict__ and are found by normal lookup, so
    __getattr__ only ever fires for the missing ones - exactly the production
    behaviour that makes a footerless embed return None instead of raising.
    """

    def __init__(self, **attrs):
        self.__dict__.update(attrs)

    def __getattr__(self, name):
        return None


def embed(**attrs):
    """An embed double. fields entries are Proxy objects with name/value."""
    fields = attrs.pop("fields", None)
    if fields is not None:
        attrs["fields"] = [Proxy(**f) for f in fields]
    return Proxy(**attrs)


# --- (a) extract_message_text as a unit --------------------------------


def test_a_content_wins_and_is_returned_unchanged():
    # Non-empty content short-circuits the walk entirely: embeds are a fallback,
    # never a supplement (AC 1, and the hybrid-message hazard in Dev Notes 4).
    text = extract_message_text(GASTLY_SPAWN, [embed(description="ignored")])

    assert text == GASTLY_SPAWN


def test_a_empty_and_missing_inputs_yield_empty_string():
    # Never None: the caller guard downstream is a falsy test, unchanged by 2.5.
    assert extract_message_text("", None) == ""
    assert extract_message_text("", []) == ""
    assert extract_message_text(None, None) == ""
    assert extract_message_text(None, []) == ""


def test_a_walk_order_and_join_rules():
    # title, description, each field as name + SPACE + value, footer.text,
    # author.name - parts joined with a newline (AC 1).
    text = extract_message_text(
        "",
        [
            embed(
                title="T",
                description="D",
                fields=[{"name": "N", "value": "V"}],
                footer=Proxy(text="F"),
                author=Proxy(name="A"),
            )
        ],
    )

    assert text == "T\nD\nN V\nF\nA"


def test_a_missing_parts_are_skipped_never_rendered_as_none():
    # The failure this prevents is a literal None reaching a regex: :Cp: None.
    text = extract_message_text(
        "",
        [embed(title=None, description="D", fields=[{"name": "N", "value": None}])],
    )

    assert text == "D\nN"
    assert "None" not in text


def test_a_empty_embed_and_multiple_embeds():
    # An embed with every part unset contributes nothing and raises nothing.
    assert extract_message_text("", [embed()]) == ""
    # Embeds are walked in order and concatenated.
    assert extract_message_text("", [embed(description="one"), embed(description="two")]) == "one\ntwo"


def test_a_footerless_embed_reads_none_without_raising():
    # The Proxy double never had footer or author set, so production's
    # EmbedProxy-returns-None path is the one exercised here.
    walked = embed(description="D")

    assert walked.footer is None
    assert walked.author is None
    assert extract_message_text("", [walked]) == "D"


def test_a_whitespace_only_content_falls_through_to_embeds():
    # Discord content can be whitespace; it counts as empty (AC 1).
    text = extract_message_text("   \n\t ", [embed(description="D")])

    assert text == "D"


# --- (b) content-only behaviour is unchanged by the new parameter -------


def test_b_content_only_parse_is_unchanged(caplog):
    with_param = parse_message(GASTLY_SPAWN, POKEMON_MAP, embeds=None)
    without_param = parse_message(GASTLY_SPAWN, POKEMON_MAP)

    assert with_param.dex_number == 92
    assert with_param.iv_pct == 100.0
    assert with_param.cp == 1141
    assert with_param.is_shiny is True
    # Same body, same result whether or not the caller passes the parameter.
    assert with_param.pokemon_name == without_param.pokemon_name
    assert with_param.dex_number == without_param.dex_number
    assert warnings_in(caplog) == []


def test_b_content_wins_over_embeds_through_parse_message(caplog):
    # Fallback, not supplement: the embed names a different species and must be
    # invisible. If it were concatenated this would be a multi-species drop.
    spawn = parse_message(
        GASTLY_SPAWN, POKEMON_MAP, embeds=[embed(description=":raichu: :Iv: 0.00 (0/0/0)")]
    )

    assert spawn.dex_number == 92
    assert spawn.iv_pct == 100.0
    assert warnings_in(caplog) == []


# --- (c) embed-only messages parse -------------------------------------


def test_c_embed_only_description_body(caplog):
    body = (
        ":gastly: :shiny: Gastly :cloudy_boosted:\n"
        ":Iv: 100.00 (15/15/15) | :Lv: 35 | :Cp: 1141"
    )
    spawn = parse_message("", POKEMON_MAP, embeds=[embed(description=body)])

    assert spawn.dex_number == 92
    assert spawn.pokemon_name == "gastly"
    assert spawn.iv_pct == 100.0
    assert spawn.iv_atk == 15
    assert spawn.cp == 1141
    assert spawn.level == 35
    assert spawn.is_shiny is True
    assert spawn.weather_boosted is True
    assert warnings_in(caplog) == []


def test_c_species_in_title_only(caplog):
    # The fixture that justifies the superset: the epic's literal walk
    # (description + field values) would drop the one token the parse depends
    # on, and the message would return None instead of a Gastly.
    spawn = parse_message(
        "",
        POKEMON_MAP,
        embeds=[embed(title=":gastly: Gastly", description=":Iv: 100.00 (15/15/15) | :Cp: 1141")],
    )

    assert spawn is not None
    assert spawn.dex_number == 92
    assert spawn.cp == 1141
    assert warnings_in(caplog) == []


def test_c_species_in_field_name_with_stats_in_value(caplog):
    # Second superset justification: a field NAME carries the species.
    spawn = parse_message(
        "",
        POKEMON_MAP,
        embeds=[embed(fields=[{"name": ":raichu: Raichu", "value": ":Iv: 98.00 (15/14/15) | :Cp: 1600"}])],
    )

    assert spawn.dex_number == 26
    assert spawn.iv_pct == 98.0
    assert spawn.iv_def == 14
    assert spawn.cp == 1600
    assert warnings_in(caplog) == []


def test_c_species_in_footer_or_author_is_read(caplog):
    # The rest of the superset. Also the malignant half of the ambiguity note in
    # Dev Notes 4: anything that reaches the walk can contribute a species.
    footer_spawn = parse_message(
        "", POKEMON_MAP, embeds=[embed(description=":Iv: 100.00 (15/15/15)", footer=Proxy(text=":gastly:"))]
    )
    author_spawn = parse_message(
        "", POKEMON_MAP, embeds=[embed(description=":Iv: 100.00 (15/15/15)", author=Proxy(name=":gastly:"))]
    )

    assert footer_spawn.dex_number == 92
    assert author_spawn.dex_number == 92
    assert warnings_in(caplog) == []


def test_c_pvp_rank_split_across_field_name_and_value(caplog):
    # The space-join proof. A rank encoded as name=:gl: / value=1 only resolves
    # because the pair is joined with a SPACE. A newline join would resolve too
    # today - _PVP_GL_RE uses \s*, which crosses newlines - but that looseness is
    # already queued for tightening to [ \t]* in a future hardening pass
    # (deferred-work 2.3). The space join is what keeps this fixture green after
    # that pass; NEGCTRL-3 proves it.
    spawn = parse_message(
        "",
        POKEMON_MAP,
        embeds=[
            embed(
                title=":medicham: Medicham",
                fields=[
                    {"name": ":gl:", "value": "1"},
                    {"name": ":Cp:", "value": "1431"},
                ],
            )
        ],
    )

    assert spawn.dex_number == 308
    assert spawn.pvp_great_rank == 1
    assert spawn.cp == 1431
    assert spawn.pvp_ultra_rank is None
    assert spawn.pvp_master_rank is None
    assert warnings_in(caplog) == []


def test_c_whitespace_only_content_falls_through_through_parse_message(caplog):
    spawn = parse_message(
        "  \n ", POKEMON_MAP, embeds=[embed(description=":gastly: :Iv: 100.00 (15/15/15)")]
    )

    assert spawn.dex_number == 92
    assert spawn.iv_pct == 100.0
    assert warnings_in(caplog) == []


# --- (d) nothing to read returns None, never raises ---------------------


def test_d_empty_inputs_return_none_without_raising(caplog):
    assert parse_message("", POKEMON_MAP, embeds=None) is None
    assert parse_message("", POKEMON_MAP, embeds=[]) is None
    assert parse_message("", POKEMON_MAP, embeds=[embed()]) is None
    # Every part explicitly None rather than absent - the other way an embed
    # arrives empty from discord.py.
    assert (
        parse_message(
            "",
            POKEMON_MAP,
            embeds=[embed(title=None, description=None, fields=[], footer=None, author=None)],
        )
        is None
    )
    # A footerless embed reached through the None-returning proxy.
    assert parse_message("   ", POKEMON_MAP, embeds=[embed(description="just chat")]) is None
    assert warnings_in(caplog) == []


def test_d_empty_catalog_guard_is_unchanged_by_embeds(caplog):
    # The empty-catalog guard stays keyed on pokemon_map alone (AC 2). An absent
    # embed list is the normal state, never a fault - same rule 2.4 set for the
    # form and costume maps.
    assert parse_message(GASTLY_SPAWN, {}, embeds=[embed(description=":gastly:")]) is None
    assert warnings_in(caplog) == []


# --- (e) dedupe across embed parts --------------------------------------


def test_e_same_species_in_title_and_description_is_one_species(caplog):
    # Keying by dex collapses the repeat: the superset must not manufacture a
    # false ambiguity out of a species the embed names twice.
    spawn = parse_message(
        "",
        POKEMON_MAP,
        embeds=[embed(title=":gastly: Gastly", description=":gastly: :Iv: 100.00 (15/15/15)")],
        discord_message_url=MESSAGE_URL,
    )

    assert spawn is not None
    assert spawn.dex_number == 92
    assert spawn.pokemon_name == "gastly"
    assert warnings_in(caplog) == []


def test_e_two_species_across_embed_parts_still_drops_as_ambiguous(caplog):
    # The mirror image: two DIFFERENT species reached through the walk are a real
    # ambiguity and the existing 2.1 guard must still fire on them. Both species
    # are inside ONE embed, so per-embed parsing cannot separate them.
    spawn = parse_message(
        "",
        POKEMON_MAP,
        embeds=[embed(title=":gastly:", description=":raichu: :Iv: 100.00 (15/15/15)")],
    )

    assert spawn is None
    assert [r.event_name for r in warnings_in(caplog)] == ["multiple_pokemon_shortcodes"]


# --- (f) blank content that is not whitespace (02.5 review) -------------


def test_f_zero_width_content_falls_through_to_the_embeds(caplog):
    # str.strip() removes only characters where isspace() is true, so each of
    # these read as real content, won outright, and blacked out the embed on
    # exactly the channels the walk exists to unblock. Discord uses them to force
    # a visually empty message. U+00A0 already fell through - Python does treat
    # it as whitespace - so the old behaviour was not even self-consistent.
    for blank in ("​", "﻿", "⁠", "­", " ", "​  ⁠"):
        spawn = parse_message(blank, POKEMON_MAP, embeds=[embed(description=GASTLY_SPAWN)])

        assert spawn is not None, repr(blank)
        assert spawn.dex_number == 92
    assert warnings_in(caplog) == []


def test_f_real_content_still_wins_over_the_embeds(caplog):
    # The blank rule must not swallow a genuine one-character message.
    spawn = parse_message(
        ":raichu: :Iv: 100.00 (15/15/15)",
        POKEMON_MAP,
        embeds=[embed(description=GASTLY_SPAWN)],
    )

    assert spawn is not None
    assert spawn.dex_number == 26
    assert warnings_in(caplog) == []


# --- (g) hostile embed shapes do not raise (02.5 review) ----------------


def test_g_non_string_embed_parts_do_not_raise(caplog):
    # Embed.__init__ stringifies only title, description and url; _footer,
    # _author and _fields are taken straight from the gateway payload and
    # Embed.fields wraps them unchanged. A non-str in any of those positions used
    # to raise TypeError: sequence item N: expected str instance out of the join,
    # and only ever on the embed-only path.
    assert extract_message_text("", [embed(title=1141)]) == "1141"
    assert extract_message_text("", [embed(description=99)]) == "99"
    assert extract_message_text("", [embed(fields=[{"name": ":Cp:", "value": 1141}])]) == ":Cp: 1141"
    assert extract_message_text("", [embed(footer=Proxy(text=7))]) == "7"
    assert extract_message_text("", [embed(author=Proxy(name=7))]) == "7"

    spawn = parse_message(
        "",
        POKEMON_MAP,
        embeds=[embed(title=":gastly: Gastly", fields=[{"name": ":Cp:", "value": 1141}])],
    )

    assert spawn is not None
    assert spawn.cp == 1141
    assert warnings_in(caplog) == []


def test_g_a_single_embed_is_accepted_as_well_as_a_list():
    # Passing one Embed where a list was meant used to raise TypeError: 'Embed'
    # object is not iterable. Raising there would defeat the same never-crash
    # contract the rest of the walk keeps.
    one = embed(description=GASTLY_SPAWN)

    assert extract_message_text("", one) == extract_message_text("", [one])
    assert parse_message("", POKEMON_MAP, embeds=one).dex_number == 92


# --- (h) per-embed parsing stops cross-embed bleed (02.5 review) --------


def test_h_a_marker_cannot_take_its_value_from_another_embed(caplog):
    # The walk joins embeds with a newline and every extractor regex uses \s* or
    # \s+, which cross it - so a :Cp: alone in embed 1 used to take 9999 from an
    # unrelated embed 2. Each embed is now parsed on its own first, and the first
    # that resolves to exactly one species wins.
    spawn = parse_message(
        "",
        POKEMON_MAP,
        embeds=[embed(title=":gastly: Gastly", description=":Cp:"), embed(description="9999")],
    )

    assert spawn is not None
    assert spawn.dex_number == 92
    assert spawn.cp is None


def test_h_an_iv_cannot_be_assembled_across_two_embeds(caplog):
    # The same bleed through the IV regex, which is the one that would put a
    # fabricated 100% hundo into a Pushover notification.
    spawn = parse_message(
        "",
        POKEMON_MAP,
        embeds=[embed(title=":gastly: Gastly :Iv:"), embed(description="100.00 (15/15/15)")],
    )

    assert spawn is not None
    assert spawn.dex_number == 92
    assert spawn.iv_pct is None


def test_h_branding_species_in_a_second_embed_still_drops_the_message(caplog):
    # NOT fixed here, and pinned so nobody assumes it was. A branding footer on
    # an unrelated second embed contributes a second species and drops a
    # perfectly good spawn - a total blackout from boilerplate. Two embeds
    # resolve, so the narrow rule above does not apply: choosing embed 1 would be
    # guessing which embed is the spawn, and preferring "the embed carrying
    # :Iv:/:Cp:" is a heuristic that wants real captured messages behind it
    # before it goes in. Recorded in deferred-work.md under the 02.5 review
    # alongside the footer/author superset it comes from.
    spawn = parse_message(
        "",
        POKEMON_MAP,
        embeds=[
            embed(description=GASTLY_SPAWN),
            embed(footer=Proxy(text="powered by :pikachu: bot")),
        ],
    )

    assert spawn is None
    assert [r.event_name for r in warnings_in(caplog)] == ["multiple_pokemon_shortcodes"]


def test_h_a_single_embed_message_is_unchanged(caplog):
    # The guard is scoped to genuinely multi-embed messages: with one embed the
    # joined body IS the only body, so nothing about the existing path moves.
    spawn = parse_message("", POKEMON_MAP, embeds=[embed(description=GASTLY_SPAWN)])

    assert spawn is not None
    assert spawn.dex_number == 92
    assert spawn.cp == 1141
    assert spawn.iv_pct == 100.0
    assert warnings_in(caplog) == []


def test_h_an_unresolvable_multi_embed_message_falls_back_to_the_joined_body(caplog):
    # When no single embed resolves, the joined body is still tried last, so the
    # ambiguity and structured-unknown branches see exactly the text they did
    # before. Two different species across two embeds is a real ambiguity.
    spawn = parse_message(
        "",
        POKEMON_MAP,
        embeds=[embed(description=":gastly:"), embed(description=":raichu: :Iv: 90.00 (14/14/13)")],
    )

    assert spawn is None
    assert [r.event_name for r in warnings_in(caplog)] == ["multiple_pokemon_shortcodes"]
