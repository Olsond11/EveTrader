"""
turned_out.py -- what a batch was expected to earn, and what it did earn.

The app says what everything the maintainer builds will sell for and what it will
cost, on six pages, and nothing ever went back to look (2026-12-25).

EXPECTED is written down when a job is first seen: build_economics, for its
own runs, blueprint and station, at that hour's prices. Until this module
existed nothing was written down, so for older jobs, and for one started
while the app had no prices, it is worked out afterwards by the same function
from the daily prices of the days before the job (market_history). Those are
marked, because the app never said it.

GOT is the ledger's: the sales matched to that batch (matching.run_matching,
first in, first out), less the tax on them, their share of the broker fees
and what the batch cost. The same figures as the Overview's Profit by item.

INVENTING THE COPY is in neither side's favour: which attempt made which copy
is not on record anywhere, so the expected cost of it counts on both.

A PART HE COULD MAKE HIMSELF, a Tech 1 item in a Tech 2 one above all, is
expected to be made when the rest of the app says so. What it did cost is for
manufactured_lots to know.

The two are only ever compared for units that have been sold.
"""
import time
import traceback
from datetime import datetime, timedelta, timezone

import db
import industry_calculator as ic
import market_history
import market_universe
import report
import station_trading
from industry_calculator import build_economics, pricing
from manufactured_lots import _resolve_material_efficiency, all_jobs, began, corrected_cost

# A job this young can still have the prices of its own start. Older than
# that, "now" is a different market, and the daily prices are nearer.
STILL_NEW = 24 * 3600
# Jobs for the same item started within this of each other are one batch. He
# starts ten 10-run copies in a minute, but not always in the same minute.
ONE_BATCH = 12 * 3600
# "About as expected": within this share of the expected profit.
CLOSE = 0.10

PARTS = ("price", "fees", "materials", "install", "invention")

def _when(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


# --------------------------------------------------------------- expected

def _what_it_takes(cur, blueprint_type_id):
    """Everything a price is needed for: the materials, and those of inventing the copy."""
    cur.execute("""
        SELECT material_type_id FROM sde_blueprint_materials WHERE blueprint_type_id = ? AND activity_id = 1
        UNION
        SELECT needs.material_type_id FROM sde_blueprint_products invents
        JOIN sde_blueprint_materials needs ON needs.blueprint_type_id = invents.blueprint_type_id AND needs.activity_id = 8
        WHERE invents.product_type_id = ? AND invents.activity_id = 8
    """, (blueprint_type_id, blueprint_type_id))
    return [row[0] for row in cur.fetchall()]


def _planned_decryptor(cur, product_type_id):
    cur.execute("SELECT decryptor FROM build_plan_items WHERE product_type_id = ? AND decryptor IS NOT NULL "
                "ORDER BY archived_at IS NOT NULL, created_at DESC LIMIT 1", (product_type_id,))
    row = cur.fetchone()
    return row[0] if row else None


def _planned_hub(cur, job):
    """The hub it was made for, if a line on the Build Plan said so when it began."""
    started = _when(began(job))
    cur.execute("SELECT sell_hub FROM build_plan_items WHERE product_type_id = ? AND created_at <= ? "
                "AND (archived_at IS NULL OR archived_at >= ?) ORDER BY created_at DESC LIMIT 1",
                (job["product_type_id"], started, started))
    row = cur.fetchone()
    return row[0] if row else None


def _expect(cur, job, hub_name, me, hub_caches=None, sell_hub=None):
    """
    What build_economics says of one job, per unit, or None without a price
    for all of it. With hub_caches at those prices, and without at the usual
    ones of the days before it started.
    """
    then = hub_caches is None
    if then:
        ids = [job["product_type_id"], *_what_it_takes(cur, job["blueprint_type_id"])]
        prices = market_history.usual_prices_before(market_universe.HUBS.get(hub_name), ids, began(job)[:10])
        if any(type_id not in prices for type_id in ids):
            return None         # what people pay for it now says nothing about then
        hub_caches = pricing.as_orders(prices, hub_name)
    found = build_economics.product_build_economics(
        cur, job["product_type_id"], hub_name, runs=job["runs"], material_efficiency=me, hub_caches=hub_caches,
        character_id=job["who"], system_id=pricing._get_blueprint_system_id(job["facility_id"]),
        decryptor_key=None if then else _planned_decryptor(cur, job["product_type_id"]),
        sell_hub=sell_hub,
        # Where he builds it, for the parts he could build himself. What he
        # had the blueprints for back then is not known.
        location_id=None if then else job["facility_id"])
    if not found["priced"]:
        return None
    units = found["units"]
    # EVE's own record of what the job cost. It was no different then.
    install = job["cost"] if then and job["cost"] is not None else found["install_cost"]
    # The job that makes a part is in what the part costs, as in the ledger.
    parts = sum(part["install_cost"] for part in found["built_parts"])
    return {
        # sale_price weighs what is asked against what people pay TODAY,
        # which nobody knew then: the price that went in is the one.
        "price": (found.get("asking_price") if then else None) or found["sell_price"],
        # Of what it sells for, what EVE takes: repricing the order as well.
        "fee_rate": found["fee_rate"] + found["repricing"] / (units * found["sell_price"]),
        "materials": (found["material_cost"] + parts) / units,
        "install": (install - parts) / units,
        "invention": found["invention_cost"] / units,
        "hub": found["sold_at"],
    }


def note_batches(hub_name, now=None):
    """
    Writes down what is expected of every manufacturing job that has nothing
    written down yet. Called by the data refresh, once the jobs are in, and
    before the ledger is worked out. Returns how many it did.

    Works everything out first and writes it in one go, so that no page has
    to wait for the database meanwhile.

    Puts right on the way what an old batch cost, where that was counted
    wrong (manufactured_lots.corrected_cost).
    """
    now = now or time.time()
    live = station_trading.peek_recent_hub_caches()
    alike, rows, put_right, parts = {}, [], [], {}
    with db.reuse_connections():
        conn = db.get_connection()
        cur = conn.cursor()
        for job in _without_a_figure(cur):
            new = now - _when(began(job)) < STILL_NEW
            if new and live is None:
                continue        # there may be prices at the next refresh
            me, _known = _resolve_material_efficiency(cur, job["blueprint_id"])
            # Ten jobs alike are one sum.
            sell_hub = _planned_hub(cur, job) if new else None
            key = (new, me, began(job)[:10], sell_hub,
                   *(job[k] for k in ("product_type_id", "runs", "who", "facility_id", "cost")))
            if key not in alike:
                try:
                    alike[key] = _expect(cur, job, hub_name, me, live if new else None, sell_hub)
                except Exception:
                    # One odd recipe must not keep the rest from being done.
                    alike[key] = None
                    if key not in _SAID:
                        _SAID.add(key)
                        print(f"What to expect of job {job['job_id']} couldn't be worked out --")
                        traceback.print_exc()
            found = alike[key]
            if found is None:
                continue
            rows.append((job["job_id"], now, 0 if new else 1, found["hub"], job["start_date"], job["end_date"], job["cost"],
                         *(found[k] for k in ("price", "fee_rate", "materials", "install", "invention"))))
            cost = None if new else corrected_cost(cur, job, hub_name, parts)
            if cost is not None:
                put_right.append((cost, -job["job_id"]))
        conn.close()
    conn = db.get_connection()
    try:
        conn.executemany("INSERT INTO batch_forecasts (job_id, noted_at, from_history, hub_name, start_date, end_date, "
                         "job_cost, price, fee_rate, materials, install, invention) "
                         "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        for cost, transaction_id in put_right:
            name, was = conn.execute("SELECT i.name, t.unit_price FROM transactions t JOIN items i USING (type_id) "
                                     "WHERE transaction_id = ?", (transaction_id,)).fetchone()
            print(f"What job {-transaction_id} ({name}) cost was wrong: {was:,.2f} each, now {cost:,.2f}")
            conn.execute("UPDATE transactions SET unit_price = ? WHERE transaction_id = ?", (cost, transaction_id))
        conn.commit()
    finally:
        conn.close()
    return len(rows)


# Jobs that raised, so that the log has each of them once.
_SAID = set()


def _without_a_figure(cur):
    noted = {row[0] for row in cur.execute("SELECT job_id FROM batch_forecasts")}
    return [job for job in all_jobs(cur) if job["status"] != "cancelled" and job["job_id"] not in noted]


def wants_history(region_id):
    """
    The items whose daily prices would say what to expect of a batch that has
    nothing written down: what it takes and makes, if they were last looked
    up before it started. For standing_orders.top_up_buildable_history.
    """
    conn = db.get_connection()
    cur = conn.cursor()
    asked = dict(cur.execute("SELECT type_id, fetched_at FROM market_history_sync WHERE region_id = ?", (region_id,)))
    wanted = set()
    for job in _without_a_figure(cur):
        started = _when(began(job))
        wanted.update(t for t in (job["product_type_id"], *_what_it_takes(cur, job["blueprint_type_id"]))
                      if asked.get(t, 0) < started)
    conn.close()
    return wanted


# -------------------------------------------------------------------- got

def _fees_in_those_days(cur):
    """
    day -> the share of his sales that went on fees in the month before it, or
    None: what to expect of a batch from before anything was written down.
    Today's rates are no measure of those. In December 2026 his skills took
    1.2 points off, and half of what every older batch seemed to have lost on
    repricing was that.

    Of the items he makes. Until a month after the app began to see which
    order a fee was for, it is that month.
    """
    made = {row[0] for row in cur.execute("SELECT DISTINCT type_id FROM transactions WHERE transaction_id < 0")}
    seen_since = cur.execute("SELECT MIN(new_issued) FROM order_change_log WHERE old_issued IS NULL").fetchone()[0]
    if not made or not seen_since:
        return lambda day: None
    fees = [(date, fee) for date, fee, type_id, is_buy in report._attributed_broker_fees()
            if type_id in made and not is_buy]
    sales, tax = [], []
    for date, type_id, value in cur.execute("SELECT date, type_id, quantity * unit_price FROM transactions WHERE is_buy = 0"):
        sales.append((date, value, value if type_id in made else 0.0))
    for date, amount in cur.execute("SELECT date, ABS(amount) FROM journal_entries WHERE ref_type = 'transaction_tax'"):
        tax.append((date, amount))
    first = datetime.fromisoformat(seen_since[:10])
    answers = {}

    def rate(day):
        ends = max(datetime.fromisoformat(day), first + timedelta(days=30))
        if ends not in answers:
            within = (ends - timedelta(days=30)).date().isoformat(), ends.date().isoformat()
            total = lambda rows, column=1: sum(row[column] for row in rows if within[0] <= row[0] < within[1])
            all_sales, of_his_own = total(sales), total(sales, 2)
            answers[ends] = total(tax) / all_sales + total(fees) / of_his_own if of_his_own else None
        return answers[ends]
    return rate


def by_item(since=None):
    """
    What was sold since then out of his own batches: [item], the furthest
    below what was expected first, and the totals.

    An item is {"type_id", "name", "sold", "expected", "got", "difference",
    "why", "batches"}; expected and got are totals for the units sold, of
    PARTS and "profit", and None where nothing was expected of any of them.
    A batch is the same with "began", "forgotten" (then that is when it
    finished), "made", "used", "left", "jobs", "afterwards" (worked out later)
    and "days" (from finished to last sold).
    """
    conn = db.get_connection()
    cur = conn.cursor()
    where, params = ("AND f.closed_date >= ?", (since,)) if since else ("", ())
    sales = cur.execute(f"""
        SELECT -f.buy_transaction_id, f.type_id, i.name, SUM(f.quantity), SUM(f.quantity * sold.unit_price),
               SUM(f.fees_total), MAX(f.closed_date), bought.quantity, bought.unit_price,
               bought.date
        FROM flips f JOIN transactions sold ON sold.transaction_id = f.sell_transaction_id
        JOIN transactions bought ON bought.transaction_id = f.buy_transaction_id
        JOIN items i ON i.type_id = f.type_id
        WHERE f.buy_transaction_id < 0 {where} GROUP BY f.buy_transaction_id""", params).fetchall()
    ever_sold = dict(cur.execute("SELECT -buy_transaction_id, SUM(quantity) FROM flips "
                                 "WHERE buy_transaction_id < 0 GROUP BY 1").fetchall())
    left = dict(cur.execute("SELECT -transaction_id, SUM(quantity_remaining) FROM lots "
                            "WHERE transaction_id < 0 GROUP BY 1").fetchall())
    names = ("start_date", "end_date", "cost", "afterwards", "price", "fee_rate", "materials", "install", "invention")
    jobs = {job["job_id"]: {**dict.fromkeys(names), **job} for job in _without_a_figure(cur)}
    jobs.update((row[0], dict(zip(names, row[1:]))) for row in cur.execute(
        "SELECT job_id, start_date, end_date, job_cost, from_history, price, fee_rate, materials, install, invention "
        "FROM batch_forecasts"))
    in_those_days = _fees_in_those_days(cur)
    conn.close()
    broker_fees, _ = report.get_prorated_sell_fees(since=since)
    units_sold, _ = report._sold_units_by_type(since)

    items = {}
    for job_id, type_id, name, sold, revenue, tax, last_sale, made, unit_cost, finished in sales:
        # Forgotten, and there is no blueprint for it here either.
        job = jobs.get(job_id) or {**dict.fromkeys(names), "end_date": finished}
        # Not on record for a job EVE has forgotten. Then it is somewhere in
        # what the batch cost, and only which line it is on is a guess.
        install = job["cost"] / made if job["cost"] is not None else job["install"] or 0
        got = _with_profit({
            "price": revenue, "fees": tax + broker_fees.get(type_id, 0.0) * sold / units_sold[type_id],
            "materials": (unit_cost - install) * sold, "install": install * sold, "invention": (job["invention"] or 0) * sold})
        fee_rate = (job["afterwards"] and in_those_days(began(job)[:10])) or job["fee_rate"]
        expected = None if job["price"] is None else _with_profit({
            "price": job["price"] * sold, "fees": job["price"] * fee_rate * sold,
            **{k: job[k] * sold for k in ("materials", "install", "invention")}})
        items.setdefault((type_id, name), []).append({
            "began": _when(began(job)), "forgotten": job["start_date"] is None, "made": made, "sold": sold,
            "left": left.get(job_id, 0), "used": max(0, made - ever_sold[job_id] - left.get(job_id, 0)),
            "jobs": 1, "afterwards": job["afterwards"],
            "days": max(0.0, (_when(last_sale) - _when(job["end_date"])) / 86400),
            "expected": expected, "got": got})

    out = []
    for (type_id, name), batches in items.items():
        batches = _together(batches)
        out.append({"type_id": type_id, "name": name, "batches": batches, **_sum_up(batches)})
    out.sort(key=lambda item: (item["difference"] is None, item["difference"] or 0, item["name"]))
    return out, _sum_up([batch for item in out for batch in item["batches"]])


def _with_profit(parts):
    return {**parts, "profit": parts["price"] - sum(parts[k] for k in PARTS[1:])}


def _add(one, other):
    if one is None or other is None:
        return one or other
    return {k: one[k] + other[k] for k in one}


def _together(jobs):
    """The jobs started in one go as one batch, newest first. One with nothing expected stays apart."""
    batches = []
    for job in sorted(jobs, key=lambda j: -j["began"]):
        last = batches[-1] if batches else None
        if last and last["began"] - job["began"] < ONE_BATCH and (last["expected"] is None) == (job["expected"] is None):
            for k in ("made", "sold", "left", "used", "jobs"):
                last[k] += job[k]
            last["days"] = max(last["days"], job["days"])
            last["afterwards"] = last["afterwards"] or job["afterwards"]
            last["began"] = job["began"]
            last["expected"], last["got"] = _add(last["expected"], job["expected"]), _add(last["got"], job["got"])
        else:
            batches.append(dict(job))
    for batch in batches:
        batch["difference"] = _difference(batch)
    return batches


def _difference(one):
    return one["got"]["profit"] - one["expected"]["profit"] if one["expected"] else None


def _sum_up(batches):
    """Of the batches something was expected of. The others are counted in "unknown"."""
    known = [b for b in batches if b["expected"]]
    expected = got = None
    for batch in known:
        expected, got = _add(expected, batch["expected"]), _add(got, batch["got"])
    whole = {"sold": sum(b["sold"] for b in known) if known else sum(b["sold"] for b in batches),
             "expected": expected, "got": got, "unknown": len(batches) - len(known)}
    return {**whole, "difference": _difference(whole) if known else None, "why": why(expected, got) if known else None}


def why(expected, got):
    """
    The part most of the difference is in: (part, ISK it made to the profit),
    or None when the profit came out within a tenth of what was expected.
    """
    off = got["profit"] - expected["profit"]
    if abs(off) <= CLOSE * abs(expected["profit"]):
        return None
    made = {k: (got[k] - expected[k]) * (1 if k == "price" else -1) for k in PARTS}
    part = max(PARTS, key=lambda k: made[k] * (1 if off > 0 else -1))
    return part, made[part]
