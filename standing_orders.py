"""
standing_orders.py -- what a slow order is actually earning you.

The maintainer, 2026-10-30: "Slow orders need different metrics than flipping,
because what matters is return per day on tied-up capital rather than
profit per trade."

That one sentence is the whole module. A 20% margin that takes thirty
days to fill is worse than a 4% margin that cycles weekly, and nothing
in this app could previously tell you so -- My Orders showed price,
competition and breakeven, all of which are about a single trade, and
none of which know how long your ISK has been standing still.

THE THREE NUMBERS (his step 2, 2026-10-30)

  margin per unit   sell x (1 - sales_tax - broker) - buy x (1 + broker),
                    on the effective rates the app already derives from
                    his skills and the venue, not a typed-in guess.
  fill days         volume_remain / (daily volume x a realistic share).
  return per day    (margin x units) / (capital locked x fill days).

The third is the one to rank on. The first two exist to produce it.

WHAT IT REFUSES TO GUESS

Every input can be missing, and each missing one is reported rather than
defaulted:

  * no history for the item     -> fill days unknown, so return unknown
  * only one side of the trade  -> says which side it has
  * no cost basis for held stock-> a sell order's capital is unknown

A return-per-day figure is a ranking number: it decides what he keeps
and what he cancels. Filling a gap with an assumption would move real
ISK on the strength of a number nobody chose.

WHY `issued` IS NOT USED FOR ELAPSED TIME

ESI resets `issued` on every modification -- measured on his own change
log, 998 of 998 reprices moved it. Capital has been locked since the
order first went up, not since he last nudged the price, so elapsed
figures come from undercut_check's on_market_days (the earliest issue
date ever recorded) and are lower bounds.
"""

import math
import time
from datetime import datetime, timezone

import db
import esi_client
import market_history
import market_share
import market_universe
from industry_calculator.pricing import get_sell_fee_rate

# What share of an item's daily volume you can realistically expect to
# be YOURS. The maintainer, 2026-10-30: "A conservative share (say 10-25%) is
# better than assuming you get all of it."
#
# Assuming the whole market is the flattering error: it makes every
# order look like it fills tomorrow, which makes return-per-day look
# enormous on exactly the thin items where an order really sits for
# months. Adjustable, like his other cutoffs.
#
# SINCE 2026-12-23 THIS IS THE LAST RESORT. market_share.py measures it
# from his own orders, item by item and separately for buying and selling,
# and only falls back here while there is nothing to measure.
MARKET_SHARE_SETTING_KEY = "standing_order_market_share"
DEFAULT_MARKET_SHARE = 0.20

# How many days of history the volume average is taken over. Long enough
# to ride out a quiet week, short enough to notice an item dying.
VOLUME_WINDOW_DAYS = 30


def get_market_share():
    raw = db.get_setting(MARKET_SHARE_SETTING_KEY)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_MARKET_SHARE
    return value if 0 < value <= 1 else DEFAULT_MARKET_SHARE


def set_market_share(share):
    db.set_setting(MARKET_SHARE_SETTING_KEY, str(float(share)))


def daily_volume(region_id, type_id, window_days=VOLUME_WINDOW_DAYS):
    """
    Average units traded per day, or None when there is no history.

    peek_history, never get_history: this runs over every open order and
    must never be the thing that triggers a cold fetch. Syncing is the
    orders sync's job (see undercut_check.sync_order_market_history),
    which is already an ESI cycle and already runs on a timer.

    None is a real answer and is passed straight through to "fill time
    unknown". An item with no history is usually one that barely trades,
    which is precisely when assuming a volume would flatter it most.
    """
    return daily_volume_detail(region_id, type_id, window_days=window_days)["volume"]


def daily_volume_detail(region_id, type_id, window_days=VOLUME_WINDOW_DAYS):
    """
    {volume, checked, days} -- average units traded per day, AND whether
    anyone has ever looked.

    WHY THIS EXISTS SEPARATELY. peek_history deliberately returns None
    for "nothing has ever been stored" and [] for "we looked and it
    trades nothing" -- its own docstring says so, because those are
    different facts. daily_volume above then collapsed both into None,
    throwing the distinction away at the boundary.

    That cost something real. The maintainer, 2026-11-29, on the LP store ranking:
    "A lot of these are ranked high, but they have virtually no sales
    history, I'm guessing they are mostly not used often and so they
    don't sell." An item with no recorded sales should sink. An item
    nobody has SYNCED should not be treated as if it had been measured
    and found dead -- the app has simply never asked, and saying "this
    doesn't sell" on that basis would be a claim the data cannot support.

    checked is True when history has been stored for this (region, item)
    at all, so a caller can tell "measured at zero" from "never
    measured". volume is None in both cases, and the caller decides what
    that means.
    """
    history = market_history.peek_history(region_id, type_id, days=window_days)
    if history is None:
        return {"volume": None, "checked": False, "days": 0}
    if not history:
        return {"volume": None, "checked": True, "days": 0}
    return {"volume": market_history.per_day(history, window_days), "checked": True,
            "days": len(history)}


# ---------------------------------------------------------------------------
# Sellability bands -- this module's opening question, asked coarsely
# ---------------------------------------------------------------------------
# The maintainer, 2026-12-11, about the Production page's Opportunities tab: "There
# are high margin % items that rarely sell and some items may not sell for
# a lot but they sell a large quantity."
#
# That is the sentence at the top of this file, asked about manufacturing
# instead of about a standing order. The full answer is a rate -- margin
# times units per day, the same shape as return per day above. A band is
# the coarse form: it cannot say how FAST something sells, only whether
# anything is known to have sold at all. That is still enough to stop an
# item nothing buys from heading a margin ranking, which is what it is for.
#
# WHY A BAND RATHER THAN ONE BLENDED NUMBER. A blended figure has to
# multiply margin by a volume, and the volume is unknown for any item
# whose history nothing has synced yet. Multiplying by an unknown forces a
# choice between defaulting it to zero -- condemning an item the app has
# simply never asked about -- and dropping the row, which is the behaviour
# the Opportunities scanner is moving away from. A band has somewhere
# honest to put "unknown".
#
# WHY "not checked" RANKS ABOVE "no recorded sales". A measured zero is a
# fact about the item; an unmeasured one is a fact about us. Sorting
# something the app has never looked at BELOW something it looked at and
# found dead would present our own gap as the item's failing. Same order,
# and the same reasoning, as lp_store.LIQUIDITY_ORDER -- which is a
# separate copy of this vocabulary that predates it, and wants folding in
# here once something needs to change in both.
#
# "hardly sells" is for a blueprint he doesn't have (blueprints_to_get.rows,
# 2026-12-30), which goes by three months of prices: it sold lately, but on too
# few days for the app to say what it normally brings.
SELLABILITY_SELLS = "sells"
SELLABILITY_SELDOM = "hardly sells"
SELLABILITY_UNCHECKED = "not checked"
SELLABILITY_NO_SALES = "no recorded sales"

SELLABILITY_ORDER = {
    SELLABILITY_SELLS: 0,
    SELLABILITY_SELDOM: 1,
    SELLABILITY_UNCHECKED: 2,
    SELLABILITY_NO_SALES: 3,
}


def sellability(region_id, type_id, window_days=VOLUME_WINDOW_DAYS):
    """
    {band, volume, checked, days} -- which sellability band one item falls
    into in one region, and the volume figure the band came from.

    Deliberately a thin wrapper over daily_volume_detail rather than a
    second reading of market_history: the three bands ARE that function's
    three return shapes, named.

        checked, volume > 0      -> SELLABILITY_SELLS
        checked, volume 0 / None -> SELLABILITY_NO_SALES
        never checked            -> SELLABILITY_UNCHECKED

    "No recorded sales" means none in the window. ESI publishes a history
    row only for a day an item actually traded, so an item last sold three
    months ago has history and still has no sales here. (Until 2026-12-22
    its last 30 rows were read as its last 30 days, and it banded as
    selling.)

    Reads only stored history, because daily_volume_detail reads only
    stored history (peek_history, never get_history). That is what makes
    this safe to call once per row of a scan over every owned blueprint:
    it can never be the thing that turns a cold cache into hundreds of
    ESI round-trips. The cost of that choice is that a cold cache bands
    everything as UNCHECKED, which is why anything calling this needs a
    way to go and fetch the history the band is missing.

    A region_id of None lands in UNCHECKED rather than raising --
    peek_history finds nothing stored for it, which is the truth: no
    history has been read for a region we can't name.
    """
    detail = daily_volume_detail(region_id, type_id, window_days=window_days)
    if not detail["checked"]:
        band = SELLABILITY_UNCHECKED
    elif detail["volume"]:
        band = SELLABILITY_SELLS
    else:
        band = SELLABILITY_NO_SALES
    return {"band": band, **detail}


def earning_rate(region_id, type_id, margin_per_unit, daily_volume, shares=None):
    """
    {profit_per_day, yours_per_day, share_note} -- what an item earns in a
    day if it is always up for sale: the margin on one, times how many sell,
    times how many of those his orders usually get.

    The sharper form of the bands above, which the maintainer asked for first and
    which stay: "There are high margin % items that rarely sell and some
    items may not sell for a lot but they sell a large quantity." A band
    says whether a thing sells; this is what puts a thin margin that sells
    all day above a fat one that sells twice a month (2026-12-23).

    None for all of it without a daily volume. A volume nobody has looked up
    is not a volume of zero, and the bands already say which it is.

    It is what the MARKET would take, not what he could make: how long the
    job runs, and how many job slots he has, are not in it.
    """
    if margin_per_unit is None or not daily_volume:
        return {"profit_per_day": None, "yours_per_day": None, "share_note": None}
    found = market_share.share_for(region_id, type_id, False, shares)
    yours = daily_volume * found["share"]
    return {"profit_per_day": margin_per_unit * yours, "yours_per_day": yours,
            "share_note": market_share.in_words(found, False)}


def yours_per_day(region_id, type_id, daily_volume, shares=None):
    """How many of a day's sales his own orders can expect. None when nobody has looked."""
    return earning_rate(region_id, type_id, 0.0, daily_volume, shares)["yours_per_day"]


def net_margin_per_unit(buy_price, sell_price, fee_rate=None, sales_tax=None,
                        broker_fee=None, location_id=None):
    """
    What one unit clears after fees, buying at `buy_price` and selling at
    `sell_price`.

        sell x (1 - sales_tax - broker) - buy x (1 + broker)

    the maintainer's formula, with his rates: the broker fee is paid on BOTH sides
    (posting the buy order and posting the sell order) while sales tax
    falls only on the sale. Getting that asymmetric is the classic way to
    make a standing order look better than it is.

    The rates come from get_sell_fee_rate, which already accounts for his
    skills and for the station the order is at. Passing them in is
    for tests and for pricing a hypothetical venue.
    """
    if buy_price is None or sell_price is None:
        return None
    if sales_tax is None or broker_fee is None:
        _rate, sales_tax, broker_fee, _source = get_sell_fee_rate(location_id)
    sell_side = sell_price * (1 - sales_tax - broker_fee)
    buy_side = buy_price * (1 + broker_fee)
    return sell_side - buy_side


def fill_days(volume_remain, volume_per_day, share=None):
    """
    How long this order should take to clear, in days.

    None when there is no volume to divide by -- an item nothing trades
    does not have a long fill time, it has an unknowable one, and those
    are different claims. Returning a very large number instead would
    sort the item to the bottom as though it had been measured.
    """
    return market_share.days_to_sell(volume_remain, volume_per_day,
                                     get_market_share() if share is None else share)


def return_per_day(margin_per_unit, units, capital_locked, days):
    """
    The ranking number: what each ISK of committed capital earns per day.

    (margin x units) / (capital x days). Expressed as a fraction, so
    0.004 is 0.4% a day -- comparable across items of any price, which is
    the point. A 20% margin over thirty days is 0.6%/day; a 4% margin
    over seven is 0.57%/day, and they are much closer than they look.

    None whenever an input is missing or zero. Negative is a real and
    useful answer: the trade loses money, and saying so is the job.
    """
    if margin_per_unit is None or not units or not capital_locked or not days:
        return None
    if capital_locked <= 0 or days <= 0:
        return None
    return (margin_per_unit * units) / (capital_locked * days)


def order_economics(status, cost_basis_by_type=None, share=None):
    """
    The standing-order view of one open order, from a My Orders status
    row (undercut_check.get_order_statuses) plus optional cost basis.

    Returns a dict that always carries `reason` when something could not
    be computed, so the page can say why rather than render a blank.

    THE TWO CASES, because an order is only ever one side of a trade:

    SELL order. The capital is what the stock COST, not what it is
    listed at -- listing something at a hopeful price does not tie up
    that much ISK, it ties up what you paid. Margin is the sale after
    fees minus that cost. Without a cost basis on record neither is
    knowable, and both come back None.

    BUY order. The capital is the ISK committed to the order
    (price x volume), which is exact. The margin is NOT computed: it
    would need an exit price, and a buy order does not carry one. The
    two real numbers -- ISK committed and expected fill time -- are
    still returned, because a 90M bid that takes six weeks to fill is
    precisely the slow capital this module exists to show.

    (Pairing a buy and a sell on the same item to get a true round-trip
    margin is a genuine next step and is deliberately NOT done here --
    it is a different claim, about a loop rather than about one order,
    and it needs a rule for what to do when the two sides are at
    different stations.)
    """
    volume_remain = status.get("volume_remain") or 0
    price = status.get("my_price")
    type_id = status.get("type_id")
    region_id = status.get("region_id")
    location_id = status.get("location_id")
    is_buy = bool(status.get("is_buy_order"))

    out = {
        "type_id": type_id,
        "is_buy_order": is_buy,
        "volume_remain": volume_remain,
        "daily_volume": None,
        "share_note": None,
        "fill_days": None,
        "margin_per_unit": None,
        "capital_locked": None,
        "return_per_day": None,
        "on_market_days": status.get("on_market_days"),
        "reprice_drag": None,
        "margin_after_reprices": None,
        "reason": None,
    }

    if region_id and type_id:
        out["daily_volume"] = daily_volume(region_id, type_id)
        if share is None:
            found = market_share.share_for(region_id, type_id, is_buy)
            share, out["share_note"] = found["share"], market_share.in_words(found, is_buy)
    out["fill_days"] = fill_days(volume_remain, out["daily_volume"], share=share)
    # EVERY missing input, not the first one found. Two can be absent at
    # once, and naming only one means fixing it changes nothing and the
    # page still will not say why -- the same half-answer that made a
    # recovered corp-sync failure look like a broken feature.
    missing = []
    if out["daily_volume"] is None:
        missing.append("no market history for this item yet")

    cost_basis = (cost_basis_by_type or {}).get(type_id)
    if is_buy:
        out["capital_locked"] = (price or 0) * volume_remain
    elif cost_basis:
        out["capital_locked"] = cost_basis * volume_remain
        out["margin_per_unit"] = net_margin_per_unit(
            cost_basis, price, location_id=location_id)
    else:
        missing.append("no cost basis on record for this stock")

    # What the babysitting costs (the maintainer, 2026-10-30: "the cost of
    # reposting orders will add up pretty quick"). Charged against the
    # margin before the return is taken, because it comes out of the
    # same trade -- and left as None, not zero, when his change log
    # cannot support a rate.
    out["reprice_drag"] = None
    effective_margin = out["margin_per_unit"]
    if out["margin_per_unit"] is not None and out["fill_days"]:
        drag = reprice_drag((price or 0) * volume_remain, out["fill_days"], location_id=location_id)
        if drag and volume_remain:
            out["reprice_drag"] = drag
            effective_margin = out["margin_per_unit"] - (drag["total"] / volume_remain)
    out["margin_after_reprices"] = (
        effective_margin if out["reprice_drag"] else None)

    out["return_per_day"] = return_per_day(
        effective_margin, volume_remain, out["capital_locked"],
        out["fill_days"])
    if out["return_per_day"] is None and not missing:
        if out["margin_per_unit"] is None:
            missing.append("only the buy side is open -- no sell price to "
                           "measure a return against")
        else:
            missing.append("not enough to compute a return")
    out["reason"] = "; ".join(missing) if missing else None
    return out


def sync_order_market_history(statuses):
    """
    Make sure the items he holds orders in have daily history on file.

    Called from the orders sync rather than from a page render. Two
    reasons: that sync is already an ESI cycle on a timer, and
    ensure_history_synced has a 24-hour freshness guard of its own, so
    this is a no-op on all but one run a day per item. Twenty-odd items
    once a day is nothing; the same work on every page view would not be.

    Best-effort per item -- one unlucky fetch must not take the orders
    sync down with it, since orders are the thing the page is actually
    for.
    """
    seen = set()
    for status in statuses:
        key = (status.get("region_id"), status.get("type_id"))
        if not all(key) or key in seen:
            continue
        seen.add(key)
        try:
            market_history.ensure_history_synced(key[0], key[1])
        except esi_client.EsiRateLimited:
            break       # the rest would only wait in the same queue; next time
        except Exception:
            continue
    return len(seen)


# Sales figures for what he could build are looked up again after this long,
# so many at a time. ESI answers 100 a minute for the whole app, and this
# must never be what a scan he is waiting for has to queue behind.
BUILDABLE_HISTORY_MAX_AGE_SECONDS = 2 * 24 * 60 * 60
BUILDABLE_HISTORY_AT_ONCE = 40
# After this many that wouldn't come, it is EVE or the connection and not the
# items. And one that wouldn't is left for a day, or the same few at the head
# of the queue would stop all the others for good.
BUILDABLE_HISTORY_FAILURES = 3
_NO_HISTORY_SINCE = {}          # (region, type): when it last wouldn't come


def top_up_buildable_history(region_id, at_most=BUILDABLE_HISTORY_AT_ONCE, also=()):
    """
    Keep the sales figures of everything he could build or invent current,
    the oldest first, a few after each data refresh. Also whatever would say
    what one of his batches was expected to earn (turned_out.wants_history).
    Whatever is left of at_most after that goes to `also`, [(region_id,
    type_ids, how old they may be)]: what he has now, at every hub he sells at
    (where_to_sell.wants_history), and then what he could build
    (what_to_start.wants_history).
    Returns how many it looked up.

    Until 2026-12-24 nothing did this. The Production lists read what is
    stored and never ask, so what an item sells for and how fast was
    whatever it had been the last time he pressed the button: ten days old
    for 106 of his 208 products, and never looked up at all for 47. He
    expects one refresh to bring everything ("I thought everything pulled
    from the one data refresh").
    """
    import industry_calculator
    import turned_out

    due = _due_for_a_look(region_id, industry_calculator.buildable_products(), turned_out.wants_history(region_id))
    for other_region, type_ids, max_age in also:
        due += [one for one in _due_for_a_look(other_region, type_ids, max_age=max_age) if one not in due]
    looked_up = failed = 0
    for region_id, type_id in due[:at_most]:
        if esi_client.error_budget()["low"]:
            break
        try:
            market_history.ensure_history_synced(
                region_id, type_id, max_age=BUILDABLE_HISTORY_MAX_AGE_SECONDS)
        except esi_client.EsiRateLimited:
            break       # the rest would only wait in the same queue; next time
        except Exception:
            _NO_HISTORY_SINCE[(region_id, type_id)] = time.time()
            failed += 1
            if failed >= BUILDABLE_HISTORY_FAILURES:
                break
            continue
        looked_up += 1
    return looked_up


def _due_for_a_look(region_id, type_ids, in_any_case=frozenset(), max_age=BUILDABLE_HISTORY_MAX_AGE_SECONDS):
    """
    [(region_id, type_id)], the longest ago first: those of type_ids whose
    sales figures are too old, and in_any_case. Not one that wouldn't come
    within the last day.
    """
    conn = db.get_connection()
    asked = dict(conn.execute(
        "SELECT type_id, fetched_at FROM market_history_sync WHERE region_id = ?", (region_id,)))
    conn.close()
    due_before = time.time() - max_age
    a_day_ago = time.time() - 24 * 60 * 60
    stale = {t for t in type_ids if asked.get(t, 0) < due_before}
    return [(region_id, t) for t in sorted(stale | in_any_case, key=lambda t: (asked.get(t, 0), t))
            if _NO_HISTORY_SINCE.get((region_id, t), 0) < a_day_ago]


# ---------------------------------------------------------------------------
# Discovery: what else is worth standing an order in?
#
# The maintainer, 2026-10-30, step 3: find slow-order candidates by spread after
# fees, mid-band daily volume, few competing orders and price stability;
# rank by return per day and show the capital required.
#
# The Station Trading page already looks for two-sided spreads and ranks
# them by margin percent. That is the flipping question, and step 2 was
# the argument that it is the wrong one for capital you intend to park:
# the fattest margin at a hub is routinely an item that trades four units
# a week. Same candidates, different question, so the spread arithmetic
# is shared (station_trading.spread_candidates) and only the judging
# lives here.
#
# WHY A BAND RATHER THAN A FLOOR ON VOLUME
#
# Too thin is obvious -- the order never fills. Too thick is the one
# worth saying out loud: the heavily traded items at a hub are where the
# 0.01-ISK undercut war lives, and a standing order there is not a
# standing order, it is a commitment to reprice every ten minutes. That
# is the opposite of what this feature is for, so the top of the band is
# a real filter and not a formality.
# ---------------------------------------------------------------------------

SLOW_MIN_DAILY_VOLUME = 20        # below this the order is furniture
SLOW_MAX_DAILY_VOLUME = 20_000    # above this you are in a repricing war
SLOW_MAX_VOLATILITY_PCT = 12.0    # stdev of daily % moves; above this the spread is noise
SLOW_MAX_FILL_DAYS = 45.0         # capital parked longer than this is not an order, it's a donation
SLOW_CANDIDATE_POOL = 150         # how many candidates may cost an ESI history call
SLOW_TOP_N = 40

# A spread this wide at a trade hub is not an opportunity, it is a book
# nobody is making a market in -- the "best sell" is somebody's forgotten
# order from a month ago. The maintainer's first live run at Jita came back with a
# MEDIAN margin of 364% and a 95th percentile of 1,423%, on items trading
# about one unit a day. Rejected and counted rather than dropped, so the
# tally still shows how many there were.
SLOW_MAX_MARGIN_PCT = 1.0

# Volatility needs enough price points to mean anything. Below this,
# "stable" is not a finding, it is an absence -- and absence reported as
# zero is exactly how an unmeasured item sails through a stability
# filter looking like the calmest thing on the market.
MIN_VOLATILITY_SAMPLE_DAYS = 10


def price_stability(history):
    """
    (volatility_pct, measured) -- the standard deviation of day-over-day
    percent moves, and whether there was enough history to say.

    Delegates the arithmetic to market_volatility, which already owns it
    for the Trends screener. What is added here is the second half of the
    tuple: that function returns 0.0 both for "rock steady" and for "not
    enough data", and those must not be the same answer to a filter whose
    job is to reject jumpy items.
    """
    import market_volatility

    prices = [h.get("average") for h in (history or [])
              if h.get("average") is not None]
    if len(prices) < MIN_VOLATILITY_SAMPLE_DAYS:
        return None, False
    return market_volatility._recent_volatility_pct(history), True


def _round_trip_days(units, volume_per_day, share=None, buy_share=None):
    """
    Days for BOTH orders to clear, which is the cycle a standing margin
    trade actually turns on.

    Buy fills, then sell fills: two fills, so twice the one-sided
    estimate. Charging only one of them would halve every cycle and
    double every return -- and it would do it silently, because a
    one-sided number looks perfectly reasonable on its own.

    buy_share when the two sides are known to differ, which they do: his
    buy orders win a good deal less of the market than his sell orders.
    """
    selling = fill_days(units, volume_per_day, share=share)
    buying = fill_days(units, volume_per_day, share=buy_share or share)
    return None if selling is None or buying is None else buying + selling


def find_standing_candidates(hub_name, isk_budget=None, share=None,
                             min_daily_volume=SLOW_MIN_DAILY_VOLUME,
                             max_daily_volume=SLOW_MAX_DAILY_VOLUME,
                             max_margin_pct=SLOW_MAX_MARGIN_PCT,
                             max_volatility_pct=SLOW_MAX_VOLATILITY_PCT,
                             max_fill_days=SLOW_MAX_FILL_DAYS,
                             top_n=SLOW_TOP_N, pool_size=SLOW_CANDIDATE_POOL,
                             sync_history=True, measurements=None, progress=None):
    """
    Items at `hub_name` worth standing a two-sided order in, best return
    per day first.

    `isk_budget` is ISK PER ITEM -- what you would park in one order --
    and it is an input, not a ceiling to be worked around: it sizes every
    candidate, which is what makes the cycle times comparable. A budget
    too large for a hub's cheap items shows up honestly as a pile of
    "too slow" rejections rather than as a page of shrunken orders.

    Pass a list as `measurements` to have every MEASURED candidate
    recorded before any filter sees it -- volume, competition, price
    movement, cycle length. That is how the thresholds get checked
    against real data instead of re-guessed: a count of "7 too thin"
    says nothing about whether the floor is in the right place, while
    the distribution it came from says exactly. Nothing in the normal
    path passes it; see diagnose_blueprint.py --standing.

    Returns {"results", "total_found", "pool_checked", "fee_rate_source",
             "rejected"} -- `rejected` being a tally of why candidates
    fell out, because a screener that only ever shows survivors gives no
    way to tell "nothing qualifies" from "the filters are too tight".

    WHAT IT COSTS. The hub's orders (free if a scan just loaded them), plus at most `pool_size` market-history calls, each cached for
    a day. The pool is pre-ranked by total profit at full size -- the
    deliberately optimistic ordering, since every later filter can only
    shrink a candidate, never promote one. Items already outside the
    competition band are dropped before the pool is cut, because those
    are free to reject and spending an ESI call to reject them is waste.
    """
    import station_trading
    from arbitrage_calculator import TRADE_HUBS, get_effective_fee_components

    station_trading._verify_hub_station(hub_name)
    location_id = station_trading.HUB_STATIONS[hub_name]
    region_id = TRADE_HUBS[hub_name]
    isk_budget = (station_trading.DEFAULT_ISK_BUDGET
                  if isk_budget is None else isk_budget)
    # Asked for once: this runs on a scan's own thread, where nothing else
    # would remember it from one candidate to the next.
    shares = market_share.measure() if share is None else None

    station_cache = station_trading.orders_at(hub_name)
    tax_rate, broker_rate, fee_rate_source = get_effective_fee_components(location_id)

    candidates = station_trading.spread_candidates(
        station_cache, tax_rate, broker_rate, isk_budget)

    rejected = {"implausible": 0, "too_thin": 0, "too_busy": 0,
                "too_jumpy": 0, "stability_unknown": 0, "too_slow": 0,
                "no_history": 0, "not_checked": 0}

    # COMPETITION IS NOT A FILTER, and the first version had it as the
    # first one. The maintainer's live Jita run threw out 4,850 of 5,000 spreads on
    # a cap of twelve orders a side, leaving only the dead tail -- median
    # one unit traded a day. At a hub a deep book is what an actively
    # traded item LOOKS like; rejecting on it deletes every real item and
    # keeps the forgotten ones.
    #
    # The thing the cap was meant to guard against -- getting dragged
    # into the 0.01-ISK undercut loop -- is handled twice over without
    # it. An item where that loop is running has had its spread competed
    # down below fees, so it never clears spread_candidates in the first
    # place; and the maintainer, 2026-10-30: "they did increase fees awhile back to
    # help avoid it as much. The cost of reposting orders will add up
    # pretty quick. I will be adjusting orders as needed, manually." The
    # count stays on the page as a column, because it is worth seeing.
    #
    # What a wildly fat spread DOES mean at a hub is a broken book, so
    # that is the free rejection instead -- and it is free for the same
    # reason the old one was: no history lookup needed to see it.
    in_band = []
    for c in candidates:
        if max_margin_pct and c["margin_pct"] > max_margin_pct:
            rejected["implausible"] += 1
            continue
        in_band.append(c)

    # Which candidates get to cost an ESI call. Order-book depth, the
    # same proxy scan_margin_trades uses, because at a hub it is the best
    # free signal that an item actually trades -- and the pool is the
    # whole ballgame: everything downstream can only shrink it.
    #
    # It replaces ranking by total profit at full budget, which sounds
    # sensible and is a trap: that figure is margin x (budget / price),
    # so the cheapest items with the silliest margins dominate it by
    # orders of magnitude. On the maintainer's live run all 150 lookups went to
    # items trading about one unit a day, and 146 of them came back
    # rejected as too thin. The pool was spending its entire ESI budget
    # proving that dead items are dead.
    in_band.sort(key=lambda c: c["buy_order_count"] + c["sell_order_count"],
                 reverse=True)
    pool = in_band[:pool_size]

    results = []
    for n, c in enumerate(pool):
        if progress and n and n % 10 == 0:
            progress(f"Checking standing-order candidates: {n} of {len(pool)}...")
        if sync_history:
            try:
                market_history.ensure_history_synced(
                    region_id, c["type_id"], max_age=market_history.SCAN_MAX_AGE_SECONDS)
            except Exception:
                pass  # one bad fetch is one missing candidate, not a dead scan
        history = market_history.peek_history(region_id, c["type_id"],
                                              days=VOLUME_WINDOW_DAYS)
        if history is None:
            # Never successfully asked about, which is a fact about us and
            # not about the item. Counted apart from the ones that nobody
            # trades.
            if measurements is not None:
                measurements.append({"type_id": c["type_id"], "daily_volume": None,
                                     "competing": max(c["buy_order_count"],
                                                      c["sell_order_count"]),
                                     "margin_pct": c["margin_pct"],
                                     "volatility_pct": None, "cycle_days": None,
                                     "verdict": "not_checked"})
            rejected["not_checked"] += 1
            continue
        if not history:
            if measurements is not None:
                measurements.append({"type_id": c["type_id"], "daily_volume": None,
                                     "competing": max(c["buy_order_count"],
                                                      c["sell_order_count"]),
                                     "margin_pct": c["margin_pct"],
                                     "volatility_pct": None, "cycle_days": None,
                                     "verdict": "no_history"})
            rejected["no_history"] += 1
            continue

        volume_per_day = market_history.per_day(history, VOLUME_WINDOW_DAYS)
        measured = None
        if measurements is not None:
            measured = {"type_id": c["type_id"], "daily_volume": volume_per_day,
                        "competing": max(c["buy_order_count"], c["sell_order_count"]),
                        "margin_pct": c["margin_pct"], "volatility_pct": None,
                        "cycle_days": None, "verdict": None}
            measurements.append(measured)
        if volume_per_day < min_daily_volume:
            if measured is not None:
                measured["verdict"] = "too_thin"
            rejected["too_thin"] += 1
            continue
        if max_daily_volume and volume_per_day > max_daily_volume:
            if measured is not None:
                measured["verdict"] = "too_busy"
            rejected["too_busy"] += 1
            continue

        volatility, is_measurable = price_stability(history)
        if measured is not None:
            measured["volatility_pct"] = volatility
        if not is_measurable:
            # Unknown is not a pass. The whole point of the filter is to
            # keep capital out of items whose price wanders, and an
            # unmeasured item is the one we know least about.
            if measured is not None:
                measured["verdict"] = "stability_unknown"
            rejected["stability_unknown"] += 1
            continue
        if max_volatility_pct and volatility > max_volatility_pct:
            if measured is not None:
                measured["verdict"] = "too_jumpy"
            rejected["too_jumpy"] += 1
            continue

        # THE ORDER SIZE IS THE BUDGET, and deliberately not a multiple
        # of the item's own volume. This is the one design decision the
        # whole screen turns on, so it is worth the paragraph.
        #
        # scan_margin_trades caps its order size at N days of the item's
        # traded volume, which is right for ranking by margin percent.
        # It cannot be right here: if size is proportional to volume,
        # then time-to-fill is the SAME for every item by construction
        # (units/volume cancels), every row reports an identical cycle,
        # and return-per-day collapses back to margin-divided-by-a-
        # constant -- which is to say, back to the margin ranking this
        # screen exists to disagree with. The first version did exactly
        # that and the table came out sorted by margin with a column of
        # identical "45d" beside it.
        #
        # So: a fixed amount of ISK per item, which is what "how much
        # would I park in one order" actually means, and the cycle is
        # then a real measurement that differs per item. An item that
        # cannot absorb that much ISK inside max_fill_days is REJECTED
        # and counted -- never quietly shrunk until it fits, which would
        # turn "this item can't take your money" into a flattering row.
        units = c["max_units"]
        if share is not None:
            sell_share = buy_share = share
            share_note = None
        else:
            selling = market_share.share_for(region_id, c["type_id"], False, shares)
            buying = market_share.share_for(region_id, c["type_id"], True, shares)
            sell_share, buy_share = selling["share"], buying["share"]
            share_note = (market_share.in_words(buying, True) + ", and "
                          + market_share.in_words(selling, False))
        cycle_days = _round_trip_days(units, volume_per_day, share=sell_share,
                                      buy_share=buy_share)
        if measured is not None:
            measured["cycle_days"] = cycle_days
        if cycle_days is None or cycle_days > max_fill_days:
            if measured is not None:
                measured["verdict"] = "too_slow"
            rejected["too_slow"] += 1
            continue

        capital = c["my_buy_price"] * units
        # Same correction as order_economics, over the ROUND TRIP: an
        # order being held is an order being repriced, and here that is
        # true of both legs. Valued at the capital rather than tracking
        # each leg's own value separately -- the two differ by the
        # margin, which is small against the fee arithmetic, and
        # pretending to a precision the count does not have would be
        # false comfort.
        drag = reprice_drag(capital, cycle_days, location_id=location_id)
        margin_after = c["net_profit_per_unit"]
        if drag and units:
            margin_after = c["net_profit_per_unit"] - (drag["total"] / units)

        rpd = return_per_day(margin_after, units, capital, cycle_days)
        if rpd is None or rpd <= 0:
            if measured is not None:
                measured["verdict"] = "too_slow"
            rejected["too_slow"] += 1
            continue

        row = dict(c)
        row.update({
            "max_units": units,
            "total_capital_required": capital,
            "total_net_profit": c["net_profit_per_unit"] * units,
            "avg_daily_volume": volume_per_day,
            "volatility_pct": volatility,
            "cycle_days": cycle_days,
            "return_per_day": rpd,
            "reprice_drag": drag,
            "margin_after_reprices": margin_after if drag else None,
            "sell_share": sell_share,
            "buy_share": buy_share,
            "share_note": share_note,
        })
        if measured is not None:
            measured["verdict"] = "kept"
            measured["return_per_day"] = rpd
        results.append(row)

    # The ranking the whole feature exists for. Margin percent is what
    # the margin-trade scan sorts on and it is the wrong key here: a 20%
    # spread on an item that turns over monthly loses to a 4% spread
    # that turns over weekly, and only this ordering says so.
    results.sort(key=lambda r: r["return_per_day"], reverse=True)
    top = results[:top_n]
    station_trading._add_item_names(top)
    return {
        "results": top,
        "total_found": len(results),
        # Both counts, because the first version reported the pool size
        # as though it were the number of spreads on the book and there
        # was no way to tell how much had been left unexamined.
        "candidates_total": len(candidates),
        "in_band_total": len(in_band),
        "pool_checked": len(pool),
        "fee_rate_source": fee_rate_source,
        "rejected": rejected,
    }


# ---------------------------------------------------------------------------
# Reprice drag: what the babysitting costs.
#
# The maintainer, 2026-10-30: "The cost of reposting orders will add up pretty
# quick." Every figure above assumes you post an order once and wait. In
# practice an order on a contested item is moved again and again until it is
# gone, and EVE charges a fee each time.
#
# MEASURED, NOT ASSUMED, from his own order_change_log. But not as a rate a
# day. Until 2026-12-25 it was: price changes, over orders, over the days the
# LOG had been running. An order is up for a few days and the log for four
# months, so that came to one reprice a month for somebody who does it daily:
# a twentieth of the real cost of something that sells in a week. A rate over
# the days the orders were up isn't it either: he moves an order nearly every
# day at first, and hardly after ten days, and what takes a year to sell was
# charged for a year of it.
#
# So it is read straight off his orders: of all that were still up after so
# many days, how often had they been moved by then. An item's own record is
# no better at telling than all of them together (tried on the second half
# of his 622 orders, going by the first), so there is one answer for all.
# ---------------------------------------------------------------------------

# How many orders an answer has to rest on. For a longer time than that many
# of his orders have lasted, it is the answer for the longest that many did.
ORDERS_TO_GO_BY = 20
_ORDER_LIVES = {"key": None, "lives": [], "answers": {}}


def _order_lives():
    """
    [(days up, [(day, ISK repriced)], ISK listed)], one for each sell order
    the app saw from its first day.
    """
    conn = db.get_connection()
    try:
        key = (str(db.DB_PATH), conn.execute("SELECT MAX(id) FROM order_change_log").fetchone()[0],
               int(time.time() // 3600))
        if _ORDER_LIVES["key"] == key:
            return _ORDER_LIVES
        still_up = {row[0] for row in conn.execute("SELECT order_id FROM character_orders")}
        orders = {}
        for order_id, old_price, new_price, units, old_issued, issued, seen in conn.execute(
                "SELECT order_id, old_price, new_price, new_volume_remain, old_issued, new_issued, detected_at "
                "FROM order_change_log WHERE is_buy_order = 0 ORDER BY id"):
            seen, placed = _parse_log_time(seen), _parse_log_time(issued)
            if old_price is None and placed and new_price and units:
                orders[order_id] = {"placed": placed, "listed": new_price * units, "moved": [], "last": seen}
            order = orders.get(order_id)
            if order is None:
                continue
            order["last"] = max(order["last"], seen)
            if old_price is not None and new_price != old_price and issued != old_issued and placed:
                order["moved"].append((placed, new_price * (units or 0)))
    finally:
        conn.close()
    now, day = datetime.now(timezone.utc), 86400.0
    lives = [(((now if order_id in still_up else o["last"]) - o["placed"]).total_seconds() / day,
              [((when - o["placed"]).total_seconds() / day, value) for when, value in o["moved"]], o["listed"])
             for order_id, o in orders.items()]
    _ORDER_LIVES.update(key=key, lives=lives, answers={})
    return _ORDER_LIVES


def reprices_in(days):
    """
    (times, worth) -- how often one of his sell orders has been repriced by
    the time it has been up for `days`, and for how many times what it was
    listed for: an order that has half sold costs half as much to move.
    None when he hasn't had ORDERS_TO_GO_BY, which is not the same as never.
    """
    known = db.remembered(("order lives",), _order_lives)
    if len(known["lives"]) < ORDERS_TO_GO_BY:
        return None
    longest = sorted((life[0] for life in known["lives"]), reverse=True)[ORDERS_TO_GO_BY - 1]
    days = min(round(days, 1), longest)
    if days not in known["answers"]:
        def by(day):
            moved = [([value for when, value in moves if when <= day], listed)
                     for up, moves, listed in known["lives"] if up >= day]
            return (sum(len(values) for values, _listed in moved) / len(moved),
                    sum(sum(values) / listed for values, listed in moved) / len(moved))
        # The few orders that last a month are the ones nobody undercuts. That
        # makes a month cheaper than two weeks, which it can't be.
        times, worth = zip(*(by(day) for day in [*range(1, math.ceil(days)), days]))
        known["answers"][days] = max(times), max(worth)
    return known["answers"][days]


def _parse_log_time(value):
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def reprice_drag(order_value, days, location_id=None):
    """
    {"fee_each", "expected", "total"} -- what keeping this order the cheapest
    for `days` is expected to cost in fees, over about `expected` reprices,
    or None when he hasn't repriced enough for the app to say.

    One reprice of an order whose total value does not change costs
    `(1 - discount) x broker_rate x value` -- that is EVE's own relist
    formula with the increase term zero, which is the normal case when
    you are undercutting rather than raising your price. The formula is
    not reimplemented here: arbitrage_calculator.relist_fee is called
    with old and new value equal, so if CCP changes it, this moves too.

    Returning None rather than 0.0 when it can't be told is the whole
    discipline of this module repeated once more. Zero would silently
    improve every return-per-day figure on the page.
    """
    import arbitrage_calculator

    if not order_value or not days or days <= 0:
        return None
    usual = reprices_in(days)
    if usual is None:
        return None
    times, worth = usual

    discount, rate = db.remembered(("relist fee", location_id), lambda: (
        arbitrage_calculator.get_relist_discount()[0],
        arbitrage_calculator.get_broker_fee_rate_for(location_id)["rate"]))
    fee_each = arbitrage_calculator.relist_fee(order_value, order_value, rate, discount)
    if fee_each is None:
        return None
    return {"fee_each": fee_each, "expected": times, "total": fee_each * worth}


def repricing_each(price, units, per_day, location_id):
    """
    What repricing takes off each unit of something he makes, in ISK, for the
    pages that work out ONE RUN of it. One run is not what he puts up for
    sale: this goes by as many as sell in his days of stock
    (restock.get_target_cover_days), or by `units` when those take longer.

    per_day is how many of a day's sales are his, None when nobody has
    looked. 0.0 when he hasn't repriced enough to go by.
    """
    import restock

    days = max(db.remembered(("cover days",), restock.get_target_cover_days), units / per_day if per_day else 0)
    batch = max(units, (per_day or 0) * days, 1)
    drag = reprice_drag(price * batch, days, location_id=location_id)
    return drag["total"] / batch if drag else 0.0


def repricing_at(hub_name, type_id, price, units):
    """repricing_each for one item at a hub, with how fast it sells looked up here."""
    region_id = market_universe.HUBS.get(hub_name)
    per_day = yours_per_day(region_id, type_id, sellability(region_id, type_id)["volume"])
    return repricing_each(price, units, per_day, market_universe.HUB_STATIONS.get(hub_name))


# ---------------------------------------------------------------------------
# Realized return: what the capital actually earned.
#
# The maintainer's step 5, 2026-10-30. Everything above this line is a PROJECTION
# -- what an order should earn, at an assumed share of volume, over an
# estimated fill time. This is the other half: what closed trades
# actually returned per day of capital committed, out of the flips
# table, where nothing is assumed because it already happened.
#
# It exists to be compared against the projection. A screen that only
# ever predicts is a screen nobody can check, and the standing-order
# work has now put four estimates on the page (fill time, market share,
# reprice rate, cycle length) with no feedback loop at all.
#
# THE AGGREGATION IS THE SUBTLE PART, and getting it wrong is easy
# enough that it is worth stating plainly: the average of per-flip
# return rates is NOT the realized return. A 200-ISK profit held for
# half a day is a colossal daily rate on a tiny amount of capital, and
# averaging it alongside a month-long hold lets the trivial trade
# dominate a figure that is supposed to be about ISK. The correct
# denominator is ISK-DAYS -- capital multiplied by the days it was
# tied up, summed -- and the correct numerator is total net profit.
# Ratio of sums, not mean of ratios.
# ---------------------------------------------------------------------------

# A flip closed within this window tied up capital for essentially no
# time. Including it would divide real profit by nearly zero and report
# a daily return in the thousands of percent -- technically true and
# completely useless beside a figure meant for comparing slow orders.
# Counted separately instead: instant flips are a different strategy
# and the app already has a page for them.
INSTANT_FLIP_HOURS = 1.0


def realized_return_by_type(since=None, instant_hours=INSTANT_FLIP_HOURS):
    """
    Per item: what closed trades actually returned per ISK per day.

    Returns a list of dicts sorted by return_per_day descending, each
    with type_id, name, flips, quantity, net_profit, capital (mean ISK
    committed), isk_days, avg_hold_days, return_per_day, instant_flips.

    `since` matches get_profit_by_item's window exactly -- same cutoff
    on the same column -- so the two tables on the Report page can never
    be describing different periods.

    Net profit comes from report.get_net_profit_by_type rather than
    straight off the flips table. The flips rows carry sales tax only;
    broker fees are attributed through a separate and much more careful
    path, and a realized figure that quietly omitted them would flatter
    every item by exactly the cost this whole feature is about.
    """
    import report

    net_by_type = report.get_net_profit_by_type(since=since)

    since_sql, since_params = report._since_clause("flips.closed_date", since)
    conn = db.get_connection()
    try:
        rows = conn.execute(f"""
            SELECT flips.type_id,
                   items.name,
                   flips.quantity,
                   buy_txn.unit_price,
                   buy_txn.date,
                   sell_txn.date,
                   flips.net_profit
            FROM flips
            JOIN items ON flips.type_id = items.type_id
            JOIN transactions AS buy_txn
                 ON flips.buy_transaction_id = buy_txn.transaction_id
            JOIN transactions AS sell_txn
                 ON flips.sell_transaction_id = sell_txn.transaction_id
            {since_sql}
        """, since_params).fetchall()
    finally:
        conn.close()

    by_type = {}
    for type_id, name, quantity, unit_price, bought, sold, flip_net in rows:
        entry = by_type.setdefault(type_id, {
            "type_id": type_id, "name": name, "flips": 0, "quantity": 0,
            "isk_days": 0.0, "capital": 0.0, "hold_days_total": 0.0,
            "instant_flips": 0, "raw_net": 0.0, "raw_rated_net": 0.0,
        })
        entry["flips"] += 1
        entry["quantity"] += quantity or 0
        entry["raw_net"] += flip_net or 0.0

        capital = (unit_price or 0) * (quantity or 0)
        hold_days = _hold_days(bought, sold)
        if hold_days is None:
            # No usable pair of dates. Counted in `flips` so the row
            # still says how many trades it is built on, but it cannot
            # contribute to a rate.
            continue
        if hold_days * 24.0 < instant_hours:
            entry["instant_flips"] += 1
            continue
        entry["isk_days"] += capital * hold_days
        entry["capital"] += capital
        entry["hold_days_total"] += hold_days
        entry["raw_rated_net"] += flip_net or 0.0

    results = []
    for type_id, entry in by_type.items():
        rated = entry["flips"] - entry["instant_flips"]
        # The headline net is report's, so this table and Profit by Item
        # state the same profit for the same item in the same window.
        entry["net_profit"] = net_by_type.get(type_id)
        entry["avg_hold_days"] = (entry["hold_days_total"] / rated) if rated else None
        entry["avg_capital"] = (entry["capital"] / rated) if rated else None

        # The RATE, though, must use only the profit that was actually
        # earned over measured ISK-days. An instant flip contributes
        # profit and no capital-time, so leaving it in the numerator
        # while its zero ISK-days stay out of the denominator inflates
        # the rate by exactly the amount of money made fastest.
        #
        # Broker fees are attributed per TYPE, not per flip, so the
        # type's attributed net is split across its flips in proportion
        # to their own recorded net. That is an allocation, and it is
        # stated here rather than hidden: the alternative is charging a
        # type's whole fee bill against whichever of its trades happened
        # to be slow.
        if entry["raw_net"] and entry["net_profit"] is not None:
            scale = entry["net_profit"] / entry["raw_net"]
        else:
            scale = 1.0
        entry["rated_net_profit"] = entry["raw_rated_net"] * scale
        entry["instant_net_profit"] = entry["net_profit"] - entry["rated_net_profit"] \
            if entry["net_profit"] is not None else None

        # None, not zero, when there is nothing to divide by -- an item
        # whose every trade was instant has no slow-order return, which
        # is a different statement from "it returned nothing".
        entry["return_per_day"] = (
            entry["rated_net_profit"] / entry["isk_days"]
            if entry["isk_days"] > 0 else None)
        results.append(entry)

    results.sort(key=lambda e: (e["return_per_day"] is not None,
                                e["return_per_day"] or 0), reverse=True)
    return results


def realized_portfolio_return(rows):
    """
    One figure for the whole book: total net profit over total ISK-days.

    Deliberately re-derived from the summed components rather than
    averaged across the rows above -- see the module note. Returns
    {"net_profit", "isk_days", "return_per_day", "flips",
     "instant_flips"}, with return_per_day None when nothing was held
    long enough to measure.
    """
    # Only the profit that was earned over measured ISK-days -- see the
    # note in realized_return_by_type. `net_profit` here is therefore
    # NOT the page's total profit figure, and is labelled accordingly.
    net = sum(r.get("rated_net_profit") or 0 for r in rows)
    isk_days = sum(r["isk_days"] for r in rows)
    return {
        "net_profit": net,
        "isk_days": isk_days,
        "flips": sum(r["flips"] for r in rows),
        "instant_flips": sum(r["instant_flips"] for r in rows),
        "return_per_day": (net / isk_days) if isk_days > 0 else None,
    }


def _hold_days(bought, sold):
    start, end = _parse_log_time(bought), _parse_log_time(sold)
    if start is None or end is None:
        return None
    days = (end - start).total_seconds() / 86400.0
    return days if days >= 0 else None
