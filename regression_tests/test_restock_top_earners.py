"""
The running-low panel only considers his best ISK earners.

The maintainer, 2026-10-25: "For the build plan section, can you have the running
low section only show my top isk making items. Maybe start with top 15."

His choices, each of which is a way to get this wrong:

  * Ranked on TOTAL realised profit (units x margin), not revenue and
    not margin per unit -- a cheap thing he shifts in volume can outrank
    an expensive thing he sells twice a month, and that is what actually
    pays him.
  * Over 90 days, NOT the two weeks the restock rate uses. The rate
    wants to react to how fast stock is moving; a ranking wants to sit
    still rather than reshuffle after one good week.
  * The limit bounds the CANDIDATE POOL, not the output. If six of his
    top fifteen are running low he sees six. Backfilling to fifteen
    would pad the list with things he barely earns from -- the exact
    noise this removes.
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
MANUFACTURING = 1


def days_ago(n):
    return (datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ")


# Four products, all built, all sold out, all selling steadily -- so the
# ONLY thing that can separate them is what they earn.
#   BIG     huge profit, sold in volume
#   STEADY  decent profit
#   SMALL   tiny profit
#   LOSS    sells well but loses money
#   STALE   earned a fortune, but not inside the window
BIG, STEADY, SMALL, LOSS, STALE = 300, 301, 302, 303, 304
# (name, profit per flip, how many days ago the sales were, units per sale)
#
# Units per sale is deliberately INVERTED against profit: the Small
# Earner shifts 10 a day while the Big Earner shifts 1. Ranking by units
# moved -- which is what this panel used to do -- puts the Small Earner
# first, and ranking by earnings puts it last. Without that split the
# two orderings are indistinguishable and a regression to the old sort
# passes unnoticed.
PRODUCTS = {
    BIG: ("Big Earner", 20_000.0, 1, 1),
    STEADY: ("Steady Earner", 2_000.0, 1, 4),
    SMALL: ("Small Earner", 50.0, 1, 10),
    LOSS: ("Loss Maker", -500.0, 1, 8),
    STALE: ("Stale Earner", 90_000.0, 200, 2),
}

conn = db.get_connection()
cur = conn.cursor()
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (STATION,))
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
            "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))

transaction_id = 1
flip_id = 1
for type_id, (name, profit_per_flip, age_days, units) in PRODUCTS.items():
    blueprint_type_id = type_id + 1000
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)",
                (blueprint_type_id, f"{name} Blueprint"))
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
    # Built at least once, so it qualifies as something he makes.
    cur.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
                "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
                "start_date, end_date, facility_id, cost) "
                "VALUES (?, ?, 1, ?, ?, ?, 10, 'delivered', ?, ?, ?, 100.0)",
                (type_id, CHAR, blueprint_type_id, blueprint_type_id, type_id,
                 days_ago(60), days_ago(59), STATION))
    # Sales, and the realised profit behind them.
    for day in range(20):
        sell_id, buy_id = transaction_id, transaction_id + 1
        transaction_id += 2
        when = days_ago(day + age_days)
        cur.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
                    "unit_price, is_buy, location_id) VALUES (?, ?, ?, ?, 1000.0, 0, ?)",
                    (sell_id, when, type_id, units, STATION))
        cur.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
                    "unit_price, is_buy, location_id) VALUES (?, ?, ?, ?, 500.0, 1, ?)",
                    (buy_id, when, type_id, units, STATION))
        cur.execute("INSERT INTO flips (type_id, buy_transaction_id, sell_transaction_id, "
                    "quantity, gross_profit, fees_total, net_profit, closed_date) "
                    "VALUES (?, ?, ?, ?, ?, 0.0, ?, ?)",
                    (type_id, buy_id, sell_id, units, profit_per_flip,
                     profit_per_flip, when))
        flip_id += 1
conn.commit()
conn.close()

import report
import build_plan

print("=" * 72)
print("1. Profit is summed per type_id, inside the window")
print("=" * 72)

since_90 = days_ago(90)
profit = report.get_net_profit_by_type_id(since=since_90)
assert profit[BIG] == 20_000.0 * 20, profit
assert profit[STEADY] == 2_000.0 * 20, profit
assert profit[LOSS] == -500.0 * 20, profit
assert STALE not in profit, (
    "the Stale Earner's sales are 200+ days old -- a 90-day window must not see them",
    profit)
print(f"   90 days: Big {profit[BIG]:,.0f}, Steady {profit[STEADY]:,.0f}, "
      f"Loss {profit[LOSS]:,.0f}; Stale absent")

all_time = report.get_net_profit_by_type_id()
assert all_time[STALE] == 90_000.0 * 20, (
    "with no window it is still his biggest earner ever", all_time)
print(f"   all time: Stale reappears at {all_time[STALE]:,.0f}")

print("=" * 72)
print("2. Only top earners are suggested, best first")
print("=" * 72)

# Top 2 of the pool. Big and Steady earn most; Small and Loss must not
# appear however badly they need restocking.
top2 = build_plan.restock_suggestions(limit=2, window_days=90)
names = [s["name"] for s in top2]
assert names == ["Big Earner", "Steady Earner"], (
    "the pool is the two best earners, and the panel is ordered by earnings -- "
    "ordering by units moved would undo the gate at the point of display", names)
print(f"   limit 2 -> {names}")

top4 = build_plan.restock_suggestions(limit=4, window_days=90)
names4 = [s["name"] for s in top4]
assert "Small Earner" in names4, names4
assert names4[0] == "Big Earner" and names4[-1] == "Small Earner", (
    "the Small Earner moves TEN a day to the Big Earner's one, so sorting by units "
    "would invert this list. Earnings decide the order", names4)
assert "Loss Maker" not in names4, (
    "a line that LOST money over the window is not a top earner. Ranking on a "
    "negative would let the worst of them in whenever he has fewer profitable "
    "lines than the limit", names4)
print(f"   limit 4 -> {names4} (the loss-maker never qualifies)")

assert all(s["net_profit"] > 0 for s in top4), top4
assert [s["net_profit"] for s in top4] == sorted(
    (s["net_profit"] for s in top4), reverse=True), top4
print("   every row carries the earnings that put it there, descending")

print("=" * 72)
print("3. The limit bounds the POOL, not the output")
print("=" * 72)

# Give the Big Earner plenty of stock so it no longer needs starting.
conn = db.get_connection()
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, "
             "location_flag, location_type, quantity) "
             "VALUES (99001, ?, ?, ?, 'Hangar', 'station', 100000)",
             (CHAR, BIG, STATION))
conn.commit()
conn.close()

gated = build_plan.restock_suggestions(limit=2, window_days=90)
gated_names = [s["name"] for s in gated]
assert gated_names == ["Steady Earner"], (
    "the Big Earner is stocked up, so it drops out -- and the panel shows ONE row "
    "rather than reaching past the pool to find a second. Backfilling is exactly "
    "what the maintainer said not to do", gated_names)
print(f"   top earner well stocked -> {gated_names}, not padded back up to 2")

print("=" * 72)
print("4. The window is the ranking window, not the rate window")
print("=" * 72)

# Across a year the Stale Earner out-earns everything, so a pool of one
# IS the Stale Earner...
year = report.get_net_profit_by_type_id(since=days_ago(365))
assert max(year, key=year.get) == STALE, year

# ...and it still doesn't get suggested, because it hasn't sold in
# months. The earnings gate NARROWS the candidates; it does not
# overrule the liveness gate that keeps dead lines off this panel.
# Those are two independent conditions and both have to pass -- a
# change that let "it used to earn a fortune" resurrect a line he
# stopped selling would refill the panel with exactly the ghosts the
# liveness gate was added to remove.
stale_pool = build_plan.restock_suggestions(limit=1, window_days=365)
assert stale_pool == [], (
    "the Stale Earner tops the 365-day ranking but last sold 200 days ago -- "
    "earning well once is not a reason to restock something nobody is buying",
    stale_pool)
print("   365 days: Stale Earner ranks top, and is still not suggested (not live)")

# At 90 days the Stale Earner isn't even in the pool. Case 3 stocked
# the Big Earner up, so a pool of two surfaces the Steady Earner --
# which is the whole behaviour in one line: ranked by earnings, gated
# by need, never backfilled.
ninety = report.get_net_profit_by_type_id(since=days_ago(90))
assert STALE not in ninety, ninety
assert [s["name"] for s in build_plan.restock_suggestions(limit=2, window_days=90)] \
    == ["Steady Earner"], build_plan.restock_suggestions(limit=2, window_days=90)
print("   90 days: Stale Earner out of the pool; Steady Earner surfaces")

print("=" * 72)
print("5. The defaults are 15 and 90 days, and they clamp")
print("=" * 72)

assert db.get_top_earners_limit() == db.DEFAULT_TOP_EARNERS_LIMIT == 15
assert db.get_top_earners_window_days() == db.DEFAULT_TOP_EARNERS_WINDOW_DAYS == 90
db.set_top_earners_limit(0)
assert db.get_top_earners_limit() == 1, (
    "a limit of 0 would empty the panel with no hint why")
db.set_top_earners_limit(99999)
assert db.get_top_earners_limit() == 500, "an unbounded limit just turns the gate off"
db.set_top_earners_limit(15)
db.set_top_earners_window_days(0)
assert db.get_top_earners_window_days() == 1
db.set_top_earners_window_days(90)
print("   limit clamps to 1..500, window to 1..3650")

print("=" * 72)
print("6. Only things he PRODUCES are ranked, and ranked before the cut")
print("=" * 72)

# The maintainer, 2026-10-25: "Astro-Inertial Compact Missile Guidance and Pithum
# C-Type EM Shield Amplifier are not buildable items... It needs to be
# top sellers that I produce."
#
# A trader item that out-earns everything he builds. Ranking all
# earners and intersecting with "built" afterwards lets it eat a slot
# in the top N -- so a top-15 silently becomes a top-14 of things he
# can act on. On his real data five of fifteen slots went this way.
TRADED = 400
conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (?, 'Faction Thing He Resells')",
             (TRADED,))
transaction_id = 90000
for day in range(5):
    when = days_ago(day + 1)
    conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
                 "unit_price, is_buy, location_id) VALUES (?, ?, ?, 1, 9000.0, 0, ?)",
                 (transaction_id, when, TRADED, STATION))
    conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
                 "unit_price, is_buy, location_id) VALUES (?, ?, ?, 1, 1000.0, 1, ?)",
                 (transaction_id + 1, when, TRADED, STATION))
    # Earns more than every manufactured line put together.
    conn.execute("INSERT INTO flips (type_id, buy_transaction_id, sell_transaction_id, "
                 "quantity, gross_profit, fees_total, net_profit, closed_date) "
                 "VALUES (?, ?, ?, 1, 9000000.0, 0.0, 9000000.0, ?)",
                 (TRADED, transaction_id + 1, transaction_id, when))
    transaction_id += 2
conn.commit()
conn.close()

profit_now = report.get_net_profit_by_type_id(since=days_ago(90))
assert profit_now[TRADED] > profit_now[BIG], (
    "sanity: the traded item out-earns everything he builds", profit_now)

# A pool of two must be the two best PRODUCED items -- Big Earner
# (stocked up in case 3, so it drops out) and Steady Earner. If the
# trader took a slot the pool would be {trader, Big} and the panel
# would come back empty.
one = build_plan.restock_suggestions(limit=2, window_days=90)
assert [s["name"] for s in one] == ["Steady Earner"], (
    "the traded item out-earns everything but cannot be built -- it must not take a "
    "slot, or the slots fill with things this panel can never suggest", one)
print(f"   traded item earns {profit_now[TRADED]:,.0f} and still takes no slot")

# ...and it never appears, at any limit.
everything = build_plan.restock_suggestions(limit=50, window_days=90)
assert "Faction Thing He Resells" not in [s["name"] for s in everything], everything
print(f"   at limit 50 the panel is {[s['name'] for s in everything]}")

print("=" * 72)
print("7. The restock trigger leaves time to act")
print("=" * 72)

import restock as _restock

assert _restock.get_safety_margin_days() == _restock.DEFAULT_SAFETY_MARGIN_DAYS == 3

conn = db.get_connection()
cur = conn.cursor()
steps = build_plan.expand_steps(cur, STEADY, 1)
baseline = _restock.restock_status(cur, STEADY, steps, in_flight=0)
per_day = baseline["rate"]["per_day"]
lead = baseline["lead_time"]["days"]

# THE CASE THAT MATTERS: stock sitting BETWEEN the rebuild time and the
# rebuild time plus the margin. The old rule (cover <= lead) says no,
# the new rule says yes. A fixture at zero cover triggers under both and
# proves nothing -- which is what the first version of this test did.
target_cover = lead + 1.5                      # inside the 3-day margin
stock = int(round(per_day * target_cover))
assert stock > 0, (per_day, target_cover)
status = _restock.restock_status(cur, STEADY, steps, in_flight=stock)
cover = status["days_of_cover"]
conn.close()

assert lead < cover < lead + 3, (
    "fixture must land in the gap between the two rules", lead, cover)
assert status["trigger_days"] == lead + 3, status
assert status["should_start"] is True, (
    "stock inside the margin has to flag -- waiting until cover drops below the "
    "rebuild time means the batch lands exactly as you hit zero", status)
print(f"   cover {cover:.1f}d, rebuild {lead:.1f}d, trigger at "
      f"{status['trigger_days']:.1f}d -> start now")
print(f"   {status['reason']}")

# Same stock, no margin: the knife edge says wait. That difference IS
# the bug being fixed.
conn = db.get_connection()
cur = conn.cursor()
knife = _restock.restock_status(cur, STEADY, steps, in_flight=stock,
                                safety_margin_days=0)
conn.close()
assert knife["trigger_days"] == lead, knife
assert knife["should_start"] is False, (
    "with no margin the old rule leaves this unflagged -- that is exactly the "
    "permanently-empty panel he reported", knife)
print(f"   margin 0 -> trigger {knife['trigger_days']:.1f}d, "
      f"should_start=False (the old, too-late behaviour)")

print()
print("ALL CASES PASSED")
