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

SALES RATE comes from his own wallet and his own orders: units sold in
the last 30 days, falling back to 90 when 30 holds too few sales to mean
anything, over THE DAYS HE HAD IT UP FOR SALE in them. Which window was
used is reported, because "0.4 a day" from two sales and from sixty are
very different claims.

It was over all 30 until 2026-12-28. The maintainer: "It looks off to me, days to
sell should only count days it was actually listed to sell." The middle one
of his items had been up on 11 of them: 199 Warp Scrambler I were gone in 12
days, and this said 6.6 a day. Held against what he sold in the week after,
at 1,074 moments since October, it was a factor of 4.1 out in the middle and
nearly always too low. By the days it was up that is 2.2, and as often too
high as too low, also for what was up a day or two. (By the hour is worse:
2.4, and too high. What is gone in an hour is gone for that day.)

LEAD TIME is from starting the first job to collecting the last. A Tech 2
item's chain is copy + invent + manufacture, which is days, where the
manufacturing job alone is a couple of hours -- planning against the
manufacturing step alone would start the restock far too late. And when he
builds the Tech 1 item in it himself, that is a job too (2026-12-26): beside
the copying and inventing, and before the last one. See lead_time_days.

Each job counts for what it takes the character who would run it, at the
size it would be (industry_calculator.job_time). It was the median of his
own past jobs until then, which said 6 hours for 50 Ion Blaster Cannon II
he had never built. That is 12, after 26 for the Tech 1 ones.
"""
import datetime
import statistics

import db
import market_share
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


def days_for_sale(cur, type_id, window):
    """
    On how many of the last `window` days he had a sell order up for it, or sold
    any: one that came and went between two refreshes left nothing else. There is
    no telling about the days before the app kept track of his orders, so those
    count, up to the last sale when he has none up now.
    """
    now = datetime.datetime.now(datetime.timezone.utc)
    first = now - datetime.timedelta(days=window)
    orders, since = db.remembered(("when for sale",), lambda: market_share.when_for_sale(cur.connection, now))
    days = {datetime.date.fromisoformat(day) for day, in cur.execute(
        "SELECT DISTINCT substr(date, 1, 10) FROM transactions WHERE type_id = ? AND is_buy = 0 AND date >= ?",
        (type_id, _cutoff(window)))}
    unknown = since.date() if _listed(cur, type_id) or not days else min(since.date(), max(days))
    for began, ended in [(first.date(), unknown)] + [(a.date(), z.date()) for a, z in orders.get(type_id, ())]:
        day = max(began, first.date())
        while day <= ended:
            days.add(day)
            day += datetime.timedelta(days=1)
    return min(window, len(days))           # today and the first one are both in there


def sales_rate(cur, type_id):
    """
    {"per_day", "units", "sales", "window_days", "days_for_sale", "is_fallback"}
    for one item, from his own sell transactions. per_day is over the days he
    had it for sale.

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
    days = days_for_sale(cur, type_id, window)
    return {
        "per_day": units / days if units else 0.0,
        "units": units,
        "sales": sales,
        "window_days": window,
        "days_for_sale": days,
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


def how_fast(cur, type_id):
    """
    sales_rate, and "none_for_sale": the day of the last sale of something he
    has sold none of for a month because he had none for sale (2026-12-26), which
    says nothing about how fast it goes. Otherwise None.
    """
    rate = sales_rate(cur, type_id)
    ran_out = not rate["is_live"] and rate["sales"] >= MIN_SALES_FOR_SHORT_WINDOW and not _listed(cur, type_id)
    return {**rate, "none_for_sale": rate["last_sale"][:10] if ran_out else None}


def _listed(cur, type_id):
    """How many he has up for sale."""
    return cur.execute("SELECT COALESCE(SUM(volume_remain), 0) FROM character_orders "
                       "WHERE type_id = ? AND is_buy_order = 0", (type_id,)).fetchone()[0]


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

    listed = _listed(cur, type_id)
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


def _days_until(moment):
    """From now to an ISO date out of ESI, 0 once it has passed."""
    end = datetime.datetime.strptime(moment[:19], "%Y-%m-%dT%H:%M:%S")
    return max(0.0, (end - datetime.datetime.utcnow()).total_seconds() / 86400)


def lead_time_days(cur, steps, corp_ids=()):
    """
    How long the whole chain takes, start to finish.

    `steps` is a build_plan item's: copy, invent, manufacture, each after the
    one before it, and with materials attached the parts he builds himself.
    A part is waited for by the step it is for (its "parts"), and runs beside
    whatever else that step is waiting for: a Tech 1 gun can be built while
    the blueprint for the Tech 2 one is being invented. What is in a job
    already takes what is left of that job.

    "seconds" on a step is its own time. Without it, because nobody can run
    it yet or EVE's times aren't here, the median of his past jobs for it.
    Does NOT model queuing for a slot, or him not being there when one ends:
    it is the least it can take, which is what "start now or you'll be short"
    turns on.

    {"days", "all_measured", "breakdown", "part"}. part is what the last job
    waits for longer than for its blueprint, {"name", "days"}: how much of
    days is because of it. None when there is no such thing.
    """
    breakdown = []

    def takes(step):
        if step.get("runs") == 0 and step.get("running_until"):
            days, measured = _days_until(step["running_until"]), True
        elif step.get("seconds") is not None:
            days, measured = step["seconds"] / 86400, True
        else:
            days, measured = _activity_days(cur, step["blueprint_type_id"], step["activity_id"], corp_ids)
        breakdown.append({"activity_id": step["activity_id"], "days": days, "measured": measured})
        return days

    def parts_of(step):
        """(how long until they are there, the name of the last one)"""
        waits = [(parts_of(part)[0] + takes(part), part["part"]["name"]) for part in step.get("parts") or ()]
        waits += [(_days_until(part["until"]), part["name"]) for part in step.get("running_parts") or ()]
        return max(waits, default=(0.0, None))

    done, part = 0.0, None
    for step in steps:
        if step.get("part"):
            continue                    # counted with the step it is for
        there, name = parts_of(step)
        part = {"name": name, "days": there - done} if there > done else None
        done = max(done, there) + takes(step)
    return {"days": done, "all_measured": all(b["measured"] for b in breakdown), "breakdown": breakdown, "part": part}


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

    rate = how_fast(cur, type_id)
    position = stock_position(cur, type_id, corp_ids, in_flight=in_flight)
    lead = lead_time_days(cur, steps, corp_ids) if steps else {
        "days": 0.0, "all_measured": False, "breakdown": [], "part": None}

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
