"""Parse community spawn messages into the ParsedSpawn contract.

Story 2.1 owns the contract and species resolution. Every field is declared
here, but the ones owned by later parser stories (02.2 IV/CP/variant flags,
02.3 PvP/despawn, 02.4 forms) are left at their defaults on purpose.

Pure by design: no network, no DB, no file I/O, no discord.py import. Text in,
value object out. The caller (02.5) walks the embed and supplies the context.
"""

import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

log = logging.getLogger("bot.parser")

# Every emoji shortcode token in the message, in document order. Tokenizing is
# O(tokens) rather than O(catalog), and unlike a scan-once-per-catalog-name
# loop it can still see a second species after finding the first - which is
# what makes the ambiguity rejection below possible at all.
_SHORTCODE_RE = re.compile(r":([a-z0-9_\-]+):")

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


@dataclass(frozen=True, slots=True, kw_only=True)
class ParsedSpawn:
    """One parsed spawn message.

    Frozen because each pipeline stage is pure: the matcher and notifier only
    ever read this. kw_only is load-bearing rather than stylistic - received_at
    is required but declared after defaulted fields, which without kw_only is a
    TypeError at import time. It also makes a transposed-argument bug on a
    20-field object impossible.
    """

    pokemon_name: str
    dex_number: Optional[int]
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


def _resolve_species(content: str, pokemon_map: dict[str, int]) -> dict[int, str]:
    """Map dex number to catalog key for every species named in the message.

    Insertion order is first-appearance order. Keying by dex number rather than
    by token is what collapses a repeated shortcode - or two tokens sharing a
    dex - into a single species instead of a false ambiguity.

    A Discord custom emoji name cannot contain a hyphen, but pokemon.name_lower
    is the raw PokeAPI slug and roughly a hundred of them are hyphenated:
    mr-mime, ho-oh, porygon-z, tapu-koko, type-null, every Paradox form. So a
    token that misses is retried with underscores mapped to hyphens. The value
    stored is the catalog key rather than the raw token, which keeps
    pokemon_name a valid name_lower whichever form the message carried.
    """
    resolved: dict[int, str] = {}
    for token in _SHORTCODE_RE.findall(content.lower()):
        key = token
        dex_number = pokemon_map.get(key)
        if dex_number is None and "_" in token:
            key = token.replace("_", "-")
            dex_number = pokemon_map.get(key)
        if dex_number is None:
            continue
        resolved.setdefault(dex_number, key)
    return resolved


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


def parse_message(
    content: str,
    pokemon_map: dict[str, int],
    *,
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
    """
    if not content or not pokemon_map:
        # No text to read, or a catalog that never loaded. 02.5 walks the embed,
        # where the description, field values and footer text are all optional
        # and can arrive as None. An empty catalog is a bot fault rather than an
        # unknown species: nothing can be identified without it, so the escape
        # hatch below would label every real spawn unknown and invert itself
        # into the alert storm it exists to avoid. Sustained breakage is caught
        # by the hourly no-parse alarm in ADR-012, not by a warn per message.
        return None

    if received_at is None:
        received_at = datetime.now(timezone.utc)

    # Normalise once so every downstream regex - species, 02.2 stats, PvP,
    # despawn - reads full-width digits as ASCII (PARSE-06). A no-op on ASCII, so
    # 02.1/02.2 fixtures are unaffected; 02.3 fixture (e) proves it belongs here
    # (both 2.1 and 2.2 explicitly reserved unicodedata for this story).
    content = unicodedata.normalize("NFKC", content)

    resolved = _resolve_species(content, pokemon_map)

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
    # Extraction runs on the resolved-species return alone. The <unknown> return
    # above and both None returns keep every 02.2 and 02.3 field at its default:
    # an unidentifiable species has no consumer for IV/PvP/despawn, and
    # spawn_log.dex_number is NOT NULL so it cannot even persist (Dev Notes 2).
    return ParsedSpawn(
        pokemon_name=pokemon_name,
        dex_number=dex_number,
        **_extract_stats(content),
        **_extract_pvp(content),
        despawn_time=_compute_despawn_time(content, received_at),
        received_at=received_at,
        discord_channel=discord_channel,
        discord_message_url=discord_message_url,
        city=city,
    )
