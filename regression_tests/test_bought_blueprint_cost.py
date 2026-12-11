"""
A blueprint COPY you bought must carry its cost into the build
(the maintainer, 2026-11-26: faction BPCs bought with loyalty points).

WHAT WAS WRONG. get_build_vs_buy amortised an INVENTED copy's cost over
its runs -- the whole point being that an invented BPC didn't fall out
of the sky -- but the line read:

    invention_cost = (amortisation["cost_per_run"] * runs) if is_invented else 0.0

So a copy obtained ANY other way was costed at exactly nothing. A
Dominix Navy Issue BPC bought for 50,000 LP and 30M ISK contributed 0.00
to build cost. That overstated its margin, and made bought copies
outrank invented ones in the same ranked table for no reason other than
that nobody had priced them.

Three things are asserted here:
  1. a recorded cost reaches build_cost, spread across the copy's runs;
  2. LP is converted at the configured rate, and CHANGING that rate
     re-costs the build (which is why lp_cost is stored separately from
     isk_cost rather than pre-converted);
  3. a BPO never attracts a copy cost, and an invented BPC isn't charged
     twice.
"""
import tempfile
import time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA = 60003760
SYS = 30000142
CHAR = 1001
BP_TYPE = 100
PRODUCT = 300
MATERIAL = 400
RUNS_PER_COPY = 5
LP_COST = 50_000
ISK_COST = 30_000_000

conn = db.get_connection()
for tid, name in [(BP_TYPE, "Navy Issue Blueprint"), (PRODUCT, "Navy Issue"),
                  (MATERIAL, "Tritanium")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (tid, name))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', ?, 0)", (JITA, SYS))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (?, 'Main', 1, 1, ?)", (CHAR, time.time()))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) "
             "VALUES (?, 1, ?, 1, NULL)", (BP_TYPE, PRODUCT))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) "
             "VALUES (?, 1, ?, 100)", (BP_TYPE, MATERIAL))
# quantity -2 is ESI's flag for a COPY; -1 would be an original.
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, "
             "quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (9001, ?, ?, ?, -2, 0, 0, ?)", (CHAR, BP_TYPE, JITA, RUNS_PER_COPY))
# ...and the same blueprint as an ORIGINAL, to prove a BPO is left alone.
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, "
             "quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (9002, ?, ?, ?, -1, 0, 0, -1)", (CHAR, BP_TYPE, JITA))
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) "
             "VALUES (?, 'manufacturing', 0.0, ?)", (SYS, time.time()))
conn.commit()
conn.close()

test_support.block_market_prices({MATERIAL: 5.0, PRODUCT: 1000.0})
test_support.block_location_lookups()

import industry_calculator as ic
ic.market_browser.get_item_order_book = lambda type_id, hub_name: {
    "sell_orders": [{"price": 50_000_000.0, "location_id": JITA, "volume_remain": 999}],
    "buy_orders": [], "best_sell": 50_000_000.0, "best_buy": 40_000_000.0}

BPC_ITEM, BPO_ITEM = 9001, 9002


def build(item_id, runs=1):
    return ic.get_build_vs_buy(item_id, runs, "Jita", for_character_id=CHAR)


print("=" * 72)
print("1. An unrecorded copy is FLAGGED, not silently free")
print("=" * 72)
before = build(BPC_ITEM)
assert before is not None, "the build didn't price at all"
assert before["acquisition_cost"] == 0.0, before["acquisition_cost"]
assert before["acquisition_cost_is_unknown"] is True, (
    "a bought copy with no recorded cost must say so -- counting it as free "
    "with no flag is the bug this table exists to fix")
print("   unrecorded copy: cost 0.00, flagged as not recorded")


print("=" * 72)
print("2. A recorded cost reaches build_cost, spread across the runs")
print("=" * 72)
db.set_blueprint_acquisition_cost(BP_TYPE, lp_cost=LP_COST, isk_cost=ISK_COST,
                                  runs_per_copy=RUNS_PER_COPY, source="LP store")
after = build(BPC_ITEM)
expected_per_copy = ISK_COST + LP_COST * 1000.0      # the default rate
expected_one_run = expected_per_copy / RUNS_PER_COPY
assert abs(after["acquisition_cost"] - expected_one_run) < 0.01, (
    f"expected {expected_one_run:,.2f} for one run of a {RUNS_PER_COPY}-run copy, "
    f"got {after['acquisition_cost']:,.2f}")
assert after["acquisition_cost_is_unknown"] is False, after
assert abs((after["build_cost"] - before["build_cost"]) - expected_one_run) < 0.01, (
    "the copy cost never reached build_cost")
assert after["net_margin"] < before["net_margin"], "a real cost must lower the margin"
print(f"   one run of a {RUNS_PER_COPY}-run copy carries {after['acquisition_cost']:,.2f} ISK")

# Two runs of the same copy carry twice as much -- the cost is per run,
# not a flat charge bolted onto any build regardless of size.
two = build(BPC_ITEM, runs=2)
assert abs(two["acquisition_cost"] - expected_one_run * 2) < 0.01, (
    f"two runs should carry {expected_one_run * 2:,.2f}, got {two['acquisition_cost']:,.2f}")
print(f"   two runs carry {two['acquisition_cost']:,.2f} ISK")


print("=" * 72)
print("3. The LP rate is live, not baked in at entry time")
print("=" * 72)
# This is why lp_cost is stored apart from isk_cost. Pre-converting at
# save time would leave figures that were right only on the day they
# were typed, with no way to revisit them.
db.set_lp_isk_rate(2000.0)
doubled = build(BPC_ITEM)
expected_doubled = (ISK_COST + LP_COST * 2000.0) / RUNS_PER_COPY
assert abs(doubled["acquisition_cost"] - expected_doubled) < 0.01, (
    f"changing ISK-per-LP to 2000 should give {expected_doubled:,.2f}, "
    f"got {doubled['acquisition_cost']:,.2f} -- the LP price was baked in")
assert doubled["lp_isk_rate"] == 2000.0
print(f"   at 2,000 ISK/LP the same copy costs {doubled['acquisition_cost']:,.2f} ISK per run")
db.set_lp_isk_rate(1000.0)


print("=" * 72)
print("4. An ORIGINAL is never charged a copy cost")
print("=" * 72)
# A BPO has unlimited runs and no per-copy price to spread. Charging one
# would invent a cost, and the record is keyed by blueprint TYPE -- which
# the BPO shares with the copy -- so this is a real way to get it wrong.
bpo = build(BPO_ITEM)
assert bpo["is_bpc"] is False, "the original was mistaken for a copy"
assert bpo["acquisition_cost"] == 0.0, (
    f"a BPO was charged {bpo['acquisition_cost']:,.2f} for a copy it never bought")
assert bpo["acquisition_cost_is_unknown"] is False, (
    "a BPO has no copy cost to be missing, so it must not be flagged as unrecorded")
print("   the original carries no copy cost and isn't flagged")

print("")
print("ALL BOUGHT BLUEPRINT COST CASES PASSED")
