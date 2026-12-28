"""
An empty running-low panel has to say what it looked at.

The maintainer, 2026-10-25, having asked for every remaining bug: the panel had
been empty for days and there was no way to tell why from the page. It
was wrapped in `{% if suggestions %}`, so an empty one was not rendered
at all -- and a panel that isn't there reads identically whether the
pool was empty, every candidate was well stocked, nothing had sold
recently enough to measure, or the whole thing never ran.

Underneath that, four gates stand between "I build this" and a row, and
each one dropped its item without a word. The Dominix Navy Issue was the
case he asked about: one sale in thirty days, correctly held back
(nothing honest can be divided by a rate that thin), but the only way to
discover that was to read the code. He confirmed the behaviour --
"The dominix doesn't need to be included" -- so the gate stays and the
panel now says so.

WHAT THIS HOLDS

  * restock_scope accounts for EVERY pool member: a row, or a held_out
    entry with a reason. A gate that drops an item silently breaks the
    arithmetic, which is the one invariant worth asserting here.
  * The reason is the right one, and the rate gate is checked FIRST --
    days-of-cover divides by the sales rate, so when the rate is noise
    "0.0 days of cover" is the noise talking, not a finding.
  * restock_suggestions is a WRAPPER, not a second implementation.
  * The page renders the panel with no rows, states its scope, and names
    what it held back.
"""
import datetime
import tempfile
import time

import test_support
test_support.install_stubs()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

STATION = 60003760
CHAR = 1001


def days_ago(n):
    return (datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ")


# One product per gate, so each hold-out reason has exactly one owner.
#
#   RUNNER    sells steadily, no stock          -> suggested
#   THIN      ONE sale in 30 days, no stock     -> held: too_thin
#             (the Dominix case, and deliberately sized so that it WOULD
#             be suggested if the rate gate were removed -- a one-unit
#             sale rounds the suggestion to zero and would be held back
#             by the stock gate instead, proving nothing)
#   STOCKED   sells steadily, plenty on hand    -> held: stock_fine
#   NO_RECIPE sells steadily, no blueprint      -> held: no_chain
#   PLANNED   sells steadily, already on plan   -> never in the pool
RUNNER, THIN, STOCKED, NO_RECIPE, PLANNED = 500, 501, 502, 503, 504
NAMES = {
    RUNNER: "Steady Runner",
    THIN: "Dominix Navy Issue",
    STOCKED: "Well Stocked Module",
    NO_RECIPE: "Recipeless Thing",
    PLANNED: "Already Planned Module",
}
# Profit per flip, chosen so the ranking is THIN > RUNNER > STOCKED >
# NO_RECIPE. The thin one earning most is the point: it tops the pool,
# so it cannot be dismissed as "it never ranked anyway".
PROFIT = {RUNNER: 5_000.0, THIN: 400_000.0, STOCKED: 3_000.0,
          NO_RECIPE: 1_000.0, PLANNED: 9_000.0}

conn = db.get_connection()
cur = conn.cursor()
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (STATION,))
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
            "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))

transaction_id = 1
for type_id, name in NAMES.items():
    blueprint_type_id = type_id + 1000
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)",
                (blueprint_type_id, f"{name} Blueprint"))
    if type_id != NO_RECIPE:
        cur.execute("INSERT INTO sde_blueprint_products "
                    "(blueprint_type_id, activity_id, product_type_id, quantity) "
                    "VALUES (?, 1, ?, 1)", (blueprint_type_id, type_id))
        cur.execute("INSERT INTO sde_blueprint_materials "
                    "(blueprint_type_id, activity_id, material_type_id, quantity) "
                    "VALUES (?, 1, 34, 100)", (blueprint_type_id,))
        cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
                    "location_id, quantity, material_efficiency, time_efficiency, runs) "
                    "VALUES (?, ?, ?, ?, -1, 0, 0, -1)",
                    (blueprint_type_id, CHAR, blueprint_type_id, STATION))
    # Built at least once -- the first gate.
    cur.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
                "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
                "start_date, end_date, facility_id, cost) "
                "VALUES (?, ?, 1, ?, ?, ?, 10, 'delivered', ?, ?, ?, 100.0)",
                (type_id, CHAR, blueprint_type_id, blueprint_type_id, type_id,
                 days_ago(60), days_ago(59), STATION))

    # Sales. THIN gets a SINGLE sale; everything else sells daily.
    if type_id == THIN:
        sale_days, units = [5], 4
    else:
        sale_days, units = list(range(1, 21)), 2
    for day in sale_days:
        sell_id, buy_id = transaction_id, transaction_id + 1
        transaction_id += 2
        when = days_ago(day)
        cur.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
                    "unit_price, is_buy, location_id) VALUES (?, ?, ?, ?, 1000.0, 0, ?)",
                    (sell_id, when, type_id, units, STATION))
        cur.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
                    "unit_price, is_buy, location_id) VALUES (?, ?, ?, ?, 500.0, 1, ?)",
                    (buy_id, when, type_id, units, STATION))
        cur.execute("INSERT INTO flips (type_id, buy_transaction_id, sell_transaction_id, "
                    "quantity, gross_profit, fees_total, net_profit, closed_date) "
                    "VALUES (?, ?, ?, ?, ?, 0.0, ?, ?)",
                    (type_id, buy_id, sell_id, units, PROFIT[type_id],
                     PROFIT[type_id], when))

# A line he earned a fortune on and then stopped selling. Invisible to
# a 90-day ranking, top of a 365-day one -- which is the only way the
# "has stopped selling" gate is reachable at all: it needs an item that
# RANKS on old earnings while having no sales inside the rate window.
STALE = 505
cur.execute("INSERT INTO items (type_id, name) VALUES (?, 'Retired Earner')", (STALE,))
cur.execute("INSERT INTO items (type_id, name) VALUES (?, 'Retired Earner Blueprint')",
            (STALE + 1000,))
cur.execute("INSERT INTO sde_blueprint_products "
            "(blueprint_type_id, activity_id, product_type_id, quantity) "
            "VALUES (?, 1, ?, 1)", (STALE + 1000, STALE))
cur.execute("INSERT INTO sde_blueprint_materials "
            "(blueprint_type_id, activity_id, material_type_id, quantity) "
            "VALUES (?, 1, 34, 100)", (STALE + 1000,))
cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
            "location_id, quantity, material_efficiency, time_efficiency, runs) "
            "VALUES (?, ?, ?, ?, -1, 0, 0, -1)",
            (STALE + 1000, CHAR, STALE + 1000, STATION))
cur.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
            "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
            "start_date, end_date, facility_id, cost) "
            "VALUES (?, ?, 1, ?, ?, ?, 10, 'delivered', ?, ?, ?, 100.0)",
            (STALE, CHAR, STALE + 1000, STALE + 1000, STALE,
             days_ago(220), days_ago(219), STATION))
cur.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
            "unit_price, is_buy, location_id) VALUES (80001, ?, ?, 10, 5000.0, 0, ?)",
            (days_ago(200), STALE, STATION))
cur.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
            "unit_price, is_buy, location_id) VALUES (80002, ?, ?, 10, 1000.0, 1, ?)",
            (days_ago(201), STALE, STATION))
cur.execute("INSERT INTO flips (type_id, buy_transaction_id, sell_transaction_id, "
            "quantity, gross_profit, fees_total, net_profit, closed_date) "
            "VALUES (?, 80002, 80001, 10, 9000000.0, 0.0, 9000000.0, ?)",
            (STALE, days_ago(200)))

# Enough of the stocked one on hand to cover months of sales.
cur.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, "
            "location_flag, location_type, quantity) "
            "VALUES (98001, ?, ?, ?, 'Hangar', 'station', 100000)",
            (CHAR, STOCKED, STATION))
# ...and one product already on the plan, which must not reach the pool.
cur.execute("INSERT INTO build_plan_items (product_type_id, target_quantity, created_at) "
            "VALUES (?, 50, ?)", (PLANNED, time.time()))
conn.commit()
conn.close()

import build_plan

print("=" * 72)
print("1. Every item considered is accounted for -- a row, or a reason")
print("=" * 72)

scope = build_plan.restock_scope(limit=10, window_days=90)
funnel = scope["funnel"]
assert funnel["built"] == 6, funnel
assert funnel["unplanned"] == 5, (
    "the planned product is held out before ranking -- one already being watched "
    "above shouldn't hold a slot here", funnel)
assert funnel["ranked"] == 4, (
    "the retired line sold 200 days ago, so a 90-day ranking cannot see it", funnel)
assert funnel["pool"] == 4, funnel

accounted = len(scope["suggestions"]) + len(scope["held_out"])
assert accounted == funnel["pool"], (
    "every item in the pool must come back either as a row or as a held_out entry "
    "with a reason -- an item that appears in neither has been dropped by a gate "
    "that doesn't report itself, which is the whole bug",
    len(scope["suggestions"]), len(scope["held_out"]), funnel)
print(f"   pool {funnel['pool']}: {len(scope['suggestions'])} shown, "
      f"{len(scope['held_out'])} held back, 0 unexplained")

print("=" * 72)
print("2. The reason is the right one, per item")
print("=" * 72)

assert [s["name"] for s in scope["suggestions"]] == ["Steady Runner"], scope["suggestions"]
reasons = {h["name"]: h["reason"] for h in scope["held_out"]}
assert reasons == {
    "Dominix Navy Issue": "too_thin",
    "Well Stocked Module": "stock_fine",
    "Recipeless Thing": "no_chain",
}, reasons
for held in scope["held_out"]:
    assert held["detail"], held
    print(f"   {held['name']:<22} {held['reason']:<11} {held['detail']}")

thin = next(h for h in scope["held_out"] if h["product_type_id"] == THIN)
assert "1 sale in 30 days" in thin["detail"], (
    "the detail has to carry the actual evidence -- 'not live' tells him nothing, "
    "'1 sale in 30 days' is the whole argument", thin["detail"])
assert thin["net_profit"] == max(h["net_profit"] for h in scope["held_out"]), (
    "the thin one is his TOP earner in this window, so it is held back on the rate "
    "and nothing else", scope["held_out"])

print("=" * 72)
print("3. The rate gate is the ONLY thing holding the Dominix back")
print("=" * 72)

# This is what makes case 2 worth anything. The Dominix passes the stock
# gate outright -- no stock, trigger fires, a real quantity to build --
# so the rate gate is the only reason it isn't a row, and deleting that
# gate puts it straight on the panel. Sized for it too: a one-unit sale
# would round the suggestion to zero and be held back by the stock gate
# instead, and then case 2 would pass with the rate gate gone.
#
# (Gate ORDER is not what this tests, and isn't worth testing: all the
# gates have to pass, so order changes only which reason is reported.
# What it does buy is precision, which case 6 covers.)
import restock as _restock

conn = db.get_connection()
cur = conn.cursor()
steps = build_plan.expand_steps(cur, THIN, 1)
status = _restock.restock_status(cur, THIN, steps)
conn.close()
assert status["rate"]["is_live"] is False, status["rate"]
assert status["should_start"] is True, (
    "sanity: with no stock the trigger DOES fire, so nothing but the rate gate is "
    "keeping this off the panel", status)
assert status["suggested_quantity"] > 0, (
    "and it comes with a quantity to build, so it would really be a row", status)
print(f"   the Dominix trigger fires ({status['suggested_quantity']} suggested) and "
      "the rate gate still holds it back")

print("=" * 72)
print("4. restock_suggestions is a wrapper, not a second implementation")
print("=" * 72)

rows = build_plan.restock_suggestions(limit=10, window_days=90)
assert [r["name"] for r in rows] == [s["name"] for s in scope["suggestions"]], (
    rows, scope["suggestions"])
import inspect
body = inspect.getsource(build_plan.restock_suggestions)
assert "restock_scope" in body and "expand_steps" not in body, (
    "restock_suggestions must delegate. A parallel copy of this gate is the trap "
    "this file exists to close -- the diagnostic reimplemented it once and spent a "
    "week printing a pool the page had stopped using", body)
print("   restock_suggestions delegates to restock_scope")

print("=" * 72)
print("5. The page renders the panel EMPTY, and says what it looked at")
print("=" * 72)

# A pool of one, and that one is the Dominix: nothing to show.
one = build_plan.restock_scope(limit=1, window_days=90)
assert one["suggestions"] == [], one["suggestions"]
assert [h["name"] for h in one["held_out"]] == ["Dominix Navy Issue"], one["held_out"]

db.set_top_earners_limit(1)
db.set_top_earners_window_days(90)

import app as flaskapp          # before app_routes: they import `app`
import app_routes.build_plan_routes as build_plan_routes   # noqa: F401
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()
page = client.get("/plan").get_data(as_text=True)
# The template wraps its prose, so a sentence in the source can arrive
# split across a newline and an indent. Assert against the collapsed
# text, which is what a reader sees.
flat = " ".join(page.split())

assert "Running low among your top earners" in flat, (
    "the panel itself has to be on the page with no rows. Wrapped in "
    "`{% if suggestions %}` it vanished, and an absent panel cannot be told apart "
    "from one that never ran")
assert "Nothing to start" in flat, flat[flat.find("Running low"):][:600]
assert "Not on this list, " in flat
assert "Dominix Navy Issue" in flat, (
    "the held-back item has to be NAMED. 'Nothing to start' on its own is the same "
    "silence in a different font")
assert "too seldom to tell how fast" in flat
assert "1 sale in 30 days" in flat, (
    "and the evidence travels with it, in the title text")
print("   empty panel renders, states its scope, and names the Dominix")

# With rows, the held-back list is still there -- "why isn't X here" is
# the question this panel provokes whether or not it has rows in it.
db.set_top_earners_limit(10)
flat = " ".join(client.get("/plan").get_data(as_text=True).split())
assert "Steady Runner" in flat and "Not on this list, " in flat
assert "Well Stocked Module" in flat and "Recipeless Thing" in flat
assert "has enough stock for now" in flat
assert "no blueprint the app can follow" in flat
print("   with rows, the held-back list and its reasons are still shown")

db.set_top_earners_limit(15)

print("=" * 72)
print("6. A line that stopped selling says so, in its own words")
print("=" * 72)

# Over a year the retired line is his biggest earner by far, so it tops
# the pool -- and it has no sales inside the rate window at all, so
# there is no rate, no days of cover, and nothing to divide. "Has
# stopped selling" is the precise answer; calling it "too thin to read a
# rate from" would describe a rate it doesn't have.
year = build_plan.restock_scope(limit=1, window_days=365)
assert year["suggestions"] == [], year["suggestions"]
retired = year["held_out"][0]
assert retired["name"] == "Retired Earner", year["held_out"]
assert retired["reason"] == "not_selling", (
    "no sales in the rate window means days_of_cover is None -- there is no rate "
    "to call thin", retired)
assert "nothing is draining this" in retired["detail"], retired
print(f"   365-day pool of one -> {retired['name']}: {retired['detail']}")

# And it reaches the page in those words, not the thin-rate ones.
db.set_top_earners_limit(1)
db.set_top_earners_window_days(365)
flat = " ".join(client.get("/plan").get_data(as_text=True).split())
assert "Retired Earner" in flat, flat[flat.find("Running low"):][:600]
assert "1 without a sale in the last 30 days" in flat, (
    "the page needs this branch too -- a reason the code can produce and the "
    "template has no words for is a blank line where an explanation should be",
    flat[flat.find("Held back"):][:600])
print("   the page says it hasn't sold")

# Sold out is not sold seldom (2026-12-26). His two best sellers were "too
# seldom to tell how fast" with 256 and 333 sales in ninety days, the last of
# them five weeks ago: he had run out of both.
conn = db.get_connection()
conn.executemany("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
                 "VALUES (?, ?, ?, 2, 5000.0, 0, ?)", [(81000 + day, days_ago(day), STALE, STATION) for day in range(35, 47)])
conn.commit()
ran_out, = build_plan.restock_scope(limit=1, window_days=365)["suggestions"]
assert ran_out["name"] == "Retired Earner" and ran_out["ran_out"] == days_ago(35)[:10], ran_out
conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, location_id, region_id, volume_remain, issued) "
             "VALUES (77, ?, 0, 1000.0, ?, 10000002, 12, ?)", (STALE, STATION, days_ago(3)))
conn.commit()
held = build_plan.restock_scope(limit=1, window_days=365)["held_out"][0]
assert held["reason"] == "not_selling" and held["detail"] == f"12 sales in 90 days, the last on {days_ago(35)[:10]}. 12 up for sale now", held
conn.close()
print("   twelve sales and then none is not selling seldom")
db.set_top_earners_limit(15)
db.set_top_earners_window_days(90)

print()
print("ALL CASES PASSED")
