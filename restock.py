"""
restock.py -- "when do I need to start building more?"

the maintainer, 2026-10-15: "Will this also track when finished goods are sold, so
I know when to start building more? They don't have to be completely
sold, but when I will need to start building more."

The question isn't "am I out" -- by then it's too late, because building
takes time. It's "will I be out before a new batch can land". So:

    days of cover  = everything I could still sell / units sold per day
    start building when days of cover <= how long building takes

STOCK IS THREE THINGS, and leaving any of them out gives the wrong
answer in a different direction:

  * in the hangar (character_assets, plus the corp hangar);
  * LISTED on the market -- an item sitting in a sell order is not in
    character_assets at all, it's in the market's hands. Counting only
    the hangar would say he's out of Expanded Cargohold II while 25 of
    them sit on the Dodixie market;
  * in flight -- runs in industry jobs that haven't been delivered.
    Already paid for, not sellable yet, but they WILL land, so counting
    them stops the page shouting "build more" at something already in
    the oven.

SALES RATE comes from his own wallet: units sold per day over the last
30 days, falling back to 90 when 30 holds too few sales to mean
anything. Which window was used is reported, because "0.4 a day" from
two sales and from sixty are very different claims.

LEAD TIME is measured from his own delivered jobs rather than assumed:
the median real duration of each activity in the chain. A Tech 2 item's
chain is copy + invent + manufacture, which is days, where the
manufacturing job alone is a couple of hours -- planning against the
manufacturing step alone would start the restock far too late.
"""
import datetime
import statistics

import db
from db import get_connection

SALES_WINDOW_DAYS = 30
SALES_FALLBACK_WINDOW_DAYS = 90
# Below this many sales, a 30-day rate is noise rather than a trend, and
# the longer window is the more honest number.
MIN_SALES_FOR_SHORT_WINDOW = 3

# How many days of stock a restock aims to put back.
#
# 30 -> 14, the maintainer 2026-10-15: "let do two weeks instead of 30 days to
# start. The market might be to volatile for 30 days."
# 14 -> 7,  the maintainer 2026-11-03: "14 is turning out to be to long for prices
# fluctuating."
#
# Both moves are the same argument, and it is worth stating because the
# number looks like a preference and is not. Building N days of stock
# commits today's material prices to stock that sells over the next N
# days. The longer the cover, the more of the batch is sold at prices
# nobody could see when its cost was fixed -- so a volatile market makes
# a long cover a bet rather than a buffer, whatever the margin looked
# like at install time.
#
# The cost of going shorter is more frequent rebuilds, which the job
# count (JOB_COUNT_PLAN.md) now makes visible on each step -- so if 7
# turns out to mean twice the trips to the industry window, that is a
# number on the page rather than a surprise.
TARGET_COVER_DAYS_SETTING_KEY = "restock_target_cover_days"
DEFAULT_TARGET_COVER_DAYS = 7

# SAFETY MARGIN (the maintainer, 2026-10-25).
#
# should_start used to be `days_of_cover <= lead_time` -- flag it only
# once stock will run out BEFORE a rebuild can land. That is the knife
# edge: the new batch arrives exactly as you hit zero, so any delay is a
# stockout, and in practice nothing ever qualified. On his data, items
# with 0.2 and 0.4 days of cover sat unflagged because a T2 module
# rebuild is quicker still, and the panel was permanently empty.
#
# The margin is how much warning you want on top of the rebuild time.
# Note the asymmetry it fixes: target_cover_days was being used
# ONLY to size the batch, never to decide when to start one -- the app
# knew he wanted a fortnight of cover and wouldn't mention it until he
# had hours.
SAFETY_MARGIN_DAYS_SETTING_KEY = "restock_safety_margin_days"
DEFAULT_SAFETY_MARGIN_DAYS = 3


def get_safety_margin_days():
    raw = db.get_setting(SAFETY_MARGIN_DAYS_SETTING_KEY)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_SAFETY_MARGIN_DAYS
    return value if value >= 0 else DEFAULT_SAFETY_MARGIN_DAYS


def set_safety_margin_days(days):
    db.set_setting(SAFETY_MARGIN_DAYS_SETTING_KEY, str(float(days)))

# Used only when he has never run that activity, so there's no real
# duration to measure. Deliberately not zero: an unmeasured step still
# takes time, and zero would mean "start building the moment you run
# out", which is the mistake this module exists to prevent.
FALLBACK_ACTIVITY_DAYS = {1: 0.25, 5: 1.0, 8: 0.5, 3: 1.0, 4: 1.0}


def get_target_cover_days():
    raw = db.get_setting(TARGET_COVER_DAYS_SETTING_KEY)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_TARGET_COVER_DAYS
    return value if value > 0 else DEFAULT_TARGET_COVER_DAYS


def set_target_cover_days(days):
    db.set_setting(TARGET_COVER_DAYS_SETTING_KEY, str(float(days)))


def _cutoff(days_ago):
    moment = datetime.datetime.utcnow() - datetime.timedelta(days=days_ago)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def sales_rate(cur, type_id):
    """
    {"per_day", "units", "sales", "window_days", "is_fallback"} for one
    item, from his own sell transactions.

    Returns per_day 0.0 with sales 0 when he has never sold it -- a
    perfectly good answer meaning "nothing is draining this", not an
    error.
    """
    def measure(days):
        cur.execute("SELECT COUNT(*), COALESCE(SUM(quantity), 0), MAX(date) FROM transactions "
                    "WHERE type_id = ? AND is_buy = 0 AND date >= ?",
                    (type_id, _cutoff(days)))
        sales, units, last = cur.fetchone()
        return sales or 0, units or 0, last

    sales, units, last_sale = measure(SALES_WINDOW_DAYS)
    window, fallback = SALES_WINDOW_DAYS, False
    if sales < MIN_SALES_FOR_SHORT_WINDOW:
        long_sales, long_units, long_last = measure(SALES_FALLBACK_WINDOW_DAYS)
        if long_sales > sales:
            sales, units, last_sale = long_sales, long_units, long_last
            window, fallback = SALES_FALLBACK_WINDOW_DAYS, True
    return {
        "per_day": units / window if units else 0.0,
        "units": units,
        "sales": sales,
        "window_days": window,
        "is_fallback": fallback,
        "last_sale": last_sale,
        # Whether this still looks like a LIVE line rather than a
        # one-off build from months ago. Several sales, and at least one
        # of them recent. Without this, anything he ever built and sold
        # out of reads as "0.0 days of cover -- start now" forever: the
        # first draft of the suggestions list was almost entirely dead
        # items like a single Vexor Navy Issue sold in August.
        "is_live": sales >= MIN_SALES_FOR_SHORT_WINDOW
                   and bool(last_sale) and last_sale >= _cutoff(SALES_WINDOW_DAYS),
    }


def stock_position(cur, type_id, corp_ids=(), in_flight=0):
    """
    {"on_hand", "listed", "in_flight", "total"} -- everything that could
    still reach a buyer. See this module's docstring for why all three
    parts have to be counted.
    """
    cur.execute("SELECT COALESCE(SUM(quantity), 0) FROM character_assets WHERE type_id = ?",
                (type_id,))
    on_hand = cur.fetchone()[0] or 0
    if corp_ids:
        placeholders = ",".join("?" * len(corp_ids))
        cur.execute(f"SELECT COALESCE(SUM(quantity), 0) FROM corporation_assets "
                    f"WHERE type_id = ? AND corporation_id IN ({placeholders})",
                    (type_id, *corp_ids))
        on_hand += cur.fetchone()[0] or 0

    cur.execute("SELECT COALESCE(SUM(volume_remain), 0) FROM character_orders "
                "WHERE type_id = ? AND is_buy_order = 0", (type_id,))
    listed = cur.fetchone()[0] or 0

    return {"on_hand": on_hand, "listed": listed, "in_flight": in_flight,
            "total": on_hand + listed + in_flight}


def _activity_days(cur, blueprint_type_id, activity_id, corp_ids=()):
    """
    Median real duration of this character's own delivered jobs of that
    activity on that blueprint, in days.

    Median rather than mean: one job left sitting undelivered for a week
    would drag an average into nonsense, and it's the typical job that
    sets the lead time.
    """
    durations = []
    cur.execute("""
        SELECT (julianday(replace(end_date, 'Z', '')) - julianday(replace(start_date, 'Z', '')))
        FROM character_industry_jobs
        WHERE blueprint_type_id = ? AND activity_id = ? AND status = 'delivered'
    """, (blueprint_type_id, activity_id))
    durations.extend(d for (d,) in cur.fetchall() if d and d > 0)
    if corp_ids:
        placeholders = ",".join("?" * len(corp_ids))
        cur.execute(f"""
            SELECT (julianday(replace(end_date, 'Z', '')) - julianday(replace(start_date, 'Z', '')))
            FROM corporation_industry_jobs
            WHERE blueprint_type_id = ? AND activity_id = ? AND status = 'delivered'
              AND corporation_id IN ({placeholders})
        """, (blueprint_type_id, activity_id, *corp_ids))
        durations.extend(d for (d,) in cur.fetchall() if d and d > 0)

    if not durations:
        return FALLBACK_ACTIVITY_DAYS.get(activity_id, 1.0), False
    return statistics.median(durations), True


def lead_time_days(cur, steps, corp_ids=()):
    """
    How long the whole chain takes, from his own job history.

    `steps` is build_plan.expand_steps' output, so a Tech 2 item sums
    copy + invent + manufacture. Does NOT model queuing or how many jobs
    run at once -- it is the time for the chain to run once, which is
    what "start now or you'll be short" turns on.
    """
    total, measured_all = 0.0, True
    breakdown = []
    for step in steps:
        days, measured = _activity_days(cur, step["blueprint_type_id"],
                                        step["activity_id"], corp_ids)
        total += days
        measured_all = measured_all and measured
        breakdown.append({"activity_id": step["activity_id"], "days": days,
                          "measured": measured})
    return {"days": total, "all_measured": measured_all, "breakdown": breakdown}


def restock_status(cur, type_id, steps, corp_ids=(), in_flight=0, target_cover_days=None,
                   safety_margin_days=None):
    """
    The whole answer for one item: how fast it sells, what's left, how
    long a rebuild takes, and whether to start now.

    `should_start` is days_of_cover <= lead_time + safety_margin: by the
    time a new batch lands you would be inside your margin, so start it
    now. `suggested_quantity` tops the position back up to
    target_cover_days of sales.

    The margin is the whole difference between advice you can act on and
    advice that arrives too late -- see SAFETY_MARGIN_DAYS_SETTING_KEY.

    days_of_cover is None when nothing is selling -- an infinity is not
    a useful number to render, and "nothing is draining this" is the
    honest reading.
    """
    if target_cover_days is None:
        target_cover_days = get_target_cover_days()
    if safety_margin_days is None:
        safety_margin_days = get_safety_margin_days()

    rate = sales_rate(cur, type_id)
    position = stock_position(cur, type_id, corp_ids, in_flight=in_flight)
    lead = lead_time_days(cur, steps, corp_ids) if steps else {
        "days": 0.0, "all_measured": False, "breakdown": []}

    per_day = rate["per_day"]
    if per_day <= 0:
        return {
            "rate": rate, "position": position, "lead_time": lead,
            "days_of_cover": None, "should_start": False,
            "suggested_quantity": 0, "target_cover_days": target_cover_days,
            "reason": "no sales in the last "
                      f"{rate['window_days']} days -- nothing is draining this",
        }

    days_of_cover = position["total"] / per_day
    target_units = per_day * target_cover_days
    suggested = max(0, int(round(target_units - position["total"])))
    trigger_days = lead["days"] + safety_margin_days
    should_start = days_of_cover <= trigger_days

    if should_start:
        reason = (f"{days_of_cover:.1f} days of stock left; a rebuild takes "
                  f"{lead['days']:.1f} and you want {safety_margin_days:.0f} days' "
                  f"margin -- start now")
    else:
        reason = (f"{days_of_cover:.1f} days of stock; start in about "
                  f"{max(0.0, days_of_cover - trigger_days):.1f} days")

    return {
        "rate": rate,
        "position": position,
        "lead_time": lead,
        "days_of_cover": days_of_cover,
        "should_start": should_start,
        "suggested_quantity": suggested,
        "target_cover_days": target_cover_days,
        "safety_margin_days": safety_margin_days,
        "trigger_days": trigger_days,
        "reason": reason,
    }
