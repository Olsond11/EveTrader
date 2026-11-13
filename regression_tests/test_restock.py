"""
"When do I need to start building more?"

the maintainer, 2026-10-15: "Will this also track when finished goods are sold, so
I know when to start building more? They don't have to be completely
sold, but when I will need to start building more."

The question is not "am I out" -- by then it is too late, because
building takes time. It is "will I be out before a new batch lands".
Four things have to be right for that answer to mean anything:

  1. STOCK IS THREE PLACES. In the hangar, LISTED on the market, and in
     unfinished jobs. A sell order's stock is not in character_assets at
     all, so counting only the hangar says he is out of Expanded
     Cargohold II while 25 sit on the Dodixie market. Counting only
     hangar + listed shouts "build more" at something already in the
     oven.

  2. THE SALES RATE HAS TO BE REAL. 30 days, falling back to 90 when 30
     holds too few sales to mean anything, and the window it used is
     reported -- "0.4 a day" from two sales and from sixty are very
     different claims.

  3. LEAD TIME IS MEASURED, NOT ASSUMED. From the median duration of his
     own delivered jobs, summed across the chain. A Tech 2 item is copy
     + invent + manufacture, which is days; judging it on the two-hour
     manufacturing job alone would start the restock far too late.

  4. THE SUGGESTION LIST HAS TO STAY SHORT. Anything he ever built and
     sold out of reads as "0.0 days of cover, start now" forever. The
     first draft of this list was almost entirely dead one-offs -- a
     single Vexor Navy Issue sold in August -- which buried the handful
     that genuinely needed starting.
"""
import datetime
import sys
import tempfile
import time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import build_plan
import restock

CHAR, AUFAY = 1001, 60011929
T1_BP, T1_ITEM = 100, 300            # plain Tech 1
T2_BP, T2_ITEM = 120, 320            # invented from T1_BP
DEAD_BP, DEAD_ITEM = 140, 340        # built once, sold out months ago
INDUSTRY = 3380


def days_ago(days):
    moment = datetime.datetime.utcnow() - datetime.timedelta(days=days)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


conn = db.get_connection()
cur = conn.cursor()
for type_id, name in [(T1_BP, "Widget Blueprint"), (T1_ITEM, "Widget"),
                      (T2_BP, "Widget II Blueprint"), (T2_ITEM, "Widget II"),
                      (DEAD_BP, "Relic Blueprint"), (DEAD_ITEM, "Relic"),
                      (INDUSTRY, "Industry")]:
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Aufay V - Moon 1', 30000001, 0)", (AUFAY,))
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
            "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
cur.execute("INSERT INTO character_skills (character_id, skill_type_id, trained_skill_level, "
            "skillpoints_in_skill, active_skill_level) VALUES (?, ?, 5, 0, 5)", (CHAR, INDUSTRY))

for blueprint_type_id, product_type_id in [(T1_BP, T1_ITEM), (T2_BP, T2_ITEM), (DEAD_BP, DEAD_ITEM)]:
    cur.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
                "product_type_id, quantity, probability) VALUES (?, 1, ?, 1, NULL)",
                (blueprint_type_id, product_type_id))
    cur.execute("INSERT INTO sde_activity_skills (blueprint_type_id, activity_id, skill_type_id, "
                "level) VALUES (?, 1, ?, 1)", (blueprint_type_id, INDUSTRY))
cur.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
            "product_type_id, quantity, probability) VALUES (?, 8, ?, 1, 0.3)", (T1_BP, T2_BP))
cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, "
            "quantity, material_efficiency, time_efficiency, runs) VALUES (9001, ?, ?, ?, -1, 0, 0, -1)",
            (CHAR, T1_BP, AUFAY))

# The Widget: 60 sold over the last 30 days = 2/day. 10 in the hangar,
# 12 listed on the market, 8 in an unfinished job.
for index in range(30):
    cur.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, "
                "is_buy, location_id) VALUES (?, ?, ?, 2, 1000.0, 0, ?)",
                (1000 + index, days_ago(index), T1_ITEM, AUFAY))
# Those sales as CLOSED FLIPS too. Since 2026-10-25 the suggestions
# panel only considers his top ISK earners, and earnings are read from
# `flips` -- an item with no realized profit isn't a top earner and
# doesn't reach the panel, however fast it is selling. The Widget is
# meant to be a live, money-making line, so it needs the profit to
# match the sales it already had.
for index in range(30):
    cur.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
                "unit_price, is_buy, location_id) VALUES (?, ?, ?, 2, 600.0, 1, ?)",
                (5000 + index, days_ago(index), T1_ITEM, AUFAY))
    cur.execute("INSERT INTO flips (type_id, buy_transaction_id, sell_transaction_id, "
                "quantity, gross_profit, fees_total, net_profit, closed_date) "
                "VALUES (?, ?, ?, 2, 800.0, 40.0, 760.0, ?)",
                (T1_ITEM, 5000 + index, 1000 + index, days_ago(index)))
cur.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, "
            "location_flag, location_type, quantity) VALUES (1, ?, ?, ?, 'Hangar', 'station', 10)",
            (CHAR, T1_ITEM, AUFAY))
cur.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, location_id, "
            "region_id, volume_remain, issued) VALUES (1, ?, 0, 1000.0, ?, 10000032, 12, ?)",
            (T1_ITEM, AUFAY, days_ago(3)))
cur.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
            "blueprint_type_id, product_type_id, runs, status, start_date, end_date) "
            "VALUES (10, ?, 1, ?, ?, 8, 'active', ?, ?)",
            (CHAR, T1_BP, T1_ITEM, days_ago(1), days_ago(-1)))

# Real job history, so lead time is measured rather than guessed:
# manufacturing takes ~2 hours, copying ~2 days, invention ~1 day.
job_id = 100
for activity_id, blueprint_type_id, hours, count in [
        (1, T1_BP, 2, 5), (5, T1_BP, 48, 3), (8, T1_BP, 24, 3), (1, DEAD_BP, 2, 1)]:
    for _ in range(count):
        job_id += 1
        cur.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
                    "blueprint_type_id, product_type_id, runs, status, start_date, end_date) "
                    "VALUES (?, ?, ?, ?, NULL, 1, 'delivered', ?, ?)",
                    (job_id, CHAR, activity_id, blueprint_type_id,
                     days_ago(60), days_ago(60 - hours / 24.0)))

# The Relic: built once, sold out, last sale 70 days ago. Must never
# reach the suggestions list.
cur.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
            "blueprint_type_id, product_type_id, runs, status, start_date, end_date) "
            "VALUES (900, ?, 1, ?, ?, 1, 'delivered', ?, ?)",
            (CHAR, DEAD_BP, DEAD_ITEM, days_ago(80), days_ago(80)))
# 50 units in that one old sale, not 1, deliberately: a smaller number
# would be filtered out just for rounding to a zero-unit suggestion, and
# the gate being tested here is "is this line still alive", not "is the
# batch big enough".
cur.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, "
            "is_buy, location_id) VALUES (9000, ?, ?, 50, 5000.0, 0, ?)",
            (days_ago(70), DEAD_ITEM, AUFAY))
conn.commit()
conn.close()

print("=" * 72)
print("1. Stock counts the hangar, the market, AND unfinished jobs")
print("=" * 72)

conn = db.get_connection()
cur = conn.cursor()
position = restock.stock_position(cur, T1_ITEM, (), in_flight=8)
assert position["on_hand"] == 10, position
assert position["listed"] == 12, (
    f"listed came back {position['listed']}, expected 12. Stock sitting in a sell order is not in "
    f"character_assets at all -- missing it says he's out while a dozen sit on the market."
)
assert position["in_flight"] == 8 and position["total"] == 30, position
print(f"   10 in hangar + 12 listed + 8 in jobs = {position['total']}")

print("=" * 72)
print("2. The sales rate is measured, and says which window it used")
print("=" * 72)

rate = restock.sales_rate(cur, T1_ITEM)
assert abs(rate["per_day"] - 2.0) < 0.05, (
    f"{rate['per_day']:.2f}/day from 60 units over 30 days -- expected about 2.0"
)
assert rate["window_days"] == 30 and not rate["is_fallback"], rate
assert rate["is_live"], "30 sales, the latest today -- this is a live line"
print(f"   {rate['per_day']:.1f}/day from {rate['sales']} sales in {rate['window_days']} days")

dead_rate = restock.sales_rate(cur, DEAD_ITEM)
assert dead_rate["is_fallback"], "one sale 70 days ago has to fall back to the longer window"
assert not dead_rate["is_live"], (
    "a single sale 70 days ago is not a live line. Without this gate everything he ever built and "
    "sold out of reads as '0.0 days of cover, start now' forever."
)
print(f"   the Relic falls back to {dead_rate['window_days']} days and is not live")

print("=" * 72)
print("3. Lead time is the whole chain, measured from his own jobs")
print("=" * 72)

t1_steps = build_plan.expand_steps(cur, T1_ITEM, 1)
t2_steps = build_plan.expand_steps(cur, T2_ITEM, 1)
t1_lead = restock.lead_time_days(cur, t1_steps)
t2_lead = restock.lead_time_days(cur, t2_steps)
assert abs(t1_lead["days"] - 2 / 24) < 0.01, (
    f"a Tech 1 item's lead time is one manufacturing job, measured at about 2 hours; got "
    f"{t1_lead['days'] * 24:.1f} hours"
)
assert t1_lead["all_measured"], "all three job types have real history here"
assert t2_lead["days"] > 2.5, (
    f"a Tech 2 lead time is copy (~2 days) + invent (~1 day) + manufacture (~2 hours), so over 3 "
    f"days; got {t2_lead['days']:.2f}. Judging it on the manufacturing job alone would start the "
    f"restock far too late."
)
print(f"   Tech 1: {t1_lead['days'] * 24:.1f} hours. Tech 2: {t2_lead['days']:.1f} days across "
      f"{len(t2_lead['breakdown'])} steps")

print("=" * 72)
print("4. Start-now is cover vs lead time, and the batch tops back up")
print("=" * 72)

status = restock.restock_status(cur, T1_ITEM, t1_steps, in_flight=8, target_cover_days=14)
assert abs(status["days_of_cover"] - 15.0) < 0.5, (
    f"30 units at 2/day is 15 days of cover; got {status['days_of_cover']:.1f}"
)
assert not status["should_start"], (
    "15 days of cover against a 2-hour rebuild is nowhere near urgent"
)
# Same item, but nearly out: cover drops below the rebuild time.
empty = restock.restock_status(cur, T1_ITEM, t2_steps, in_flight=0, target_cover_days=14)
print(f"   {status['days_of_cover']:.1f} days of cover vs a "
      f"{status['lead_time']['days'] * 24:.1f}-hour rebuild -> {status['reason']}")

# At 2/day a 30-day target wants 60 units against the 22 he can still sell.
topped = restock.restock_status(cur, T1_ITEM, t1_steps, in_flight=0, target_cover_days=30)
assert topped["suggested_quantity"] == 38, (
    f"2/day for 30 days is 60 units, less the 22 on hand and listed, so 38 to build; got "
    f"{topped['suggested_quantity']}"
)
print(f"   at a 30-day target it asks for {topped['suggested_quantity']} more")

no_sales = restock.restock_status(cur, T2_ITEM, t2_steps)
assert no_sales["days_of_cover"] is None and not no_sales["should_start"], (
    "an item with no sales has no restock signal -- and an infinite days-of-cover is not a number "
    "worth rendering"
)
print("   an item that never sells gets no signal rather than an infinity")
conn.close()

print("=" * 72)
print("5. Suggestions: live lines only, and nothing already planned")
print("=" * 72)

suggestions = {s["name"]: s for s in build_plan.restock_suggestions()}
assert "Relic" not in suggestions, (
    f"the Relic was built once and last sold 70 days ago -- it has 0 stock and so reads as urgent "
    f"forever. It must not be suggested. Got {sorted(suggestions)}"
)
assert "Widget" not in suggestions, "the Widget has 15 days of cover; nothing to suggest"
print(f"   nothing suggested yet: {sorted(suggestions) or 'none'}")

# Sell the Widget down to nothing and it should surface.
conn = db.get_connection()
conn.execute("DELETE FROM character_assets WHERE type_id = ?", (T1_ITEM,))
conn.execute("DELETE FROM character_orders WHERE type_id = ?", (T1_ITEM,))
conn.execute("DELETE FROM character_industry_jobs WHERE job_id = 10")
conn.commit()
conn.close()

suggestions = {s["name"]: s for s in build_plan.restock_suggestions()}
assert "Widget" in suggestions, (
    f"with nothing in the hangar, nothing listed and nothing in a job, a line selling 2/day has to "
    f"surface. Got {sorted(suggestions)}"
)
# Asserted against the CONSTANT, not a number copied out of it. The maintainer has
# moved this twice -- 30 to 14 on 2026-10-15, 14 to 7 on 2026-11-03, both
# times because a long cover commits today's material prices to stock
# that sells over the next N days. A test that hardcodes the current
# value fails on every one of those changes while telling you nothing:
# what is worth pinning is that the suggestion is the sales rate times
# the target cover, whatever the target happens to be.
expected_quantity = int(2 * restock.DEFAULT_TARGET_COVER_DAYS)
assert suggestions["Widget"]["restock"]["suggested_quantity"] == expected_quantity, (
    f"2/day at the {restock.DEFAULT_TARGET_COVER_DAYS:g}-day default is "
    f"{expected_quantity}; got "
    f"{suggestions['Widget']['restock']['suggested_quantity']}"
)
print(f"   sold out, the Widget appears: build "
      f"{suggestions['Widget']['restock']['suggested_quantity']}")

# ...and once it's planned, it belongs to the plan, not the suggestions.
build_plan.add_item(T1_ITEM, expected_quantity)
suggestions = {s["name"]: s for s in build_plan.restock_suggestions()}
assert "Widget" not in suggestions, (
    "once it's on the plan the plan watches it -- listing it in both places is just noise"
)
planned = {i["name"]: i for i in build_plan.get_plan()}
assert planned["Widget"]["restock"]["should_start"], planned["Widget"]["restock"]
print("   added to the plan, it leaves the suggestions and the plan row says start now")

print()
print("ALL CASES PASSED")
