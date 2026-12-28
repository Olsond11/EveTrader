"""
Four fixes from the 2026-10-03 audit pass, all of which put a wrong number
in front of the maintainer.

1. PER-RUN vs PER-UNIT REVENUE (pre-existing, the worst of the four).
   scan_manufacturing_opportunities priced the COST of a full run but took
   REVENUE to be one unit's market price -- it never read
   sde_blueprint_products.quantity. For any blueprint producing more than
   one unit per run (ammo, charges, drones: most of industry) the tab
   reported a ~98% loss on something strongly profitable, and because the
   list is ranked and truncated those blueprints sank out of sight
   entirely. Measured on the real code: a 100-unit run costing 50,212 ISK
   with the product at 1,000 ISK/unit showed -49,317 (-98.2%) while the
   Manufacture tab showed +39,287 (+78.2%) for the identical blueprint at
   the identical run count. costing.get_build_vs_buy and
   scan_potential_inventions were always correct; this scan was the only
   outlier.

2. CORP ROWS HAD NO ACTING CHARACTER. Both scans passed a corp blueprint's
   NULL character_id straight into price_materials / check_activity_skills
   / get_invention_probability, so corp rows got materials pooled across
   every character AND every corp, and a red "Missing skill" for skills the
   selected character actually has.

3. OWNED STOCK AT ANOTHER STATION COUNTED AS ON HAND. The maintainer, 2026-10-03:
   "It says 1,263,708 already owned of tritanium and I can't find it." It
   was real -- a 2,343,750 corp Office stack at a station where he owns no
   blueprints, while the blueprints he was costing sat in Aufay. A corp
   hangar spans every station the corp holds an office in, so "already
   owned" had come to mean "exists somewhere in the corp", and that
   quantity was subtracted from what he was told to buy.

4. ASSET SAFETY COUNTED AS ON HAND. Wrapped stock is owned but unusable
   until delivered and paid for. His data had 247 item types in wraps.

The through-line: every one of these reported MORE profit or LESS shopping
than reality, except (1) which did the reverse by hiding profit. All four
are the kind that cost you a trip to the wrong station.
"""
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

AUFAY = 60011929       # where the blueprints are
FAR_STATION = 60002110  # where the corp stock is -- no blueprints here
SYS = 30000142
CORP = 98000100
UNITS_PER_RUN = 100
MAT_PER_RUN = 500

conn = db.get_connection()
for tid, n in [(100, "Ammo Blueprint"), (300, "Ammo"), (400, "Widget Parts"),
               (1, "Office"), (2, "Asset Safety Wrap"), (3380, "Industry")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (tid, n))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, 'Aufay V - Moon 1', ?, 0)", (AUFAY, SYS))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, 'Far Away Station', 30000999, 0)", (FAR_STATION,))
now = time.time()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at, corporation_id) "
             "VALUES (1001, 'Pilot Alpha', 1, 1, ?, ?)", (now, CORP))
conn.execute("INSERT INTO corporations (corporation_id, name, ticker, fetched_at) VALUES (?, 'Test Corp', 'CID', ?)", (CORP, now))
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, 'manufacturing', 0.0, ?)", (SYS, now))
# ONE RUN MAKES 100 UNITS -- the whole point of case 1.
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) "
             "VALUES (100, 1, 300, ?, NULL)", (UNITS_PER_RUN,))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) "
             "VALUES (100, 1, 400, ?)", (MAT_PER_RUN,))
conn.execute("INSERT INTO sde_activity_skills (blueprint_type_id, activity_id, skill_type_id, level) VALUES (100, 1, 3380, 1)")
conn.execute("INSERT INTO character_skills (character_id, skill_type_id, trained_skill_level, skillpoints_in_skill, active_skill_level) "
             "VALUES (1001, 3380, 5, 100000, 5)")
# The blueprint is CORP-owned and sits in an Office at Aufay.
conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, location_flag, location_type, quantity) "
             "VALUES (5001, ?, 1, ?, 'OfficeFolder', 'station', 1)", (CORP, AUFAY))
conn.execute("INSERT INTO corporation_blueprints (item_id, corporation_id, type_id, location_id, location_flag, quantity, "
             "material_efficiency, time_efficiency, runs) VALUES (9101, ?, 100, 5001, 'CorpSAG1', -1, 0, 0, -1)", (CORP,))
# Materials: 20,000 at Aufay (reachable), 2,000,000 at a FAR station, 9,999 in ASSET SAFETY.
conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, location_flag, location_type, quantity) "
             "VALUES (6001, ?, 400, 5001, 'CorpSAG1', 'item', 20000)", (CORP,))
conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, location_flag, location_type, quantity) "
             "VALUES (5002, ?, 1, ?, 'OfficeFolder', 'station', 1)", (CORP, FAR_STATION))
conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, location_flag, location_type, quantity) "
             "VALUES (6002, ?, 400, 5002, 'CorpSAG1', 'item', 2000000)", (CORP,))
conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, location_flag, location_type, quantity) "
             "VALUES (5003, ?, 2, ?, 'CorpSAG5', 'station', 1)", (CORP, AUFAY))
conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, location_flag, location_type, quantity) "
             "VALUES (6003, ?, 400, 5003, 'CorpSAG5', 'item', 9999)", (CORP,))
conn.commit()
conn.close()

import station_trading as st
st.peek_full_hub_caches = lambda: {"Jita": {
    300: {"liquid": True, "sell": [{"price": 1000.0, "location_id": 60003760, "volume_remain": 999999}], "buy": []},
    400: {"liquid": True, "sell": [{"price": 100.0, "location_id": 60003760, "volume_remain": 9999999}], "buy": []}}}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}
conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (60003760, 'Jita IV - Moon 4', ?, 0)", (SYS,))
conn.commit(); conn.close()

import industry_calculator as ic

# Install-cost estimation reaches ESI /markets/prices/ for real on a
# cold cache, and this test's margins depend on the job cost it derives
# from them -- so before this fixture existed, the blueprint was being
# ranked against the live Jita market. Fixed values, with the system's
# manufacturing cost index already pinned to 0.0 above, make the install
# cost a known quantity instead of today's weather.
test_support.block_market_prices({100: 1000.0, 300: 100.0, 400: 10.0})
import report
PRICES = {300: 1000.0, 400: 100.0}
ic.market_browser.get_item_order_book = lambda t, h: {
    "best_sell": PRICES.get(t, 1000.0), "best_buy": PRICES.get(t, 1000.0) * 0.9,
    "sell_orders": [{"price": PRICES.get(t, 1000.0), "location_id": 60003760, "volume_remain": 9999999}]}
ic.esi_client.fetch_industry_cost_indices = lambda: []

print("=" * 72)
print("1. Revenue is a whole RUN's output, and both tabs agree")
print("=" * 72)

opps = ic.scan_manufacturing_opportunities("Jita", character_id=1001)
assert opps, (
    "the multi-output blueprint produced NO opportunity row at all. Before this fix its margin came out at "
    "about -98%, which on a ranked, truncated list meant it was never rendered -- the failure wasn't a wrong "
    "number on screen, it was the row silently disappearing from the one table that ranks what to build."
)
o = opps[0]
assert o["units_per_run"] == UNITS_PER_RUN, o.get("units_per_run")
expected_revenue = 1000.0 * UNITS_PER_RUN
assert abs(o["revenue"] - expected_revenue) < 1e-6, (o["revenue"], expected_revenue)
assert abs(o["margin"] - (expected_revenue - o["build_cost"])) < 1e-6, (
    f"margin must be a whole run's revenue minus a whole run's cost. Got {o['margin']:,.2f}; with the old "
    f"per-unit formula it would have been {1000.0 - o['build_cost']:,.2f}."
)
assert o["margin"] > 0, (
    f"this blueprint is strongly profitable and still reads as a loss: {o['margin']:,.2f}"
)
print(f"OK: build_cost={o['build_cost']:,.2f}  {o['units_per_run']} units x 1,000 = "
      f"{o['revenue']:,.2f} revenue  margin={o['margin']:,.2f} ({o['margin_pct']:+.1f}%)")

bvb = ic.get_build_vs_buy(9101, 1, "Jita", for_character_id=1001)
assert abs(bvb["margin"] - o["margin"]) < 1e-6, (
    f"the two tabs disagree about the same blueprint at the same run count: Opportunities {o['margin']:,.2f} "
    f"vs Manufacture {bvb['margin']:,.2f}. That contradiction is what made the bug visible."
)
assert abs(bvb["net_margin"] - o["net_margin"]) < 1e-6, (bvb["net_margin"], o["net_margin"])
print(f"OK: Manufacture tab agrees exactly -- margin {bvb['margin']:,.2f}, net {bvb['net_margin']:,.2f}")

# A 1-output blueprint must be completely unaffected.
conn = db.get_connection()
conn.execute("INSERT INTO items (type_id,name) VALUES (101,'Single Blueprint')")
conn.execute("INSERT INTO items (type_id,name) VALUES (301,'Single Product')")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id,activity_id,product_type_id,quantity,probability) VALUES (101,1,301,1,NULL)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id,activity_id,material_type_id,quantity) VALUES (101,1,400,10)")
conn.execute("INSERT INTO character_blueprints (item_id,character_id,type_id,location_id,quantity,material_efficiency,time_efficiency,runs) "
             "VALUES (9201,1001,101,?,-1,0,0,-1)", (AUFAY,))
conn.commit(); conn.close()
st.peek_full_hub_caches = lambda: {"Jita": {
    300: {"liquid": True, "sell": [{"price": 1000.0, "location_id": 60003760, "volume_remain": 999999}], "buy": []},
    301: {"liquid": True, "sell": [{"price": 5000.0, "location_id": 60003760, "volume_remain": 999999}], "buy": []},
    400: {"liquid": True, "sell": [{"price": 100.0, "location_id": 60003760, "volume_remain": 9999999}], "buy": []}}}
single = [x for x in ic.scan_manufacturing_opportunities("Jita", character_id=1001) if x["blueprint_type_id"] == 101][0]
assert single["units_per_run"] == 1
assert abs(single["margin"] - (single["sell_price"] - single["build_cost"])) < 1e-6, (
    "a 1-output blueprint's margin changed -- the fix must be a no-op for the single-unit case"
)
print(f"OK: a 1-output blueprint is unchanged (margin {single['margin']:,.2f})")

print("=" * 72)
print("2. A corp row is judged against the SELECTED character, not nobody")
print("=" * 72)

assert o["is_corp_owned"] and o["character_id"] is None, (o["is_corp_owned"], o["character_id"])
assert o["skill_gate"]["meets_requirements"] is True, (
    "the Opportunities tab reported a missing skill for a corp-owned blueprint. A corp row has character_id "
    "None by design, and check_activity_skills(None, ...) finds no skills at all, so Pilot Alpha -- who has "
    f"Industry V -- was shown a red 'Missing skill'. Got: {o['skill_gate'].get('missing')}"
)
assert bvb["skill_gate"]["meets_requirements"] is True
print("OK: skill gate passes on both tabs for the same corp blueprint")

print("=" * 72)
print("3. Owned stock at ANOTHER station no longer counts as on hand")
print("=" * 72)

pooled = report._get_untracked_asset_qty_by_type(character_id=1001)
at_aufay, breakdown = report._get_untracked_asset_qty_by_type(
    character_id=1001, location_id=AUFAY, return_breakdown=True)
assert pooled.get(400) == 20000 + 2000000, pooled.get(400)
assert at_aufay.get(400) == 20000, (
    f"expected only the 20,000 actually at Aufay, got {at_aufay.get(400)}. This is the maintainer's bug: 2,000,000 "
    "units sitting in a corp office at a different station were being counted as material on hand and "
    "subtracted from what he was told to buy."
)
assert breakdown["corp_elsewhere"][400] == {FAR_STATION: 2000000}, breakdown["corp_elsewhere"]
print(f"OK: {pooled.get(400):,} unfiltered -> {at_aufay.get(400):,} at the build station, "
      f"2,000,000 reported as elsewhere")

sl = ic.get_shopping_list([9101], "Jita", runs_by_item_id={9101: 1}, character_id=1001)
assert sl["build_location_id"] == AUFAY, (
    f"the shopping list didn't resolve the corp blueprint's Office to a real station: {sl['build_location_id']}. "
    "A corp blueprint's location_id is its Office's item_id, not a station, so it has to be walked up first."
)
mat = next(li for li in sl["line_items"] if li["type_id"] == 400)
assert mat["qty_from_untracked_assets"] == MAT_PER_RUN, (
    f"the run needs {MAT_PER_RUN} and 20,000 are genuinely at Aufay, so it should all come from stock: "
    f"got {mat['qty_from_untracked_assets']}"
)
elsewhere_names = [e["name"] for e in sl["owned_elsewhere"]]
assert "Widget Parts" in elsewhere_names, (
    f"the shopping list must SAY the other 2,000,000 exists elsewhere rather than silently dropping it -- "
    f"not being told where it was is the whole reason the maintainer couldn't find it. Got {elsewhere_names}"
)
far = next(e for e in sl["owned_elsewhere"] if e["name"] == "Widget Parts")
assert far["total"] == 2000000 and far["locations"][0]["station"] == "Far Away Station", far
print(f"OK: shopping list reports {far['total']:,} x {far['name']} at {far['locations'][0]['station']}")

print("=" * 72)
print("4. Asset-safety stock is excluded everywhere")
print("=" * 72)

assert breakdown["corp_asset_safety"].get(400) == 9999, (
    f"9,999 units wrapped in asset safety should be reported as excluded, got "
    f"{breakdown['corp_asset_safety'].get(400)}"
)
assert at_aufay.get(400) == 20000, (
    "asset-safety stock at the build station was counted as available. It's owned, but it can't go into a "
    "build until it's delivered and paid for, so counting it says a build is ready when it isn't."
)
safety_names = [a["name"] for a in sl["owned_asset_safety"]]
assert "Widget Parts" in safety_names, safety_names
print(f"OK: 9,999 excluded and reported ({safety_names})")

held = ic.blueprints._get_character_holdings_at_location(1001, AUFAY)
assert held.get(400) == 20000, (
    f"Buildable Now counted asset-safety stock too: got {held.get(400)}, expected 20,000"
)
print(f"OK: Buildable Now also excludes it ({held.get(400):,} at Aufay)")

print()
print("ALL CASES PASSED")
