"""
market_universe.py

Builds a per-HUB cached market dataset (full item universe + order books +
liquidity flags + category scope) that both the single-hop arbitrage
scanner and the future multi-hop router read from.

Design decisions this implements (per project discussion):
  1. Fetch is per-HUB, not per-hub-PAIR -- so any route between any two
     (or more) hubs just reads from a shared cache instead of re-fetching.
  2. One order-book fetch per hub per scan run (shared cache/TTL), not
     per item and not per route -- keeps ESI call counts sane even when
     scanning thousands of items across 5 hubs and multi-leg routes.
  3. Liquidity filtering is computed per-item-per-hub once, then reused
     by any route that touches that hub -- not recomputed per pair.
  4. Category/market-group filtering is computed once per scan run and
     shared across every hub and every route.

Integration notes:
  - This replaces the manual item watchlist. build_all_hub_caches() gives
    you every traded item (filtered by category + liquidity) at every hub,
    ready for arbitrage_calculator.py / scan_round_trip to consume instead
    of a hardcoded list.
  - Reuse your existing item-name lookup (already in esi_client.py) to
    resolve type_ids to names for the report/UI -- not duplicated here.
  - Requires aiohttp (pip install aiohttp --break-system-packages if you
    hit externally-managed-environment errors on Windows this usually
    isn't needed -- just `pip install aiohttp`).
  - build_all_hub_caches() is still a normal sync function -- it runs the
    async work internally via asyncio.run(), so your Flask routes and any
    other existing callers don't need to change at all.
"""

import requests
import aiohttp
import asyncio
import json
import os
import random
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from db import get_connection, list_characters, DATA_DIR
from auth import get_token
import app_identity as _app_identity

ESI_BASE = "https://esi.evetech.net/latest"

# THE ONE PLACE A TRADE HUB IS DEFINED.
#
# A hub needs three different ids, and until 2026-11-30 they lived in
# three different modules: the region here, the station in
# station_trading.HUB_STATIONS, the solar system in
# industry_calculator.constants.HUB_SYSTEM_IDS. Each is needed by a
# different endpoint -- market orders are per region, station trading is
# per station, industry cost indices are per system -- so the three
# dicts were not redundant, but having them SEPARATE meant a hub could
# be half-added. A hub present in two of the three would price, rank and
# scan in some places and be silently absent in others.
#
# They are now derived from this, so adding a hub is one entry. The
# three names below are still exported from their old homes, because
# their callers are about regions, stations and systems respectively and
# should not have to know a hub has other ids at all.
#
# The ids are static: NPC stations are never reassigned, and these
# systems and regions have been fixed for the life of the game.
# station_trading._verify_hub_station() checks a hub's resolved station
# NAME against its key the first time it is scanned, so a wrong station
# id here fails loudly rather than quietly scanning somewhere else.
TRADE_HUB_IDS = {
    "Jita":    {"region": 10000002, "system": 30000142, "station": 60003760},
    "Amarr":   {"region": 10000043, "system": 30002187, "station": 60008494},
    "Dodixie": {"region": 10000032, "system": 30002659, "station": 60011866},
    "Rens":    {"region": 10000030, "system": 30002510, "station": 60004588},
    "Hek":     {"region": 10000042, "system": 30002053, "station": 60005686},
    # Added 2026-11-30 at the maintainer's request. IDs read from ESI with
    # `diagnose_blueprint.py --find-hub`, not typed in from memory: both
    # systems have several Federation Navy stations with near-identical
    # names (Oursulaert alone has three "Federation Navy Testing
    # Facilities" on different planets), and the wrong station id does
    # NOT fail loudly -- see this dict's note above.
    #
    # Intaki V (Intaki Prime) - Federation Navy Anchorage, in Placid.
    "Intaki":  {"region": 10000048, "system": 30003788, "station": 60015180},
    # Oursulaert III - Federation Navy Testing Facilities, in Essence.
    # NOT 60011737 (VII - Moon 1) or 60011743 (IV), which carry the same
    # station name on different planets.
    "Oursulaert": {"region": 10000064, "system": 30004969, "station": 60011740},
}

# Hub name -> region id, for market order fetches. Same mapping this
# module has always exported; it is now a view of TRADE_HUB_IDS rather
# than a second list of hubs.
HUBS = {name: ids["region"] for name, ids in TRADE_HUB_IDS.items()}


# Market group NAMES to scope the scan to -- adjust freely. These are the
# categories that make sense to physically haul in a cargo hold. Matched
# against group["name"] from /markets/groups/{id}/.
ALLOWED_CATEGORIES = {
    "Minerals",
    "Ammunition & Charges",
    "Ship Equipment",
    "Ship and Module Modifications",  # rigs, subsystems, mutaplasmids -- confirmed
                                       # via diagnostic to be a real ~1100-item
                                       # top-level category that was previously
                                       # entirely excluded (this is most of what
                                       # was reported missing as "ship modules")
    "Components",
    "Trade Goods",
    "Materials",
    # "Commodities" removed -- diagnostic confirmed no market group anywhere
    # in the ~2100-group tree is actually named this; it was a dead/typo
    # entry contributing 0 items.
}

# --- Base filter thresholds -------------------------------------------------
# These are starting points. Once you've run a few scans and know what looks
# right, treat these as your tuned "base" values -- every function below also
# accepts these as optional arguments, so you can override any of them for a
# single scan (e.g. testing a looser or tighter gross-profit cutoff) without
# editing this file. Both of these are also exposed as adjustable fields on
# the arbitrage scan form (app.py's arbitrage_scan route), so a user can
# loosen/tighten per scan without a code change.
#
# Lowered from the original 3 / 1,000,000 -- those values, combined with
# arbitrage_calculator.MIN_FILL_VALUE_ISK's redesign (see that constant's
# comment), were together excluding most finished modules/equipment from
# the hub-to-hub scanner: modules typically have fewer standing orders per
# side than raw materials/ammo/trade goods do, since players buy them to
# fit rather than resell. 2 orders / 500k ISK still screens out genuinely
# dead listings (a single stale order sitting for weeks) while letting
# thinner-but-real module order books through.
MIN_ORDER_COUNT = 2          # skip items with fewer than this many orders on the relevant side at a hub
MIN_ISK_DEPTH = 500_000      # skip items whose relevant side's depth is worth less than this
MIN_GROSS_PROFIT_PCT = 0.0   # skip items whose best-sell/best-buy spread is below this % (0 = off)

# Named presets for the "Market liquidity" dropdown on the Arbitrage scan
# form -- MIN_ORDER_COUNT/MIN_ISK_DEPTH used to be exposed as two raw
# number fields directly, which meant picking a value required guessing
# whether, say, "500,000 ISK depth" was loose or strict with no point of
# reference. A named preset lets someone reason about the tradeoff
# ("show me more, possibly-thinner opportunities" vs "only show me stuff
# I can safely fill") instead of picking an arbitrary number. "balanced"
# is intentionally identical to MIN_ORDER_COUNT/MIN_ISK_DEPTH above
# (today's already-tuned defaults), so selecting it is a no-op relative to
# leaving these untouched. app.py's arbitrage() route matches a scan's
# saved (min_order_count, min_isk_depth) against these to decide which
# option the dropdown should show as selected on page load -- anything
# that doesn't exactly match one of these three falls back to "custom",
# which reveals the raw fields again for hand-tuning.
LIQUIDITY_PRESETS = {
    "loose": {
        "min_order_count": 1,
        "min_isk_depth": 100_000,
        "label": "Loose -- show more, including thinner markets",
    },
    "balanced": {
        "min_order_count": MIN_ORDER_COUNT,
        "min_isk_depth": MIN_ISK_DEPTH,
        "label": "Balanced (recommended)",
    },
    "strict": {
        "min_order_count": 5,
        "min_isk_depth": 2_000_000,
        "label": "Strict -- only deep, safely-fillable markets",
    },
}

# Skill type IDs behind the cargo-scaling bonuses below -- cross-checked
# against EVE Ref (everef.net/types/<id>, SDE-derived) and the EVE
# University wiki, which agreed on every figure. Each entry notes exactly
# what it does and doesn't bonus, since this area had real surprises:
#
# - GALLENTE_HAULER: the modern name for what used to be called "Gallente
#   Industrial" (same skill, same type ID -- confirmed via the Gallente
#   Freighter skill's own prerequisite listing, which still names it
#   "Gallente Hauler IV"). +5%/level to Iteron Mark V and Nereus's main
#   cargo hold; +10%/level to Kryos/Epithal/Miasmos's OWN specialized
#   hold specifically (Mineral Hold, Ice Hold, Planetary Commodities
#   Hold, Mining Hold respectively) -- NOT their tiny 550 m3 standard
#   cargo hold, which this app doesn't model separately anyway.
# - TRANSPORT_SHIPS: +5%/level to a Deep Space Transport's Fleet Hangar
#   (the 50,000 m3 bay this app uses for Occator -- see its comment
#   below). Confirmed by TWO independent sources (EVE University wiki,
#   eveonlineships.com) that this skill gives Blockade Runners (Viator)
#   NO cargo bonus at all -- it buys warp speed and cloak CPU reduction
#   on that hull instead. HOWEVER (corrected 2026-08-31, the maintainer caught
#   this): Viator's cargo is NOT flat regardless of skills -- it's
#   GALLENTE_HAULER (not Transport Ships) that scales it, same +5%/level
#   to cargo capacity as Iteron Mark V/Nereus, per the same two sources.
#   The dict entry below was wrong to zero this out; only the "Transport
#   Ships doesn't help Viator's cargo" half of the original claim was
#   actually true.
# - GALLENTE_FREIGHTER: +5%/level to both Obelisk and Anshar.
GALLENTE_HAULER_SKILL_TYPE_ID = 3340
TRANSPORT_SHIPS_SKILL_TYPE_ID = 19719
GALLENTE_FREIGHTER_SKILL_TYPE_ID = 20527

# Stock (unfit, zero skills) cargo hold capacities for well-known hauler
# hulls -- offered as extra options in the Arbitrage scan form's "Ship"
# dropdown, alongside whatever the user has saved themselves in the
# cargo_profiles table. base_m3 figures cross-checked against EVE Ref
# (SDE-derived, everef.net/types/<id>) and the EVE University wiki, which
# agreed exactly on every one as of this writing.
#
# skill_type_id/bonus_pct_per_level (None/0 when a hull has no cargo
# skill at all, e.g. Viator) let resolve_ship_cargo_presets() below turn
# base_m3 into an actual skilled number using the character's synced
# character_skills, instead of always showing the flat unskilled hull
# stat. Pick a preset as a starting point either way -- it still won't
# account for cargo expander modules/rigs, which aren't skills and this
# app has no way to know about.
#
# Only Gallente is filled in for now -- add another faction's line here
# the same way when needed (same shape).
SHIP_CARGO_PRESETS = {
    "Gallente": {
        # T1 industrial -- Mark I-IV also exist in-game but Mark V
        # outclasses them once any Gallente Hauler skill is trained at
        # all, so they're skipped here.
        "Iteron Mark V": {"base_m3": 5_800, "skill_type_id": GALLENTE_HAULER_SKILL_TYPE_ID, "skill_name": "Gallente Hauler", "bonus_pct_per_level": 5},
        "Nereus": {"base_m3": 2_700, "skill_type_id": GALLENTE_HAULER_SKILL_TYPE_ID, "skill_name": "Gallente Hauler", "bonus_pct_per_level": 5},
        # T2 Blockade Runner -- single hold, no Fleet Hangar. Scaled by
        # GALLENTE_HAULER (not Transport Ships -- see the comment block
        # above), same +5%/level as the T1 industrials.
        "Viator": {"base_m3": 3_600, "skill_type_id": GALLENTE_HAULER_SKILL_TYPE_ID, "skill_name": "Gallente Hauler", "bonus_pct_per_level": 5},
        # T2 Deep Space Transport. Its own "Cargo Capacity" stat is only
        # 3,900 -- but a DST also has a separate Fleet Hangar (bonused by
        # Transport Ships, see above), which is the bay actually used for
        # general hauling; the small Cargo Hold is typically just
        # ammo/drones/misc while flying, not the payload. Using the Fleet
        # Hangar number here since that's what "how much can this ship
        # haul" actually means for a DST.
        "Occator": {"base_m3": 50_000, "skill_type_id": TRANSPORT_SHIPS_SKILL_TYPE_ID, "skill_name": "Transport Ships", "bonus_pct_per_level": 5},
        "Obelisk": {"base_m3": 440_000, "skill_type_id": GALLENTE_FREIGHTER_SKILL_TYPE_ID, "skill_name": "Gallente Freighter", "bonus_pct_per_level": 5},    # Freighter
        "Anshar": {"base_m3": 137_500, "skill_type_id": GALLENTE_FREIGHTER_SKILL_TYPE_ID, "skill_name": "Gallente Freighter", "bonus_pct_per_level": 5},     # Jump Freighter
    },
}

# Specialized-hold haulers -- each entry is a (ship, specific hold) pair
# rather than one entry per ship, because a single ship can have more
# than one specialized hold of a DIFFERENT size for a DIFFERENT category
# (Kryos has both a Mineral Hold and an Ice Hold), so "pick Kryos" alone
# doesn't determine one cargo number the way it does for the general
# haulers above.
#
# category_names feeds directly into market_universe.build_allowed_type_ids()
# -- the SAME function and cache the normal scan universe is built from --
# to scope a scan down to just the items that would actually fit in that
# hold, instead of the app's normal broad category set. This only works
# because "Materials" (already in ALLOWED_CATEGORIES) turns out to
# already be an ANCESTOR of every category needed here (Minerals, Ice
# Ores, Raw Materials, Gas Clouds Materials, and all five of Planetary
# Materials's children -- Raw/Processed/Refined/Specialized/Advanced
# Planetary Materials -- all nest under it in ESI's market group tree)
# -- confirmed by walking the actual tree, not assumed. That means
# selecting one of these doesn't require fetching any NEW category from
# ESI, just resolving type_ids for a narrower slice of what the default
# scan already covers.
#
# Only the ship's MAIN specialized hold is modeled -- the small 550 m3
# standard cargo hold every one of these ships also has is skipped
# (small enough not to matter for arbitrage-sized hauls), so a
# hold-restricted scan only ever considers items that fit the hold shown.
SPECIALIZED_HOLD_PRESETS = {
    "Gallente": [
        {
            "ship": "Kryos", "hold_name": "Mineral Hold", "base_m3": 50_000,
            "skill_type_id": GALLENTE_HAULER_SKILL_TYPE_ID, "skill_name": "Gallente Hauler", "bonus_pct_per_level": 10,
            "category_names": ["Minerals"],
        },
        {
            "ship": "Kryos", "hold_name": "Ice Hold", "base_m3": 30_000,
            "skill_type_id": GALLENTE_HAULER_SKILL_TYPE_ID, "skill_name": "Gallente Hauler", "bonus_pct_per_level": 10,
            "category_names": ["Ice Ores"],
        },
        {
            # "Planetary Materials" has FIVE child groups in ESI's tree,
            # one per processing tier: Raw (P0), Processed (P1), Refined
            # (P2), Specialized (P3), Advanced (P4). EVE Uni's own
            # "Planetary Commodities" terminology explicitly covers only
            # P1-P4 -- P0 raw resources are called out separately and are
            # NOT considered "commodities" -- so the Epithal's Planetary
            # Commodities Hold is modeled on all four processed tiers,
            # not just P2. (Originally shipped with only "Refined
            # Planetary Materials" i.e. P2 alone -- a gap caught in a
            # follow-up audit of the market tree, corrected here.)
            "ship": "Epithal", "hold_name": "Planetary Commodities Hold", "base_m3": 45_000,
            "skill_type_id": GALLENTE_HAULER_SKILL_TYPE_ID, "skill_name": "Gallente Hauler", "bonus_pct_per_level": 10,
            "category_names": [
                "Processed Planetary Materials",
                "Refined Planetary Materials",
                "Specialized Planetary Materials",
                "Advanced Planetary Materials",
            ],
        },
        {
            # Miasmos's own in-game description: "meant solely for
            # ferrying all types of interstellar ore: ice, gasses and
            # asteroids" -- Raw Materials covers asteroid ore (Standard
            # Ores/Moon Ores) and ice ore (Ice Ores is nested under it);
            # Gas Clouds Materials is a separate sibling group under
            # Materials, added alongside it.
            "ship": "Miasmos", "hold_name": "Mining Hold", "base_m3": 42_000,
            "skill_type_id": GALLENTE_HAULER_SKILL_TYPE_ID, "skill_name": "Gallente Hauler", "bonus_pct_per_level": 10,
            "category_names": ["Raw Materials", "Gas Clouds Materials"],
        },
    ],
}


def _fetch_skill_levels(skill_ids, character_id):
    """
    Shared by resolve_ship_cargo_presets()/resolve_specialized_hold_presets()
    below. Returns (has_synced, levels, verified_names):
      - has_synced: whether character_skills has ever been populated at
        all (distinct from "this particular skill wasn't found in it" --
        see _apply_skill_bonus for why that distinction matters).
      - levels: {skill_type_id: trained_skill_level} for whichever of the
        requested IDs were actually found FOR character_id specifically.
      - verified_names: {skill_type_id: item name}, used to confirm a
        hardcoded skill ID still names the skill it's supposed to before
        a nonzero level from it is ever trusted.

    character_id is REQUIRED (the maintainer, 2026-08-31 -- see arbitrage.html's new
    "Skills from" character dropdown, app.get_arbitrage_skill_character_id).
    character_skills' primary key is (character_id, skill_type_id) -- once
    more than one character is synced, a query that filters only on
    skill_type_id can pull back more than one character's row for the
    SAME skill, and `dict(cur.fetchall())` silently keeps whichever one
    happened to come back last, not necessarily the character actually
    being asked about. Confirmed as a real bug (the maintainer, 2026-08-31): a
    hauler character's own trained level was getting clobbered by a
    second character's untrained 0 for the same skill, entirely
    silently. A None character_id (nobody registered yet) is still
    accepted and just yields no rows, same as any character_id that
    matches nothing.
    """
    if not skill_ids or character_id is None:
        return False, {}, {}

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM character_skills")
    has_synced = (cur.fetchone()[0] or 0) > 0
    levels, verified_names = {}, {}
    if has_synced:
        placeholders = ",".join("?" * len(skill_ids))
        cur.execute(
            f"SELECT skill_type_id, trained_skill_level FROM character_skills "
            f"WHERE character_id = ? AND skill_type_id IN ({placeholders})",
            (character_id, *skill_ids),
        )
        levels = dict(cur.fetchall())
        cur.execute(f"SELECT type_id, name FROM items WHERE type_id IN ({placeholders})", tuple(skill_ids))
        verified_names = dict(cur.fetchall())
    conn.close()
    return has_synced, levels, verified_names


def _apply_skill_bonus(base_m3, skill_id, skill_name, bonus_pct_per_level, has_synced, levels, verified_names):
    """
    Returns (effective_m3, skill_level). skill_level is None when truly
    unknown (character_skills has never been synced, or this preset has
    no scaling skill at all -- e.g. Viator), and 0 when it IS known that
    the skill is untrained -- same "synced-but-absent-means-untrained"
    convention as arbitrage_calculator.get_skill_based_fee_components(),
    not "unknown". Either way the resulting m3 number is identical
    (base_m3, since a 0 level applies a 0% bonus) -- the distinction only
    changes what the UI can honestly say about WHY it's showing the stock
    number.

    A nonzero level is only trusted after confirming the hardcoded
    skill_id's own name still matches skill_name -- same defensive check
    get_skill_based_fee_components() uses, so a wrong ID fails back to
    the stock number instead of silently applying an unrelated skill's
    level. The name check only runs when level > 0, since an untrained
    skill contributes a 0% bonus either way -- nothing to verify.
    """
    if not skill_id or not has_synced:
        return base_m3, None

    level = levels.get(skill_id, 0)
    if level > 0:
        actual_name = (verified_names.get(skill_id) or "").lower()
        expected_name = (skill_name or "").lower()
        if not expected_name or expected_name not in actual_name:
            # Hardcoded ID doesn't name the skill we think it does --
            # don't trust the level, but we DO still know skills are
            # synced, so this stays a "verification failed" case rather
            # than silently pretending to be untrained.
            return base_m3, None

    m3 = int(round(base_m3 * (1 + bonus_pct_per_level * level / 100.0)))
    return m3, level


def resolve_ship_cargo_presets(presets=SHIP_CARGO_PRESETS, character_id=None):
    """
    Turns each preset's base_m3 into character_id's actual skilled
    capacity -- see _apply_skill_bonus() for exactly how. Returns the
    same {faction: {name: ...}} shape as the input, but each leaf becomes
    a dict: {"m3": <effective, int>, "base_m3": <int>, "skill_name": <str
    or None>, "skill_level": <int or None>}.

    character_id picks WHICH character's character_skills rows to read
    (the maintainer, 2026-08-31 -- the Arbitrage page's "Skills from" dropdown lets
    this be any registered character, not just the primary trading one,
    since whoever's actually flying the hauler might not be who places
    the market orders). See _fetch_skill_levels for why this can no
    longer be omitted now that more than one character can have a row
    for the same skill.
    """
    all_skill_ids = {entry["skill_type_id"] for ships in presets.values() for entry in ships.values() if entry["skill_type_id"]}
    has_synced, levels, verified_names = _fetch_skill_levels(all_skill_ids, character_id)

    resolved = {}
    for faction, ships in presets.items():
        resolved[faction] = {}
        for name, entry in ships.items():
            m3, skill_level = _apply_skill_bonus(
                entry["base_m3"], entry["skill_type_id"], entry["skill_name"], entry["bonus_pct_per_level"],
                has_synced, levels, verified_names,
            )
            resolved[faction][name] = {
                "m3": m3,
                "base_m3": entry["base_m3"],
                "skill_name": entry["skill_name"],
                "skill_level": skill_level,
            }
    return resolved


def resolve_specialized_hold_presets(presets=SPECIALIZED_HOLD_PRESETS, character_id=None):
    """
    Same skill-resolution as resolve_ship_cargo_presets(), but for the
    (ship, hold) list shape SPECIALIZED_HOLD_PRESETS uses instead of the
    {name: ...} dict shape -- these need a stable key that distinguishes
    Kryos's two different holds, so each resolved entry is keyed by
    "<ship> -- <hold_name>" instead of just the ship name, and carries its
    category_names through unchanged for the caller to turn into a
    type_id filter.

    character_id -- see resolve_ship_cargo_presets's docstring.
    """
    all_skill_ids = {entry["skill_type_id"] for entries in presets.values() for entry in entries if entry["skill_type_id"]}
    has_synced, levels, verified_names = _fetch_skill_levels(all_skill_ids, character_id)

    resolved = {}
    for faction, entries in presets.items():
        resolved[faction] = []
        for entry in entries:
            m3, skill_level = _apply_skill_bonus(
                entry["base_m3"], entry["skill_type_id"], entry["skill_name"], entry["bonus_pct_per_level"],
                has_synced, levels, verified_names,
            )
            resolved[faction].append({
                "ship": entry["ship"],
                "hold_name": entry["hold_name"],
                "key": f"{entry['ship']} -- {entry['hold_name']}",
                "m3": m3,
                "base_m3": entry["base_m3"],
                "skill_name": entry["skill_name"],
                "skill_level": skill_level,
                "category_names": entry["category_names"],
            })
    return resolved

# --- Category scope cache ----------------------------------------------------
# Market groups barely change day to day, so there's no need to re-walk the
# whole group tree (a few hundred small ESI calls) on every scan run. Cache
# the resulting type_id set to a local JSON file and only refetch once it's
# older than CATEGORY_CACHE_TTL_SECONDS.
# Under DATA_DIR (%APPDATA%\EveTrader\), not next to this file -- see
# db.migrate_legacy_cache_files() for why, and for the one-time move of
# any cache still sitting at the old project-relative path.
CATEGORY_CACHE_PATH = os.path.join(DATA_DIR, "category_cache.json")
CATEGORY_CACHE_TTL_SECONDS = 7 * 24 * 60 * 60  # 1 week -- market groups rarely change

# --- ETag cache for order-book pages -----------------------------------------
# ESI supports conditional requests: send back the ETag we got last time via
# If-None-Match, and if that page hasn't changed, ESI returns a cheap 304
# with no body instead of the full payload. Persisted to disk so it's useful
# across separate runs, not just within one.
ETAG_CACHE_PATH = os.path.join(DATA_DIR, "etag_cache.json")  # DATA_DIR, not next to the code -- see CATEGORY_CACHE_PATH above
ETAG_CACHE_MAX_BYTES = 32 * 1024 * 1024


# No spaces after ':' or ',' -- this file is machine-read only, and at a
# couple hundred MB the pretty-printing whitespace is real megabytes.
_ETAG_JSON_SEPARATORS = (",", ":")


def _load_etag_cache(cache_path=ETAG_CACHE_PATH):
    if not os.path.exists(cache_path):
        return {}
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return {}


def _evict_etag_entries_to_fit(cache, max_bytes):
    """
    Drops entries from `cache`, in place and oldest-first, until its encoded
    size fits in max_bytes.

    Measures each entry's encoded cost ONCE, then evicts against a running
    total. The obvious implementation -- re-encode the whole cache, pop one
    entry, re-encode, repeat -- is quadratic, and this cache gets big enough
    in practice for that to matter enormously. Measured against synthetic
    caches of the real shape (ESI order-book pages, ~1000 orders each):
    9MB took 1.5s, 18MB 5.9s, 34MB 21s, 66MB 81s -- cleanly O(n^2), which
    extrapolates to roughly SIXTEEN MINUTES on the 225MiB cache this app had
    actually accumulated by 2026-09-16.

    That cost lands on a background scan thread, so it wouldn't freeze the
    UI -- the scan would just appear to hang at the very end with a core
    pegged. The nastier part is that nothing is written until the shrink
    finishes, so killing the app while it's grinding leaves the oversized
    file on disk untouched and the NEXT run pays the same sixteen minutes
    over again. One pass to measure plus one to evict is O(n) and does the
    same job in seconds.

    Eviction order is dict insertion order. Python dicts do NOT move a key
    on update, so an entry refreshed many times keeps its original
    position -- this is "least recently ADDED", not a true LRU. That's the
    right shape here anyway: what piles up is entries for regions/pages a
    targeted scan touched once and never looked at again, which are exactly
    the oldest-added ones. (build_all_hub_caches_async already prunes to
    the keys it saw; it's the targeted merge-save path that grows.)
    """
    sizes = {}
    # 2 for the enclosing {}. Each entry costs its encoded key, a ':', its
    # encoded value, and a ',' -- one comma more than a real encoding uses,
    # since the last entry has none. That makes this over-estimate by
    # exactly one byte, which is the safe direction to be wrong in.
    total = 2
    for key, value in cache.items():
        size = (
            len(json.dumps(key, separators=_ETAG_JSON_SEPARATORS).encode("utf-8"))
            + 1
            + len(json.dumps(value, separators=_ETAG_JSON_SEPARATORS).encode("utf-8"))
            + 1
        )
        sizes[key] = size
        total += size

    for key in list(cache):
        if total <= max_bytes:
            break
        del cache[key]
        total -= sizes[key]


def _save_etag_cache(cache, cache_path=ETAG_CACHE_PATH):
    """Persist ETags, capped at ETAG_CACHE_MAX_BYTES (see _evict_etag_entries_to_fit)."""
    encoded = json.dumps(cache, separators=_ETAG_JSON_SEPARATORS).encode("utf-8")
    if len(encoded) > ETAG_CACHE_MAX_BYTES:
        _evict_etag_entries_to_fit(cache, ETAG_CACHE_MAX_BYTES)
        encoded = json.dumps(cache, separators=_ETAG_JSON_SEPARATORS).encode("utf-8")

    # Written as bytes rather than via json.dump(f) so the encoding above
    # isn't thrown away and redone -- at this size that second pass is real
    # seconds. json.dumps defaults to ensure_ascii=True, so `encoded` is
    # pure ASCII and round-trips through _load_etag_cache regardless of the
    # machine's locale.
    with open(cache_path, "wb") as f:
        f.write(encoded)


# ---------------------------------------------------------------------------
# Category scope (computed ONCE per scan run, not per item -- and cached to
# disk so it's not even recomputed every run, see build_allowed_type_ids)
# ---------------------------------------------------------------------------

def fetch_market_group_tree():
    resp = requests.get(f"{ESI_BASE}/markets/groups/", timeout=30,
                        headers=_esi_request_headers())
    resp.raise_for_status()
    return resp.json()  # list of all market_group_ids


def fetch_market_group(group_id):
    resp = requests.get(f"{ESI_BASE}/markets/groups/{group_id}/", timeout=30,
                        headers=_esi_request_headers())
    resp.raise_for_status()
    return resp.json()


def _load_category_cache(allowed_category_names, cache_path, ttl_seconds):
    """Returns cached type_ids if the cache file exists, matches the current
    category selection, and isn't older than ttl_seconds. Otherwise None."""
    if not os.path.exists(cache_path):
        return None
    try:
        with open(cache_path, "r") as f:
            cached = json.load(f)
    except (json.JSONDecodeError, OSError):
        return None

    age = time.time() - cached.get("built_at", 0)
    if age > ttl_seconds:
        return None
    if set(cached.get("categories", [])) != set(allowed_category_names):
        return None  # category selection changed -- cache no longer valid

    return set(cached["type_ids"])


def _save_category_cache(type_ids, allowed_category_names, cache_path):
    with open(cache_path, "w") as f:
        json.dump(
            {
                "built_at": time.time(),
                "categories": sorted(allowed_category_names),
                "type_ids": sorted(type_ids),
            },
            f,
        )


def build_allowed_type_ids(
    allowed_category_names=ALLOWED_CATEGORIES,
    max_workers=10,
    use_cache=True,
    cache_path=CATEGORY_CACHE_PATH,
    cache_ttl_seconds=CATEGORY_CACHE_TTL_SECONDS,
):
    """
    Walks the market group tree once and collects every type_id belonging
    to a group whose name is in allowed_category_names, OR to any
    descendant (child/grandchild/...) of such a group.

    This recursion matters: ESI market groups are hierarchical, and a
    top-level group like "Ammunition & Charges" usually has few or no
    types attached directly to it -- the actual items live several levels
    down in leaf subgroups (e.g. "Ammunition & Charges" -> "Projectile
    Ammo" -> "Small Projectile Ammo"). Matching only the top-level node's
    own `types` list misses almost everything.

    Cheap compared to the order book fetch, but not free -- so by default
    this is cached to disk and reused for up to cache_ttl_seconds before
    being rebuilt. Pass use_cache=False to force a fresh rebuild.
    """
    if use_cache:
        cached = _load_category_cache(allowed_category_names, cache_path, cache_ttl_seconds)
        if cached is not None:
            return cached

    group_ids = fetch_market_group_tree()
    groups = {}  # group_id -> full group dict (name, types, parent_group_id)

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(fetch_market_group, gid): gid for gid in group_ids}
        for future in as_completed(futures):
            group = future.result()
            groups[group["market_group_id"]] = group

    # Build parent -> children map so we can walk down from any matched root.
    children_of = {}
    for gid, group in groups.items():
        parent_id = group.get("parent_group_id")
        children_of.setdefault(parent_id, []).append(gid)

    root_ids = [gid for gid, group in groups.items() if group.get("name") in allowed_category_names]

    allowed_type_ids = set()

    def collect(group_id):
        group = groups[group_id]
        allowed_type_ids.update(group.get("types", []))
        for child_id in children_of.get(group_id, []):
            collect(child_id)

    for root_id in root_ids:
        collect(root_id)

    if use_cache:
        _save_category_cache(allowed_type_ids, allowed_category_names, cache_path)

    return allowed_type_ids


# ---------------------------------------------------------------------------
# Item volumes (fetched ONCE up front for the whole allowed universe, not
# one-at-a-time mid-scan)
# ---------------------------------------------------------------------------
#
# arbitrage_calculator.get_item_volume() has a fallback that hits ESI's
# /universe/types/{id}/ for any type_id missing a cached volume. That
# fallback was fine back when the scanner only covered a small hardcoded
# watchlist (every item had usually already been looked up). Now that the
# scanner covers the full category-scoped universe -- thousands of
# type_ids, most of which the `items` table has never seen because it was
# only ever populated from the character's own transactions/orders -- that
# same fallback fires for nearly every candidate item, synchronously, one
# request at a time, in the middle of the scan loop. That serial network
# fetch is what actually makes a scan feel like it never finishes.
#
# ensure_item_volumes_cached() fetches everything missing concurrently,
# up front, and writes it to the items table so get_item_volume() reads
# from the local cache from then on. Volumes are static per type_id, so
# each item only ever needs to be fetched once, ever.

def _esi_request_headers():
    """
    Identify this app to ESI. See app_identity, which builds the string.

    ESI asks third-party apps to identify themselves; unidentified clients
    can be deprioritized under load, and it also makes this traceable in
    our own logs/proxies if something's misbehaving.

    Originally only used for the small per-item/station/system lookups
    below -- renamed from _TYPE_INFO_HEADERS and reused for the
    aiohttp.ClientSession()s that fetch market orders too (see
    build_all_hub_caches_async / build_region_caches_async), after a
    market-tree audit turned up that those sessions were created with NO
    headers at all, meaning the highest-volume ESI traffic this app
    generates went out under aiohttp's generic default User-Agent
    ("Python/3.x aiohttp/x.x") -- exactly the pattern CCP's own
    rate-limiting devblog calls out as more likely to get deprioritized
    under the market-orders rate limit that went live Feb 24, 2026.

    2026-12-11: WAS A MODULE CONSTANT holding the literal
    "eve-trader-arbitrage-tool (contact: local use only)". That was true
    while this only ever ran on one machine and became wrong the moment a
    build could be handed to someone else. It is a function now so a
    contact typed on the Settings page takes effect on the next request
    instead of at the next restart; app_identity memoises the string, so
    this is not a database read per call.
    """
    return _app_identity.request_headers()


def _fetch_type_info(type_id, timeout=10):
    # 10s instead of a longer timeout: this is a small, static-data
    # lookup that normally answers in well under a second. A straggler
    # that hasn't responded in 10s is much more likely to be a dead
    # connection than a slow-but-fine one, and with thousands of these
    # in flight across a bounded thread pool, a handful of 30s+ stragglers
    # can single-handedly stall the whole batch for minutes. Failing
    # faster here just means that item falls back to the (already
    # existing) per-item fetch in get_item_volume() if it's ever a real
    # candidate, instead of blocking everything else up front.
    resp = requests.get(
        f"{ESI_BASE}/universe/types/{type_id}/", headers=_esi_request_headers(), timeout=timeout
    )
    resp.raise_for_status()
    return resp.json()


def ensure_item_volumes_cached(type_ids, max_workers=20, on_progress=None):
    """
    Given an iterable of type_ids, fetches (name, packaged volume) for any
    that don't already have a cached volume in the items table, in
    parallel, and upserts them. No-ops if everything's already cached.

    This can touch thousands of items the first time it runs for a given
    type_id (nothing to show for it until it's fully done), so progress
    is printed to stdout every few seconds by default -- otherwise this
    step looks indistinguishable from a hang. Pass on_progress(done,
    total, missing_errors) for a custom callback (e.g. to feed the Flask
    scan-progress UI) instead of/alongside the default print.
    """
    type_ids = list({int(t) for t in type_ids})
    if not type_ids:
        return

    conn = get_connection()
    cur = conn.cursor()
    missing = []
    # SQLite caps bound parameters per statement, so chunk the lookup
    # instead of passing all type_ids in one IN (...) clause.
    chunk_size = 900
    for i in range(0, len(type_ids), chunk_size):
        chunk = type_ids[i:i + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        cur.execute(
            f"SELECT type_id FROM items WHERE type_id IN ({placeholders}) AND volume IS NOT NULL",
            chunk,
        )
        cached_ids = {row[0] for row in cur.fetchall()}
        missing.extend(tid for tid in chunk if tid not in cached_ids)
    conn.close()

    total_missing = len(missing)
    if not total_missing:
        return

    print(f"[market_universe] Warming volume cache for {total_missing} never-seen items...", flush=True)

    # Written incrementally (every BATCH_SIZE results, not once at the very
    # end): this can be thousands of requests taking multiple minutes the
    # first time, and it runs in a daemon thread kicked off by the Flask
    # background scan -- if the process is interrupted (a caller's own
    # timeout, Ctrl+C, app restart) partway through, a single end-of-run
    # write would lose everything fetched so far, forcing a full re-fetch
    # next time. Committing in batches means an interrupted run keeps
    # whatever it already finished, and the next call only has to fetch
    # what's still actually missing.
    BATCH_SIZE = 250
    batch = []
    total_fetched = 0
    conn = get_connection()

    def flush_batch():
        nonlocal batch, total_fetched
        if not batch:
            return
        cur = conn.cursor()
        cur.executemany(
            """
            INSERT INTO items (type_id, name, volume)
            VALUES (?, ?, ?)
            ON CONFLICT(type_id) DO UPDATE SET volume = excluded.volume
            """,
            batch,
        )
        conn.commit()
        total_fetched += len(batch)
        batch = []

    done = 0
    errors = 0
    last_report = time.time()
    try:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(_fetch_type_info, tid): tid for tid in missing}
            for future in as_completed(futures):
                tid = futures[future]
                done += 1
                try:
                    data = future.result()
                except requests.exceptions.RequestException:
                    # ESI doesn't have this type_id (or a transient failure) --
                    # skip it. get_item_volume()'s per-item fallback will
                    # still catch it later if it ever becomes a real candidate.
                    errors += 1
                else:
                    volume = data.get("packaged_volume", data.get("volume"))
                    name = data.get("name") or f"type_id {tid}"
                    batch.append((tid, name, volume))
                    if len(batch) >= BATCH_SIZE:
                        flush_batch()

                now = time.time()
                if on_progress:
                    on_progress(done, total_missing, errors)
                elif now - last_report >= 3:
                    print(f"[market_universe]   {done}/{total_missing} volumes fetched ({errors} errors)...", flush=True)
                    last_report = now
    finally:
        flush_batch()
        conn.close()

    print(f"[market_universe] Volume cache warm-up done: {total_fetched} fetched, {errors} errors.", flush=True)


# ---------------------------------------------------------------------------
# Station/structure names (so results can show "where do I go", not just a
# bare numeric location_id)
# ---------------------------------------------------------------------------
#
# NPC station IDs (Jita IV - Moon 4, Amarr VIII, Dodixie IX, Rens VI, Hek
# VIII, and every other in-game NPC station) top out in the low hundred
# millions. Player-owned structures (citadels) are allocated IDs starting
# around 10^12 -- there's no overlap, so a simple numeric threshold reliably
# tells the two apart without an extra lookup.
STRUCTURE_ID_THRESHOLD = 1_000_000_000_000

# Player structures need an authenticated, docking-access-gated lookup
# (esi-universe.read_structures.v1, see auth.SCOPES) to resolve a real
# name -- unlike NPC stations, GET /universe/structures/{id}/ 403s unless
# the token has that scope AND the character currently has docking access
# to that specific structure. A structure that fails (missing scope, no
# access) gets a clear numeric placeholder instead of erroring, and is
# retried periodically (see STRUCTURE_NAME_RETRY_INTERVAL_SECONDS below)
# rather than either hammered every call or stuck unresolved forever once
# one attempt fails -- e.g. right after granting the new scope via
# re-login, or after gaining docking access somewhere new.
STRUCTURE_NAME_RETRY_INTERVAL_SECONDS = 3600
# The maintainer, 2026-09-14: shortened from " (docking access required to see
# name)" -- with the 13-digit structure ID already in the string, the old
# wording pushed rows in the industry tables wide enough to need
# horizontal scrolling to read them.
_STRUCTURE_NAME_UNRESOLVED_SUFFIX = " (no access)"


def condense_location_names(names):
    """
    the maintainer, 2026-09-14: "Can you shorten up how it looks" -- a combined
    blueprint-copy row that spans multiple structures joins their names
    with ", " for display (see production.html's opportunities table).
    When every one of those structures is still unresolved, that naive
    join repeats " (no access)" once per structure -- e.g. "Structure
    #123 (no access), Structure #456 (no access)" -- which is redundant
    and makes an already-long combined row even longer for zero extra
    information. If 2+ names ALL end in the unresolved suffix, strip it
    from each and append it ONCE at the end instead: "Structure #123,
    Structure #456 (no access)". A single unresolved name, or any mix of
    resolved and unresolved names, is left as a plain join -- resolving
    only some of the group isn't safe to summarize the same way, and one
    name has nothing to condense against.
    """
    names = list(names)
    unresolved = [n for n in names if n.endswith(_STRUCTURE_NAME_UNRESOLVED_SUFFIX)]
    if len(unresolved) < 2 or len(unresolved) != len(names):
        return ", ".join(names)
    stripped = [n[: -len(_STRUCTURE_NAME_UNRESOLVED_SUFFIX)] for n in names]
    return ", ".join(stripped) + _STRUCTURE_NAME_UNRESOLVED_SUFFIX


_STATIONS_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS stations (
        location_id       INTEGER PRIMARY KEY,
        name              TEXT NOT NULL,
        system_id         INTEGER,
        is_structure      INTEGER NOT NULL DEFAULT 0,
        last_attempted_at REAL
    )
"""


# The maintainer, 2026-09-14: every past spelling of the unresolved-placeholder
# text, oldest first -- see _migrate_legacy_unresolved_placeholder_text's
# docstring for why this list exists at all and needs a new entry any
# time _STRUCTURE_NAME_UNRESOLVED_SUFFIX's wording changes again.
_LEGACY_STRUCTURE_NAME_UNRESOLVED_SUFFIXES = (
    " (docking access required to see name)",
)


def _ensure_stations_table(conn):
    conn.execute(_STATIONS_TABLE_SQL)
    _migrate_legacy_unresolved_placeholder_text(conn)


def _migrate_legacy_unresolved_placeholder_text(conn):
    """
    the maintainer, 2026-09-14: shortening _STRUCTURE_NAME_UNRESOLVED_SUFFIX's
    wording (see its own comment) introduced a real regression, which is
    what you actually hit as "I don't see a change" / "the refresh timer
    isn't working, it just stays": ensure_station_names_cached decides
    whether an already-cached structure is still eligible for retry via
    `name.endswith(_STRUCTURE_NAME_UNRESOLVED_SUFFIX)`. The moment that
    constant's TEXT changed, every row already sitting in the stations
    table with the OLD suffix baked into its name stopped matching that
    check -- permanently. Not "retry in an hour," not "retry once the
    real 403 clears" -- NEVER retried again, no matter how much real time
    passes, because the stored string no longer looks like an unresolved
    placeholder to this code at all. It isn't "missing" either (there's
    already a row), so it just sits there silently forever with stale
    text. This migration is the fix: rewrite any row still carrying an
    old-format suffix to the CURRENT canonical placeholder text (using
    the same f-string ensure_station_names_cached itself would produce,
    not text surgery on the old string), so it's retry-eligible again
    starting with the very next call. Cheap to run unconditionally --
    the LIKE-free full-table scan below only touches structure rows, and
    once every row is on the current suffix there's nothing left to
    match, so this becomes a no-op read on every later call. Never
    touches a resolved (real) name -- only rows whose name ends with a
    suffix in _LEGACY_STRUCTURE_NAME_UNRESOLVED_SUFFIXES above.
    """
    cur = conn.cursor()
    cur.execute("SELECT location_id, name FROM stations WHERE is_structure = 1")
    updates = []
    for location_id, name in cur.fetchall():
        if name.endswith(_STRUCTURE_NAME_UNRESOLVED_SUFFIX):
            continue  # already current -- nothing to migrate
        for legacy_suffix in _LEGACY_STRUCTURE_NAME_UNRESOLVED_SUFFIXES:
            if name.endswith(legacy_suffix):
                updates.append((f"Structure #{location_id}{_STRUCTURE_NAME_UNRESOLVED_SUFFIX}", location_id))
                break
    if updates:
        cur.executemany("UPDATE stations SET name = ? WHERE location_id = ?", updates)
        conn.commit()


def _fetch_station_info(location_id, timeout=10):
    resp = requests.get(
        f"{ESI_BASE}/universe/stations/{location_id}/", headers=_esi_request_headers(), timeout=timeout
    )
    resp.raise_for_status()
    return resp.json()


def _fetch_structure_info(structure_id, token, timeout=10):
    """
    Authenticated structure-name lookup (GET /universe/structures/{id}/)
    -- unlike _fetch_station_info above, this ESI endpoint requires an
    Authorization header from a token with esi-universe.read_structures.v1
    AND belonging to a character with actual docking access to this
    specific structure (CCP's own authorization check on the endpoint,
    not something this app can pre-validate). Expect this to 403 for any
    structure you can't currently dock at, or if the saved token predates
    this scope being added (see auth.SCOPES' re-login note) -- callers
    should treat that the same as any other RequestException, same
    convention as _fetch_station_info.

    Response shape (per ESI): {name, owner_id, solar_system_id, ...} --
    note solar_system_id, NOT system_id like the NPC station endpoint.
    """
    headers = dict(_esi_request_headers())
    headers["Authorization"] = f"Bearer {token['access_token']}"
    resp = requests.get(
        f"{ESI_BASE}/universe/structures/{structure_id}/", headers=headers, timeout=timeout
    )
    resp.raise_for_status()
    return resp.json()


def _fetch_structure_info_any_character(structure_id, tokens, timeout=10):
    """
    Tries _fetch_structure_info with each of `tokens` in turn, returning
    the first success -- docking access is a property of ONE SPECIFIC
    character (CCP's own per-character authorization check on this ESI
    endpoint), not the account as a whole, so with more than one character
    synced the structure a BPO happens to sit in might only be dockable by
    an alt, not whichever character ensure_station_names_cached used to
    pick. The maintainer, 2026-09-14: "Is there a way to fix the docking access
    required to see name, for player stations that I am docked at and
    have access to?" -- see ensure_station_names_cached's own docstring
    for the (much larger) bug this uncovered underneath that question.

    Raises the LAST character's RequestException if every one fails (403
    for a structure none of them can dock at looks the same as before:
    the caller's own except clause treats it identically either way) --
    or, if `tokens` is empty, a plain RequestException so the caller's
    except-based fallback still applies.

    The maintainer, 2026-09-14: confirmed via temporary diagnostic logging that a
    handful of structures (where the maintainer actually stores blueprints, so he
    can clearly dock there in-game) return a clean, consistent 403
    Forbidden from ESI for EVERY one of his 6 characters. That's not a
    bug in this fallback -- CCP's docking-access check for this specific
    endpoint is apparently NOT the same thing as "can this character fly
    in and dock" (which governs hangar/BPO storage); it looks tied to
    corp-level roles on the structure's OWNER corp, which being able to
    physically dock doesn't grant on its own. No amount of retrying or
    additional character tokens fixes that from this app's side -- see
    ensure_station_names_cached's placeholder text, which is accurate as
    written for structures in that position.
    """
    last_exc = None
    for token in tokens:
        try:
            return _fetch_structure_info(structure_id, token, timeout=timeout)
        except requests.exceptions.RequestException as exc:
            last_exc = exc
    raise last_exc or requests.exceptions.RequestException("no character tokens available")


def ensure_station_names_cached(location_ids, max_workers=20):
    """
    Resolves station/structure names for a batch of location_ids and
    caches them locally -- same pattern as ensure_item_volumes_cached.
    Safe to call with a mix of already-cached and never-seen IDs; only
    fetches what's actually missing, EXCEPT for player structures that
    are cached but still unresolved (still showing the "docking access
    required" placeholder) -- those are retried too, but throttled to
    once every STRUCTURE_NAME_RETRY_INTERVAL_SECONDS per structure (via
    last_attempted_at) rather than on every single call. That throttle
    matters here specifically because station names get resolved eagerly
    for every location a market scan's results touch (see market_browser/
    arbitrage_calculator's callers) -- most of those are structures this
    character has no docking access to and never will, so without a
    backoff this would retry (and 403 against) the same never-resolvable
    structures on every single scan, forever. NPC stations never retry
    once cached -- that lookup is public and doesn't depend on auth/
    access, so even a prior transient failure (falls back to
    "Station #{id}") isn't worth refetching.
    """
    location_ids = list({int(loc) for loc in location_ids if loc})
    if not location_ids:
        return

    now = time.time()
    conn = get_connection()
    _ensure_stations_table(conn)
    cur = conn.cursor()
    missing = []
    retry_structures = []
    chunk_size = 900
    for i in range(0, len(location_ids), chunk_size):
        chunk = location_ids[i:i + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        cur.execute(
            f"SELECT location_id, name, last_attempted_at FROM stations WHERE location_id IN ({placeholders})",
            chunk,
        )
        cached_rows = {row[0]: (row[1], row[2]) for row in cur.fetchall()}
        missing.extend(loc for loc in chunk if loc not in cached_rows)
        for loc, (name, last_attempted_at) in cached_rows.items():
            if (
                loc >= STRUCTURE_ID_THRESHOLD
                and name.endswith(_STRUCTURE_NAME_UNRESOLVED_SUFFIX)
                and (last_attempted_at is None or now - last_attempted_at >= STRUCTURE_NAME_RETRY_INTERVAL_SECONDS)
            ):
                retry_structures.append(loc)
    conn.commit()
    conn.close()

    if not missing and not retry_structures:
        return

    structure_ids = list({loc for loc in missing if loc >= STRUCTURE_ID_THRESHOLD} | set(retry_structures))
    station_ids = [loc for loc in missing if loc < STRUCTURE_ID_THRESHOLD]

    conn = get_connection()
    cur = conn.cursor()

    if structure_ids:
        # allow_interactive=False -- this runs from background refresh
        # threads and ordinary page-view paths alike, same reasoning as
        # get_or_refresh_character_data: it must never pop a login prompt
        # or block waiting on one. No usable token (never logged in yet,
        # or refresh failed) just means every structure below falls
        # straight to the placeholder, same as before this scope existed.
        #
        # The maintainer, 2026-09-14: this used to call get_token(allow_interactive=
        # False) with NO character_id -- get_token has required a
        # character_id since the 2026-08-29 multi-character migration (see
        # its own docstring), so that call has been raising TypeError on
        # every single invocation ever since, silently swallowed by the
        # bare except below into token = None. In other words: structure
        # names have NEVER resolved since that migration, for ANY
        # character, regardless of actual docking access -- not a docking-
        # access problem at all, a plain broken function call. Fixed by
        # actually asking auth for a token per character, and -- since
        # docking access is a property of ONE SPECIFIC character, not the
        # account as a whole -- trying every active character's token
        # against a given structure (via _fetch_structure_info_any_
        # character) until one of them succeeds, primary character first
        # (db.list_characters' own ordering) since that's the most likely
        # candidate but by no means the only one with real access.
        tokens = []
        for character in list_characters(active_only=True):
            try:
                tokens.append(get_token(character["character_id"], allow_interactive=False))
            except Exception:
                continue

        if not tokens:
            # No usable token for ANY character right now -- no ESI
            # request is actually made, so this must NOT count as a real
            # attempt against the retry backoff. Only insert placeholder
            # rows for locations that aren't in the table at all yet
            # (leaving last_attempted_at NULL so they're retried on the
            # very next call once a token becomes available); rows already
            # in retry_structures are left completely untouched, so a
            # genuine prior 403's backoff timer isn't reset by this no-op.
            # Without this distinction, a run of token-less background
            # refreshes (e.g. right after token.json is deleted) stamps
            # every structure's last_attempted_at anyway, which then
            # falsely throttles them for a full hour even after the user
            # logs back in and a real token is available.
            new_ids = [loc for loc in structure_ids if loc in missing]
            if new_ids:
                cur.executemany(
                    """
                    INSERT INTO stations (location_id, name, system_id, is_structure, last_attempted_at)
                    VALUES (?, ?, NULL, 1, NULL)
                    ON CONFLICT(location_id) DO NOTHING
                    """,
                    [(loc, f"Structure #{loc}{_STRUCTURE_NAME_UNRESOLVED_SUFFIX}") for loc in new_ids],
                )
        else:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futures = {
                    pool.submit(_fetch_structure_info_any_character, loc, tokens): loc
                    for loc in structure_ids
                }
                for future in as_completed(futures):
                    loc = futures[future]
                    try:
                        data = future.result()
                    except requests.exceptions.RequestException:
                        name = f"Structure #{loc}{_STRUCTURE_NAME_UNRESOLVED_SUFFIX}"
                        system_id = None
                    else:
                        name = data.get("name") or f"Structure #{loc}"
                        system_id = data.get("solar_system_id")
                    cur.execute(
                        """
                        INSERT INTO stations (location_id, name, system_id, is_structure, last_attempted_at)
                        VALUES (?, ?, ?, 1, ?)
                        ON CONFLICT(location_id) DO UPDATE SET
                            name = excluded.name, system_id = excluded.system_id,
                            last_attempted_at = excluded.last_attempted_at
                        """,
                        (loc, name, system_id, now),
                    )
        conn.commit()

    if station_ids:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(_fetch_station_info, loc): loc for loc in station_ids}
            for future in as_completed(futures):
                loc = futures[future]
                try:
                    data = future.result()
                except requests.exceptions.RequestException:
                    name = f"Station #{loc}"
                    system_id = None
                else:
                    name = data.get("name") or f"Station #{loc}"
                    system_id = data.get("system_id")
                cur.execute(
                    """
                    INSERT INTO stations (location_id, name, system_id, is_structure)
                    VALUES (?, ?, ?, 0)
                    ON CONFLICT(location_id) DO UPDATE SET name = excluded.name, system_id = excluded.system_id
                    """,
                    (loc, name, system_id),
                )
        conn.commit()
    conn.close()


def get_station_name(location_id):
    """Single-lookup convenience -- resolves and caches on demand if this
    particular location_id was never warmed via ensure_station_names_cached."""
    if not location_id:
        return None
    conn = get_connection()
    _ensure_stations_table(conn)
    cur = conn.cursor()
    cur.execute("SELECT name FROM stations WHERE location_id = ?", (location_id,))
    row = cur.fetchone()
    conn.close()
    if row:
        return row[0]

    ensure_station_names_cached([location_id])

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT name FROM stations WHERE location_id = ?", (location_id,))
    row = cur.fetchone()
    conn.close()
    return row[0] if row else f"Station #{location_id}"


# ---------------------------------------------------------------------------
# System security status (so routes can be filtered/labeled by low-sec vs
# high-sec vs null-sec, since the region-wide order book fetch above pulls
# in orders from every station in the region -- not just the trade hub
# station itself, and some trade-hub regions do have low-sec pockets).
# ---------------------------------------------------------------------------

SECURITY_HIGH = "high"
SECURITY_LOW = "low"
SECURITY_NULL = "null"
SECURITY_UNKNOWN = "unknown"
ALL_SECURITY_LEVELS = {SECURITY_HIGH, SECURITY_LOW, SECURITY_NULL}

_SYSTEMS_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS systems (
        system_id       INTEGER PRIMARY KEY,
        name            TEXT,
        security_status REAL
    )
"""


def _ensure_systems_table(conn):
    conn.execute(_SYSTEMS_TABLE_SQL)


def security_label(security_status):
    """
    Standard EVE bucketing: >=0.5 (rounded to 1 decimal, same as the
    in-game display) is high-sec, 0.1-0.4 is low-sec, <=0.0 is null-sec.
    Wormhole space also reports a nominal ~0.0-or-negative security_status
    from this same ESI field, so it falls into "null" here too -- there's
    no separate flag for it.
    """
    if security_status is None:
        return SECURITY_UNKNOWN
    rounded = round(security_status, 1)
    if rounded >= 0.5:
        return SECURITY_HIGH
    if rounded > 0.0:
        return SECURITY_LOW
    return SECURITY_NULL


def _fetch_system_info(system_id, timeout=10):
    resp = requests.get(
        f"{ESI_BASE}/universe/systems/{system_id}/", headers=_esi_request_headers(), timeout=timeout
    )
    resp.raise_for_status()
    return resp.json()


def ensure_system_security_cached(system_ids, max_workers=20):
    """
    Resolves and caches security_status for a batch of system_ids -- same
    lazy-fill pattern as ensure_station_names_cached/ensure_item_volumes_cached.
    Safe to call with a mix of already-cached and never-seen IDs.
    """
    system_ids = list({int(s) for s in system_ids if s})
    if not system_ids:
        return

    conn = get_connection()
    _ensure_systems_table(conn)
    cur = conn.cursor()
    missing = []
    chunk_size = 900
    for i in range(0, len(system_ids), chunk_size):
        chunk = system_ids[i:i + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        cur.execute(f"SELECT system_id FROM systems WHERE system_id IN ({placeholders})", chunk)
        cached_ids = {row[0] for row in cur.fetchall()}
        missing.extend(sid for sid in chunk if sid not in cached_ids)
    conn.commit()
    conn.close()

    if not missing:
        return

    conn = get_connection()
    cur = conn.cursor()
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(_fetch_system_info, sid): sid for sid in missing}
        for future in as_completed(futures):
            sid = futures[future]
            try:
                data = future.result()
            except requests.exceptions.RequestException:
                name = None
                security_status = None
            else:
                name = data.get("name")
                security_status = data.get("security_status")
            cur.execute(
                """
                INSERT INTO systems (system_id, name, security_status)
                VALUES (?, ?, ?)
                ON CONFLICT(system_id) DO UPDATE SET
                    name = excluded.name, security_status = excluded.security_status
                """,
                (sid, name, security_status),
            )
    conn.commit()
    conn.close()


def ensure_location_security_cached(location_ids, max_workers=20):
    """
    Given station/structure location_ids that already have a cached row in
    `stations` (call ensure_station_names_cached first -- this doesn't
    resolve station names itself), resolves and caches the security status
    of each one's system. NPC stations always have a system_id already
    cached; a player structure only has one once its name has actually
    resolved (see STRUCTURE_ID_THRESHOLD above and ensure_station_names_
    cached's docking-access retry logic) -- until then, or if it never
    resolves (no docking access), it simply stays "unknown" instead of
    erroring.
    """
    location_ids = list({int(loc) for loc in location_ids if loc})
    if not location_ids:
        return

    conn = get_connection()
    _ensure_stations_table(conn)
    cur = conn.cursor()
    placeholders = ",".join("?" for _ in location_ids)
    cur.execute(
        f"SELECT system_id FROM stations WHERE location_id IN ({placeholders}) AND system_id IS NOT NULL",
        location_ids,
    )
    system_ids = {row[0] for row in cur.fetchall()}
    conn.close()

    if system_ids:
        ensure_system_security_cached(system_ids, max_workers=max_workers)


def get_location_security(location_id):
    """
    Returns (security_status, label) for a location_id, using whatever's
    already cached (call ensure_location_security_cached first for a
    batch -- this does a single on-demand lookup, no network fallback).
    Returns (None, "unknown") for anything not resolvable: no location_id,
    an uncached station, or a player structure that hasn't resolved a
    system_id yet (no docking access, or the new scope hasn't been
    granted -- see ensure_station_names_cached).
    """
    if not location_id:
        return None, SECURITY_UNKNOWN
    conn = get_connection()
    _ensure_stations_table(conn)
    _ensure_systems_table(conn)
    cur = conn.cursor()
    cur.execute(
        """
        SELECT systems.security_status
        FROM stations
        LEFT JOIN systems ON systems.system_id = stations.system_id
        WHERE stations.location_id = ?
        """,
        (location_id,),
    )
    row = cur.fetchone()
    conn.close()
    security_status = row[0] if row else None
    return security_status, security_label(security_status)


# ---------------------------------------------------------------------------
# Jump distance between two systems (for "profit per jump" on the scanner).
# ESI's route endpoint takes system_ids, not station/location_ids -- these
# helpers read the system_id off the SAME `stations` cache the security
# lookups above use, so nothing extra needs resolving first beyond calling
# ensure_station_names_cached for the location_ids involved.
# ---------------------------------------------------------------------------

_JUMP_ROUTES_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS jump_routes (
        origin_system_id       INTEGER NOT NULL,
        destination_system_id  INTEGER NOT NULL,
        jumps                   INTEGER,
        PRIMARY KEY (origin_system_id, destination_system_id)
    )
"""


def _ensure_jump_routes_table(conn):
    conn.execute(_JUMP_ROUTES_TABLE_SQL)


def get_location_system_id(location_id):
    """
    Single-lookup convenience -- the system_id for an already-cached
    station/structure (call ensure_station_names_cached first for a
    batch). Returns None for anything not resolvable: no location_id, an
    uncached station, or a player structure that hasn't resolved a
    system_id yet (see STRUCTURE_ID_THRESHOLD above).
    """
    if not location_id:
        return None
    conn = get_connection()
    _ensure_stations_table(conn)
    cur = conn.cursor()
    cur.execute("SELECT system_id FROM stations WHERE location_id = ?", (location_id,))
    row = cur.fetchone()
    conn.close()
    return row[0] if row else None


def _fetch_route_jumps(origin_system_id, destination_system_id, timeout=10):
    resp = requests.get(
        f"{ESI_BASE}/route/{origin_system_id}/{destination_system_id}/",
        params={"flag": "shortest"},
        headers=_esi_request_headers(),
        timeout=timeout,
    )
    resp.raise_for_status()
    route = resp.json()  # list of system_ids, origin through destination inclusive
    return max(0, len(route) - 1)


def ensure_jump_counts_cached(system_id_pairs, max_workers=20):
    """
    Given an iterable of (origin_system_id, destination_system_id) pairs,
    resolves and caches the shortest-route jump count for any that aren't
    already cached -- same lazy-fill pattern as everything else in this
    module. Jump counts between two systems never change, so once a pair
    is cached (even as "no route found") it's never refetched.

    Same-system pairs are cached as 0 jumps without a network call.
    """
    pairs = {(int(o), int(d)) for o, d in system_id_pairs if o and d}
    if not pairs:
        return

    same_system = {(o, d) for o, d in pairs if o == d}
    pairs -= same_system

    conn = get_connection()
    _ensure_jump_routes_table(conn)
    cur = conn.cursor()

    if same_system:
        cur.executemany(
            "INSERT OR IGNORE INTO jump_routes (origin_system_id, destination_system_id, jumps) VALUES (?, ?, 0)",
            list(same_system),
        )
        conn.commit()

    missing = []
    for o, d in pairs:
        cur.execute(
            "SELECT 1 FROM jump_routes WHERE origin_system_id = ? AND destination_system_id = ?",
            (o, d),
        )
        if cur.fetchone() is None:
            missing.append((o, d))
    conn.close()

    if not missing:
        return

    conn = get_connection()
    cur = conn.cursor()
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(_fetch_route_jumps, o, d): (o, d) for o, d in missing}
        for future in as_completed(futures):
            o, d = futures[future]
            try:
                jumps = future.result()
            except requests.exceptions.RequestException:
                # No route ESI will compute (e.g. one endpoint is in a
                # disconnected pocket of space) or a transient failure --
                # cache as unknown so this exact pair isn't retried on
                # every future scan; a real transient failure just means
                # this pair shows "--" until something else nudges the
                # cache (a manual DB edit, a schema reset), same tradeoff
                # ensure_station_names_cached already makes for stations.
                jumps = None
            cur.execute(
                """
                INSERT INTO jump_routes (origin_system_id, destination_system_id, jumps)
                VALUES (?, ?, ?)
                ON CONFLICT(origin_system_id, destination_system_id) DO UPDATE SET jumps = excluded.jumps
                """,
                (o, d, jumps),
            )
    conn.commit()
    conn.close()


def get_jump_count(origin_system_id, destination_system_id):
    """
    Returns the cached shortest-route jump count between two systems, or
    None if not resolvable (a missing system_id on either end -- usually
    a player structure) or not yet cached (call ensure_jump_counts_cached
    first for a batch).
    """
    if not origin_system_id or not destination_system_id:
        return None
    if origin_system_id == destination_system_id:
        return 0
    conn = get_connection()
    _ensure_jump_routes_table(conn)
    cur = conn.cursor()
    cur.execute(
        "SELECT jumps FROM jump_routes WHERE origin_system_id = ? AND destination_system_id = ?",
        (origin_system_id, destination_system_id),
    )
    row = cur.fetchone()
    conn.close()
    return row[0] if row else None


# ---------------------------------------------------------------------------
# Stargate connectivity graph -- answers "which systems are within N jumps
# of X?" ESI has no radius-search endpoint for that (the /route/ endpoint
# above is pairwise only -- useless without already knowing a candidate to
# check), so this builds the underlying graph itself out of
# /universe/systems/{id}/ (stargates + NPC stations in that system) and
# /universe/stargates/{id}/ (what system a given stargate leads to),
# permanently caching every edge as it's discovered -- topology never
# changes, same reasoning as jump_routes. Used by
# station_trading.scan_quick_haul.
# ---------------------------------------------------------------------------

_SYSTEM_ADJACENCY_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS system_adjacency (
        system_id           INTEGER NOT NULL,
        neighbor_system_id  INTEGER NOT NULL,
        PRIMARY KEY (system_id, neighbor_system_id)
    )
"""
_SYSTEM_ADJACENCY_RESOLVED_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS system_adjacency_resolved (
        system_id INTEGER PRIMARY KEY
    )
"""


def _ensure_system_adjacency_tables(conn):
    conn.execute(_SYSTEM_ADJACENCY_TABLE_SQL)
    conn.execute(_SYSTEM_ADJACENCY_RESOLVED_TABLE_SQL)


def _fetch_stargate_destination(stargate_id, timeout=10):
    resp = requests.get(
        f"{ESI_BASE}/universe/stargates/{stargate_id}/", headers=_esi_request_headers(), timeout=timeout
    )
    resp.raise_for_status()
    return (resp.json().get("destination") or {}).get("system_id")


def ensure_system_adjacency_cached(system_ids, max_workers=20):
    """
    Resolves and permanently caches each system's direct stargate-hop
    neighbors, plus discovers any NPC stations sitting in it (folded into
    the same /universe/systems/{id}/ call rather than a separate fetch --
    that endpoint returns both "stargates" and "stations" together).
    Newly-discovered station_ids are immediately fed into
    ensure_station_names_cached so get_stations_in_systems can read them
    straight back out of the `stations` table afterward.

    Safe to call with a mix of already-resolved and never-seen system_ids
    -- only fetches what's actually missing, same lazy-fill pattern as
    everything else in this module.
    """
    system_ids = list({int(s) for s in system_ids if s})
    if not system_ids:
        return

    conn = get_connection()
    _ensure_system_adjacency_tables(conn)
    cur = conn.cursor()
    placeholders = ",".join("?" for _ in system_ids)
    cur.execute(
        f"SELECT system_id FROM system_adjacency_resolved WHERE system_id IN ({placeholders})", system_ids
    )
    resolved = {row[0] for row in cur.fetchall()}
    conn.close()
    missing = [sid for sid in system_ids if sid not in resolved]
    if not missing:
        return

    # Phase 1: each unresolved system's own stargate + station list.
    system_data = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(_fetch_system_info, sid): sid for sid in missing}
        for future in as_completed(futures):
            sid = futures[future]
            try:
                system_data[sid] = future.result()
            except requests.exceptions.RequestException:
                system_data[sid] = {}

    # Phase 2: resolve every distinct stargate discovered above, batched
    # across the whole frontier in one parallel burst rather than
    # per-system.
    all_stargate_ids = set()
    for data in system_data.values():
        all_stargate_ids.update(data.get("stargates") or [])

    stargate_destinations = {}
    if all_stargate_ids:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(_fetch_stargate_destination, gid): gid for gid in all_stargate_ids}
            for future in as_completed(futures):
                gid = futures[future]
                try:
                    stargate_destinations[gid] = future.result()
                except requests.exceptions.RequestException:
                    stargate_destinations[gid] = None

    conn = get_connection()
    _ensure_system_adjacency_tables(conn)
    cur = conn.cursor()
    discovered_station_ids = set()
    for sid in missing:
        data = system_data.get(sid) or {}
        for gid in data.get("stargates") or []:
            dest = stargate_destinations.get(gid)
            if dest:
                cur.execute(
                    "INSERT OR IGNORE INTO system_adjacency (system_id, neighbor_system_id) VALUES (?, ?)",
                    (sid, dest),
                )
        discovered_station_ids.update(data.get("stations") or [])
        cur.execute("INSERT OR IGNORE INTO system_adjacency_resolved (system_id) VALUES (?)", (sid,))
    conn.commit()
    conn.close()

    if discovered_station_ids:
        ensure_station_names_cached(discovered_station_ids, max_workers=max_workers)


def get_systems_within_jumps(origin_system_id, max_jumps, max_workers=20):
    """
    BFS out to max_jumps stargate-hops from origin_system_id, resolving
    (and permanently caching) any not-yet-seen part of the graph one hop
    at a time -- so a first-ever call at max_jumps=3 costs a handful of
    batched ESI round trips (one per hop, each covering every system in
    that hop's frontier at once), not one call per system pair. Returns
    {system_id: jumps_from_origin}, including the origin itself at 0.
    """
    if not origin_system_id:
        return {}
    visited = {origin_system_id: 0}
    frontier = {origin_system_id}
    for depth in range(1, max_jumps + 1):
        if not frontier:
            break
        ensure_system_adjacency_cached(frontier, max_workers=max_workers)
        conn = get_connection()
        _ensure_system_adjacency_tables(conn)
        cur = conn.cursor()
        placeholders = ",".join("?" for _ in frontier)
        cur.execute(
            f"SELECT DISTINCT neighbor_system_id FROM system_adjacency WHERE system_id IN ({placeholders})",
            list(frontier),
        )
        neighbors = {row[0] for row in cur.fetchall()}
        conn.close()
        next_frontier = neighbors - visited.keys()
        for sid in next_frontier:
            visited[sid] = depth
        frontier = next_frontier
    return visited


def get_stations_in_systems(system_ids):
    """
    NPC station location_ids sitting in any of the given systems, read
    straight from the `stations` table -- does NOT hit ESI itself. Call
    ensure_system_adjacency_cached (or get_systems_within_jumps, which
    calls it internally) on these systems first if they haven't been
    resolved yet, or this just returns nothing for them.
    """
    system_ids = [s for s in system_ids if s]
    if not system_ids:
        return []
    conn = get_connection()
    _ensure_stations_table(conn)
    cur = conn.cursor()
    placeholders = ",".join("?" for _ in system_ids)
    cur.execute(f"SELECT location_id FROM stations WHERE system_id IN ({placeholders})", system_ids)
    rows = [r[0] for r in cur.fetchall()]
    conn.close()
    return rows


# ---------------------------------------------------------------------------
# system -> constellation -> region resolution. ESI's system endpoint only
# gives constellation_id, not region_id directly -- this is the two-hop
# chain needed to know which regions' order books a jump-radius search
# actually spans (a Quick Haul search can cross into a neighboring region
# near a border system). Both hops are cached permanently -- this mapping
# never changes either.
# ---------------------------------------------------------------------------

_SYSTEM_CONSTELLATIONS_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS system_constellations (
        system_id         INTEGER PRIMARY KEY,
        constellation_id  INTEGER
    )
"""
_CONSTELLATIONS_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS constellations (
        constellation_id INTEGER PRIMARY KEY,
        region_id         INTEGER
    )
"""


def _ensure_region_lookup_tables(conn):
    conn.execute(_SYSTEM_CONSTELLATIONS_TABLE_SQL)
    conn.execute(_CONSTELLATIONS_TABLE_SQL)


def _fetch_constellation_region(constellation_id, timeout=10):
    resp = requests.get(
        f"{ESI_BASE}/universe/constellations/{constellation_id}/", headers=_esi_request_headers(), timeout=timeout
    )
    resp.raise_for_status()
    return resp.json().get("region_id")


def ensure_system_regions_cached(system_ids, max_workers=20):
    """
    Resolves and caches region_id for a batch of system_ids via the
    system -> constellation -> region chain. Safe to call with a mix of
    already-cached and never-seen system_ids.
    """
    system_ids = list({int(s) for s in system_ids if s})
    if not system_ids:
        return

    conn = get_connection()
    _ensure_region_lookup_tables(conn)
    cur = conn.cursor()
    placeholders = ",".join("?" for _ in system_ids)
    cur.execute(f"SELECT system_id FROM system_constellations WHERE system_id IN ({placeholders})", system_ids)
    cached = {row[0] for row in cur.fetchall()}
    conn.close()
    missing = [sid for sid in system_ids if sid not in cached]
    if not missing:
        return

    # Reuses _fetch_system_info (already fetches the whole system object
    # elsewhere in this module) purely for its constellation_id field.
    system_constellation = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(_fetch_system_info, sid): sid for sid in missing}
        for future in as_completed(futures):
            sid = futures[future]
            try:
                system_constellation[sid] = future.result().get("constellation_id")
            except requests.exceptions.RequestException:
                system_constellation[sid] = None

    unresolved_constellations = {cid for cid in system_constellation.values() if cid}
    conn = get_connection()
    _ensure_region_lookup_tables(conn)
    cur = conn.cursor()
    cur.execute(
        f"SELECT constellation_id FROM constellations WHERE constellation_id IN "
        f"({','.join('?' for _ in unresolved_constellations)})" if unresolved_constellations else
        "SELECT constellation_id FROM constellations WHERE 0",
        list(unresolved_constellations),
    )
    already_have = {row[0] for row in cur.fetchall()}
    conn.close()
    unresolved_constellations -= already_have

    constellation_region = {}
    if unresolved_constellations:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(_fetch_constellation_region, cid): cid for cid in unresolved_constellations
            }
            for future in as_completed(futures):
                cid = futures[future]
                try:
                    constellation_region[cid] = future.result()
                except requests.exceptions.RequestException:
                    constellation_region[cid] = None

    conn = get_connection()
    _ensure_region_lookup_tables(conn)
    cur = conn.cursor()
    for cid, region_id in constellation_region.items():
        cur.execute(
            "INSERT OR IGNORE INTO constellations (constellation_id, region_id) VALUES (?, ?)",
            (cid, region_id),
        )
    for sid, cid in system_constellation.items():
        cur.execute(
            "INSERT OR IGNORE INTO system_constellations (system_id, constellation_id) VALUES (?, ?)",
            (sid, cid),
        )
    conn.commit()
    conn.close()


def get_system_region(system_id):
    """
    Cached region_id for a system_id (call ensure_system_regions_cached
    first for a batch). None if not resolvable/not yet cached.
    """
    if not system_id:
        return None
    conn = get_connection()
    _ensure_region_lookup_tables(conn)
    cur = conn.cursor()
    cur.execute(
        """
        SELECT constellations.region_id
        FROM system_constellations
        LEFT JOIN constellations ON constellations.constellation_id = system_constellations.constellation_id
        WHERE system_constellations.system_id = ?
        """,
        (system_id,),
    )
    row = cur.fetchone()
    conn.close()
    return row[0] if row else None


# ---------------------------------------------------------------------------
# Per-hub order book (ONE call sequence per hub, not per item)
# ---------------------------------------------------------------------------

# ESI's market-orders group has been under active, enforced rate limiting
# since Feb 24, 2026 (see developers.eveonline.com's rollout blog and the
# current rate-limiting docs) -- a 429 there is now a real, expected
# response under load, not a freak occurrence. _MAX_RATE_LIMIT_RETRIES
# bounds how many times a single page will back off and retry (honoring
# the server's own Retry-After) before giving up and letting the error
# propagate like any other HTTP failure, same as it always did.
_MAX_RATE_LIMIT_RETRIES = 3
_RATE_LIMIT_RETRY_FALLBACK_SECONDS = 5.0  # used only if ESI omits Retry-After


async def _fetch_json_with_etag(session, url, params, etag_cache, semaphore, seen_keys=None):
    """
    Fetches one page with conditional-request support: if we have a cached
    ETag for this exact URL+params, send it via If-None-Match. A 304
    response means "unchanged" -- reuse the cached body instead of
    re-downloading and re-parsing it.
    Returns (body, headers).

    If seen_keys is given, the cache key for this request is recorded in
    it -- used by build_all_hub_caches_async to prune any etag_cache
    entries that weren't touched by the latest full-universe fetch (e.g.
    pages that no longer exist because an order book shrank), so the
    cache file doesn't grow forever.

    On a 429, backs off for the length of the server's own Retry-After
    header (plus a little jitter, so a whole burst of concurrent pages
    that all got 429'd together don't all retry in the exact same
    instant and immediately trip the limit again) and retries, up to
    _MAX_RATE_LIMIT_RETRIES times. The semaphore slot is released before
    sleeping, so a page backing off doesn't hold up the other pages
    queued behind it.
    """
    cache_key = url + "?" + json.dumps(params, sort_keys=True)
    if seen_keys is not None:
        seen_keys.add(cache_key)
    cached = etag_cache.get(cache_key)
    request_headers = {"If-None-Match": cached["etag"]} if cached else {}

    for attempt in range(_MAX_RATE_LIMIT_RETRIES + 1):
        async with semaphore:
            async with session.get(
                url, params=params, headers=request_headers, timeout=aiohttp.ClientTimeout(total=30)
            ) as resp:
                if resp.status == 304 and cached:
                    return cached["body"], resp.headers

                if resp.status == 429 and attempt < _MAX_RATE_LIMIT_RETRIES:
                    try:
                        delay = float(resp.headers.get("Retry-After"))
                    except (TypeError, ValueError):
                        delay = _RATE_LIMIT_RETRY_FALLBACK_SECONDS
                    delay += random.uniform(0, 1)
                else:
                    resp.raise_for_status()
                    body = await resp.json()
                    etag = resp.headers.get("ETag")
                    if etag:
                        etag_cache[cache_key] = {"etag": etag, "body": body}
                    return body, resp.headers

        # Only reached after a 429 with retries left -- the semaphore
        # slot and response were both released above before sleeping.
        await asyncio.sleep(delay)


async def fetch_region_orders_async(session, region_id, etag_cache, semaphore, seen_keys=None):
    """
    Async, ETag-aware version of the region order-book fetch. Page 1 is
    fetched first to learn the total page count, then all remaining pages
    are fetched concurrently (bounded by semaphore) instead of one at a
    time -- this is the main speedup over the old sequential version.
    """
    url = f"{ESI_BASE}/markets/{region_id}/orders/"
    first_body, headers = await _fetch_json_with_etag(
        session, url, {"order_type": "all", "page": 1}, etag_cache, semaphore, seen_keys
    )
    all_orders = list(first_body)
    total_pages = int(headers.get("X-Pages", 1))

    if total_pages > 1:
        tasks = [
            _fetch_json_with_etag(
                session, url, {"order_type": "all", "page": p}, etag_cache, semaphore, seen_keys
            )
            for p in range(2, total_pages + 1)
        ]
        for body, _ in await asyncio.gather(*tasks):
            all_orders.extend(body)

    return all_orders


def gross_profit_pct(order_entry):
    """
    Best-sell vs best-buy spread at a SINGLE hub, as a %. Not the same as
    cross-hub arbitrage profit -- this is a cheap proxy for "does this item
    ever have room to make money at all," used to filter out items with a
    razor-thin spread before they're even considered for routing.
    Returns None if there isn't a two-sided market to compare.
    """
    if not order_entry["buy"] or not order_entry["sell"]:
        return None
    best_buy = max(o["price"] for o in order_entry["buy"])
    best_sell = min(o["price"] for o in order_entry["sell"])
    if best_buy <= 0:
        return None
    # This is the SPREAD (best_sell - best_buy), not an instant round-trip
    # profit -- you can't buy at best_sell and immediately resell at
    # best_buy for a gain, since best_sell is normally ABOVE best_buy (that
    # gap is the market maker's margin, captured by posting your OWN buy
    # order at/above best_buy and sell order at/below best_sell and
    # waiting for fills, not by taking both sides at once). A previous
    # version of this function computed (best_buy - best_sell) / best_buy,
    # which is the negative of the real spread in the normal case --
    # "room to make money" items scored NEGATIVE and would have been
    # filtered OUT by `pct < min_gross_profit_pct` below, exactly
    # backwards. This one is currently dormant (MIN_GROSS_PROFIT_PCT=0.0
    # skips calling it at all in the default config) but would silently
    # invert this filter for anyone who turns it on, so fixing it now.
    return ((best_sell - best_buy) / best_buy) * 100


def is_liquid(
    order_entry,
    min_order_count=MIN_ORDER_COUNT,
    min_isk_depth=MIN_ISK_DEPTH,
    min_gross_profit_pct=MIN_GROSS_PROFIT_PCT,
):
    """
    Liquidity filter, computed once per item per hub, reused by any route.
    All three thresholds default to the base values above but can be
    overridden per call -- e.g. build_all_hub_caches(min_gross_profit_pct=5)
    to test a tighter cutoff without touching the base config.
    """
    total_orders = len(order_entry["buy"]) + len(order_entry["sell"])
    if total_orders < min_order_count:
        return False

    sell_depth = sum(o["price"] * o["volume_remain"] for o in order_entry["sell"])
    buy_depth = sum(o["price"] * o["volume_remain"] for o in order_entry["buy"])
    if max(sell_depth, buy_depth) < min_isk_depth:
        return False

    if min_gross_profit_pct > 0:
        pct = gross_profit_pct(order_entry)
        if pct is None or pct < min_gross_profit_pct:
            return False

    return True


async def build_hub_cache_async(
    session,
    region_id,
    etag_cache,
    semaphore,
    allowed_type_ids=None,
    min_order_count=MIN_ORDER_COUNT,
    min_isk_depth=MIN_ISK_DEPTH,
    min_gross_profit_pct=MIN_GROSS_PROFIT_PCT,
    seen_keys=None,
):
    """
    Builds {type_id: {"buy": [...], "sell": [...], "liquid": bool}} for one
    hub from an async, ETag-aware fetch of that region's whole order book.
    """
    orders = await fetch_region_orders_async(session, region_id, etag_cache, semaphore, seen_keys)
    cache = {}
    for o in orders:
        tid = o["type_id"]
        if allowed_type_ids is not None and tid not in allowed_type_ids:
            continue
        entry = cache.setdefault(tid, {"buy": [], "sell": []})
        entry["buy" if o["is_buy_order"] else "sell"].append(o)

    for entry in cache.values():
        entry["liquid"] = is_liquid(
            entry,
            min_order_count=min_order_count,
            min_isk_depth=min_isk_depth,
            min_gross_profit_pct=min_gross_profit_pct,
        )

    return cache


async def build_all_hub_caches_async(
    allowed_type_ids=None,
    min_order_count=MIN_ORDER_COUNT,
    min_isk_depth=MIN_ISK_DEPTH,
    min_gross_profit_pct=MIN_GROSS_PROFIT_PCT,
    max_concurrent_requests=20,
):
    """
    Fetches and caches order books for all 5 hubs concurrently -- both
    across hubs AND across each hub's own pages, bounded by a single
    semaphore so ESI doesn't get hit with unbounded concurrency. ETags are
    loaded from disk at the start and saved back at the end, so unchanged
    pages across separate runs get skipped as cheap 304s.

    Every call here fetches ALL hubs (see HUBS), so every cache_key that
    exists right now gets touched by this one run. Before saving, the
    cache is pruned down to just the keys seen during this run -- that
    drops any leftover entries from pages that no longer exist (order
    book shrank, hub removed, etc.), which otherwise accumulate forever
    since entries were only ever added, never removed.
    """
    etag_cache = _load_etag_cache()
    seen_keys = set()
    semaphore = asyncio.Semaphore(max_concurrent_requests)

    async with aiohttp.ClientSession(headers=_esi_request_headers()) as session:
        tasks = {
            name: build_hub_cache_async(
                session,
                region_id,
                etag_cache,
                semaphore,
                allowed_type_ids,
                min_order_count,
                min_isk_depth,
                min_gross_profit_pct,
                seen_keys,
            )
            for name, region_id in HUBS.items()
        }
        results = await asyncio.gather(*tasks.values())

    caches = dict(zip(tasks.keys(), results))
    etag_cache = {k: v for k, v in etag_cache.items() if k in seen_keys}
    _save_etag_cache(etag_cache)
    return caches


def build_all_hub_caches(
    allowed_type_ids=None,
    max_workers=20,
    min_order_count=MIN_ORDER_COUNT,
    min_isk_depth=MIN_ISK_DEPTH,
    min_gross_profit_pct=MIN_GROSS_PROFIT_PCT,
):
    """
    Sync entry point -- everything else in your app (Flask routes, other
    scripts) can keep calling this exactly as before. Internally this now
    runs the async + ETag implementation via asyncio.run(), so callers
    don't need to change to get the speedup.

    `max_workers` is kept as the parameter name for backward compatibility;
    it now controls max concurrent in-flight ESI requests (across all hubs
    and pages combined), not a thread count.

    Returns: {hub_name: {type_id: {"buy", "sell", "liquid"}}}

    To test a different gross-profit cutoff without editing the base
    config, e.g.:
        build_all_hub_caches(allowed_type_ids=allowed, min_gross_profit_pct=8)
    """
    return asyncio.run(
        build_all_hub_caches_async(
            allowed_type_ids=allowed_type_ids,
            min_order_count=min_order_count,
            min_isk_depth=min_isk_depth,
            min_gross_profit_pct=min_gross_profit_pct,
            max_concurrent_requests=max_workers,
        )
    )


async def build_region_caches_async(
    region_ids,
    allowed_type_ids=None,
    min_order_count=MIN_ORDER_COUNT,
    min_isk_depth=MIN_ISK_DEPTH,
    min_gross_profit_pct=MIN_GROSS_PROFIT_PCT,
    max_concurrent_requests=20,
):
    """
    Same per-region order-book fetch as build_all_hub_caches_async, but for
    an arbitrary set of region_ids instead of always all 5 named HUBS --
    used by station_trading.scan_quick_haul, which can need regions beyond
    a hub's own home region when the jump radius spills across a region
    border.

    Unlike build_all_hub_caches_async, this does NOT prune the shared ETag
    cache down to just the keys it touched -- it only ever fetches a
    SUBSET of regions on any given call, so pruning here would wipe out
    the main hub-to-hub scanner's cached ETags for every one of the 5 hubs
    this call didn't happen to touch. It still merges in whatever ETags it
    fetches/refreshes, just never deletes.
    """
    region_ids = list({int(r) for r in region_ids if r})
    if not region_ids:
        return {}

    etag_cache = _load_etag_cache()
    semaphore = asyncio.Semaphore(max_concurrent_requests)

    async with aiohttp.ClientSession(headers=_esi_request_headers()) as session:
        tasks = {
            region_id: build_hub_cache_async(
                session, region_id, etag_cache, semaphore, allowed_type_ids,
                min_order_count, min_isk_depth, min_gross_profit_pct,
                None,  # seen_keys -- deliberately not tracked, see docstring
            )
            for region_id in region_ids
        }
        results = await asyncio.gather(*tasks.values())

    caches = dict(zip(tasks.keys(), results))
    _save_etag_cache(etag_cache)  # merge-save: etag_cache was mutated in place with new/refreshed entries
    return caches


def build_region_caches(
    region_ids,
    allowed_type_ids=None,
    max_workers=20,
    min_order_count=MIN_ORDER_COUNT,
    min_isk_depth=MIN_ISK_DEPTH,
    min_gross_profit_pct=MIN_GROSS_PROFIT_PCT,
):
    """Sync entry point for build_region_caches_async. Returns {region_id: {type_id: {"buy", "sell", "liquid"}}}."""
    return asyncio.run(
        build_region_caches_async(
            region_ids,
            allowed_type_ids=allowed_type_ids,
            min_order_count=min_order_count,
            min_isk_depth=min_isk_depth,
            min_gross_profit_pct=min_gross_profit_pct,
            max_concurrent_requests=max_workers,
        )
    )


def liquid_type_ids(hub_cache):
    """Convenience: just the type_ids at a hub that passed the liquidity filter."""
    return {tid for tid, entry in hub_cache.items() if entry["liquid"]}


def _side_meets_liquidity_bar(orders, min_order_count=MIN_ORDER_COUNT, min_isk_depth=MIN_ISK_DEPTH):
    """
    True if THIS side alone (just a sell-order list, or just a buy-order
    list) clears the order-count and ISK-depth bar on its own.
    """
    if len(orders) < min_order_count:
        return False
    depth = sum(o["price"] * o["volume_remain"] for o in orders)
    return depth >= min_isk_depth


def sell_liquid_type_ids(hub_cache, min_order_count=MIN_ORDER_COUNT, min_isk_depth=MIN_ISK_DEPTH):
    """
    type_ids at this hub whose SELL side alone has enough orders/depth to
    be worth buying from -- independent of how thin or deep the buy side
    happens to be.

    Use this (not liquid_type_ids) when scoring this hub as the ORIGIN of
    an arbitrage leg: buying only ever touches sell orders, so the buy
    side's depth is irrelevant to whether this hub is a usable origin for
    this item. entry["liquid"] blends both sides together (True if EITHER
    side alone clears both thresholds, since the count check sums both
    lists and the depth check takes the max of the two) -- that can mark
    an item liquid at a hub purely because of a strong side you're not
    even going to trade against here, while a thin-but-real opposite side
    silently rides along. Checking just the relevant side directly avoids
    both mistakes: wrongly keeping candidates whose relevant side is
    actually too thin, and wrongly dropping candidates whose relevant
    side is fine but got evaluated alongside a weak irrelevant side.
    """
    return {
        tid for tid, entry in hub_cache.items()
        if _side_meets_liquidity_bar(entry["sell"], min_order_count, min_isk_depth)
    }


def buy_liquid_type_ids(hub_cache, min_order_count=MIN_ORDER_COUNT, min_isk_depth=MIN_ISK_DEPTH):
    """
    type_ids at this hub whose BUY side alone has enough orders/depth to
    be worth selling into. The destination-hub counterpart to
    sell_liquid_type_ids -- see that docstring for why this needs to be
    separate from the blended entry["liquid"] flag.
    """
    return {
        tid for tid, entry in hub_cache.items()
        if _side_meets_liquidity_bar(entry["buy"], min_order_count, min_isk_depth)
    }


if __name__ == "__main__":
    # Quick manual test: build the full dataset and print counts per hub,
    # plus timing so you can see the effect of ETag caching across runs
    # (first run populates etag_cache.json; the next run should be faster
    # for any pages that haven't changed).
    print("Building allowed category scope...")
    t0 = time.time()
    allowed = build_allowed_type_ids()
    print(f"  {len(allowed)} type_ids in allowed categories ({time.time() - t0:.1f}s)")

    print("Building per-hub caches (async, ETag-aware)...")
    t1 = time.time()
    # Once you've settled on base MIN_ORDER_COUNT / MIN_ISK_DEPTH values,
    # you can tighten or loosen just the profit cutoff per run, e.g.:
    #   caches = build_all_hub_caches(allowed_type_ids=allowed, min_gross_profit_pct=5)
    caches = build_all_hub_caches(allowed_type_ids=allowed)
    print(f"  fetched in {time.time() - t1:.1f}s")

    for hub_name, cache in caches.items():
        liquid_count = len(liquid_type_ids(cache))
        print(f"  {hub_name}: {len(cache)} traded items, {liquid_count} liquid")