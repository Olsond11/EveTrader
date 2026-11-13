"""
Two bugs the maintainer hit on 2026-10-25, both about "do I actually have a
blueprint I can start a job with right now".

  1. "Is there a way to distinguish if a blueprint or blueprint copy is
     being used vs available? Opportunities appears to be including them
     as usable when they are currently in a job"

     ESI keeps listing a blueprint while it is installed in a job -- it
     is still yours, it just can't start anything -- and nothing here
     checked. So a BPO locked in a 3-day job, and every BPC sitting
     inside a running job, counted toward what you could build now.

  2. "when using copies that are single use that I have multiples of.
     The shopping list says I am going to be short on copies when I'm
     not"

     The Opportunities table pools copies of the same blueprint at the
     same ME and shows their runs added together -- six 1-run copies
     read as 6 runs. The shopping list then resolved the ONE copy whose
     row he checked and used that copy's `runs` as the ceiling, so it
     said 1. The table offered six runs and the list called six a
     shortage.

The two interact: a pooled total must not include copies that are busy.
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
CHAR = 1001
PRODUCT, MINERAL = 500, 34
BP = 2500

conn = db.get_connection()
cur = conn.cursor()
for type_id, name in [(PRODUCT, "Widget II"), (MINERAL, "Tritanium"),
                      (BP, "Widget II Blueprint")]:
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
            "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
cur.execute("INSERT INTO sde_blueprint_products "
            "(blueprint_type_id, activity_id, product_type_id, quantity) "
            "VALUES (?, 1, ?, 1)", (BP, PRODUCT))
cur.execute("INSERT INTO sde_blueprint_materials "
            "(blueprint_type_id, activity_id, material_type_id, quantity) "
            "VALUES (?, 1, ?, 100)", (BP, MINERAL))

# Six single-run copies, all at the same ME: exactly the case he
# described. Copy 8006 is installed in a running job.
COPIES = [8001, 8002, 8003, 8004, 8005, 8006]
for item_id in COPIES:
    cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
                "location_id, quantity, material_efficiency, time_efficiency, runs) "
                "VALUES (?, ?, ?, ?, -2, 10, 0, 1)", (item_id, CHAR, BP, JITA))
BUSY_COPY = 8006
cur.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
            "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
            "start_date, end_date, facility_id, cost) "
            "VALUES (77001, ?, 1, ?, ?, ?, 1, 'active', "
            "'2026-10-24T00:00:00Z', '2026-10-27T12:00:00Z', ?, 1000.0)",
            (CHAR, BP, BUSY_COPY, PRODUCT, JITA))
conn.commit()
conn.close()

import industry_calculator as _ic
from industry_calculator import blueprints as _bp
from industry_calculator import opportunities as _opp

print("=" * 72)
print("1. A blueprint installed in a job is flagged, with when it's free")
print("=" * 72)

conn = db.get_connection()
in_use = _bp.get_blueprint_item_ids_in_use(conn.cursor())
conn.close()
assert BUSY_COPY in in_use, (
    "the job records blueprint_id, so the lock is knowable exactly -- not by guessing "
    "from the blueprint type", in_use)
assert in_use[BUSY_COPY] == "2026-10-27T12:00:00Z", in_use
assert len(in_use) == 1, ("only the copy actually in a job is locked", in_use)
print(f"   copy {BUSY_COPY} in use until {in_use[BUSY_COPY]}; the other five free")

listed = _ic.list_owned_blueprints_for_activity(1, character_id=CHAR)
by_item = {b["item_id"]: b for b in listed}
assert len(by_item) == len(COPIES), (
    "an in-use blueprint is still OWNED and still listed -- hiding it would make an "
    "opportunity vanish with no explanation", sorted(by_item))
assert by_item[BUSY_COPY]["in_use"] is True, by_item[BUSY_COPY]
assert by_item[BUSY_COPY]["in_use_until"] == "2026-10-27T12:00:00Z"
assert all(not by_item[i]["in_use"] for i in COPIES if i != BUSY_COPY), (
    "the free copies must not be dragged in with it")
print("   all six still listed; one marked in use, five not")

print("=" * 72)
print("2. In-use copies don't count toward what you can queue")
print("=" * 72)

opportunities = [
    {"blueprint_type_id": BP, "material_efficiency": 10, "item_id": item_id,
     "build_cost": 1000.0, "runs_available": 1, "is_bpo": False,
     "location_name": "Jita IV - Moon 4",
     "in_use": by_item[item_id]["in_use"],
     "in_use_until": by_item[item_id]["in_use_until"]}
    for item_id in COPIES
]
combined = _opp.combine_opportunities_by_blueprint(opportunities)
assert len(combined) == 1, combined
row = combined[0]
assert row["runs_available"] == 5, (
    "six copies, one of them locked in a job -- five runs are actually queueable. "
    "Counting the busy one is the bug he reported", row)
assert row["combined_copies"] == 6, ("all six are still owned and shown", row)
assert row["in_use_copies"] == 1 and row["in_use_until"] == "2026-10-27T12:00:00Z", row
print(f"   6 copies, 1 busy -> {row['runs_available']} runs available, "
      f"free again {row['in_use_until']}")

# Every copy busy is NOT the same as unlimited. None means unlimited
# everywhere else in this code, so a group with nothing free has to
# report 0 -- the one mistake that would turn "can't build any" into
# "build as many as you like".
all_busy = [dict(o, in_use=True, in_use_until="2026-10-27T12:00:00Z") for o in opportunities]
row_busy = _opp.combine_opportunities_by_blueprint(all_busy)[0]
assert row_busy["runs_available"] == 0, (
    "every copy in a job means zero queueable runs, never None/unlimited", row_busy)
assert row_busy["all_copies_in_use"] is True, row_busy
print("   every copy busy -> 0 runs (not 'unlimited')")

# A single-copy row that happens to be busy gets the same treatment.
single_busy = _opp.combine_opportunities_by_blueprint(
    [dict(opportunities[0], in_use=True, in_use_until="2026-10-27T12:00:00Z")])[0]
assert single_busy["runs_available"] == 0, single_busy
print("   a lone busy copy -> 0 runs too")

print("=" * 72)
print("3. The shopping list pools runs across copies, like the table does")
print("=" * 72)

PRICES = {MINERAL: 5.0}


def fake_price_materials(requirements, hub_name, hub_caches=None, character_id=None,
                         location_id=None, owned_breakdown=None, include_corp=None,
                         build_location_stock_only=None,
                         reserved_by_type=None):
    line_items, total = [], 0.0
    for r in requirements:
        unit = PRICES.get(r["type_id"], 1.0)
        cost = r["quantity"] * unit
        total += cost
        line_items.append({
            "type_id": r["type_id"], "name": r.get("name") or str(r["type_id"]),
            "quantity": r["quantity"], "qty_from_cost_basis": 0,
            "cost_basis_unit_cost": None, "qty_from_untracked_assets": 0,
            "untracked_unit_cost": None, "untracked_price_unavailable": False,
            "qty_from_market": r["quantity"], "market_unit_cost": unit,
            "market_price_tiers": [], "market_depth_short": 0,
            "line_cost": cost, "market_unavailable": False,
        })
    return line_items, total


_ic.price_materials = fake_price_materials
_ic.price_materials_cheapest_hub = lambda *a, **kw: None
_ic.price_materials_at_hubs = lambda *a, **kw: None
_ic.estimate_install_cost = lambda *a, **kw: {"total": 0.0, "eiv": 0.0,
                                              "system_id": 30000142,
                                              "activity_name": "manufacturing",
                                              "cost_index": 0.0,
                                              "facility_tax_rate": 0.0,
                                              "scc_surcharge_rate": 0.0}

# Ask for 5 runs off ONE checked copy that has 1 run of its own. Five
# free copies exist, so this is not a shortage.
sl = _ic.get_shopping_list([8001], "Jita", runs_by_item_id={8001: 5},
                           character_id=CHAR)
bp_row = sl["blueprints"][0]
assert bp_row["runs_available"] == 5, (
    "five free single-run copies is five runs; reading only the checked copy's own "
    "`runs` is what produced the phantom shortage", bp_row)
assert bp_row["runs_exceed_available"] is False, (
    "5 runs against 5 available is not short", bp_row)
assert bp_row["pooled_copies"] == 5, (
    "and it should say how many copies that's spread across", bp_row)
print(f"   5 runs requested, {bp_row['runs_available']} available across "
      f"{bp_row['pooled_copies']} copies -> not short")

# Six runs IS short, because the sixth copy is in a job.
sl6 = _ic.get_shopping_list([8001], "Jita", runs_by_item_id={8001: 6},
                            character_id=CHAR)
assert sl6["blueprints"][0]["runs_exceed_available"] is True, (
    "the sixth copy is locked in a job, so six runs really is short -- pooling must "
    "not go so far that it counts busy copies", sl6["blueprints"][0])
print("   6 runs -> short, because the sixth copy is in a job")

print("=" * 72)
print("4. Pooling stops at a different ME")
print("=" * 72)

conn = db.get_connection()
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
             "location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (8010, ?, ?, ?, -2, 0, 0, 10)", (CHAR, BP, JITA))
conn.commit()
conn.close()

sl_me = _ic.get_shopping_list([8001], "Jita", runs_by_item_id={8001: 5},
                              character_id=CHAR)
assert sl_me["blueprints"][0]["runs_available"] == 5, (
    "a 10-run copy at ME 0 must not be added to an ME 10 total -- this list's "
    "materials were costed at ME 10, so those runs are runs it isn't priced for",
    sl_me["blueprints"][0])
print("   a 10-run ME 0 copy ignored while pricing at ME 10")

print("=" * 72)
print("5. A BPO is still unlimited")
print("=" * 72)

conn = db.get_connection()
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
             "location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (8020, ?, ?, ?, -1, 10, 0, -1)", (CHAR, BP, JITA))
conn.commit()
conn.close()

sl_bpo = _ic.get_shopping_list([8020], "Jita", runs_by_item_id={8020: 500},
                               character_id=CHAR)
assert sl_bpo["blueprints"][0]["is_bpo"] is True, sl_bpo["blueprints"][0]
assert sl_bpo["blueprints"][0]["runs_available"] is None, (
    "a BPO has no run ceiling; pooling must not accidentally give it one",
    sl_bpo["blueprints"][0])
assert sl_bpo["blueprints"][0]["runs_exceed_available"] is False
print("   500 runs off a BPO -> no ceiling, not short")

print()
print("ALL CASES PASSED")
