"""Parse community spawn messages into the ParsedSpawn contract.

Story 2.1 owns the contract and species resolution; 02.2 (IV/CP/variant flags),
02.3 (PvP/despawn) and 02.4 (form/costume ids + base fall-through) fill it in;
02.5 adds embed text extraction and the parser-drought alarm. The contract is
complete at 22 fields - later epics read it, none extend it.

Pure by design: no network, no DB, no file I/O, no discord.py import. Text in,
value object out. The caller supplies message.embeds and the context;
extract_message_text walks the embeds here, by duck typing (getattr only), so
the walk lives at the single parse call site without the module ever importing
discord.py (02.5, superseding the 02.1 note that put the walk in the caller).
"""

import logging
import re
import unicodedata
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

log = logging.getLogger("bot.parser")

# Every emoji shortcode token in the message, in document order. Tokenizing is
# O(tokens) rather than O(catalog), and unlike a scan-once-per-catalog-name
# loop it can still see a second species after finding the first - which is
# what makes the ambiguity rejection below possible at all.
_SHORTCODE_RE = re.compile(r":([a-z0-9_\-]+):")

# Upper bound on the suffix-strip fall-through in _resolve_species (02.4). The
# loop is quadratic in segment count - each iteration rebuilds an O(n) join -
# and the bot is single-threaded asyncio, so an absurdly-segmented token would
# block the event loop. The longest token the catalog could ever match is a
# two-segment hyphenated slug plus a two-segment suffix (mr_mime_party_hat), so
# this bound rejects only tokens that could not have resolved anyway.
_MAX_SHORTCODE_SEGMENTS = 8

# Structured-message probe: a message carrying an IV or CP field is a spawn
# even when its species is absent from the catalog. Case-insensitive so a
# drifted-case variant from a community bot update still registers.
_STRUCTURED_MARKER_RE = re.compile(r":(?:iv|cp):", re.IGNORECASE)

# Stat/variant extraction, story 02.2. Case-insensitive on the field markers to
# match _STRUCTURED_MARKER_RE above: a known species carrying a drifted-case
# :IV: resolves as a spawn, so its IV must extract too (PARSE-03).
_IV_RE = re.compile(r":Iv:\s*([\d.]+)\s*\((\d+)/(\d+)/(\d+)\)", re.IGNORECASE)
_CP_RE = re.compile(r":Cp:\s*(\d+)", re.IGNORECASE)
_LV_RE = re.compile(r":Lv:\s*(\d+)", re.IGNORECASE)
# Size labels are captured raw then lower-cased at the one normalisation point,
# so the emitted value is always xxs/xs/xl/xxl. Missing size stays None, never a
# normal sentinel (PARSE-14).
_SIZE_RE = re.compile(r":(XXS|XS|XL|XXL):", re.IGNORECASE)
_SHINY_RE = re.compile(r":shiny:", re.IGNORECASE)
_SHADOW_RE = re.compile(r":shadow:", re.IGNORECASE)
# Weather has two shapes from the community bot: a :<weather>_boosted: shortcode
# or the bare uppercase word BOOSTED. No IGNORECASE flag - matching the literal
# lowercase word boosted in prose would misfire, so BOOSTED stays upper-only
# (PARSE-10). The bare word is \b-anchored so it flips only on the standalone
# token, never as a substring of a larger uppercase word (e.g. UNBOOSTED).
_WEATHER_RE = re.compile(r":(?:cloudy|rainy|sunny|windy|foggy|snowy)_boosted:|\bBOOSTED\b")

# PvP league ranks, story 02.3. Case-insensitive on the marker to match the
# 2.1/2.2 rule (_STRUCTURED_MARKER_RE, _IV_RE et al): a drifted-case :GL: from a
# community bot update still extracts. The digit-only group stops at the first
# non-digit, so :gl: 1 (CP 1500) captures 1 and leaves the parenthetical alone
# (PARSE-15).
_PVP_GL_RE = re.compile(r":gl:\s*(\d+)", re.IGNORECASE)
_PVP_UL_RE = re.compile(r":ul:\s*(\d+)", re.IGNORECASE)
_PVP_ML_RE = re.compile(r":ml:\s*(\d+)", re.IGNORECASE)
# Rank 1 is best. Zero is illegal-but-possible from a buggy upstream and is
# ambiguous (best-ever vs no-data), so it is treated as absent. 4096 is the
# real-world ceiling; anything larger is drift and stored as None (PARSE-09).
PVP_RANK_MIN = 1
PVP_RANK_MAX = 4096

# Despawn, story 02.3. Both forms are anchored to the Despawns keyword so a
# stray parenthetical (an IV 15/15/15 or a gl (CP 1500)) can never fabricate a
# despawn (PARSE-15, AC 4). The minutes form matches 分 and 分後; the absolute
# form is an HH:MM:SS parenthetical on the same line.
_DESPAWN_MIN_RE = re.compile(r"Despawns\s+(\d+)\s*分")
_DESPAWN_HMS_RE = re.compile(r"Despawns[^\n(]*\((\d{1,2}):(\d{2}):(\d{2})\)")

# Stands in for the species on a structured message we cannot identify, so a
# newly released Pokemon is not a multi-day notification blackout. Epic 3
# routes these via watchlist.fallback_notify_on_unknown.
UNKNOWN_POKEMON_NAME = "<unknown>"

# Parser-drought alarm, story 02.5 (PARSE-02, ADR-012 failure mode 3). The one
# failure nobody can write a fixture for in advance is total format drift: every
# message stops parsing at once and the operator notices three quiet days later.
# These are deliberately code constants rather than env vars in v1 - tuning them
# is a redeploy, which is the honest trade for one fewer knob (docs/context/
# env-vars.md). The epic's threshold supersedes PARSE-02's messages_seen > 0:
# compared with a strict >, so the 11th unparsed message in the window is the
# first that can alarm and exactly ten cannot.
DROUGHT_WINDOW_SECONDS = 3600   # one-hour rolling window
DROUGHT_MIN_MESSAGES = 10       # strict >: the 11th unparsed message can alarm
# 02.5 review addition. Message count alone does not describe a drought: eleven
# messages arriving inside eleven milliseconds satisfied the count and fired an
# alarm reading "no messages parsed in the drought window", which then burned
# the once-per-episode latch so a REAL drift minutes later stayed silent. A
# cold-start burst - a multi-part mod announcement, a raid flurry, a backlog
# replay - is exactly that shape. The window must therefore have actually spanned
# time before the count means anything. Ten minutes is a guess in the same way
# DROUGHT_MIN_MESSAGES is, and is expected to need tuning after first production
# contact (docs/context/env-vars.md).
DROUGHT_MIN_ELAPSED_SECONDS = 600


@dataclass(frozen=True, slots=True, kw_only=True)
class ParsedSpawn:
    """One parsed spawn message.

    Frozen because each pipeline stage is pure: the matcher and notifier only
    ever read this. kw_only is load-bearing rather than stylistic - received_at
    is required but declared after defaulted fields, which without kw_only is a
    TypeError at import time. It also makes a transposed-argument bug on a
    22-field object impossible.
    """

    pokemon_name: str
    dex_number: Optional[int]
    form_id: Optional[int] = None       # pokemon_forms.id; None = base form (ADR-005 sentinel)
    costume_id: Optional[int] = None    # pokemon_costumes.id; v1 has no spawn_log column for it
    iv_pct: Optional[float] = None
    iv_atk: Optional[int] = None
    iv_def: Optional[int] = None
    iv_sta: Optional[int] = None
    cp: Optional[int] = None
    level: Optional[int] = None
    is_shiny: bool = False
    is_shadow: bool = False
    weather_boosted: bool = False
    size_label: Optional[str] = None
    pvp_great_rank: Optional[int] = None
    pvp_ultra_rank: Optional[int] = None
    pvp_master_rank: Optional[int] = None
    despawn_time: Optional[datetime] = None
    received_at: datetime
    discord_channel: Optional[str] = None
    discord_message_url: Optional[str] = None
    city: Optional[str] = None


def _match_catalog_key(candidate: str, pokemon_map: dict[str, int]) -> tuple[Optional[int], Optional[str]]:
    """Look one candidate token up: exact key first, then the underscore->hyphen
    retry. Returns (dex_number, catalog_key) or (None, None).

    A Discord custom emoji name cannot contain a hyphen, but pokemon.name_lower
    is the raw PokeAPI slug and roughly a hundred of them are hyphenated:
    mr-mime, ho-oh, porygon-z, tapu-koko, type-null, every Paradox form. So a
    token that misses is retried with underscores mapped to hyphens. No
    stripping happens here - the caller owns the suffix-strip fall-through, and
    every stripped prefix must get its own hyphen retry (Dev Notes 5).
    """
    dex_number = pokemon_map.get(candidate)
    if dex_number is not None:
        return dex_number, candidate
    if "_" in candidate:
        hyphenated = candidate.replace("_", "-")
        dex_number = pokemon_map.get(hyphenated)
        if dex_number is not None:
            return dex_number, hyphenated
    return None, None


def _resolve_species(
    content: str, pokemon_map: dict[str, int]
) -> tuple[dict[int, str], list[dict]]:
    """Map dex number to catalog key for every species named in the message.

    Insertion order is first-appearance order. Keying by dex number rather than
    by token is what collapses a repeated shortcode - or two tokens sharing a
    dex - into a single species instead of a false ambiguity. The value stored
    is the catalog key rather than the raw token, keeping pokemon_name a valid
    name_lower whichever form the message carried.

    Resolution is three steps of strictly increasing permissiveness, in order
    (02.4, retro Decision 2). A token that resolves at an earlier step never
    reaches a later one, so no base or hyphenated species changes behaviour:
      1. exact key lookup in pokemon_map;
      2. the underscore->hyphen retry (steps 1 and 2 both via _match_catalog_key);
      3. if both miss, strip trailing _-segments one at a time, right to left,
         retrying the full lookup on each shorter prefix until one resolves or
         only the first segment is left. raichu_alolan -> raichu; mr_mime_galar
         -> mr_mime -> mr-mime; tauros_paldea_aqua -> tauros. Stripping is
         right-to-left only, so a prefix-qualified token (mega_gengar -> mega)
         does NOT fall through - it stays unresolved (mega/gender out of scope).

    Returns the resolved dict plus the fall-through records that reached a
    species via step 3, each {dex_number, shortcode, pokemon_name, suffix}, so
    parse_message can emit the drift log on the resolved branch alone (it, not
    this pure helper, holds discord_message_url). Records are deduped by
    (dex_number, shortcode), mirroring the dex-keyed collapse of resolved: a
    repeated shortcode is one species, so it is also one drift line. Two
    DIFFERENT suffixes over one species stay two records - they are two distinct
    drift signals (review 2026-07-31).
    """
    resolved: dict[int, str] = {}
    fell_through: list[dict] = []
    seen_fell_through: set[tuple[int, str]] = set()
    for token in _SHORTCODE_RE.findall(content.lower()):
        dex_number, key = _match_catalog_key(token, pokemon_map)
        if dex_number is None and "_" in token:
            segments = token.split("_")
            # Cap the strip loop: it rebuilds an O(n) join per iteration, so an
            # absurdly-segmented token is quadratic on the single-threaded
            # asyncio event loop. The longest real token is a 2-segment
            # hyphenated slug plus a 2-segment suffix (mr_mime_party_hat), so
            # this bound cannot reject anything the catalog could match
            # (review 2026-07-31).
            if len(segments) <= _MAX_SHORTCODE_SEGMENTS:
                for cut in range(len(segments) - 1, 0, -1):
                    dex_number, key = _match_catalog_key("_".join(segments[:cut]), pokemon_map)
                    if dex_number is not None:
                        if (dex_number, token) not in seen_fell_through:
                            seen_fell_through.add((dex_number, token))
                            fell_through.append(
                                {
                                    "dex_number": dex_number,
                                    "shortcode": token,
                                    "pokemon_name": key,
                                    "suffix": "_".join(segments[cut:]),
                                }
                            )
                        break
        if dex_number is None:
            continue
        resolved.setdefault(dex_number, key)
    return resolved, fell_through


def _safe_float(raw: str) -> float | None:
    """float() the captured IV percent, or None if the token will not parse.

    _IV_RE's [\\d.]+ can capture a malformed run (a lone dot, or 1.2.3) that
    still satisfies the surrounding parens, so the conversion is guarded: a
    garbled percentage becomes None instead of raising through parse_message.
    """
    try:
        return float(raw)
    except ValueError:
        return None


def _extract_stats(content: str) -> dict:
    """Pull the ten 02.2-owned fields off a resolved-species message body.

    A pure function of content: it reads no catalog, no context param and no
    seed flag (is_shadow comes from the message, never pokemon.can_be_shadow).

    Independence is the whole point - a real spawn can be shiny AND shadow AND
    weather-boosted AND XXL at once, so each of the four variant signals (shiny,
    shadow, weather, size) is its own unconditional pass with no elif or early
    return chaining one to another (PARSE-04, PARSE-14).

    Nundo is a value, not a miss: the IV fields guard on the match object, never
    on the number, so :Iv: 0.00 (0/0/0) survives as 0.0/0/0/0 rather than being
    swallowed by a truthiness test (PARSE-05). A body with no :Iv: line yields
    four None IV fields and raises nothing (PARSE-03). A matched-but-unparseable
    percentage (a drifted format like 1.2.3) yields iv_pct None rather than a
    ValueError propagating out of parse_message - the parser never crashes on a
    message it otherwise recognised.
    """
    iv = _IV_RE.search(content)
    cp = _CP_RE.search(content)
    lv = _LV_RE.search(content)
    size = _SIZE_RE.search(content)
    return {
        "iv_pct": _safe_float(iv.group(1)) if iv else None,
        "iv_atk": int(iv.group(2)) if iv else None,
        "iv_def": int(iv.group(3)) if iv else None,
        "iv_sta": int(iv.group(4)) if iv else None,
        "cp": int(cp.group(1)) if cp else None,
        "level": int(lv.group(1)) if lv else None,
        "is_shiny": _SHINY_RE.search(content) is not None,
        "is_shadow": _SHADOW_RE.search(content) is not None,
        "weather_boosted": _WEATHER_RE.search(content) is not None,
        "size_label": size.group(1).lower() if size else None,
    }


def _gated_rank(match: re.Match | None) -> int | None:
    """A matched PvP rank, kept only when in [PVP_RANK_MIN, PVP_RANK_MAX].

    Guard on the match for presence, then range-gate the value (PARSE-09): a
    missing marker, a zero, or an out-of-range number all become None. Storing a
    spurious 0 would make Epic 3's 0 <= max_rank test fire a false league
    notification, so the gate is a data-quality guard, not an overflow guard.
    """
    if match is None:
        return None
    rank = int(match.group(1))
    if PVP_RANK_MIN <= rank <= PVP_RANK_MAX:
        return rank
    return None


def _extract_pvp(content: str) -> dict:
    """Pull the three 02.3-owned PvP league ranks off a resolved-species body.

    A pure function of content. Each league is an independent search, so a
    missing marker yields None for that league alone and never disturbs the
    others (PARSE-15). The digit-only capture keeps a trailing (CP 1500)
    parenthetical from leaking into the rank.
    """
    return {
        "pvp_great_rank": _gated_rank(_PVP_GL_RE.search(content)),
        "pvp_ultra_rank": _gated_rank(_PVP_UL_RE.search(content)),
        "pvp_master_rank": _gated_rank(_PVP_ML_RE.search(content)),
    }


def _extract_variant_ids(content: str, form_map: dict[str, int], costume_map: dict[str, int]) -> dict:
    """Resolve form_id and costume_id off a resolved-species message body (02.4).

    Two independent first-hit passes over the same _SHORTCODE_RE tokens: the
    first token present in form_map is form_id, the first present in costume_map
    is costume_id. Independence is the 2.2 house rule - a miss on one leaves the
    other untouched (no elif, no early return), so both, one, or neither can
    resolve on a single body.

    Lookup is exact-token only: the map is authoritative or absent. No hyphen
    retry, no stripping, no fuzzy match, no mutation of the passed maps. An empty
    map (the normal v1 state - no emoji_shortcode column exists, retro
    Decision 2) simply yields None for that id.

    Returns the two ids AND the tokens they came from:
    {form_id, form_shortcode, costume_id, costume_shortcode}. The callers need
    the token for the costume log and for the drift-log suppression, and
    re-deriving it there by a different predicate is how the two scans drift
    apart - selecting by membership (token in costume_map) rather than by value
    picks the wrong token the moment a map carries a None value (review
    2026-07-31). Resolve it once, here, where the id was chosen.
    """
    form_id = costume_id = None
    form_shortcode = costume_shortcode = None
    for token in _SHORTCODE_RE.findall(content.lower()):
        if form_id is None:
            form_id = form_map.get(token)
            if form_id is not None:
                form_shortcode = token
        if costume_id is None:
            costume_id = costume_map.get(token)
            if costume_id is not None:
                costume_shortcode = token
    return {
        "form_id": form_id,
        "form_shortcode": form_shortcode,
        "costume_id": costume_id,
        "costume_shortcode": costume_shortcode,
    }


def _compute_despawn_time(content: str, received_at: datetime) -> Optional[datetime]:
    """Compute a timezone-aware despawn instant off the Despawns line.

    Minutes form wins: Despawns NN分後 is a relative duration, TZ-free and exact,
    despawn = received_at + NN minutes. It clamps an already-passed 0分後 spawn to
    received_at for free - a non-negative timedelta on a known instant can never
    land in the past - which is the only form that expresses PARSE-07 correctly.

    Absolute HH:MM:SS is the fallback, used only when no 分 token is present. The
    wall-clock is built on received_at's date in received_at's own tzinfo (the
    parser has no per-city timezone, ADR-005); if it lands before received_at it
    rolls one day forward (midnight rollover, PARSE-08), with a defensive clamp
    behind that. An out-of-range HH/MM/SS (a garbled 25:00:00) yields None rather
    than a ValueError out of parse_message; no Despawns line at all yields None
    (PARSE-16). The result inherits received_at's tzinfo, so it is tz-aware
    whenever non-None.

    Both numeric paths are magnitude-safe: an absurd upstream minutes count
    (Despawns 999999999999999分後) overflows timedelta, and that OverflowError is
    caught and returned as None rather than raised through parse_message - the
    minutes path gets the same never-crash treatment the HMS range guard gives
    the absolute path.
    """
    minutes = _DESPAWN_MIN_RE.search(content)
    if minutes is not None:
        try:
            return received_at + timedelta(minutes=int(minutes.group(1)))
        except OverflowError:
            return None

    hms = _DESPAWN_HMS_RE.search(content)
    if hms is None:
        return None

    hour, minute, second = int(hms.group(1)), int(hms.group(2)), int(hms.group(3))
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        return None

    # Strip received_at's sub-second component before building and comparing the
    # wall-clock: the absolute form has second resolution, so comparing a
    # second-truncated despawn against a received_at that still carries
    # microseconds (datetime.now(utc) always does) would roll a spawn despawning
    # this very second a full day forward.
    base = received_at.replace(microsecond=0)
    despawn = base.replace(hour=hour, minute=minute, second=second)
    if despawn < base:
        despawn += timedelta(days=1)
    if despawn < base:
        despawn = base
    return despawn


# 02.5 review addition. str.strip() removes only characters where isspace() is
# true, so a content of U+200B ZERO WIDTH SPACE - or U+FEFF, U+2060, U+00AD -
# read as non-empty, won outright, and the embed was never walked: a silent
# blackout on exactly the channels the embed walk exists to unblock. Discord
# users and bots emit these deliberately to force a visually empty message, and
# U+00A0 already fell through because Python does treat it as whitespace, so the
# old behaviour was not even self-consistent. NFKC would fold some of them but
# it runs well after the content-wins decision.
# Spelled with named escapes so the source stays pure ASCII - a literal
# zero-width character here would be invisible in every editor and diff.
_INVISIBLE_BLANKS = (
    "\N{ZERO WIDTH SPACE}"
    "\N{ZERO WIDTH NON-JOINER}"
    "\N{ZERO WIDTH JOINER}"
    "\N{WORD JOINER}"
    "\N{ZERO WIDTH NO-BREAK SPACE}"
    "\N{SOFT HYPHEN}"
)
_BLANK_CONTENT_RE = re.compile(f"^[\\s{_INVISIBLE_BLANKS}]*$")


def extract_message_text(content: str | None, embeds=None) -> str:
    """Return the message body to parse: content when it has any, else the embeds.

    Some community channels post the spawn as an embed with an empty content
    string; without this walk those channels are a silent blackout (BOT-12).
    Content wins outright - embeds are a FALLBACK, not a supplement - so a
    hybrid message carrying both loses the embed. That is faithful to BOT-12
    (if content is empty). Note the reason originally recorded here - that
    concatenating would count one species twice and mint a false ambiguity -
    was WRONG, and test_e_same_species_in_title_and_description_is_one_species
    disproves it: resolution is dex-keyed, so a repeat collapses. The honest
    reason is that the fallback shape is what AC 1 specifies and there are zero
    real captured messages to justify changing it (deferred-work, 02.5 review).
    Blank content counts as empty, and blank means whitespace OR the zero-width
    and format characters Discord uses to force a visually empty message
    (_BLANK_CONTENT_RE) - str.strip() alone missed those and blacked out the
    embed.

    Per embed the walk reads title, description, each field as name + a single
    space + value, footer.text, then author.name, and joins the parts with a
    newline. The single space inside a field is load-bearing: an embed encodes a
    rank as name=:gl: with value=1, and the PvP/stat regexes are queued for a
    \\s* -> [ \\t]* tightening in a future hardening pass (deferred-work, 2.3).
    A newline join would parse today and break the day that pass lands.

    This is a deliberate SUPERSET of the epic's description + field values. Real
    embed spawns put the species shortcode in the title or a field name, which
    the epic's two-item list would drop - losing the one token the whole parse
    depends on. The superset is safe because every extractor is an independent
    field-by-field regex (the PARSE-02 design), so extra text contributes
    nothing unless it carries a marker. It does widen the ambiguity surface: a
    footer like powered by :pikachu:bot can contribute a second species and drop
    the message. Recorded rather than solved - no real captures exist to size a
    deny-list against (Dev Notes 4).

    Duck-typed on purpose: every read is getattr(obj, name, None), so a real
    discord.Embed and a hand-built test double behave identically and this
    module still imports no discord.py. Two facts about discord.py 2.x this
    relies on: Embed.Empty was removed in favour of None, and EmbedProxy
    __getattr__ returns None for any missing attribute, so embed.footer.text is
    None on a footerless embed rather than an AttributeError. Epic 4 passes
    Embed OBJECTS, not raw payload dicts - getattr on a dict returns the
    default, so a dict would silently yield nothing.

    Every part is rendered through an f-string rather than appended raw. Embed
    __init__ stringifies only title, description and url; _footer, _author and
    _fields are assigned straight from the gateway payload and Embed.fields
    wraps them unchanged, so a non-str in any of those positions used to raise
    TypeError: sequence item N: expected str instance out of the join - and only
    ever on the embed-only path, i.e. the channels this walk exists to unblock.

    Callers should pass a list; a single embed is accepted and wrapped, because
    raising for it would defeat the same contract.

    Returns "" (never None) when there is nothing to read, so the caller's falsy
    guard is unchanged.
    """
    if content and not _BLANK_CONTENT_RE.match(content):
        return content

    # A single embed passed where a list was meant used to raise TypeError:
    # 'Embed' object is not iterable, out through on_message. __iter__ is read
    # with getattr like everything else here, so no isinstance and no import.
    if embeds is not None and getattr(embeds, "__iter__", None) is None:
        embeds = (embeds,)

    parts: list[str] = []
    for item in embeds or ():
        for attribute in ("title", "description"):
            value = getattr(item, attribute, None)
            if value:
                parts.append(f"{value}")
        for field in getattr(item, "fields", None) or ():
            pair = [
                f"{piece}"
                for piece in (getattr(field, "name", None), getattr(field, "value", None))
                if piece
            ]
            if pair:
                parts.append(" ".join(pair))
        footer_text = getattr(getattr(item, "footer", None), "text", None)
        if footer_text:
            parts.append(f"{footer_text}")
        author_name = getattr(getattr(item, "author", None), "name", None)
        if author_name:
            parts.append(f"{author_name}")
    return "\n".join(parts)


def _embed_list(content: str | None, embeds) -> tuple:
    """The embeds parse_message will actually read, as a concrete tuple.

    Empty whenever content wins, because then the embeds are never walked and
    per-embed parsing would be answering a question nobody asked. Mirrors
    extract_message_text's own blank-content rule and its single-embed wrap, so
    the two cannot drift apart.
    """
    if content and not _BLANK_CONTENT_RE.match(content):
        return ()
    if embeds is None:
        return ()
    if getattr(embeds, "__iter__", None) is None:
        return (embeds,)
    return tuple(embeds)


def parse_message(
    content: str,
    pokemon_map: dict[str, int],
    *,
    form_map: dict[str, int] | None = None,
    costume_map: dict[str, int] | None = None,
    embeds=None,
    received_at: datetime | None = None,
    discord_channel: str | None = None,
    discord_message_url: str | None = None,
    city: str | None = None,
) -> Optional[ParsedSpawn]:
    """Resolve the species of a spawn message.

    Returns None for non-spawn noise and for ambiguous multi-species messages,
    and a spawn with dex_number None for a structured message whose species is
    not in the catalog. Missing content and an unloaded catalog also return
    None; content stays typed str because a None is a caller bug rather than a
    supported input, but it is survived rather than raised through on_message.

    pokemon_map is {name_lower: dex_number}. received_at defaults to now in UTC
    but stays injectable, which is what lets later parser stories pin it. The
    context arguments are pass-through: city here is advisory display text, and
    is never the authoritative city - that is the channel map (ADR-005).

    form_map / costume_map are optional {shortcode_token: id} dicts (02.4). Both
    default to None, normalised to {} internally, and an empty map is the normal
    v1 state, not a fault: it must never trip the pokemon_map-only empty-catalog
    guard. Epic 4's db.py builds them with exactly this source query and key
    convention, so no env config and no second convention can appear later:

        form_map:    SELECT p.name_lower, f.form_name, f.id
                       FROM pokemon_forms f JOIN pokemon p ON p.dex_number = f.dex_number
                     key = f"{name_lower.replace('-', '_')}_{form_name}"  ->  f.id
        costume_map: SELECT p.name_lower, c.costume_name, c.id
                       FROM pokemon_costumes c JOIN pokemon p ON p.dex_number = c.dex_number
                      WHERE c.active
                     key = f"{name_lower.replace('-', '_')}_{costume_name}"  ->  c.id

    v1 passes neither map (no emoji_shortcode column exists - retro Decision 2),
    so form spawns resolve to the base species via suffix-strip fall-through and
    the composed key above is a convention to be validated against real messages
    before a v2 seed relies on it, not observed fact.

    embeds is the caller's message.embeds (02.5). It is a fallback, not a
    supplement: it is read only when content is empty or whitespace-only. See
    extract_message_text, which is public so that 04.3 can reuse it directly
    when re-parsing an edited message. Passing it here rather than leaving the
    walk to the caller is deliberate - channels.md documents dispatch as ONE
    parse call, so a caller-side walk could be forgotten on on_message and again
    on on_message_edit, and the failure would be silent (BOT-12 again).

    DM-rejection contract (PARSE-18, owned by 04.1 dispatch step 1). The bot
    rejects any message whose message.guild is None BEFORE the parser is
    reached, so a direct message never becomes a spawn and never reaches the
    watchlist. The parser is handed text and can never observe message.guild, so
    this is a contract it relies on rather than a check it makes - and it is why
    discord_message_url may be trusted to be a well-formed guild message link.
    """
    text = extract_message_text(content, embeds)
    # Captured before content is rebound to the normalised body below.
    walked_embeds = _embed_list(content, embeds)

    if not text or not pokemon_map:
        # No text to read, or a catalog that never loaded. Nothing to read
        # covers an empty content with no embeds, and an embed whose
        # description, field values, footer and author are all absent or None.
        # An empty catalog is a bot fault rather than an unknown species:
        # nothing can be identified without it, so the escape hatch below would
        # label every real spawn unknown and invert itself into the alert storm
        # it exists to avoid. Sustained breakage is caught by the hourly
        # no-parse alarm below (ParserDroughtTracker), not by a warn per message.
        return None

    form_map = form_map or {}
    costume_map = costume_map or {}

    if received_at is None:
        received_at = datetime.now(timezone.utc)

    # Normalise once so every downstream regex - species, 02.2 stats, PvP,
    # despawn - reads full-width digits as ASCII (PARSE-06). A no-op on ASCII, so
    # 02.1/02.2 fixtures are unaffected; 02.3 fixture (e) proves it belongs here
    # (both 2.1 and 2.2 explicitly reserved unicodedata for this story).
    content = unicodedata.normalize("NFKC", text)

    resolved, fell_through = _resolve_species(content, pokemon_map)

    # 02.5 review: the walk joins every embed into ONE body with newlines, and
    # every extractor regex uses \s* / \s+, which cross a newline - so a marker
    # in one embed pairs with a value in another, unrelated one. Measured: a
    # :Cp: alone in embed 1 took 9999 from embed 2, and an :Iv: in embed 1 took
    # its digits from embed 2 to fabricate a 100% hundo.
    #
    # The narrow fix: when exactly ONE embed names a species, that embed is
    # unambiguously the spawn and the rest of the joined body can only dilute it,
    # so parse that embed alone. Anything else - no embed resolving, or SEVERAL
    # resolving - falls through to the joined body untouched, because picking one
    # of several would be guessing which embed is the spawn, and this parser
    # never guesses a species (see the multi-species guard below). Content-only
    # and single-embed messages are unaffected either way.
    candidates = []
    for item in walked_embeds:
        body = unicodedata.normalize("NFKC", extract_message_text("", (item,)))
        found, fell = _resolve_species(body, pokemon_map)
        if len(found) == 1:
            candidates.append((body, found, fell))

    if len(candidates) == 1 and len(walked_embeds) > 1:
        content, resolved, fell_through = candidates[0]

    if len(resolved) > 1:
        # Never guess. A wrong species in spawn_log means a notification for
        # the wrong Pokemon.
        log.warning(
            "multiple pokemon shortcodes in one message; skipping",
            extra={
                "event_name": "multiple_pokemon_shortcodes",
                "discord_message_url": discord_message_url,
                "pokemon_names": list(resolved.values()),
            },
        )
        return None

    if not resolved:
        if _STRUCTURED_MARKER_RE.search(content) is None:
            # Plain chat, announcements, empty strings. The high-volume normal
            # path, so it stays silent - a warn per chat message would flood
            # Sentry.
            return None

        log.warning(
            "structured spawn carries no known pokemon shortcode",
            extra={
                "event_name": "unrecognised_pokemon_shortcode",
                "discord_message_url": discord_message_url,
            },
        )
        return ParsedSpawn(
            pokemon_name=UNKNOWN_POKEMON_NAME,
            dex_number=None,
            received_at=received_at,
            discord_channel=discord_channel,
            discord_message_url=discord_message_url,
            city=city,
        )

    dex_number, pokemon_name = next(iter(resolved.items()))
    # Extraction and both 02.4 info events run on the resolved-species return
    # alone. The <unknown> return above and both None returns keep every 02.2,
    # 02.3 and 02.4 field at its default and emit no info: an unidentifiable
    # species has no consumer for IV/PvP/despawn/form/costume, and
    # spawn_log.dex_number is NOT NULL so it cannot even persist (Dev Notes 2).
    variants = _extract_variant_ids(content, form_map, costume_map)
    variant_ids = {"form_id": variants["form_id"], "costume_id": variants["costume_id"]}

    # Drift signal: a form/costume suffix that resolved only by stripping to this
    # base species. Fired on strip SUCCESS for the returned species alone, never
    # on a strip attempt (every real body carries :cloudy_boosted:, which strips
    # to a non-species and stays silent) and never on the None/<unknown> returns.
    #
    # A token the maps resolved is CATALOGUED, not drift, so it is suppressed
    # (review 2026-07-31). pokemon_map holds base species only, so a form token
    # can never resolve at step 1 and always strips - without this, every form
    # spawn would log a drift line the moment Epic 4 supplies the maps, which is
    # the same noise failure fixture (h) exists to prevent. Tested by VALUE, not
    # membership, to stay consistent with _extract_variant_ids.
    for record in fell_through:
        if record["dex_number"] != dex_number:
            continue
        shortcode = record["shortcode"]
        if form_map.get(shortcode) is not None or costume_map.get(shortcode) is not None:
            continue
        log.info(
            "form or costume shortcode fell through to the base species",
            extra={
                "event_name": "variant_shortcode_fell_through",
                "shortcode": record["shortcode"],
                "pokemon_name": record["pokemon_name"],
                "suffix": record["suffix"],
                "discord_message_url": discord_message_url,
            },
        )

    # Costume sighting: costume identity has no v1 consumer (spawn_log has no
    # costume_id column, PARSE-13), so the info log is the operator's only
    # record it was seen. The parser only ever sees the shortcode token and the
    # id, so it logs those; the epic asks for costume_name, resolved downstream
    # from pokemon_costumes (Completion Notes). The token comes back from
    # _extract_variant_ids rather than being re-scanned here, so the id and the
    # shortcode can never name different costumes (review 2026-07-31).
    if variants["costume_id"] is not None:
        log.info(
            "costumed spawn seen; costume identity is not persisted in v1",
            extra={
                "event_name": "costume_spawn_seen",
                "costume_id": variants["costume_id"],
                "costume_shortcode": variants["costume_shortcode"],
                "pokemon_name": pokemon_name,
                "discord_message_url": discord_message_url,
            },
        )

    return ParsedSpawn(
        pokemon_name=pokemon_name,
        dex_number=dex_number,
        **variant_ids,
        **_extract_stats(content),
        **_extract_pvp(content),
        despawn_time=_compute_despawn_time(content, received_at),
        received_at=received_at,
        discord_channel=discord_channel,
        discord_message_url=discord_message_url,
        city=city,
    )


class ParserDroughtTracker:
    """Raise one alarm when the parser stops parsing everything (PARSE-02).

    Total format drift is the one failure mode no fixture can anticipate: the
    community bot changes its layout, every regex misses at once, and the
    operator finds out days later by noticing the silence. Per-message logging
    cannot catch it - a non-spawn message legitimately parses to None - so the
    signal has to be a rolling-window one: messages arrived, none of them
    parsed.

    Per bot session, not per message. parse_message deliberately does NOT drive
    this; it is pure and per-message, while this is session state that Epic 4's
    on_message owns (one tracker on the client, record() called with the result
    of each parse). Wiring it into parse_message would give every caller - and
    every test - an implicit shared counter.

    The clock is injected exactly the way received_at is, so the window logic is
    testable without sleeping.

    Clock robustness, corrected at 02.5 review - the original note here claimed a
    backwards NTP correction was harmless, and measurement showed it was not:

    - Out-of-order timestamps are clamped to the newest already seen, so _seen
      stays ordered and the head-only eviction loop stays valid. Before this, one
      skewed entry parked at the head and blocked eviction of everything expired
      behind it: an alarm fired on a single failed parse that followed nine
      SUCCESSFUL ones.
    - _last_parsed_at moves forward only, so a late-arriving backwards timestamp
      cannot discard the knowledge that a parse succeeded more recently.
    - Naive datetimes are given UTC rather than compared against an aware one,
      which used to raise TypeError out through on_message.

    One clock hazard is NOT solved and is deliberately left recorded rather than
    papered over: a successful parse carrying a timestamp far in the FUTURE
    suppresses the alarm until real time passes it by a whole window, because
    cutoff and _last_parsed_at advance together. Only a monotonic clock source
    fixes that, and the injected-datetime API is what makes AC 4's window logic
    testable. See deferred-work.md, 02.5 review.
    """

    def __init__(self) -> None:
        # Timestamps only, and bounded. The decision only ever asks whether MORE
        # than DROUGHT_MIN_MESSAGES are in-window, so a maxlen one past the
        # threshold answers it exactly: once an eleventh in-window entry
        # arrives, dropping the oldest cannot change the answer. Storing a
        # per-entry parsed flag instead would make the bound lossy - hence
        # _last_parsed_at as a separate scalar (Dev Notes, AC 4).
        self._seen: deque[datetime] = deque(maxlen=DROUGHT_MIN_MESSAGES + 1)
        self._last_parsed_at: datetime | None = None
        # Once-per-WINDOW latch, not once-per-process. A drought means every
        # subsequent message also fails, so without a latch the operator gets one
        # Sentry event per message - 2.4's anti-noise lesson. But the original
        # boolean re-armed only on a successful parse, which by definition never
        # comes during a real format drift: a permanently broken parser alarmed
        # exactly once for the life of the process, and if that single event was
        # lost (Sentry rate limit, or Sentry not yet initialised - 04.1 owns
        # init) the operator was back to noticing three quiet days later. Storing
        # the instant instead re-arms it after a full window: one alarm an hour
        # is a heartbeat, not noise (02.5 review).
        self._alarmed_at: datetime | None = None
        # True count of consecutive unparsed messages, reset by any parse.
        # messages_seen used to report len(self._seen), which the maxlen pins at
        # exactly DROUGHT_MIN_MESSAGES + 1 at the only point it is ever read - so
        # the field was a restatement of a constant and the test asserting it was
        # a tautology. An int is O(1); 2.4's review objected to an unbounded
        # STRUCTURE, which this is not.
        self._unparsed_streak = 0
        # When the current failing streak began, so the elapsed floor measures
        # how long the parser has actually been dry rather than how long the
        # last handful of messages happened to take.
        self._streak_started_at: datetime | None = None

    def record(self, *, parsed: bool, now: datetime | None = None) -> bool:
        """Record one message outcome. True only on the firing transition.

        True is returned at most once per DROUGHT_WINDOW_SECONDS while a drought
        lasts, and the latch resets immediately on a successful parse.
        """
        if now is None:
            now = datetime.now(timezone.utc)
        elif now.tzinfo is None:
            # A naive datetime used to reach the comparisons below and raise
            # TypeError out through on_message. UTC is the only defensible
            # reading: every timestamp this class generates itself is UTC.
            now = now.replace(tzinfo=timezone.utc)

        # Clamp to the newest entry already recorded. The eviction below walks
        # the head only, which is correct exactly while _seen is ordered, and
        # record() has no way to stop a caller handing it a skewed clock.
        if self._seen and now < self._seen[-1]:
            now = self._seen[-1]

        self._seen.append(now)

        # Evict before every decision. The comparison is inclusive, so an entry
        # exactly DROUGHT_WINDOW_SECONDS old has left the window.
        cutoff = now - timedelta(seconds=DROUGHT_WINDOW_SECONDS)
        while self._seen and self._seen[0] <= cutoff:
            self._seen.popleft()

        if parsed:
            # No forward-only guard is needed here: the clamp above makes now
            # non-decreasing across calls, so this can never move backwards.
            # A guard was written and then removed when its negative control
            # reddened nothing - it was unreachable, which is worse than absent
            # because it implies a hazard is being handled twice.
            self._last_parsed_at = now
            self._alarmed_at = None
            self._unparsed_streak = 0
            self._streak_started_at = None
            return False

        if self._unparsed_streak == 0:
            self._streak_started_at = now
        self._unparsed_streak += 1

        # Re-arm a window after the last alarm, so a permanent drift keeps
        # reporting once an hour instead of falling silent after one event.
        if self._alarmed_at is not None and self._alarmed_at > cutoff:
            return False

        # The condition is no successful parse in the window, not this message
        # failed: one good parse in the last hour means the format still works
        # and the rest were ordinary non-spawn chatter.
        if self._last_parsed_at is not None and self._last_parsed_at > cutoff:
            return False

        if len(self._seen) <= DROUGHT_MIN_MESSAGES:
            return False

        # Count alone is not a drought. Eleven messages inside eleven
        # milliseconds satisfied it and fired an alarm claiming an empty hour,
        # which then burned the latch and masked a real drift (02.5 review).
        # Measured from the START of the failing streak, not across the deque:
        # the deque holds only the last DROUGHT_MIN_MESSAGES + 1 entries, so on a
        # channel busier than one message a minute its span is permanently under
        # the floor and the alarm could never fire at all.
        if (
            self._streak_started_at is None
            or (now - self._streak_started_at).total_seconds() < DROUGHT_MIN_ELAPSED_SECONDS
        ):
            return False

        self._alarmed_at = now
        log.warning(
            "no messages parsed in the drought window; community bot format may have changed",
            extra={
                "event_name": "parser_drought",
                "messages_seen": self._unparsed_streak,
                "window_seconds": DROUGHT_WINDOW_SECONDS,
            },
        )
        return True
