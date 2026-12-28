import db
from db import get_connection, get_primary_character_id, get_setting, set_setting
from undercut_check import get_item_name
import re
import sqlite3
import threading
import time
import requests

import esi_client
import hauler_config
import market_history
import market_universe
import price_tick

# Single source of truth for hub->region mapping now lives in market_universe;
# reuse it here instead of keeping a second copy in sync.
TRADE_HUBS = market_universe.HUBS

# Was 50. That's how many results per hub pair/direction actually reach
# the browser -- results are ranked by profit_per_m3 and truncated to
# this count in scan_hub_against_all() BEFORE the page's click-to-sort
# column headers ever see them, so a route with a huge total net_profit
# but middling ISK/m3 could get discarded server-side before you'd ever
# get the chance to sort by "Net Profit" and find it. Raised to give the
# sort controls a genuinely useful pool to work with -- render-time tested
# up to 500 rows/table (21ms, ~1MB HTML) with no practical cost for a
# local app, so 150 has plenty of headroom.
DEFAULT_TOP_N = 150
# Was 800, sized back when this list came straight out of a per-item ESI
# call and every extra candidate cost a network round-trip. Now that hub
# order books and item volumes are both cached up front (see
# get_or_build_hub_caches), scoring a candidate here is pure in-memory
# arithmetic -- raised well past the old network-bound limit since CPU is
# now the only cost.
#
# Was then raised again from 3000 to 6000 after temporary diagnostic
# logging (added during the arbitrage deep-dive audit) confirmed real
# scans were exceeding 3000 on several hub pairs -- up to 4742 on
# Amarr<->Jita, the busiest pair -- meaning candidates past the cap were
# being dropped by select_route_candidates' quick spread-heuristic BEFORE
# they ever reached the real fill/fee/margin calculation below, on
# exactly the hub pairs with the richest candidate pools. 6000 gives
# headroom above the largest pool actually observed. Full evaluation
# below isn't quite free CPU-only arithmetic either -- get_item_volume()
# opens a fresh sqlite connection per candidate -- but it's cheap
# (~90us/candidate measured), so even the worst observed overage only
# adds ~160ms to one hub-pair/direction.
DEFAULT_ROUTE_CANDIDATE_LIMIT = 6000
MIN_NET_PROFIT = 50.0
MIN_PROFIT_MARGIN = 0.03

# HOW THE TRADE EXITS AT THE FAR END (the maintainer, 2026-10-05: "I haven't been
# hauling, because I have not found the arbitrage page very useful").
#
# Until now this scanner only ever modelled ONE exit: dump the cargo into
# whatever BUY orders already rest at the destination. That is the single
# worst price in that market, and it means a route can only ever surface
# when the gap BETWEEN hubs is wider than the destination's entire
# bid-ask spread -- you buy at the ask and sell at the bid. On anything
# liquid that almost never clears, which is exactly why the page kept
# coming back with nothing worth flying.
#
# EXIT_SELL_ORDER models what a trader actually does with a hauled cargo:
# list it. Revenue becomes the destination's own ask (undercut a touch to
# sit top of book) instead of its bid, and a broker fee appears, because
# an order you LEAVE on the book pays one -- see get_effective_fee_rate
# for why the instant path correctly pays none. The cost of that higher
# price is time, which is what days_to_sell is for: it is computed for
# this exit mode specifically, since "sell it eventually" is only a real
# plan if "eventually" is a number you can see.
EXIT_INSTANT = "instant"
EXIT_SELL_ORDER = "sell_order"
EXIT_MODES = (EXIT_INSTANT, EXIT_SELL_ORDER)
# Sell-order is the DEFAULT, deliberately. The instant exit is still
# right for a fast flip and stays one radio button away, but it is the
# pessimistic bound, not the normal case, and defaulting to it is what
# made this page look like it had nothing to offer.
DEFAULT_EXIT_MODE = EXIT_SELL_ORDER

# Past this, a price at one hub against the price at another is a typo or a
# joke rather than a margin. Station Trading's rule, applied to hauling.
MAX_SANE_PRICE_RATIO = 20

# How many items a scan may ask ESI for the sales history of, for each hub and
# each way. It answers 100 of those a minute, so this is most of what a scan
# with nothing stored spends its time on: every hub, both ways, is 240 of
# them, close to three minutes on 2026-12-25. A scan of one or two hubs asks
# for more, as many as one minute's worth allows, because those need no
# waiting for. See cap_to_daily_volume.
HISTORY_LOOKUPS_EACH_WAY = 20

# HOW MUCH THE FAR END CAN ACTUALLY ABSORB (the maintainer, 2026-10-05: "It appears
# to be asking me to buy large amounts of very slow selling items").
#
# The first cut of the sell-order exit sized every trade by cargo space and
# wallet alone, and then merely REPORTED how long the result would take to
# clear. That is the wrong way round: a hold full of something a hub moves
# five of a day is not a trade, and showing "960 days" next to it doesn't
# make it one -- it still ranked at the top on total profit, because the
# profit was real and only the timescale was absurd.
#
# So the number of days is now a CAP on the quantity, not a note about it:
# a trade is sized to this many days of what the destination genuinely
# trades, and judged on the profit of THAT trade. An item nobody buys
# doesn't produce a smaller opportunity, it stops producing one.
#
# Same mechanism station_trading.scan_margin_trades has used since it was
# written (DEFAULT_MAX_UNITS_DAYS_OF_VOLUME there, 3 days) for exactly the
# same reason -- its own comment: "so a huge isk_budget can't produce a
# 'Max Units' number that's wildly out of proportion to what actually
# trades". 7 rather than 3 here because a haul is a trip you commit to,
# so a week's inventory is a reasonable thing to carry; 0 disables the cap
# and goes back to pure cargo/capital sizing.
#
# It is still OPTIMISTIC, deliberately and knowably: it assumes you capture
# the hub's whole daily turnover of that item, when in reality you share it
# with everyone else listed. Treat it as an upper bound on how fast this
# goes, not a forecast.
DEFAULT_MAX_UNITS_DAYS_OF_VOLUME = 7.0
# Replaces the old MIN_FILL_RATIO / FILL_RATIO_REFERENCE_M3 pair (a unit
# count checked against 20% of a reference 5,000 m3 cargo's worth of
# units). That design was structurally biased by item size: how many
# UNITS a reference cargo holds is inversely proportional to volume/unit,
# so a bulky/cheap item (say 500 m3/unit, most trade goods) only needed
# ~2 units to clear the 20% bar, while a compact/pricier item (say 30
# m3/unit, most T2 modules) needed ~33 units resting on BOTH hubs' order
# books simultaneously -- far more standing depth than finished modules
# usually have, since players buy them to fit a ship, not to resell.
# That's exactly why hub-to-hub scans kept surfacing bulk trade goods,
# ammo, and minerals (which clear a unit-count bar easily) while modules
# and equipment (which don't) got filtered out before their margin was
# ever even checked, regardless of how high that margin was.
#
# Gating on the ISK VALUE the trade actually moves instead removes that
# bias: "3 modules worth 5M ISK each" and "500 units of ammo worth 30k ISK
# each" are both a real, tradeable 15M ISK of depth, and are treated the
# same regardless of how large or small a single unit of the item is.
MIN_FILL_VALUE_ISK = 250_000
# Was 90 -- raised to 300 (5 minutes) to match ESI's own documented
# budget for the market-orders rate-limit group, which went live Feb 24,
# 2026: CCP's own sizing is "enough to fetch every region's orders every
# 5 minutes." At 90s this cache was re-triggering a full 5-hub order
# fetch more than 3x as often as that budget, which risks tripping the
# now-enforced limit under normal use, not just heavy polling. ESI's
# underlying market-order data doesn't refresh faster than this either,
# so nothing fresher was ever available at the old cadence anyway.
HUB_CACHE_TTL_SECONDS = 300
_HUB_CACHE = {"expires_at": 0.0, "data": None}

# Bumped only when _HUB_CACHE is actually rebuilt from ESI below (a real
# fetch), never on a plain TTL-window hit -- this is what lets
# scan_hub_against_all's route-results cache (_ROUTE_RESULTS_CACHE) tell
# "the underlying order books are still the exact snapshot I last scanned"
# apart from "a new snapshot just came in, my old route results are
# stale" without comparing the (potentially large) hub_caches dict itself.
_HUB_CACHE_GENERATION = 0

# {route_cache_key: results_by_hub} -- see scan_hub_against_all's docstring
# for what's in a key. It holds the hubs that have been compared so far, and
# another is added to them when it is asked for.
# Cleared below every time _HUB_CACHE_GENERATION is bumped, since a new
# order-book snapshot invalidates every route computed from the old one.
_ROUTE_RESULTS_CACHE = {}

# Guards the rebuild below (the ESI fetch + all four _HUB_CACHE/
# _HUB_CACHE_GENERATION/_ROUTE_RESULTS_CACHE writes together) against two
# threads racing through the stale/empty check at once -- see
# get_or_build_hub_caches' docstring.
_HUB_CACHE_LOCK = threading.Lock()


def get_or_build_hub_caches(hubs=None):
    """
    Returns the TTL-cached hub order-book snapshot, rebuilding it from ESI if
    it's missing, expired, or has no orders for one of `hubs` (every hub, if
    it isn't said). It can hold more hubs than were asked for, never fewer.

    Double-checked locking: the common case (cache already warm) reads
    _HUB_CACHE without ever touching _HUB_CACHE_LOCK, so a warm cache hit
    from any number of concurrent callers costs nothing beyond the plain
    dict reads it always did. The lock only comes into play once a rebuild
    looks needed -- Flask's dev server (threaded=True) and this app's own
    background scan threads can both reach this function around the same
    moment, and without a lock two threads could each see "stale" at the
    same instant and both kick off market_universe.build_all_hub_caches()
    (a real multi-second ESI fetch across all 5 hubs) concurrently: wasted
    duplicate ESI load with real 429 risk, and _HUB_CACHE_GENERATION's
    bare `+= 1` isn't atomic either, so two racing rebuilds could also step
    on each other and leave the generation counter (and by extension
    _ROUTE_RESULTS_CACHE's invalidation) in an inconsistent state. Holding
    the lock across the whole fetch-and-write, and re-checking freshness
    once inside it, means only the first thread to arrive actually pays for
    the rebuild -- anyone who was waiting on the lock finds the cache
    already fresh when they get in and returns that instead of rebuilding
    again themselves.
    """
    global _HUB_CACHE_GENERATION
    wanted = list(TRADE_HUBS) if hubs is None else list(hubs)

    def good_enough():
        data = _HUB_CACHE["data"]
        return data is not None and time.time() < _HUB_CACHE["expires_at"] and all(hub in data for hub in wanted)

    if good_enough():
        return _HUB_CACHE["data"]

    with _HUB_CACHE_LOCK:
        # Re-check inside the lock -- another thread may have already
        # rebuilt (or be mid-rebuild, in which case this blocks on the
        # lock and then finds fresh data waiting) while this thread was
        # queued to acquire it.
        if good_enough():
            return _HUB_CACHE["data"]

        allowed = market_universe.build_allowed_type_ids()
        # Warm the volume cache for the whole universe BEFORE scanning, so
        # calculate_arbitrage_from_cache()'s get_item_volume() calls hit the
        # local db instead of falling back to a blocking ESI call per item
        # mid-scan (see market_universe.ensure_item_volumes_cached for why
        # that fallback was the real source of "scans take forever").
        market_universe.ensure_item_volumes_cached(allowed)
        # The SAME scan Station Trading and Opportunities use, narrowed to
        # the categories worth hauling, not one of our own. ESI has no way
        # to ask for some categories, so the two were always the same
        # thousand requests: opening both pages inside five minutes spent
        # 4,160 of the 12,000 tokens there are, and held it all twice.
        import station_trading      # lazy: it imports this module
        loaded, expires_at = station_trading.get_or_build_hubs(wanted)
        # And to the hub's own trade station. What EVE hands out is a region:
        # "sell in Dodixie" could be one step under a lone seller six jumps
        # away, in low-sec. At Dodixie the cheapest one is somewhere else for
        # a third of all items (2026-12-26). Station Trading's Quick haul is
        # for what the stations nearby have.
        hub_caches = {hub: station_trading._station_orders(
                          {type_id: entry for type_id, entry in cache.items() if type_id in allowed},
                          market_universe.HUB_STATIONS[hub])
                      for hub, cache in loaded.items()}
        _HUB_CACHE["data"] = hub_caches
        # Expires with the data it is a view of, not five minutes from now.
        _HUB_CACHE["expires_at"] = expires_at
        _HUB_CACHE_GENERATION += 1
        _ROUTE_RESULTS_CACHE.clear()
        return hub_caches


def get_hub_cache_status():
    """
    Read-only snapshot of the shared order-book cache's freshness, for the
    UI's "next scan will pull fresh prices in..." countdown -- doesn't
    build or touch the cache itself (unlike get_or_build_hub_caches),
    just reports on whatever's already there.

    has_data is False before the very first scan of this process's
    lifetime (nothing to count down to yet). seconds_remaining is clamped
    to >= 0 and reads 0 once the window has lapsed -- at that point the
    NEXT scan (of any origin hub) will refetch from ESI and start a new
    5-minute window, same as get_or_build_hub_caches already does; this
    function doesn't change that, it only reports where things stand.
    """
    has_data = _HUB_CACHE["data"] is not None
    expires_at = _HUB_CACHE["expires_at"] if has_data else None
    seconds_remaining = max(0.0, expires_at - time.time()) if has_data else 0.0
    return {
        "has_data": has_data,
        "expires_at": expires_at,
        "seconds_remaining": seconds_remaining,
        # Since the oldest of the hubs in it arrived. The page has had a
        # place for this and was never given it.
        "age_seconds": max(0.0, time.time() - (expires_at - HUB_CACHE_TTL_SECONDS)) if has_data else None,
        "ttl_seconds": HUB_CACHE_TTL_SECONDS,
    }


# EVE's current BASE rates (as of the 2023 sales tax/broker fee rebalance --
# confirmed against EVE's own support article as of this writing). Sales
# tax reduces down to ~3.37% with Accounting V; broker fee reduces down to
# a 1% floor with Broker Relations + standings. Used only as a last-resort
# fallback in get_effective_fee_components() below, for a fresh install
# with neither synced skills nor journal history yet to compute a real
# number from.
#
# The maintainer, 2026-09-03: user-editable from the Settings page (framed there as
# "last resort only", since skills/history are tried first and are almost
# always available) -- get_default_sales_tax_rate()/
# set_default_sales_tax_rate() and get_default_broker_fee_rate()/
# set_default_broker_fee_rate() below back these with app_settings; the
# two constants remain the shipped fallback default.
DEFAULT_SALES_TAX_RATE = 0.075
DEFAULT_BROKER_FEE_RATE = 0.03

DEFAULT_SALES_TAX_RATE_SETTING_KEY = "default_sales_tax_rate"
DEFAULT_BROKER_FEE_RATE_SETTING_KEY = "default_broker_fee_rate"


def get_default_sales_tax_rate():
    """Live last-resort sales tax fallback, falling back to
    DEFAULT_SALES_TAX_RATE when never set (or unparsable)."""
    raw = get_setting(DEFAULT_SALES_TAX_RATE_SETTING_KEY)
    if raw is None:
        return DEFAULT_SALES_TAX_RATE
    try:
        return float(raw)
    except (TypeError, ValueError):
        return DEFAULT_SALES_TAX_RATE


def set_default_sales_tax_rate(rate):
    set_setting(DEFAULT_SALES_TAX_RATE_SETTING_KEY, str(rate))


def get_default_broker_fee_rate():
    """Live last-resort broker fee fallback, falling back to
    DEFAULT_BROKER_FEE_RATE when never set (or unparsable)."""
    raw = get_setting(DEFAULT_BROKER_FEE_RATE_SETTING_KEY)
    if raw is None:
        return DEFAULT_BROKER_FEE_RATE
    try:
        return float(raw)
    except (TypeError, ValueError):
        return DEFAULT_BROKER_FEE_RATE


def set_default_broker_fee_rate(rate):
    set_setting(DEFAULT_BROKER_FEE_RATE_SETTING_KEY, str(rate))

# Skill IDs and their exact effect on fees, cross-checked against EVE's
# support article ("Broker Fee and Sales Tax") and EVE Ref's skill
# descriptions, and self-consistent with the support article's own worked
# example (Accounting V: 7.5% * (1 - 0.11*5) = 3.375%, matches the
# article's stated "~3.37%"). Broker Relations' reduction is a flat
# PERCENTAGE-POINT subtraction per level (not multiplicative) -- also
# matches the support article's own formula.
ACCOUNTING_SKILL_TYPE_ID = 16622
BROKER_RELATIONS_SKILL_TYPE_ID = 3446
_ACCOUNTING_REDUCTION_PER_LEVEL = 0.11    # sales tax *= (1 - 0.11 * level)
_BROKER_RELATIONS_REDUCTION_PER_LEVEL = 0.003  # broker fee -= 0.3 percentage points * level
_BROKER_FEE_FLOOR = 0.01  # EVE's documented floor (Broker Relations V + max standings); this app

# Upper sanity bounds on any computed fee rate, applied in EVERY branch of
# the fee model (skills, journal history, and the configured fallback).
# EVE's own base rates are 7.5% sales tax and 3% broker fee before skills,
# and skills only ever reduce them, so anything near these numbers is
# already implausible -- they exist to stop a mistyped setting ("150"
# instead of "1.50") from silently turning every margin on the Production
# and Arbitrage pages into a fabricated loss. Deliberately generous rather
# than tight: the job is catching typos, not second-guessing CCP.
MAX_SALES_TAX_RATE = 0.15
MAX_BROKER_FEE_RATE = 0.06
                           # doesn't read standings (a further -0.05% this ignores -- see docstring
                           # below), so without them the real floor achievable here is 1.5%, but the
                           # game's own floor is clamped to regardless as a sanity backstop.


# A player structure's market charges the owner's posted rate plus a
# fixed surcharge that goes to CONCORD as an ISK sink. Confirmed against
# EVE's own support article and the EVE University wiki (2026-10-21).
SCC_BROKER_SURCHARGE = 0.005

# EVE's flat floor on any single broker fee. Immaterial at the maintainer's order
# sizes -- 100 ISK is 1% of a 10,000 ISK order -- but the model shouldn't
# quietly claim a structure can charge less than the game allows.
MIN_BROKER_FEE_ISK = 100.0

# ---------------------------------------------------------------------------
# Repricing an existing order (the maintainer, 2026-10-21: "This is something that is
# done quite frequently").
#
# CCP's own formula, identical in the "Buy and Sell Orders" support article
# and the 2020 Broker Relations dev blog:
#
#     Fee = max(0, BR x (P2 - P1)) + (1 - RD) x BR x P2
#
# on the order's TOTAL value (unit price x volume remaining), not the unit
# price -- the EVE University wiki's worked examples make that explicit --
# with the same 100 ISK minimum as any other broker fee. BR is the venue's
# effective broker rate; RD is the relist discount. Two consequences worth
# naming because they are counter-intuitive:
#
#   * Cutting your price still costs money. max(0, ...) zeroes only the
#     increase term; the (1 - RD) x BR x P2 term is charged either way.
#   * Nothing is ever refunded, so every reprice is another sunk cost on
#     the same stock, which is exactly why the floor has to climb.
#
# SOURCES DISAGREE on the per-level bonus, so this is worth stating rather
# than burying: the 2020 dev blog that introduced the skill says 5
# percentage points per level (75% at V), while the current in-game data
# (EVE Ref's description of type 16597) and the EVE University wiki both say
# 6 (80% at V), and the wiki's history section records the raise from 5 to
# 6. The current value is used. It only ever affects the PREDICTED cost of a
# reprice you have not made yet; the floor itself is built from fees
# actually charged in the journal, so a wrong constant here can never
# corrupt a breakeven.
ADVANCED_BROKER_RELATIONS_SKILL_TYPE_ID = 16597
RELIST_BASE_DISCOUNT = 0.50
_RELIST_DISCOUNT_PER_LEVEL = 0.06
MAX_RELIST_DISCOUNT = 0.80


def _get_skill_level(skill_type_id, expected_name_fragment, character_id=None):
    """
    A synced trained level for one skill on the primary character (or
    `character_id` when given), or None when skills have never been
    synced at all.

    Same two guards as get_skill_based_fee_components: scoped to one
    character, because character_skills is keyed by (character_id,
    skill_type_id) and picking up whichever row sorted first was a real
    bug; and the hardcoded id is checked against the item's actual name,
    so a wrong constant returns None instead of a confident wrong
    number. The name check matters more here than usual -- "Broker
    Relations" is a substring of "Advanced Broker Relations", so a
    sloppy match would accept the wrong skill.

    A synced character who has simply never trained the skill reads as
    level 0, not None: untrained is a fact, not missing data.
    """
    if character_id is None:
        character_id = get_primary_character_id()
    if character_id is None:
        return None

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM character_skills WHERE character_id = ?", (character_id,))
    if (cur.fetchone()[0] or 0) == 0:
        conn.close()
        return None
    cur.execute(
        "SELECT trained_skill_level FROM character_skills "
        "WHERE character_id = ? AND skill_type_id = ?",
        (character_id, skill_type_id),
    )
    row = cur.fetchone()
    level = row[0] if row else 0
    if level:
        cur.execute("SELECT name FROM items WHERE type_id = ?", (skill_type_id,))
        name_row = cur.fetchone()
        name = (name_row[0] if name_row else "") or ""
        if expected_name_fragment not in name.lower():
            conn.close()
            return None
    conn.close()
    return level


def get_relist_discount(character_id=None):
    """
    (discount, source) -- the share of the broker fee waived when
    repricing, from Advanced Broker Relations.

    source is "skills" when the level is synced, "default" when it is
    not. The default is the UNTRAINED 50%, deliberately: an untrained
    guess overstates what a reprice will cost, and for a number whose
    job is to warn you off an expensive reprice, overstating is the safe
    direction.
    """
    level = _get_skill_level(
        ADVANCED_BROKER_RELATIONS_SKILL_TYPE_ID, "advanced broker relations", character_id)
    if level is None:
        return RELIST_BASE_DISCOUNT, "default"
    discount = RELIST_BASE_DISCOUNT + _RELIST_DISCOUNT_PER_LEVEL * level
    return min(discount, MAX_RELIST_DISCOUNT), "skills"


def relist_fee(old_value, new_value, broker_rate, relist_discount):
    """
    What EVE charges to move an existing order from a total value of
    `old_value` to `new_value`. See the formula above.
    """
    if broker_rate is None or new_value is None or old_value is None:
        return None
    increase = max(0.0, new_value - old_value)
    fee = broker_rate * increase + (1 - relist_discount) * broker_rate * new_value
    return max(fee, MIN_BROKER_FEE_ISK)


# "0.3%", "0,3 %", ".5%" -- but not the "00%" of "100%".
_PERCENT = re.compile(r"(?<![\d.,])(\d{0,2}[.,]\d{1,3}|\d{1,2})\s*%(?!\s*(?:off|discount|cheaper|below))", re.I)
_ABOUT_JOBS = re.compile(r"repro|refin|react|research|invent|copy|manufactur", re.I)
_ABOUT_MARKET = re.compile(r"market|trad(?:e|ing)|broker", re.I)


def broker_rate_in_name(name):
    """
    The owner's broker rate, as a fraction, if the structure's name gives
    one. None if it doesn't.

    The maintainer, 2026-12-23: "If a structure says it's fee you should assume that
    is correct, but leave me the option to change it if needed". EVE tells
    apps no owner's rate, but owners advertise a low one, and he trades out
    of "Botane - Cheapest Market BE SMART 0.3%".

    Not every percentage is this one. Real names that say something else,
    or could: "Perimeter - repro rig 1%TAX" is what refining costs there,
    so a name about jobs that never mentions a market is left alone. So is
    one with two different figures, and one above MAX_BROKER_FEE_RATE:
    nobody advertises that.
    """
    name = name or ""
    if _ABOUT_JOBS.search(name) and not _ABOUT_MARKET.search(name):
        return None
    said = {float(figure.replace(",", ".")) for figure in _PERCENT.findall(name)}
    if len(said) != 1:
        return None
    rate = said.pop() / 100.0
    return rate if rate <= MAX_BROKER_FEE_RATE else None


# How many of the latest charges at a station to look at.
CHARGES_LOOKED_AT = 10


def note_charged_broker_rates():
    """
    Works out the broker rate EVE really charged at each station there is an
    order at, and remembers it. Returns {location_id: (rate, when)}.

    The maintainer, 2026-12-23, told that he pays 1.15% at Dodixie where the app said
    1.5%: "Yes, please correct those". The skills only give 3% less 0.3 a
    level. Standings take more off, differently at every corporation's
    stations, and the app can't see them. What it can see is the fee: ESI
    sets an order's "issued" to the second it was placed or repriced, and
    the brokers_fee entry has that same second (report._attributed_broker_fees).

        placed    fee = rate x price x units
        repriced  fee = rate x (rise + (1 - relist discount) x price) x units

    ONE CHARGE PROVES NOTHING. An order that had partly sold before the app
    first saw it reads too high, and one repriced before then reads too low.
    So a rate has to come out of at least two of the last few charges, and
    the one most of them agree on wins, the newest if it is a tie. On his
    own log that gives the exact figure (1.1497%, 0.4%) through all of it.

    In a player structure the brokers_fee entry is the OWNER'S share alone.
    Botane - Cheapest Market BE SMART 0.3% charged exactly 0.300% through
    August 2026 and exactly 0.400% from September 1st. The SCC surcharge is
    an entry of its own (see esi_client.RELEVANT_REF_TYPES).
    """
    discount, discount_source = get_relist_discount()
    conn = get_connection()
    charges = conn.execute(
        """
        SELECT o.location_id, l.new_issued, l.old_issued, l.old_price, l.new_price,
               l.old_volume_remain, l.new_volume_remain, ABS(j.amount)
        FROM order_change_log l
        JOIN character_orders o ON o.order_id = l.order_id
        JOIN journal_entries j ON j.ref_type = 'brokers_fee' AND j.date = l.new_issued
        WHERE o.location_id IS NOT NULL AND l.new_price > 0 AND l.new_volume_remain > 0
          AND (l.old_issued IS NULL OR l.old_issued != l.new_issued)
        ORDER BY l.new_issued DESC
        """).fetchall()
    conn.close()

    readings = {}
    for place, when, placed_before, old_price, price, old_units, units, fee in charges:
        if fee <= MIN_BROKER_FEE_ISK:
            continue        # the least EVE charges, whatever the rate
        if placed_before is None:
            charged_on = price * units
        elif old_price and old_units == units and discount_source == "skills":
            charged_on = (max(0.0, price - old_price) + (1 - discount) * price) * units
        else:
            continue
        rate = fee / charged_on
        lowest, highest = ((0.0, MAX_BROKER_FEE_RATE) if place >= market_universe.STRUCTURE_ID_THRESHOLD
                           else (_BROKER_FEE_FLOOR, get_default_broker_fee_rate()))
        found = readings.setdefault(place, [])
        if lowest <= rate <= highest and len(found) < CHARGES_LOOKED_AT:
            found.append((rate, when))

    rates = {}
    for place, found in readings.items():
        agree = [sum(abs(rate - other) <= rate * 0.002 for other, _when in found) for rate, _when in found]
        if agree and max(agree) >= 2:
            rate, when = found[agree.index(max(agree))]
            rates[place] = (round(rate, 6), when)
    db.set_charged_broker_rates(rates)
    return rates


def get_broker_fee_rate_for(location_id=None, skill_broker_rate=None):
    """
    ({"rate", "source", "owner_rate", "surcharge"}) -- the broker fee
    actually charged for placing an order AT THIS VENUE.

    `source` says who says so: "typed" (Settings), "charged" (EVE did, last
    time), "name" (the structure's own name) or "skills". That is also the
    order they are believed in. What he was charged beats what a name says:
    Botane went from 0.3% to 0.4% with 0.3% still in the name.

    WHY VENUE MATTERS, and why one global rate was wrong (the maintainer,
    2026-10-21, after the fee audit): EVE charges the fee two different
    ways.

      * NPC STATION -- 3% less 0.3 percentage points per level of Broker
        Relations, less standings. get_skill_based_fee_components computes
        it without the standings; a charge has them in it. Nothing to type.

      * UPWELL STRUCTURE -- the owner posts a rate and **Broker Relations
        does not apply at all**, with a fixed 0.5% SCC surcharge added.
        ESI doesn't give the owner's rate.

    The maintainer buys out of a structure advertising 0.3%: his real fee there is
    0.8%, where the skill-derived NPC rate would say roughly 1.5%. Using
    the NPC number everywhere overstated his cost -- the safe direction
    for profit, but it hides trades that are genuinely worth doing.

    location_id None, or a venue nothing is known about, falls back to the
    skill-derived rate: a little high for an NPC station, and the honest
    default for a structure nobody has told us about.
    """
    if skill_broker_rate is None:
        _tax, skill_broker_rate, _source = get_effective_fee_components()
    unknown = {"rate": skill_broker_rate, "source": "skills", "owner_rate": None, "surcharge": 0.0}
    if location_id is None:
        return unknown

    if location_id < market_universe.STRUCTURE_ID_THRESHOLD:
        charged = db.get_charged_broker_rate(location_id)
        return unknown if charged is None else dict(unknown, rate=charged, source="charged")

    typed = db.get_market_venue(location_id)
    if typed is not None:
        owner_rate, source = max(0.0, typed["broker_fee_rate"]), "typed"
    else:
        owner_rate, source = owner_rate_without_typing(location_id)
    if owner_rate is None:
        return unknown
    return {"rate": owner_rate + SCC_BROKER_SURCHARGE, "source": source,
            "owner_rate": owner_rate, "surcharge": SCC_BROKER_SURCHARGE}


def owner_rate_without_typing(location_id):
    """(rate, source) for a player structure, going by what EVE charged there
    or else its name. (None, None) if neither says."""
    charged = db.get_charged_broker_rate(location_id)
    if charged is not None:
        return charged, "charged"
    in_name = broker_rate_in_name(market_universe.known_structure_name(location_id))
    return (None, None) if in_name is None else (in_name, "name")


def get_skill_based_fee_components():
    """
    Computes (sales_tax_rate, broker_fee_rate) directly from trained skill
    levels in the character_skills table (synced via
    esi_client.fetch_character_skills -- needs esi-skills.read_skills.v1,
    only present on the token once that scope's been added to auth.SCOPES
    and the character has re-logged in to grant it). This is MORE accurate
    than get_effective_fee_components()'s journal-derived estimate when
    it's available: it reflects your exact current trained level rather
    than a blended historical average, works from day one with zero trade
    history, and picks up a skill finishing training on the very next
    resync instead of only after enough new trades dilute the average.

    Doesn't account for corp/faction standings (a further, smaller
    reduction on the broker fee -- up to another 0.05% off -- that would
    need yet another ESI scope this app doesn't request). The returned
    broker_fee_rate is therefore a slight OVERestimate for anyone with
    strong standings -- the safe direction to be wrong in, since it
    understates profit rather than showing a rosier number than reality.

    Returns None (falls through to the journal-derived estimate) if
    there's no primary character registered yet, or that character's
    skills have never been synced. If skills HAVE been synced but don't
    include Accounting or Broker Relations, that skill is treated as
    untrained (level 0, full base rate) rather than "unknown" -- that's
    the game-accurate reading, not a missing-data case.

    Deliberately scoped to the PRIMARY character specifically (the maintainer,
    2026-08-31 fix -- see db.get_primary_character_id's own docstring:
    trading, and therefore whoever's fees these actually are, stays on
    one character even though industry data now spans all of them).
    Before this fix, the lookup below had no character_id filter at all
    -- harmless back when there was only ever one character, but
    character_skills' primary key is (character_id, skill_type_id), so
    with more than one character synced this could silently pick up
    whichever character's row for Accounting/Broker Relations happened
    to come back last from SQLite, not necessarily the primary
    character's real level. Confirmed as a real, live bug while fixing
    the same unscoped-query pattern in market_universe._fetch_skill_levels
    (see arbitrage.html's new "Skills from" dropdown).
    """
    primary_character_id = get_primary_character_id()
    if primary_character_id is None:
        return None

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM character_skills WHERE character_id = ?", (primary_character_id,))
    has_synced = (cur.fetchone()[0] or 0) > 0
    if not has_synced:
        conn.close()
        return None

    cur.execute(
        "SELECT skill_type_id, trained_skill_level FROM character_skills WHERE character_id = ? AND skill_type_id IN (?, ?)",
        (primary_character_id, ACCOUNTING_SKILL_TYPE_ID, BROKER_RELATIONS_SKILL_TYPE_ID),
    )
    levels = dict(cur.fetchall())
    conn.close()

    accounting_level = levels.get(ACCOUNTING_SKILL_TYPE_ID, 0)
    broker_relations_level = levels.get(BROKER_RELATIONS_SKILL_TYPE_ID, 0)

    # Guard against a wrong hardcoded skill ID silently producing a bogus
    # rate -- only matters when a level is actually nonzero (an untrained
    # skill contributes 0 reduction either way, so there's nothing to
    # verify). Same defensive pattern as station_trading.py's own
    # hardcoded-ID check.
    if accounting_level or broker_relations_level:
        conn = get_connection()
        cur = conn.cursor()
        cur.execute(
            "SELECT type_id, name FROM items WHERE type_id IN (?, ?)",
            (ACCOUNTING_SKILL_TYPE_ID, BROKER_RELATIONS_SKILL_TYPE_ID),
        )
        names = dict(cur.fetchall())
        conn.close()
        if accounting_level and "accounting" not in (names.get(ACCOUNTING_SKILL_TYPE_ID) or "").lower():
            return None
        if broker_relations_level and "broker relations" not in (names.get(BROKER_RELATIONS_SKILL_TYPE_ID) or "").lower():
            return None

    base_sales_tax_rate = get_default_sales_tax_rate()
    base_broker_fee_rate = get_default_broker_fee_rate()
    tax_rate = max(0.0, base_sales_tax_rate * (1 - _ACCOUNTING_REDUCTION_PER_LEVEL * accounting_level))
    broker_rate = max(_BROKER_FEE_FLOOR, base_broker_fee_rate - (_BROKER_RELATIONS_REDUCTION_PER_LEVEL * broker_relations_level))
    # Clamp the TOP end too (2026-10-03). The 0.15/0.06 caps a few functions
    # below were only ever applied to the journal-history ratio, so this
    # skills branch -- which is the one almost every real margin goes
    # through -- was unbounded above. The settings fields validate finite
    # and >= 0 with no maximum, so typing 150 instead of 1.50 produced an
    # 85.8% "sell fee" and turned every Production margin into a fabricated
    # loss. A fee rate above these caps isn't a preference, it's a typo.
    return min(tax_rate, MAX_SALES_TAX_RATE), min(broker_rate, MAX_BROKER_FEE_RATE)


def get_effective_fee_components(location_id=None):
    """
    (sales_tax_rate, broker_fee_rate, source) for an order at this station.

    Only the broker half depends on where: see get_broker_fee_rate_for,
    whose `source` is passed on when it knows better than the skills. With
    no location it is what the skills give.
    """
    sales_tax_rate, broker_rate, source = _fee_components_anywhere()
    there = get_broker_fee_rate_for(location_id, skill_broker_rate=broker_rate)
    return sales_tax_rate, there["rate"], source if there["source"] == "skills" else there["source"]


def _fee_components_anywhere():
    """
    Sales tax and broker fee rates, split apart (station trading needs
    them separately -- broker fee is paid per ORDER placed, twice for
    margin trading, while sales tax is paid once, only on the sell).

    Tries, in order: (1) get_skill_based_fee_components() -- exact,
    current, from synced character skills, when available; (2) a
    journal-derived blended historical rate; (3) EVE's base rates
    (DEFAULT_SALES_TAX_RATE / DEFAULT_BROKER_FEE_RATE) as a last resort
    for a fresh install with neither.

    Returns (sales_tax_rate, broker_fee_rate, source) -- source is
    "skills", "history", or "default", so callers can show the user which
    one they're looking at rather than presenting a number with unstated
    precision. Note that on the "history" path only the SALES TAX is
    actually derived from history; the broker fee falls back to the
    configured base rate, for the reason spelled out at that branch.
    """
    skill_based = get_skill_based_fee_components()
    if skill_based is not None:
        return skill_based[0], skill_based[1], "skills"

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT SUM(ABS(amount)) FROM journal_entries WHERE ref_type = 'transaction_tax'")
    tax = cur.fetchone()[0] or 0.0
    cur.execute("SELECT SUM(ABS(amount)) FROM journal_entries WHERE ref_type = 'brokers_fee'")
    broker = cur.fetchone()[0] or 0.0
    cur.execute("SELECT SUM(quantity * unit_price) FROM transactions WHERE is_buy = 0")
    sell_value = cur.fetchone()[0] or 0.0
    conn.close()

    if sell_value <= 0:
        return get_default_sales_tax_rate(), get_default_broker_fee_rate(), "default"

    # Clamped to a generous superset of EVE's real possible range -- a
    # handful of odd journal entries (refunds, bulk relists, etc.) could
    # otherwise skew the raw historical ratio to something not
    # representative of the rate actually charged per trade.
    #
    # SALES TAX divides cleanly: EVE charges it to the seller when an
    # order fills, so total tax over total sell value IS the rate paid.
    tax_rate = min(max(tax / sell_value, 0.0), MAX_SALES_TAX_RATE)

    # THE BROKER FEE DOES NOT (fixed 2026-10-21, the maintainer: "make sure fees
    # are being calculated correctly"). A broker fee is charged on every
    # order that isn't an immediate fill -- BUY orders included -- while
    # the denominator here is sell value alone. For anyone who buys
    # through orders rather than instant fills, and the maintainer does, that
    # inflates the implied sell-side rate by roughly the ratio of buy to
    # sell orders: close to DOUBLE for a margin trader.
    #
    # The journal can't be split by side -- entries don't say which order
    # they belonged to -- so there is no honest ratio to compute here.
    # Rather than present a derived-looking number that is wrong, fall
    # back to the configured base rate for the broker half and keep the
    # tax half, which is sound. The skills branch above is both exact and
    # preferred; this path only runs when skills have never been synced.
    broker_rate = get_default_broker_fee_rate()
    return (tax_rate or get_default_sales_tax_rate()), broker_rate, "history"


def get_effective_fee_rate():
    """
    Single rate for the hub-to-hub scanner -- SALES TAX ONLY, no broker
    fee. This used to return tax_rate + broker_rate (same combined shape
    as get_effective_fee_components()), which was WRONG for this scanner
    specifically: both legs of a hub arbitrage trade are modeled as
    instant/"immediate" fills against orders that already exist on the
    book (accumulate_buy_cost walks the origin's existing SELL orders,
    accumulate_sell_revenue walks the destination's existing BUY orders --
    see calculate_arbitrage_from_cache) -- never placing a new order of
    your own. Per EVE's own support article ("Broker Fee and Sales Tax":
    broker fee is due "on order creation for all non-immediate orders")
    and EVE University's Trading wiki page (broker fee is "paid every
    time a sell or buy order with duration other than 'immediate' is
    created"), an immediate fill against an existing order never pays a
    broker fee -- only an order YOU place and leave sitting on the book
    does. Sales tax, in contrast, applies to every completed sell
    regardless of method, so it's the only fee that belongs here.

    Including broker fee here was charging every hub-arbitrage trade a
    cost it never actually pays -- silently rejecting real profitable
    routes that fell below the MIN_PROFIT_MARGIN cutoff only because of
    that phantom cost, and understating net_profit/profit_margin on every
    route that still passed. station_trading.py's own
    scan_instant_flips/scan_quick_haul already model this correctly (see
    their "no broker fee either way" comments) since they use the exact
    same fill-existing-orders-on-both-ends execution style -- this brings
    the hub-to-hub scanner in line with that, instead of with
    station_trading's MARGIN trades, which legitimately do pay broker fee
    twice because they place two new orders of their own (see
    get_effective_fee_components(), which still correctly returns both
    rates separately for that use case).

    Prefers the skill-based tax rate when synced skills are available,
    falling back to a journal-derived historical estimate otherwise.
    """
    skill_based = get_skill_based_fee_components()
    if skill_based is not None:
        return skill_based[0]  # tax rate only -- see docstring

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT SUM(ABS(amount)) FROM journal_entries WHERE ref_type = 'transaction_tax'")
    tax = cur.fetchone()[0] or 0.0
    cur.execute("SELECT SUM(quantity * unit_price) FROM transactions WHERE is_buy = 0")
    sell_value = cur.fetchone()[0] or 0.0
    conn.close()

    # The maintainer, 2026-09-27: these two guards mirror get_effective_fee_components'
    # own, which this function had quietly drifted away from. Without them a
    # fresh install -- no synced skills, no trade history -- computed
    # 0.0 / 1.0 and returned a 0% sales tax, i.e. "selling costs nothing".
    # That overstated net profit on every hub-arbitrage route and let routes
    # through the MIN_PROFIT_MARGIN cutoff that shouldn't have passed it: the
    # same shape of bug as the industry tabs ignoring fees entirely, just
    # confined to the window before any history accumulates. Falling back to
    # the base rate is both more accurate and the safe direction to be wrong
    # in -- it understates profit rather than flattering it. The trailing
    # `or` covers the rarer case of real sell volume with no transaction_tax
    # rows behind it.
    if sell_value <= 0:
        return get_default_sales_tax_rate()
    tax_rate = min(max(tax / sell_value, 0.0), MAX_SALES_TAX_RATE)
    return tax_rate or get_default_sales_tax_rate()


def _execute_with_retry(conn, sql, params, max_attempts=5):
    """
    Retries a write with backoff if the database is briefly locked by
    another process (background scheduled tasks, the Flask app, etc.).
    WAL mode (see setup instructions) already reduces how often this
    happens, but this is a safety net for whatever slips through.
    """
    for attempt in range(max_attempts):
        try:
            conn.execute(sql, params)
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e).lower() or attempt == max_attempts - 1:
                raise
            time.sleep(0.5 * (attempt + 1))  # 0.5s, 1s, 1.5s, 2s...


# type_id -> m3, read from the items table in one go. A scan asks for one of
# these per candidate per direction, tens of thousands in all, and each used
# to be a query on a connection of its own. Volumes don't change.
_VOLUMES = {}


def get_item_volume(type_id):
    volume = _VOLUMES.get(type_id)
    if volume is not None:
        return volume
    conn = get_connection()
    _VOLUMES.update(conn.execute("SELECT type_id, volume FROM items WHERE volume IS NOT NULL"))
    conn.close()
    volume = _VOLUMES.get(type_id)
    if volume is not None:
        return volume

    # Cache miss -- fall back to a per-item ESI call and store it for next
    # time. With thousands of items now in play (vs. the old watchlist),
    # this fallback will fire a lot on the very first run through a given
    # item, then never again for that item. If a full pre-scan run feels
    # slow the first time, this is the place to consider batch-populating
    # volumes ahead of time instead of on-demand.
    #
    # None if that fails too: one item left out of a scan, where it used to
    # be the end of the scan.
    if not market_universe._due_for_lookup("volume", [type_id]):
        return None
    try:
        data = market_universe._fetch_type_info(type_id)
    except requests.exceptions.RequestException:
        market_universe._lookup_failed("volume", type_id)
        return None
    volume = data.get("packaged_volume", data.get("volume"))
    _VOLUMES[type_id] = volume

    conn = get_connection()
    _execute_with_retry(
        conn, "UPDATE items SET volume = ? WHERE type_id = ?", (volume, type_id)
    )
    conn.commit()
    conn.close()
    return volume


def sorted_sell_orders(order_entry):
    return sorted(order_entry["sell"], key=lambda o: o["price"])


def sorted_buy_orders(order_entry):
    return sorted(order_entry["buy"], key=lambda o: o["price"], reverse=True)


def accumulate_buy_cost(orders, max_units):
    units_bought = 0
    total_cost = 0.0
    for o in orders:
        if units_bought >= max_units:
            break
        take = min(o["volume_remain"], max_units - units_bought)
        total_cost += take * o["price"]
        units_bought += take
    return units_bought, total_cost


def units_within_budget(orders, max_units, isk_budget):
    """
    How many units of `max_units` you could actually pay for with
    `isk_budget`, walking the origin's sell book cheapest-first the same
    way accumulate_buy_cost does.

    Not `budget // best_price`: the book is a ladder, so the 400th unit
    costs more than the first, and dividing by the cheapest price
    overstates what the money buys on exactly the thin books where it
    matters most.

    The maintainer, 2026-10-05. total_cost was already computed on every row and
    then neither shown nor filtered on, so the page could rank a route
    needing 800M at the top for someone with 50M to spend, and never say
    what it cost.
    """
    if not isk_budget or isk_budget <= 0:
        return max_units
    units = 0
    spent = 0.0
    for o in orders:
        if units >= max_units:
            break
        take = min(o["volume_remain"], max_units - units)
        price = o["price"]
        if price <= 0:
            continue
        affordable = int((isk_budget - spent) // price)
        if affordable <= 0:
            break
        take = min(take, affordable)
        if take <= 0:
            break
        spent += take * price
        units += take
    return units


def _refuses(order, units):
    """
    True if a buy order won't take a sale this small. Selling is the only
    side it applies to: ESI gives sell orders a minimum of 1.
    """
    return units < min(order.get("min_volume") or 1, order["volume_remain"])


def accumulate_sell_revenue(orders, max_units):
    units_sold = 0
    total_revenue = 0.0
    for o in orders:
        if units_sold >= max_units:
            break
        take = min(o["volume_remain"], max_units - units_sold)
        if _refuses(o, take):
            continue
        total_revenue += take * o["price"]
        units_sold += take
    return units_sold, total_revenue


def primary_fill_location(orders, max_units):
    """
    Given the same orders/max_units accounting used by accumulate_buy_cost
    or accumulate_sell_revenue, returns whichever location_id contributed
    the most units toward the fill -- i.e. where the bulk of this trade
    actually happens. A trade can span several stations (order book depth
    at the single best-priced station often isn't enough on its own), so
    "the station" isn't always a single well-defined place -- this picks
    the one that matters most for "where do I actually go", rather than
    just the cheapest single order's station, which might only be a
    sliver of the real volume.
    """
    units_taken = 0
    location_units = {}
    for o in orders:
        if units_taken >= max_units:
            break
        take = min(o["volume_remain"], max_units - units_taken)
        if _refuses(o, take):
            continue
        location_units[o["location_id"]] = location_units.get(o["location_id"], 0) + take
        units_taken += take
    if not location_units:
        return None
    return max(location_units.items(), key=lambda kv: kv[1])[0]


def calculate_arbitrage_from_cache(type_id, sell_orders, buy_orders, cargo_m3, fee_rate, min_profit_margin=MIN_PROFIT_MARGIN, min_fill_value_isk=MIN_FILL_VALUE_ISK, freight_mode=False, dest_sell_orders=None, exit_mode=EXIT_INSTANT, broker_fee_rate=0.0, isk_budget=None, max_units_override=None, max_sell_price=None):
    """
    Same math as before, but sell_orders/buy_orders are passed in from the
    already-fetched market_universe hub cache instead of being pulled from
    ESI per item. No network calls happen in this function.

    min_profit_margin defaults to the module-level MIN_PROFIT_MARGIN but
    can be overridden per call -- e.g. from a per-scan value chosen in the
    UI, without touching the base config. Same for min_fill_value_isk /
    MIN_FILL_VALUE_ISK.

    freight_mode=True models paying a third-party freight/courier service
    to move this trade instead of hauling it yourself: cargo_m3 is
    ignored as a cap (ships have a hold size, a courier contract doesn't
    -- trade size is bounded only by how deep the order books on both
    ends actually go, same accumulate_buy_cost/accumulate_sell_revenue
    walk as always), and a flat freight fee (see
    hauler_config.estimate_hauler_fee) is charged against net_profit --
    based on total_cost (the ISK value of the goods actually acquired),
    the same "collateral value" basis that fee model already uses for
    the Production page's material hauling, so the whole app prices
    freight from one config instead of two. The profitability floors
    below (MIN_NET_PROFIT / min_profit_margin) are checked AFTER the
    freight fee is subtracted, so a big bulk route only surfaces if it's
    still genuinely worth it once you've paid to move it.
    """
    volume = get_item_volume(type_id)
    if not volume:
        return None

    if freight_mode:
        # A courier contract isn't capped by a SHIP's cargo hold, but it's
        # still capped by the CONTRACT's own size limit --
        # hauler_config.get_hauler_rates()["max_cargo_m3"] (the service
        # tier this app's freight rate is quoted for; user-editable from
        # the Settings page as of 2026-09-03, no longer a fixed constant
        # read straight off HAULER_RATES). This used to be a huge
        # sentinel instead, which meant a freight-mode route could size
        # itself to whatever the order books' depth allowed with no upper
        # bound at all -- routes that no real courier contract at the
        # quoted rate could actually move in one trip. Capping on the
        # contract's own volume limit (same way max_units_by_cargo already
        # caps on the ship's hold in non-freight mode) keeps results
        # physically executable; order-book depth via accumulate_buy_cost/
        # accumulate_sell_revenue below still applies on top of this.
        max_units_by_cargo = int(hauler_config.get_hauler_rates()["max_cargo_m3"] // volume)
        if max_units_by_cargo <= 0:
            return None
    else:
        max_units_by_cargo = int(cargo_m3 // volume)
        if max_units_by_cargo <= 0:
            return None

    # What the money can reach, before what the market can. Applied to the
    # cargo cap rather than after the fill so every number downstream --
    # units, cost, revenue, margin, ISK/m3 -- describes the trade you could
    # actually afford, not a bigger one scaled down afterwards.
    max_units_by_cargo = min(max_units_by_cargo,
                             units_within_budget(sell_orders, max_units_by_cargo, isk_budget))
    # What the destination can actually absorb, when the caller has worked
    # it out (see cap_to_daily_volume). Applied here rather than by
    # trimming the finished row, so cost, revenue, fees, margin and ISK/m3
    # all describe the smaller trade instead of a bigger one's figures with
    # a different unit count written beside them.
    if max_units_override is not None:
        max_units_by_cargo = min(max_units_by_cargo, int(max_units_override))
    if max_units_by_cargo <= 0:
        return None

    units_available_to_buy, _ = accumulate_buy_cost(sell_orders, max_units_by_cargo)

    sell_unit_price = None
    if exit_mode == EXIT_SELL_ORDER:
        # Listing, not dumping. The quantity is NOT capped by the
        # destination's buy-order depth -- you aren't consuming those
        # orders, you're adding supply of your own above them. What caps
        # it is your hold, your wallet, and how long you're willing to
        # wait (days_to_sell, attached later).
        #
        # The price is a touch under the destination's current best ask,
        # which is where you'd have to sit to be first in the queue. A
        # single stale order can't run away with this: the destination's
        # SELL side has to clear the same liquidity bar the buy side does
        # in instant mode (see scan_hub_against_all's pool selection), so
        # a lone order propping up a fake price never reaches here.
        if not dest_sell_orders:
            return None
        best_ask = dest_sell_orders[0]["price"]
        if best_ask <= 0:
            return None
        sell_unit_price = price_tick.next_below(best_ask)
        if max_sell_price is not None:
            sell_unit_price = min(sell_unit_price, max_sell_price)
        if sell_unit_price <= 0:
            return None
        if best_ask / max(sell_orders[0]["price"], 0.01) > MAX_SANE_PRICE_RATIO:
            return None         # a joke or a typo, not a price
        actual_units = units_available_to_buy
    else:
        actual_units = min(units_available_to_buy, max_units_by_cargo)
        while actual_units > 0:
            # Again until it settles: bringing fewer can put an order's
            # minimum out of reach, which means selling fewer still.
            units_sellable, _ = accumulate_sell_revenue(buy_orders, actual_units)
            if units_sellable >= actual_units:
                break
            actual_units = units_sellable

    if actual_units <= 0:
        return None

    _, total_cost = accumulate_buy_cost(sell_orders, actual_units)
    if exit_mode == EXIT_SELL_ORDER:
        total_revenue = actual_units * sell_unit_price
    else:
        _, total_revenue = accumulate_sell_revenue(buy_orders, actual_units)

    # Gate on the ISK VALUE this trade actually moves at actual_units, not
    # on a unit count relative to a fixed-m3 reference cargo -- see
    # MIN_FILL_VALUE_ISK's module-level comment for why the old unit-count
    # design was biased against low-volume/high-value items like modules.
    # min() of both sides' value, since a trade is only as real as its
    # smaller leg (e.g. a huge sell-side glut against a thin buy-side would
    # otherwise look "deep" using only the bigger number).
    fill_value = min(total_cost, total_revenue)
    if fill_value < min_fill_value_isk:
        return None

    # Where the bulk of this trade actually happens -- sell_orders is what
    # we're BUYING from (the origin's sell book), buy_orders is what we're
    # SELLING into (the destination's buy book), so these are named from
    # the trader's perspective, not the order type's.
    buy_location_id = primary_fill_location(sell_orders, actual_units)
    if exit_mode == EXIT_SELL_ORDER:
        # Where you'd list: alongside the ask you're undercutting. There's
        # no fill to take a location from in this mode, since the order is
        # the one you're about to create.
        sell_location_id = dest_sell_orders[0].get("location_id")
    else:
        sell_location_id = primary_fill_location(buy_orders, actual_units)

    # An order you LEAVE on the book pays a broker fee on creation; an
    # immediate fill against someone else's order doesn't. That asymmetry
    # is the whole reason get_effective_fee_rate returns sales tax alone --
    # correct for the instant exit, and wrong the moment you list. So the
    # broker rate is charged here and only here.
    if exit_mode == EXIT_SELL_ORDER:
        estimated_fees = total_revenue * (fee_rate + broker_fee_rate)
    else:
        estimated_fees = total_revenue * fee_rate
    # NO COURIER FEE (2026-12-01). freight_mode used to subtract an
    # estimated third-party haulage charge here. The maintainer flies his own
    # goods and asked for the courier fee model to go, so the fee is
    # zero and freight_mode now means only what its other half always
    # did: CAP THE TRADE SIZE AT WHAT ACTUALLY FITS, using
    # max_cargo_m3 and the per-unit volume this function has on hand
    # (see max_units_by_cargo above). That cap is a physical fact, not a
    # service you buy, which is why it stays.
    freight_fee = 0.0
    net_profit = total_revenue - total_cost - estimated_fees - freight_fee

    # Only worth surfacing if the route remains profitable after execution
    # costs and still clears a minimum threshold for a real trade. Small
    # spreads can be technically positive but not meaningful enough to justify
    # the round-trip work or to be useful as a trading opportunity.
    if net_profit <= 0:
        return None
    if net_profit < MIN_NET_PROFIT:
        return None
    if total_cost <= 0:
        return None
    profit_margin = net_profit / (total_cost + estimated_fees + freight_fee)
    if profit_margin < min_profit_margin:
        return None

    return {
        "type_id": type_id,
        "max_units": actual_units,
        "avg_buy_price": total_cost / actual_units,
        "avg_sell_price": total_revenue / actual_units,
        "volume_per_unit": volume,
        "gross_revenue": total_revenue,
        "total_cost": total_cost,
        "estimated_fees": estimated_fees,
        "freight_fee": freight_fee,
        "net_profit": net_profit,
        "profit_margin": profit_margin,
        "buy_location_id": buy_location_id,
        "sell_location_id": sell_location_id,
        "freight_mode": freight_mode,
        "exit_mode": exit_mode,
        # The price you'd list at, in sell-order mode only -- None for an
        # instant exit, where avg_sell_price (the volume-weighted walk down
        # the destination's buy book) is the meaningful number instead.
        "sell_unit_price": sell_unit_price,
        # What this trade ties up. Same number as total_cost, named for
        # what it means to the person deciding whether to take it.
        "capital_required": total_cost,
    }


def cap_to_daily_volume(results, origin_cache, destination_cache, cargo_m3, fee_rate,
                        days_of_volume, sell_region_id, resize_limit,
                        min_profit_margin=MIN_PROFIT_MARGIN, min_fill_value_isk=MIN_FILL_VALUE_ISK,
                        freight_mode=False, broker_fee_rate=0.0, isk_budget=None, allow_fetch=True,
                        max_lookups=None):
    """
    Re-sizes each route to what the destination actually trades, and
    re-prices it at that size (the maintainer, 2026-10-05 -- see
    DEFAULT_MAX_UNITS_DAYS_OF_VOLUME for why this is a cap and not a note).

    The row is RECOMPUTED rather than trimmed. Buying 35 units instead of
    4,800 doesn't just divide everything by 137: the buy walks a shorter,
    cheaper stretch of the origin's sell ladder, so the average price paid,
    the margin and the ISK/m3 are all genuinely different numbers. Scaling
    a big trade's figures down would quietly understate the small one.

    Three outcomes per row:
      - the hub trades enough that the cap doesn't bind -> untouched;
      - it trades some, but less -> re-priced at that smaller size, and
        dropped if the smaller trade no longer clears the profit floors
        (which is the correct answer, not a loss of a result);
      - it trades NOTHING in the window -> dropped. An item with no
        turnover isn't a smaller opportunity, it's the absence of one.
    A failed lookup is none of those: the row is kept at its original size
    with days_to_sell left unknown, because a network hiccup is not
    evidence about an item (see daily_volume_at).

    THE PRICE IS CHECKED AS WELL AS THE QUANTITY. The best ask is what
    somebody would like to be paid, and units per day is how fast it sells
    at what people do pay. So the assumed price is held to a typical day's
    highest sale over the same month (market_at's typical_high).

    Bounded to the first `resize_limit` rows, already ranked, and to
    max_lookups calls to ESI among them: it answers 100 history requests a
    minute. Rows past that are read from what is stored, or left unknown.
    What is looked up keeps for a week, so each scan knows more than the
    one before.
    """
    if days_of_volume <= 0 or sell_region_id is None:
        return results
    lookups_left = resize_limit if max_lookups is None else max_lookups

    capped = []
    for index, row in enumerate(results):
        if index >= resize_limit:
            break
        type_id = row["type_id"]
        market = market_at(sell_region_id, type_id, allow_fetch=False, max_age=True)
        if market is None and allow_fetch and lookups_left > 0:
            lookups_left -= 1
            market = market_at(sell_region_id, type_id)
        if market is None:
            market = market_at(sell_region_id, type_id, allow_fetch=False)      # old beats nothing

        if market is None:
            row["sell_hub_daily_volume"] = None
            row["days_to_sell"] = None
            capped.append(row)
            continue

        daily, typical_high = market["volume"], market["typical_high"]
        if daily <= 0:
            continue  # nothing trades here -- not a trade at any size

        target_units = int(daily * days_of_volume)
        if target_units < 1:
            continue  # less than one unit a week moves; there's no trade to size

        overpriced = typical_high is not None and row["sell_unit_price"] > typical_high
        if target_units >= row["max_units"] and not overpriced:
            row["sell_hub_daily_volume"] = daily
            row["days_to_sell"] = row["max_units"] / daily
            capped.append(row)
            continue

        origin_entry = origin_cache.get(type_id)
        dest_entry = destination_cache.get(type_id)
        if not origin_entry or not dest_entry:
            continue
        resized = calculate_arbitrage_from_cache(
            type_id, sorted_sell_orders(origin_entry), sorted_buy_orders(dest_entry),
            cargo_m3, fee_rate, min_profit_margin=min_profit_margin,
            min_fill_value_isk=min_fill_value_isk, freight_mode=freight_mode,
            dest_sell_orders=sorted_sell_orders(dest_entry), exit_mode=EXIT_SELL_ORDER,
            broker_fee_rate=broker_fee_rate, isk_budget=isk_budget,
            max_units_override=min(target_units, row["max_units"]),
            max_sell_price=typical_high)
        if resized is None:
            continue  # the trade this hub can absorb isn't worth making
        volume_used = resized["max_units"] * resized["volume_per_unit"]
        resized["profit_per_m3"] = resized["net_profit"] / volume_used if volume_used else 0
        resized["total_m3"] = volume_used
        resized["sell_hub_daily_volume"] = daily
        resized["days_to_sell"] = resized["max_units"] / daily
        # Carry across whatever the display enrichment already attached --
        # this row replaces the old one in a list that may already have
        # been through add_names/add_stations.
        for key in ("name", "buy_station", "sell_station", "buy_security", "buy_security_label",
                    "sell_security", "sell_security_label", "jumps", "profit_per_jump"):
            if key in row:
                resized[key] = row[key]
        capped.append(resized)
    return capped


def scan_direction(origin_cache, destination_cache, cargo_m3, fee_rate, type_ids, min_profit_margin=MIN_PROFIT_MARGIN, min_fill_value_isk=MIN_FILL_VALUE_ISK, freight_mode=False, exit_mode=EXIT_INSTANT, broker_fee_rate=0.0, isk_budget=None):
    """
    Pure in-memory scan across the given type_ids -- no ESI calls, no
    thread pool needed anymore, since origin_cache/destination_cache
    already hold every hub's full order book from
    market_universe.build_all_hub_caches().
    """
    results = []
    for type_id in type_ids:
        origin_entry = origin_cache.get(type_id)
        dest_entry = destination_cache.get(type_id)
        if not origin_entry or not dest_entry:
            continue
        # Which side of the DESTINATION's book matters depends on how the
        # trade exits: dumping needs buy orders to dump into, listing needs
        # sell orders to price against and undercut.
        if not origin_entry["sell"]:
            continue
        if exit_mode == EXIT_SELL_ORDER:
            if not dest_entry["sell"]:
                continue
        elif not dest_entry["buy"]:
            continue

        sell_orders = sorted_sell_orders(origin_entry)
        buy_orders = sorted_buy_orders(dest_entry)
        dest_sell_orders = sorted_sell_orders(dest_entry) if exit_mode == EXIT_SELL_ORDER else None

        result = calculate_arbitrage_from_cache(
            type_id, sell_orders, buy_orders, cargo_m3, fee_rate,
            min_profit_margin=min_profit_margin, min_fill_value_isk=min_fill_value_isk,
            freight_mode=freight_mode, dest_sell_orders=dest_sell_orders,
            exit_mode=exit_mode, broker_fee_rate=broker_fee_rate, isk_budget=isk_budget)
        if result and result["net_profit"] > 0:
            volume_used = result["max_units"] * result["volume_per_unit"]
            result["profit_per_m3"] = result["net_profit"] / volume_used if volume_used else 0
            # total_m3 is how much of your cargo hold this specific trade
            # fills at max_units -- volume_per_unit (already in the result)
            # is the per-item number, so the UI can show both "how much
            # room does one unit take" and "how much of my hold does
            # buying all of these use".
            result["total_m3"] = volume_used
            results.append(result)

    if freight_mode:
        # There's no cargo hold being optimized against in freight mode
        # (see calculate_arbitrage_from_cache), so "ISK per m3" isn't the
        # meaningful ranking anymore -- a freight contract is judged on
        # total bottom-line ISK, same as any other bulk buy.
        results.sort(key=lambda r: r["net_profit"], reverse=True)
    else:
        results.sort(key=lambda r: r["profit_per_m3"], reverse=True)
    return results


# How many recent days of ESI daily market history to average for the
# "how many sell per day" figure shown on freight-mode results -- long
# enough to smooth out day-to-day noise, short enough to reflect current
# demand rather than a stale trend from a year ago.
DAILY_VOLUME_WINDOW_DAYS = 30


def add_daily_volume(results, buy_region_id, sell_region_id):
    """
    Attaches recent average daily trade volume at both ends of the trade
    (buy_hub_daily_volume, sell_hub_daily_volume) to each freight-mode
    result -- context for judging whether a big bulk fill is actually
    realistic to move, NOT a filter. A route showing 5,000 units against
    a hub that's only turned over ~200 units/day recently is still shown
    here, just now clearly labeled as a multi-day fill rather than
    something you fill in one instant trade -- same "screener, not a
    guarantee" spirit as market_volatility's Top Movers panel.

    Deliberately called only on the final top_n slice actually displayed
    to the user (after truncation), the same
    "only enrich what's shown" pattern add_stations() already uses below
    for station names/security/jump counts. market_history.get_history
    has its own 24h sync cache per (region_id, type_id) -- repeat calls
    for the same item across hub pairs in one scan session are free local
    reads, not new ESI calls -- but a fully cold cache could still mean a
    real ESI round-trip per never-before-seen item, so this stays scoped
    to the displayed slice rather than the wider pre-filter candidate
    pool to keep that bounded to what you actually see.
    """
    for r in results:
        for key, region_id in (("buy_hub_daily_volume", buy_region_id),
                               ("sell_hub_daily_volume", sell_region_id)):
            # None, shown as "--", if it couldn't be looked up.
            r[key] = daily_volume_at(region_id, r["type_id"])[0]
    return results


# Memo for daily_volume_at, thrown away whenever the order books are
# refetched (_HUB_CACHE_GENERATION). One scan asks about the same item once
# per hub pair and direction, and the alert watcher asks again from every
# origin hub -- the same (region, item) pair can come up dozens of times in
# a single sweep, and each one was a pair of SQLite connections reading a
# year of rows to average the last 30. Measured at 0.93ms a lookup on
# The maintainer's database, which is nothing once and 17 seconds across a sweep.
#
# A plain dict with no lock: two threads racing here can only duplicate a
# read that is already idempotent, and the generation check means a stale
# entry can never outlive the prices it was gathered alongside.
_DAILY_VOLUME_MEMO = {}
_DAILY_VOLUME_MEMO_GENERATION = None


def market_at(region_id, type_id, allow_fetch=True, max_age=False):
    """
    What one item does in one region over the last DAILY_VOLUME_WINDOW_DAYS:
    {"volume": units per day, "typical_high": what people have lately paid
    (market_history.usual_price), or None if nothing sold}. None if it isn't
    known.

    allow_fetch=False is the version that never calls ESI. With max_age it
    also turns down an answer old enough to be worth asking for again.
    """
    global _DAILY_VOLUME_MEMO, _DAILY_VOLUME_MEMO_GENERATION
    if _DAILY_VOLUME_MEMO_GENERATION != _HUB_CACHE_GENERATION:
        _DAILY_VOLUME_MEMO = {}
        _DAILY_VOLUME_MEMO_GENERATION = _HUB_CACHE_GENERATION

    # Keyed on how it was asked too: a cache-only miss is "we haven't
    # fetched this yet", which a later fetching caller must be free to
    # resolve rather than inherit as settled fact.
    key = (region_id, type_id)
    if key in _DAILY_VOLUME_MEMO:
        return _DAILY_VOLUME_MEMO[key]

    try:
        if allow_fetch:
            history = market_history.get_history(
                region_id, type_id, days=DAILY_VOLUME_WINDOW_DAYS,
                max_age=market_history.SCAN_MAX_AGE_SECONDS)
        elif max_age and not market_history.is_fresh(
                region_id, type_id, market_history.SCAN_MAX_AGE_SECONDS):
            return None
        else:
            history = market_history.peek_history(region_id, type_id, days=DAILY_VOLUME_WINDOW_DAYS)
    except Exception:
        return None             # deliberately not memoized -- a hiccup isn't an answer
    if history is None:
        return None             # never fetched; peek_history only
    answer = {"volume": market_history.per_day(history, DAILY_VOLUME_WINDOW_DAYS),
              "typical_high": market_history.usual_price(history)}
    if allow_fetch or max_age:
        _DAILY_VOLUME_MEMO[key] = answer        # as good as asking ESI would get
    return answer


def daily_volume_at(region_id, type_id, allow_fetch=True):
    """
    (average daily traded volume, known) for one item in one region.

    The second element matters. An EMPTY history is a real answer -- ESI
    publishes a row for every day an item actually traded, so nothing back
    means nothing traded, and 0.0/True is the honest reading. A thrown
    exception is NOT: that's the lookup failing, and the right answer there
    is None/False so callers can leave the row alone rather than condemn an
    item for a network hiccup. Collapsing both into "no data" is how a
    perfectly liquid item gets silently dropped the one time ESI blips.

    allow_fetch=False reads only what is already stored and never calls
    ESI, returning None/False for an item nothing has been fetched for yet
    -- which lands in that same "unknown, leave it alone" branch. That is
    the mode the BACKGROUND alert watcher runs in: it sweeps every hub pair
    every five minutes, so letting it fetch turned a cold cache into
    thousands of ESI round-trips on a timer. Same reasoning, and the same
    shape, as station_trading.peek_full_hub_caches vs
    get_or_build_full_hub_caches. A scan YOU ran still fetches: you're
    waiting on it, and there's a progress bar saying so.
    """
    market = market_at(region_id, type_id, allow_fetch=allow_fetch)
    return (None, False) if market is None else (market["volume"], True)


def add_time_to_sell(results, sell_region_id, allow_fetch=True):
    """
    How long the position would take to clear at the destination, given how
    much of that item the destination's region has actually been trading
    (30-day mean daily volume).

    Only meaningful for a SELL-ORDER exit -- an instant dump into existing
    buy orders is done the moment you dock, so there is no waiting to
    estimate. That's also why this isn't paid for in instant mode: like
    add_daily_volume below it can cost a real ESI round-trip per
    never-before-seen item, so it runs on the displayed slice only, and
    only where the answer changes a decision.

    days_to_sell is None when there's no history for that item. The row is
    KEPT rather than dropped in that case, including when a max-days filter
    is on: "we don't know" and "it would take six months" are different
    answers, and silently hiding the first as if it were the second is how
    a filter starts lying.
    """
    for r in results:
        daily, known = daily_volume_at(sell_region_id, r["type_id"], allow_fetch=allow_fetch)
        r["sell_hub_daily_volume"] = daily if known else None
        r["days_to_sell"] = (r["max_units"] / daily) if (known and daily) else None
    return results


def add_names(results):
    for r in results:
        r["name"] = get_item_name(r["type_id"])
    return results


def add_stations(results):
    """
    Resolves buy_location_id/sell_location_id into human-readable station
    names, their system's security status, and the shortest-route jump
    distance between them (for "profit per jump") -- batched over just
    the results being shown (not the whole candidate pool) so this stays
    cheap -- called after truncating to top_n, same as add_names.
    """
    location_ids = set()
    for r in results:
        if r.get("buy_location_id"):
            location_ids.add(r["buy_location_id"])
        if r.get("sell_location_id"):
            location_ids.add(r["sell_location_id"])
    if location_ids:
        market_universe.ensure_station_names_cached(location_ids)
        market_universe.ensure_location_security_cached(location_ids)

    # Jump distance needs each leg's SYSTEM, not its station -- resolve
    # those once and batch-fetch whatever route pairs aren't already
    # cached, then reuse the same (cheap, local) lookups in the main pass
    # below instead of hitting ESI per row.
    system_pairs = set()
    for r in results:
        buy_system = market_universe.get_location_system_id(r.get("buy_location_id"))
        sell_system = market_universe.get_location_system_id(r.get("sell_location_id"))
        if buy_system and sell_system:
            system_pairs.add((buy_system, sell_system))
    if system_pairs:
        market_universe.ensure_jump_counts_cached(system_pairs)

    for r in results:
        r["buy_station"] = market_universe.get_station_name(r.get("buy_location_id"))
        r["sell_station"] = market_universe.get_station_name(r.get("sell_location_id"))

        buy_security, buy_security_label = market_universe.get_location_security(r.get("buy_location_id"))
        sell_security, sell_security_label = market_universe.get_location_security(r.get("sell_location_id"))
        r["buy_security"] = buy_security
        r["buy_security_label"] = buy_security_label
        r["sell_security"] = sell_security
        r["sell_security_label"] = sell_security_label

        buy_system = market_universe.get_location_system_id(r.get("buy_location_id"))
        sell_system = market_universe.get_location_system_id(r.get("sell_location_id"))
        jumps = market_universe.get_jump_count(buy_system, sell_system)
        r["jumps"] = jumps
        # 0 jumps (buy/sell in the same system) and an unresolvable route
        # (usually a player structure at one end -- see
        # get_location_system_id) both fall back to None/"--" rather than
        # a divide-by-zero or a number that isn't really comparable to a
        # genuine per-jump figure.
        r["profit_per_jump"] = (r["net_profit"] / jumps) if jumps else None
    return results


def select_route_candidates(origin_cache, destination_cache, candidate_type_ids, limit=DEFAULT_ROUTE_CANDIDATE_LIMIT,
                            exit_mode=EXIT_INSTANT):
    """
    Score each candidate by the quick spread gap before doing the expensive fill calculation.

    exit_mode decides what you'd be paid: the destination's best BUY order if
    you dump, its cheapest SELL order if you list one of your own. This used
    to look at the buy orders either way. Listing has been the default since
    2026-10-05, so from then until 2026-12-22 an item only reached that
    calculation if it could ALSO be dumped at a profit, which is a much
    shorter list than the one the page says it is showing.
    """
    listing = exit_mode == EXIT_SELL_ORDER
    paid_side = "sell" if listing else "buy"
    scored = []
    for type_id in candidate_type_ids:
        origin_entry = origin_cache.get(type_id)
        dest_entry = destination_cache.get(type_id)
        if not origin_entry or not dest_entry:
            continue
        if not origin_entry.get("sell") or not dest_entry.get(paid_side):
            continue

        best_sell = min(order["price"] for order in origin_entry["sell"])
        best_buy = (min if listing else max)(order["price"] for order in dest_entry[paid_side])
        if best_buy <= 0:
            continue

        # Profit is what you'd RECEIVE (dest's best buy order) minus what
        # you'd PAY (origin's best sell order) -- best_buy - best_sell, not
        # the other way around. Getting this backwards meant every
        # genuinely profitable candidate (best_buy > best_sell) computed a
        # negative "spread" and was discarded here before it ever reached
        # the real fill/profit calculation below, while trades that lose
        # money at the best available prices were the ones kept and scored.
        gross_spread = best_buy - best_sell
        if gross_spread <= 0:
            continue

        spread_pct = gross_spread / best_buy
        # sorted_sell_orders/sorted_buy_orders (the SAME helpers
        # scan_direction uses right before the real fill calculation) --
        # order_entry["sell"]/["buy"] come straight from ESI in whatever
        # order the market-orders endpoint happened to return them, NOT
        # price-sorted. Slicing [:10] off the raw, unsorted list used to
        # grab an arbitrary 10 orders rather than the cheapest 10 sells /
        # highest 10 buys -- for a genuinely deep, cheap book where the
        # best-priced orders happened to land outside the first 10 raw
        # entries, this could score a real, profitable candidate as
        # "shallow" and let select_route_candidates's limit cut it before
        # it ever reached calculate_arbitrage_from_cache's accurate fill
        # simulation. Sorting first makes this depth estimate actually
        # measure the front of the book, matching what a real fill would
        # walk.
        sell_depth = sum(order["price"] * order["volume_remain"] for order in sorted_sell_orders(origin_entry)[:10])
        paid_orders = sorted_sell_orders(dest_entry) if listing else sorted_buy_orders(dest_entry)
        buy_depth = sum(order["price"] * order["volume_remain"] for order in paid_orders[:10])
        score = spread_pct * 1_000_000 + min(sell_depth, buy_depth) / 1_000
        scored.append((score, type_id))

    scored.sort(key=lambda item: item[0], reverse=True)
    return [type_id for _, type_id in scored[:limit]]


def scan_hub_against_all(origin_hub_name, cargo_m3, hub_caches=None, top_n=DEFAULT_TOP_N, progress_callback=None, target_hubs=None, min_profit_margin=MIN_PROFIT_MARGIN, min_order_count=market_universe.MIN_ORDER_COUNT, min_isk_depth=market_universe.MIN_ISK_DEPTH, min_fill_value_isk=MIN_FILL_VALUE_ISK, type_id_filter=None, freight_mode=False, exit_mode=DEFAULT_EXIT_MODE, isk_budget=None, max_units_days_of_volume=DEFAULT_MAX_UNITS_DAYS_OF_VOLUME, allow_history_fetch=True, both_ways=True):
    """
    Scan the origin hub against specified target hubs (or all other hubs if target_hubs is None or empty).
    Only those: nothing is loaded, worked out or looked up for a hub that
    wasn't asked for (the maintainer, 2026-12-26).
    Both directions are scanned (outbound and inbound), or with both_ways=False
    only from the origin: "inbound" is there then, and empty.
    Returns the top `top_n` opportunities per direction per hub pair
    (default 50), ranked by profit-per-m3 -- or by net_profit when
    freight_mode is on (see scan_direction's freight-mode ranking note).

    freight_mode=True switches every route in this scan to the paid-
    courier model (see calculate_arbitrage_from_cache): cargo_m3 stops
    acting as a per-trip cap, a flat freight fee is charged against each
    route's profit, and each displayed result is additionally enriched
    with recent average daily trade volume at both hubs (see
    add_daily_volume) so a bulk fill can be judged against how much this
    item realistically turns over per day -- purely informational, never
    a filter, same as this app's other historical screeners.

    To prevent stale market data, hub caches are reused for a short TTL and
    refreshed automatically after that window rather than rebuilt on every
    request. This keeps the scan fast enough for active use while ensuring the
    data doesn't drift too far behind current ESI prices.

    min_profit_margin defaults to MIN_PROFIT_MARGIN but can be overridden
    per scan (e.g. a value chosen in the UI) -- this only affects the
    in-memory filtering pass, not the cached order books, so changing it
    between scans within the cache TTL doesn't trigger any new ESI calls.
    Same for min_order_count / min_isk_depth (the per-side liquidity bar,
    see market_universe.sell_liquid_type_ids / buy_liquid_type_ids) and
    min_fill_value_isk (the ISK-value fill floor, see
    calculate_arbitrage_from_cache) -- all three are exposed as adjustable
    fields on the scan form so a user can loosen or tighten them without a
    code change.

    type_id_filter, if given, is a set of type_ids to restrict candidates
    to -- intersected in alongside the liquidity pools, before scoring, so
    it's just as cheap as the existing liquidity filter rather than an
    extra pass over results afterward. Used for specialized-hold ships
    (Kryos/Epithal/Miasmos -- see market_universe.SPECIALIZED_HOLD_PRESETS)
    where the hold physically only fits items from one or two market
    categories; None (the default) means no restriction, same as today.

    Route-results caching: when hub_caches isn't explicitly passed in
    (the normal/production path -- see get_or_build_hub_caches), a scan
    for a given origin hub, cargo size, and filter combination is
    memoized per underlying hub-cache "generation" (bumped only when
    get_or_build_hub_caches actually refetches from ESI, not on every
    TTL-window hit -- see _HUB_CACHE_GENERATION). A hub that has already
    been compared that way is free to go back to, and only the ones that
    haven't are worked out. It used to work out every hub whatever was
    ticked, so that a change of the ticks was free: but a hub costs forty
    questions to ESI, a hundred a minute, and he waited close to three
    minutes for the one hub he had asked for.
    Explicit hub_caches callers (tests, or anything supplying its own
    dataset) opt out of all of this.
    """
    others = [hub for hub in TRADE_HUBS if hub != origin_hub_name]
    # A hub isn't compared with itself, and nothing left to compare with is
    # no choice at all.
    target_hubs = [hub for hub in others if hub in (target_hubs or others)] or others
    using_managed_cache = hub_caches is None
    if using_managed_cache:
        hubs = [origin_hub_name] + target_hubs
        if progress_callback:
            where = ("every hub" if target_hubs == others else f"{len(hubs)} hubs" if len(hubs) > 3
                     else " and ".join([", ".join(hubs[:-1]), hubs[-1]]))
            progress_callback("running", 6, "building", f"Loading the prices at {where}...", total_steps=5, completed_steps=0)
        hub_caches = get_or_build_hub_caches(hubs)

    # Computed here (before the cache key/lookup below) rather than down in
    # its original spot after the cache-hit return, specifically so it can
    # be included IN route_cache_key -- see the fee_rate note on that key.
    fee_rate = get_effective_fee_rate()
    # Broker fee is only ever charged on a SELL-ORDER exit (see
    # calculate_arbitrage_from_cache), so it's resolved only then -- and it
    # joins the cache key for exactly the reason fee_rate does: it moves
    # with trained skills, independently of the hub-cache generation.
    # {hub: rate}: the order goes up where you sell, and EVE takes more at
    # some stations than at others.
    broker_fee_rates = {
        hub: get_effective_fee_components(market_universe.HUB_STATIONS[hub])[1]
        if exit_mode == EXIT_SELL_ORDER else 0.0
        for hub in TRADE_HUBS}

    # {hub: its routes} worked out so far with these same settings, and these
    # same prices. This scan adds its own to them.
    compared = {}
    if using_managed_cache:
        route_cache_key = (
            _HUB_CACHE_GENERATION,
            origin_hub_name,
            cargo_m3,
            top_n,
            min_profit_margin,
            min_order_count,
            min_isk_depth,
            min_fill_value_isk,
            tuple(sorted(type_id_filter)) if type_id_filter is not None else None,
            freight_mode,
            exit_mode,
            isk_budget,
            max_units_days_of_volume,
            # A sweep that was forbidden from fetching can leave rows
            # uncapped purely because their history hadn't been pulled yet.
            # That is a different answer from the one a scan you ran would
            # get, so the two can't share an entry.
            allow_history_fetch,
            both_ways,
            tuple(sorted(broker_fee_rates.items())),
            # get_effective_fee_rate() depends on this character's trained
            # skills (see its docstring), which can change between scans
            # within the same hub-cache generation (skills sync on refresh,
            # not tied to _HUB_CACHE_GENERATION at all). Without this in
            # the key, a scan run right after training a fee-reducing skill
            # would silently reuse a cached result computed at the OLD,
            # higher fee_rate -- every route's estimated_fees/profit in
            # that stale result would be wrong until the next hub-cache
            # refresh happened to also change _HUB_CACHE_GENERATION.
            fee_rate,
        )
        compared = _ROUTE_RESULTS_CACHE.setdefault(route_cache_key, {})

    def asked_for():
        return {hub: compared[hub] for hub in target_hubs if hub in compared}

    to_scan = [hub for hub in target_hubs if hub not in compared]
    if not to_scan:
        return asked_for()

    if progress_callback:
        progress_callback("running", 28, "filtering", "Filtering liquid items...", total_steps=5, completed_steps=2)

    # fee_rate was already computed above (before the cache-key/lookup), so
    # it's available here unchanged -- not recomputed.
    origin_cache = hub_caches[origin_hub_name]
    # Side-specific, not the blended liquid_type_ids: buying at the origin
    # only ever touches its sell orders, selling at the origin (the
    # inbound leg's second half) only ever touches its buy orders. See
    # market_universe.sell_liquid_type_ids for why blending both sides
    # into one flag was excluding and including the wrong items.
    origin_sell_liquid = market_universe.sell_liquid_type_ids(origin_cache, min_order_count=min_order_count, min_isk_depth=min_isk_depth)
    origin_buy_liquid = market_universe.buy_liquid_type_ids(origin_cache, min_order_count=min_order_count, min_isk_depth=min_isk_depth)

    total_hubs = len(to_scan)
    lookups_each = max(HISTORY_LOOKUPS_EACH_WAY,
                       esi_client.HISTORY_REQUESTS_PER_MINUTE // ((2 if both_ways else 1) * total_hubs))
    for index, hub_name in enumerate(to_scan, start=1):
        if progress_callback:
            percent = 28 + int((index / total_hubs) * 60)
            progress_callback(
                "running",
                percent,
                "scanning",
                f"Scanning {origin_hub_name} -> {hub_name}...",
                total_steps=max(1, total_hubs + 4),
                completed_steps=2 + index,
                hub_total=total_hubs,
                hub_done=index - 1,
            )

        destination_cache = hub_caches[hub_name]
        destination_sell_liquid = market_universe.sell_liquid_type_ids(destination_cache, min_order_count=min_order_count, min_isk_depth=min_isk_depth)
        destination_buy_liquid = market_universe.buy_liquid_type_ids(destination_cache, min_order_count=min_order_count, min_isk_depth=min_isk_depth)

        # Outbound (origin -> hub_name) buys against origin's sell orders
        # and sells against hub_name's buy orders, so it's scored using
        # exactly those two sides. Inbound is the reverse trade, not the
        # same trade read backwards -- it needs its OWN candidate list
        # scored from hub_name's sell orders and origin's buy orders.
        # These used to share a single candidate list computed only from
        # the outbound side's numbers, which meant a route that was a
        # weak outbound candidate but a strong inbound one could be
        # dropped before inbound scanning ever got to see it.
        # The destination side that has to be liquid depends on the exit:
        # dumping needs depth on the buy side to dump INTO, listing needs
        # depth on the sell side to price against. Getting this wrong is
        # not cosmetic -- screening the wrong side is what would let a
        # single stale ask become the "market price" a whole route is
        # built on.
        if exit_mode == EXIT_SELL_ORDER:
            outbound_pool = origin_sell_liquid & destination_sell_liquid
            inbound_pool = destination_sell_liquid & origin_sell_liquid
        else:
            outbound_pool = origin_sell_liquid & destination_buy_liquid
            inbound_pool = destination_sell_liquid & origin_buy_liquid

        if type_id_filter is not None:
            outbound_pool = outbound_pool & type_id_filter
            inbound_pool = inbound_pool & type_id_filter

        outbound_candidates = select_route_candidates(
            origin_cache,
            destination_cache,
            outbound_pool,
            limit=DEFAULT_ROUTE_CANDIDATE_LIMIT,
            exit_mode=exit_mode,
        )
        inbound_candidates = select_route_candidates(
            destination_cache,
            origin_cache,
            inbound_pool,
            limit=DEFAULT_ROUTE_CANDIDATE_LIMIT,
            exit_mode=exit_mode,
        ) if both_ways else []

        scan_kwargs = dict(min_profit_margin=min_profit_margin, min_fill_value_isk=min_fill_value_isk,
                           freight_mode=freight_mode, exit_mode=exit_mode, isk_budget=isk_budget)
        outbound = scan_direction(origin_cache, destination_cache, cargo_m3, fee_rate, outbound_candidates,
                                  broker_fee_rate=broker_fee_rates[hub_name], **scan_kwargs)
        inbound = scan_direction(destination_cache, origin_cache, cargo_m3, fee_rate, inbound_candidates,
                                 broker_fee_rate=broker_fee_rates[origin_hub_name], **scan_kwargs)

        # ABSORPTION CAP, BEFORE ANYTHING ELSE LOOKS AT THESE ROWS.
        # Re-sizing changes net profit, margin and ISK/m3, so it has to
        # happen before the ranking those feed -- capping afterwards would
        # leave the list ordered by trades that no longer exist. Everything
        # downstream (enrichment, truncation) then operates on
        # trades the destination can really take. See cap_to_daily_volume.
        capping = exit_mode == EXIT_SELL_ORDER and max_units_days_of_volume and max_units_days_of_volume > 0
        if capping:
            cap_kwargs = dict(min_profit_margin=min_profit_margin, min_fill_value_isk=min_fill_value_isk,
                              freight_mode=freight_mode,
                              isk_budget=isk_budget, allow_fetch=allow_history_fetch,
                              max_lookups=lookups_each)
            # Named from the TRADER's side, like buy_location_id/
            # sell_location_id already are: outbound sells at hub_name,
            # inbound sells back at the origin.
            outbound = cap_to_daily_volume(outbound, origin_cache, destination_cache, cargo_m3, fee_rate,
                                           max_units_days_of_volume, TRADE_HUBS[hub_name],
                                           top_n * 3, broker_fee_rate=broker_fee_rates[hub_name], **cap_kwargs)
            inbound = cap_to_daily_volume(inbound, destination_cache, origin_cache, cargo_m3, fee_rate,
                                          max_units_days_of_volume, TRADE_HUBS[origin_hub_name],
                                          top_n * 3, broker_fee_rate=broker_fee_rates[origin_hub_name], **cap_kwargs)
            sort_key = "net_profit" if freight_mode else "profit_per_m3"
            # The ones whose sales aren't known go after the ones whose are:
            # their figures assume that everything brought will sell.
            for rows in (outbound, inbound):
                rows.sort(key=lambda r: (r["days_to_sell"] is not None, r[sort_key]), reverse=True)

        outbound_shown = add_stations(add_names(outbound[:top_n]))
        inbound_shown = add_stations(add_names(inbound[:top_n]))

        if exit_mode == EXIT_SELL_ORDER and not capping:
            # Cap switched off: the estimate is still worth showing, it just
            # isn't binding anything. cap_to_daily_volume already attached it
            # on the capped path, so this would be a second round of lookups.
            add_time_to_sell(outbound_shown, sell_region_id=TRADE_HUBS[hub_name],
                             allow_fetch=allow_history_fetch)
            add_time_to_sell(inbound_shown, sell_region_id=TRADE_HUBS[origin_hub_name],
                             allow_fetch=allow_history_fetch)

        if freight_mode:
            # Only the slice actually displayed gets enriched -- see
            # add_daily_volume's docstring for why. buy/sell region_id
            # are named from the trader's perspective (matching
            # buy_location_id/sell_location_id already on each result),
            # not from "outbound"/"inbound" scan direction: outbound buys
            # at the origin and sells at hub_name, inbound is the reverse.
            add_daily_volume(outbound_shown, buy_region_id=TRADE_HUBS[origin_hub_name], sell_region_id=TRADE_HUBS[hub_name])
            add_daily_volume(inbound_shown, buy_region_id=TRADE_HUBS[hub_name], sell_region_id=TRADE_HUBS[origin_hub_name])

        compared[hub_name] = {
            "outbound": outbound_shown,
            "inbound": inbound_shown,
            # outbound/inbound above are truncated to top_n for display;
            # these are the true counts of everything that passed every
            # filter, for the page's "top 50 of 214".
            "outbound_total": len(outbound),
            "inbound_total": len(inbound),
            "not_checked": (sum(1 for r in outbound + inbound if r["days_to_sell"] is None)
                            if capping else 0),
        }
        if progress_callback:
            progress_callback(
                "running",
                percent,
                "scanning",
                f"Scanning {origin_hub_name} -> {hub_name}...",
                total_steps=max(1, total_hubs + 4),
                completed_steps=2 + index,
                hub_total=total_hubs,
                hub_done=index,
                results_snapshot=asked_for(),
            )

    if progress_callback:
        progress_callback(
            "running",
            95,
            "ranking",
            "Ranking the best trades...",
            total_steps=max(1, total_hubs + 4),
            completed_steps=max(1, total_hubs + 3),
            hub_total=total_hubs,
            hub_done=total_hubs,
        )

    return asked_for()


if __name__ == "__main__":
    results = scan_hub_against_all("Dodixie", cargo_m3=5000)
    for hub_name, data in results.items():
        print(f"\n=== Dodixie <-> {hub_name} ===")
        print(f"Outbound ({len(data['outbound'])} results, showing top 10):")
        for r in data["outbound"][:10]:
            print(f"  {r['name']}: {r['max_units']} units, {r['net_profit']:,.2f} profit")
        print(f"Inbound ({len(data['inbound'])} results, showing top 10):")
        for r in data["inbound"][:10]:
            print(f"  {r['name']}: {r['max_units']} units, {r['net_profit']:,.2f} profit")