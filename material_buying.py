"""
material_buying.py -- which components a buy order would save most on.

The maintainer, 2026-11-03: "What would be a good way to track which
manufacturing components I buy at the highest cost. My plan is to set
those as buy orders to try and get the cost down some."

WHY NOT "HIGHEST COST". The expensive components are not the ones worth
changing. What a buy order saves is the spread, and what it saves you
over a month is the spread times how much you actually get through --
so a cheap component you buy constantly with a wide spread beats an
expensive one you buy twice a year. Ranking on unit price, or even on
total spend, puts the wrong rows at the top.

THE THREE NUMBERS, and all three have to be together:

  saving per unit   what you paid, less what a buy order would likely
                    get (the best bid plus one tick -- his choice, and
                    the optimistic one, so it is a CEILING on the
                    saving rather than a forecast).
  monthly saving    that, times your real consumption over the window.
                    The ranking number.
  fill days         how long the order sits before it fills. A buy
                    order that fills slower than you consume the
                    material is not a saving, it is a stockout -- and
                    a stalled build costs more than the spread.

WHAT IT MEASURES AGAINST, and the one thing it cannot see. The paid
price comes from your real buy transactions, not an estimate. ESI does
not record whether a purchase was an instant fill from someone's sell
order or your own buy order completing, so this cannot tell you which
of your buys were already patient ones. It does not need to: a material
you already buy-order shows a paid price near the bid, so its saving
comes out small on its own. Nothing has to be classified.
"""
import db
import esi_client
import market_share
import price_tick
import standing_orders

# Ignore materials below this much total spend in the window. Not a
# judgement about the item -- a saving of a few thousand ISK is real and
# still not worth an order slot, a watch and a reprice.
MIN_SPEND_TO_REPORT = 1_000_000.0

# How far back to measure what he actually buys. Long enough that an
# occasional large purchase does not dominate, short enough to describe
# how he trades now.
DEFAULT_WINDOW_DAYS = 30

# A buy order has to fill fast enough to keep up with consumption, or
# it starves the build it was meant to feed. Expressed as a multiple of
# the window: at 1.0, an order that takes longer to fill than the period
# it supplies is flagged.
STOCKOUT_RATIO = 1.0

# A standing buy order is for something bought REPEATEDLY. The maintainer's first
# live run put a single Kronos -- one unit, one purchase, 992,900,000
# ISK -- third from the top on a 102M "saving", which is not a buying
# habit to optimise, it is a ship he bought once. Flagged rather than
# dropped: a large one-off is worth seeing, just not worth bidding on.
MIN_PURCHASES_FOR_PATTERN = 2

# How many candidates may cost a market-history lookup. Same bounded
# shape as the standing-order screen: the spend floor has already cut
# the list down, and each sync has its own 24-hour freshness guard, so
# this is a handful of calls a day at most.
HISTORY_SYNC_POOL = 60


def material_type_ids():
    """
    (type_ids, scope) -- what counts as a material YOU buy to build
    with, and which rule produced the set.

    SCOPED TO BLUEPRINTS HE OWNS OR HAS RUN. The first version took
    every manufacturing input in the SDE, which sounds conservative and
    is not: if anything anywhere in EVE consumes an item, it qualified.
    The maintainer's first live run put a Kronos third from the top -- a finished
    battleship he bought to fly. His words, 2026-11-03: "Kronos also
    isn't a build material, that is a finished product."

    It is a material to SOMEBODY, which is exactly why the game-wide
    rule cannot tell the difference. What can is his own industry: a
    blueprint he owns, or one he has actually installed a job with.

    scope is "owned" normally, and "sde" on the fallback below -- a
    fresh database with no blueprints and no job history would
    otherwise produce an empty report, which reads as "nothing to save"
    when it means "nothing is known yet".
    """
    conn = db.get_connection()
    try:
        rows = conn.execute("""
            SELECT DISTINCT m.material_type_id
            FROM sde_blueprint_materials m
            WHERE m.activity_id = 1
              AND m.blueprint_type_id IN (
                  SELECT type_id FROM character_blueprints
                  UNION SELECT type_id FROM corporation_blueprints
                  UNION SELECT blueprint_type_id FROM character_industry_jobs
                  UNION SELECT blueprint_type_id FROM corporation_industry_jobs
              )
        """).fetchall()
        scope = "owned"
        if not rows:
            rows = conn.execute(
                "SELECT DISTINCT material_type_id FROM sde_blueprint_materials "
                "WHERE activity_id = 1").fetchall()
            scope = "sde"
    finally:
        conn.close()
    return {row[0] for row in rows}, scope


def purchases_by_type(window_days=DEFAULT_WINDOW_DAYS):
    """
    {type_id: {"name", "quantity", "spend", "avg_unit_price", "buys"}}
    for manufacturing materials bought inside the window.

    The average is WEIGHTED by quantity, not a mean of the unit prices:
    one careless 1,000-unit purchase matters more than ten careful
    10-unit ones, and a plain average would hide exactly that.

    BOUGHT, not built (2026-12-22). A finished job is stored as a purchase
    at cost, under a negative transaction_id (manufactured_lots.py), so
    the Tech 1 modules he makes for his Tech 2 jobs were on this list as
    things he keeps buying, with advice to build them instead.
    """
    # The cutoff is computed here rather than through report's
    # range_cutoff, which only understands the Overview's fixed range
    # KEYS ("24h", "7d", ...) and returns None for anything else. A
    # first version called a report.range_cutoff_days that does not
    # exist, behind a hasattr guard -- so the window was silently
    # ignored and every figure described all of history while claiming
    # to describe a month. Same ISO-8601 UTC format and the same
    # rolling-window-from-now meaning as report.range_cutoff.
    from datetime import datetime, timedelta, timezone

    since = None
    if window_days:
        since = (datetime.now(timezone.utc)
                 - timedelta(days=window_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    materials, material_scope = material_type_ids()

    conn = db.get_connection()
    try:
        if since:
            rows = conn.execute(
                "SELECT t.type_id, COALESCE(i.name, 'type ' || t.type_id), "
                "       SUM(t.quantity), SUM(t.quantity * t.unit_price), COUNT(*) "
                "FROM transactions t LEFT JOIN items i ON t.type_id = i.type_id "
                "WHERE t.is_buy = 1 AND t.transaction_id > 0 AND t.date >= ? "
                "GROUP BY t.type_id",
                (since,)).fetchall()
        else:
            rows = conn.execute(
                "SELECT t.type_id, COALESCE(i.name, 'type ' || t.type_id), "
                "       SUM(t.quantity), SUM(t.quantity * t.unit_price), COUNT(*) "
                "FROM transactions t LEFT JOIN items i ON t.type_id = i.type_id "
                "WHERE t.is_buy = 1 AND t.transaction_id > 0 GROUP BY t.type_id").fetchall()
    finally:
        conn.close()

    out = {}
    out_scope = material_scope
    for type_id, name, quantity, spend, buys in rows:
        if type_id not in materials or not quantity:
            continue
        out[type_id] = {
            "type_id": type_id, "name": name, "quantity": quantity,
            "spend": spend or 0.0, "avg_unit_price": (spend or 0.0) / quantity,
            "buys": buys,
        }
    return out, out_scope


def buy_order_opportunities(hub_name, window_days=DEFAULT_WINDOW_DAYS,
                            min_spend=MIN_SPEND_TO_REPORT, share=None,
                            hub_caches=None, sync_history=True):
    """
    Materials ranked by what switching to buy orders would save over the
    window, best first.

    Each row: paid, best_bid, target_price, saving_per_unit,
    window_saving, quantity, fill_days, capital, stockout_risk, reason.

    `reason` is set and the row still returned when the saving cannot be
    computed -- no order book, no bid, no trade history. A material
    dropped for want of data looks exactly like one with nothing to
    gain, and those are opposite conclusions.
    """
    import station_trading
    from arbitrage_calculator import TRADE_HUBS

    station_trading._verify_hub_station(hub_name)
    location_id = station_trading.HUB_STATIONS[hub_name]
    region_id = TRADE_HUBS[hub_name]
    shares = market_share.measure() if share is None else None

    if hub_caches is None:
        hub_caches = station_trading.get_or_build_full_hub_caches()
    station_cache = station_trading._station_orders(hub_caches[hub_name],
                                                    location_id)

    purchases, material_scope = purchases_by_type(window_days=window_days)
    candidates = {type_id: bought for type_id, bought in purchases.items()
                  if bought["spend"] >= min_spend}

    # MAKE SURE THERE IS HISTORY TO JUDGE FILL TIME WITH. daily_volume
    # only ever reads what is already stored, which is right for it --
    # it runs over every open order and must never trigger a cold fetch.
    # Here that read-only habit produced a near-useless report: the maintainer's
    # first Jita run came back "no market history" on almost every row,
    # because his history is synced for the regions he holds ORDERS in
    # and he trades from Dodixie. The analysis silently degraded at any
    # hub he does not already trade in, which is exactly the hub he
    # might want to compare against.
    #
    # Bounded by spend, biggest first: the floor has already cut the
    # list, and ensure_history_synced has its own 24-hour guard, so a
    # second run the same day costs nothing.
    if sync_history:
        import market_history

        by_spend = sorted(candidates.values(), key=lambda c: -c["spend"])
        for bought in by_spend[:HISTORY_SYNC_POOL]:
            try:
                market_history.ensure_history_synced(region_id, bought["type_id"])
            except esi_client.EsiRateLimited:
                break      # every one after it would stand in the same queue
            except Exception:
                continue   # one bad fetch is one unknown fill time, not a dead report

    results = []
    for type_id, bought in candidates.items():
        row = dict(bought)
        row.update({"best_bid": None, "target_price": None,
                    "saving_per_unit": None, "window_saving": None,
                    "fill_days": None, "share_note": None, "capital": None,
                    "stockout_risk": None, "reason": None,
                    "one_off": bought["buys"] < MIN_PURCHASES_FOR_PATTERN})

        entry = station_cache.get(type_id)
        bids = [o["price"] for o in (entry or {}).get("buy", [])]
        if not bids:
            row["reason"] = "nobody is bidding on this at " + hub_name
            results.append(row)
            continue

        best_bid = max(bids)
        # His choice, 2026-11-03: outbid the top buy order by one tick.
        # The optimistic read -- it assumes you win the bid -- so the
        # saving is a ceiling, and the fill estimate beside it is what
        # stops that being mistaken for a promise.
        target = price_tick.next_above(best_bid)
        row["best_bid"] = best_bid
        row["target_price"] = target
        saving = bought["avg_unit_price"] - target
        row["saving_per_unit"] = saving
        row["window_saving"] = saving * bought["quantity"]
        row["capital"] = target * bought["quantity"]

        if row["one_off"]:
            # Still ranked and still shown -- a billion-ISK purchase is
            # worth seeing -- but never counted as something to act on.
            row["reason"] = (f"bought once in this window, not a buying "
                             f"pattern to put an order on")
        if saving <= 0:
            # Already paying at or under the bid: he is either already
            # buy-ordering this or getting it below market. Kept in the
            # list, because "nothing to gain here" is worth seeing.
            row["reason"] = "already buying at or below the current bid"

        volume = standing_orders.daily_volume(region_id, type_id)
        if volume is None:
            row["reason"] = row["reason"] or "no market history to judge fill time"
        else:
            if shares is None:
                mine = share
            else:
                found = market_share.share_for(region_id, type_id, True, shares)
                mine, row["share_note"] = found["share"], market_share.in_words(found, True)
            row["fill_days"] = standing_orders.fill_days(
                bought["quantity"], volume, share=mine)
            if row["fill_days"] is not None:
                # The check that turns a saving into a decision: an
                # order that takes longer to fill than the period it
                # supplies cannot keep the build fed.
                row["stockout_risk"] = row["fill_days"] > window_days * STOCKOUT_RATIO
        results.append(row)

    # Ranked on ISK saved over the window. Rows that could not be
    # measured sort last rather than being dropped.
    results.sort(key=lambda r: (r["window_saving"] is not None,
                                r["window_saving"] or 0), reverse=True)
    return {
        "hub": hub_name,
        "window_days": window_days,
        "material_scope": material_scope,
        "results": results,
        "total_spend": sum(r["spend"] for r in results),
        "total_saving": sum(r["window_saving"] or 0 for r in results
                            if (r["window_saving"] or 0) > 0),
    }


# ---------------------------------------------------------------------------
# Build it instead?
#
# The maintainer, 2026-11-03, looking at a 250mm Railgun I he pays 160,112 for
# against an 11,250 bid: "Would this be an instance where it would be
# better to build those T1 modules myself? I know the shopping list is
# supposed to factor that into build cost."
#
# It does, and it cannot help here. industry_calculator.substitution
# only ever swaps a material for its ingredients when he ALREADY OWNS
# the blueprint at the build location (_owned_blueprints_for_products
# is the gate). That is correct for what it does -- it is deciding
# whether to use the blueprints in front of him -- but it means the app
# can never say the thing this situation calls for: you are paying
# fourteen times the bid for something whose blueprint would pay for
# itself in a week.
#
# So this answers the other question. For a material he does NOT own a
# blueprint for, what would building it cost, and how long would the
# blueprint take to repay buying it?
#
# WHAT IT ASSUMES, and why each assumption is the pessimistic one:
#   * ME 0. A fresh BPO is unresearched, so this is what he would
#     actually pay on day one, not the best case after research.
#   * Materials at market, ignoring stock he holds -- the replacement
#     cost. Building from minerals he happens to own is not a saving,
#     it is spending the minerals.
#   * The blueprint's own price is CCP's adjusted price, which is a
#     reference value rather than an NPC seed price. Stated as such,
#     because payback in days is only as good as it.
# ---------------------------------------------------------------------------


def build_instead_of_buy(hub_name, rows, window_days=DEFAULT_WINDOW_DAYS,
                         hub_caches=None):
    """
    For each material row, what building it would cost and whether the
    blueprint repays itself.

    Adds to each row, in place: buildable, blueprint_type_id,
    blueprint_name, owns_blueprint, build_cost_per_unit,
    build_saving_per_unit, build_window_saving, blueprint_price,
    payback_days, build_reason.

    Rows it cannot cost carry build_reason and nothing else -- a
    material with no recipe on file and one that is genuinely cheaper
    to buy must not look the same.
    """
    import industry_calculator as ic

    conn = db.get_connection()
    cur = conn.cursor()
    try:
        owned = {row[0] for row in cur.execute(
            "SELECT type_id FROM character_blueprints "
            "UNION SELECT type_id FROM corporation_blueprints")}
        try:
            adjusted = ic.get_adjusted_prices()
        except Exception:
            adjusted = {}

        for row in rows:
            row.update({"buildable": False, "blueprint_type_id": None,
                        "blueprint_name": None, "owns_blueprint": None,
                        "build_cost_per_unit": None,
                        "build_saving_per_unit": None,
                        "build_window_saving": None, "blueprint_price": None,
                        "payback_days": None, "build_reason": None})

            bp = cur.execute("""
                SELECT p.blueprint_type_id, COALESCE(i.name, ''), p.quantity
                FROM sde_blueprint_products p
                LEFT JOIN items i ON p.blueprint_type_id = i.type_id
                WHERE p.product_type_id = ? AND p.activity_id = 1
            """, (row["type_id"],)).fetchone()
            if bp is None:
                row["build_reason"] = "no manufacturing recipe on file"
                continue
            blueprint_type_id, blueprint_name, per_run = bp
            row.update({"buildable": True,
                        "blueprint_type_id": blueprint_type_id,
                        "blueprint_name": blueprint_name or f"type {blueprint_type_id}",
                        "owns_blueprint": blueprint_type_id in owned})

            # ME 0: a fresh blueprint is unresearched.
            requirements = ic.get_material_requirements(blueprint_type_id, 1, 0)
            if not requirements:
                row["build_reason"] = "recipe has no materials on file"
                continue
            try:
                _lines, materials_cost = ic.price_materials(
                    requirements, hub_name, hub_caches=hub_caches,
                    ignore_holdings=True)
            except Exception as exc:
                row["build_reason"] = f"could not price the inputs ({type(exc).__name__})"
                continue

            units = per_run or 1
            row["build_cost_per_unit"] = materials_cost / units
            row["build_saving_per_unit"] = (row["avg_unit_price"]
                                            - row["build_cost_per_unit"])
            row["build_window_saving"] = (row["build_saving_per_unit"]
                                          * row["quantity"])

            if row["owns_blueprint"]:
                row["build_reason"] = "you already own this blueprint"
                continue
            price = adjusted.get(blueprint_type_id)
            if not price:
                row["build_reason"] = "no reference price for the blueprint"
                continue
            row["blueprint_price"] = price
            if row["build_window_saving"] > 0:
                # Days for the saving to repay the blueprint, at his
                # current consumption rate. The number that turns "this
                # is cheaper" into "buy the blueprint".
                per_day = row["build_window_saving"] / window_days
                row["payback_days"] = price / per_day if per_day else None
            else:
                row["build_reason"] = "building it would not be cheaper"
    finally:
        conn.close()
    return rows
