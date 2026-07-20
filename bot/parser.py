"""Parse community spawn messages into the ParsedSpawn contract.

Story 2.1 owns the contract and species resolution. Every field is declared
here, but the ones owned by later parser stories (02.2 IV/CP/variant flags,
02.3 PvP/despawn, 02.4 forms) are left at their defaults on purpose.

Pure by design: no network, no DB, no file I/O, no discord.py import. Text in,
value object out. The caller (02.5) walks the embed and supplies the context.
"""

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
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
    # above and both None returns keep every 02.2 field at its default: an
    # unidentifiable species has no consumer for IV, and spawn_log.dex_number is
    # NOT NULL so it cannot even persist (Dev Notes 2).
    return ParsedSpawn(
        pokemon_name=pokemon_name,
        dex_number=dex_number,
        **_extract_stats(content),
        received_at=received_at,
        discord_channel=discord_channel,
        discord_message_url=discord_message_url,
        city=city,
    )
