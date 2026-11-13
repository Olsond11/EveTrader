"""
The running-low panel orders by what a batch is worth TODAY.

The maintainer, 2026-10-26, picking up three outstanding items: "Rank running-low
by current margin instead of historical earnings" and "name the material
that moved on an underwater line".

The panel ranked on realised profit over ninety days -- which is history,
and history is exactly what a price move invalidates. The line that
earned best last quarter got recommended most insistently this evening,
however the market had turned.

THREE THINGS THIS HOLDS, each of which is a way to get it wrong:

  * The POOL still comes from earnings. A currently-underwater item has
    to stay in, because "your top seller is losing money" is the most
    useful sentence this panel has; ranking it out would hide precisely
    that.
  * The score is per-unit margin x the SUGGESTED QUANTITY, not margin per
    unit. Per-unit would float an expensive thing he sells twice a month
    over the cheap line he shifts in volume -- the trap the original
    ranking was written to avoid.
  * Unpriced rows sort BELOW priced ones rather than mixing in. Their
    only number is ninety days of earnings, which is always larger than
    one batch's margin, so mixing the two would hand the top of the list
    to whatever happened not to be priced.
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

JITA, CHAR = 60003760, 1001
# VOLUME earns most historically and sells in bulk; PRICEY earns less but
# each unit carries a far bigger margin. They exist to be ranked against
# each other two different ways.
VOLUME, PRICEY, SUNK = 5001, 5002, 5003
NAMES = {VOLUME: "Bulk Widget", PRICEY: "Expensive Widget", SUNK: "Underwater Widget"}
TRIT, ISOGEN = 34, 37


def days_ago(n):
    return (datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ")


conn = db.get_connection()
cur = conn.cursor()
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
            "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
for type_id, name in [(TRIT, "Tritanium"), (ISOGEN, "Isogen")]:
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))

transaction_id = 1
for type_id, name in NAMES.items():
    bp = type_id + 1000
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (bp, name + " Blueprint"))
    cur.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
                "product_type_id, quantity) VALUES (?, 1, ?, 1)", (bp, type_id))
    cur.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
                "material_type_id, quantity) VALUES (?, 1, ?, 100)", (bp, TRIT))
    cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
                "location_id, quantity, material_efficiency, time_efficiency, runs) "
                "VALUES (?, ?, ?, ?, -1, 0, 0, -1)", (bp, CHAR, bp, JITA))
    cur.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
                "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
                "start_date, end_date, facility_id, cost) "
                "VALUES (?, ?, 1, ?, ?, ?, 10, 'delivered', ?, ?, ?, 100.0)",
                (type_id, CHAR, bp, bp, type_id, days_ago(60), days_ago(59), JITA))
    # Historical earnings: VOLUME is the biggest by a distance.
    profit = {VOLUME: 20_000.0, PRICEY: 3_000.0, SUNK: 5_000.0}[type_id]
    units = {VOLUME: 10, PRICEY: 1, SUNK: 4}[type_id]
    for day in range(1, 21):
        sell_id, buy_id = transaction_id, transaction_id + 1
        transaction_id += 2
        when = days_ago(day)
        cur.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
                    "unit_price, is_buy, location_id) VALUES (?, ?, ?, ?, 1000.0, 0, ?)",
                    (sell_id, when, type_id, units, JITA))
        cur.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
                    "unit_price, is_buy, location_id) VALUES (?, ?, ?, ?, 500.0, 1, ?)",
                    (buy_id, when, type_id, units, JITA))
        cur.execute("INSERT INTO flips (type_id, buy_transaction_id, sell_transaction_id, "
                    "quantity, gross_profit, fees_total, net_profit, closed_date) "
                    "VALUES (?, ?, ?, ?, ?, 0.0, ?, ?)",
                    (type_id, buy_id, sell_id, units, profit, profit, when))
conn.commit()
conn.close()

import build_plan
import report

HUB = "Jita"
historical = report.get_net_profit_by_type_id(since=days_ago(90))
assert historical[VOLUME] > historical[SUNK] > historical[PRICEY], historical

print("=" * 72)
print("1. With nothing priced, it falls back to earnings -- as it always did")
print("=" * 72)

cold = build_plan.restock_scope(limit=10, window_days=90, price_hub=HUB)
names = [s["name"] for s in cold["suggestions"]]
assert names and names[0] == NAMES[VOLUME], (
    "no prices means no current value, so the ninety-day ranking still stands",
    names)
assert all(s["current_batch_value"] is None for s in cold["suggestions"]), cold
print(f"   {names}")

print("=" * 72)
print("2. Priced, the order follows what each BATCH is worth now")
print("=" * 72)

# Margins chosen so the three possible orderings all DISAGREE -- which
# is the only way this test can tell them apart:
#
#   historical earnings : Bulk, Underwater, Expensive
#   margin PER UNIT     : Expensive, Bulk, Underwater
#   batch value (right) : Bulk, Expensive, Underwater
#
# Bulk's batch is the most valuable despite a far smaller per-unit
# margin, because the panel is suggesting ten times as many of them. A
# per-unit sort would put Expensive first; the ninety-day ranking would
# put Underwater second. Only the batch-value sort produces the order
# asserted below.
by_product = {s["product_type_id"]: s for s in cold["suggestions"]}
margins = {VOLUME: 600.0, PRICEY: 5_000.0, SUNK: -800.0}
for type_id, per_unit in margins.items():
    db.save_build_economics(type_id, HUB, {
        "priced": True, "reason": None, "per_unit_margin": per_unit,
        "underwater": per_unit < 0, "margin_pct": per_unit / 10.0,
        "units": 1, "hub_name": HUB, "sell_price": 1000.0,
        "breakeven_price": 1800.0 if per_unit < 0 else 900.0,
    })

priced = build_plan.restock_scope(limit=10, window_days=90, price_hub=HUB)
order = [s["name"] for s in priced["suggestions"]]
values = {s["name"]: s["current_batch_value"] for s in priced["suggestions"]}
for name, value in values.items():
    print(f"   {name:<20} batch worth {value:>12,.0f}")

bulk = by_product[VOLUME]["restock"]["suggested_quantity"]
expensive = by_product[PRICEY]["restock"]["suggested_quantity"]
print(f"   (suggested batches: {NAMES[VOLUME]} {bulk}, {NAMES[PRICEY]} {expensive})")

assert order == [NAMES[VOLUME], NAMES[PRICEY], NAMES[SUNK]], (order, values)
assert order[-1] == NAMES[SUNK], (
    "the underwater one sinks, because this panel is a list of things to go "
    "and build", order, values)

# NOT the historical order: ninety days of earnings put Underwater
# second, and it is now last.
historical_order = sorted(NAMES.values(),
                          key=lambda n: -historical[
                              next(t for t, v in NAMES.items() if v == n)])
assert order != historical_order, (
    "if these match, the fixture can't show that anything changed",
    order, historical_order)

# NOT the per-unit order either. This is the trap the original ranking
# was written to avoid: Expensive carries eight times Bulk's margin on
# every unit, and is still the smaller batch to go and build.
per_unit_order = sorted(values, key=lambda n: -margins[
    next(t for t, v in NAMES.items() if v == n)])
assert order != per_unit_order, (
    "ranking on margin PER UNIT floats an expensive thing he sells twice a "
    "month over the cheap line he shifts in volume -- the exact mistake the "
    "ninety-day ranking was careful not to make", order, per_unit_order)
assert per_unit_order[0] == NAMES[PRICEY] and order[0] == NAMES[VOLUME], (
    order, per_unit_order)

assert values[NAMES[VOLUME]] == margins[VOLUME] * bulk, values
assert values[NAMES[PRICEY]] == margins[PRICEY] * expensive, (
    "the score is per-unit margin x the quantity being suggested", values)

print("=" * 72)
print("3. An underwater top seller stays in the pool, with its loss")
print("=" * 72)

sunk_row = next(s for s in priced["suggestions"] if s["product_type_id"] == SUNK)
assert sunk_row["economics"]["underwater"] is True, sunk_row["economics"]
assert sunk_row["current_batch_value"] < 0, sunk_row["current_batch_value"]
assert NAMES[SUNK] in [s["name"] for s in priced["suggestions"]], (
    "ranking an unprofitable line OUT of the panel would hide the single most "
    "useful thing it can tell him")
print(f"   {NAMES[SUNK]} still listed, batch worth "
      f"{sunk_row['current_batch_value']:,.0f}")

print("=" * 72)
print("4. Unpriced rows sort below priced ones, not above")
print("=" * 72)

conn = db.get_connection()
conn.execute("DELETE FROM build_economics_cache WHERE product_type_id = ?", (PRICEY,))
conn.commit()
conn.close()

mixed = build_plan.restock_scope(limit=10, window_days=90, price_hub=HUB)
mixed_order = [s["name"] for s in mixed["suggestions"]]
unpriced = [s for s in mixed["suggestions"] if s["current_batch_value"] is None]
priced_rows = [s for s in mixed["suggestions"] if s["current_batch_value"] is not None]
assert unpriced and priced_rows, mixed_order
first_unpriced = mixed_order.index(unpriced[0]["name"])
last_priced = max(mixed_order.index(p["name"]) for p in priced_rows)
assert first_unpriced > last_priced, (
    "an unpriced row's only number is ninety days of earnings, which dwarfs any "
    "single batch's margin -- mixing the two sorts hands the top of the list to "
    "whatever happens not to be priced yet", mixed_order)
print(f"   {mixed_order} (unpriced last)")

print("=" * 72)
print("5. A broken price cache doesn't take the panel down")
print("=" * 72)

real_getter = db.get_build_economics


def exploding(*args, **kwargs):
    raise RuntimeError("simulated cache failure")


db.get_build_economics = exploding
try:
    fallback = build_plan.restock_scope(limit=10, window_days=90, price_hub=HUB)
finally:
    db.get_build_economics = real_getter
assert [s["name"] for s in fallback["suggestions"]][0] == NAMES[VOLUME], (
    "with no prices available the panel has to fall back to the earnings order, "
    "not disappear", fallback["suggestions"])
print("   falls back to the earnings order")

print()
print("ALL CASES PASSED")
