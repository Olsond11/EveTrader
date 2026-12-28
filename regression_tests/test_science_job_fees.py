"""
What EVE charges to install a research or invention job (2026-12-22).

Both were wrong, and wrong in a way no made-up fixture could show: the code
agreed with its own docstring. What showed it was 1,275 jobs with the price
EVE really charged. The formulas those jobs fit are checked here with round
numbers; see the note in industry_calculator/pricing.py for the evidence.
"""
import time

import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import db
db.run_schema_migrations()

import industry_calculator as ic
from industry_calculator import pricing
from industry_calculator.constants import (
    INVENTION_ACTIVITY_ID, MANUFACTURING_ACTIVITY_ID,
    MATERIAL_EFFICIENCY_ACTIVITY_ID, TIME_EFFICIENCY_ACTIVITY_ID)

SYSTEM, STATION, CHAR = 30000142, 60003760, 1001
T1_BP, T1, T2_BP, T2, OTHER_BP, OTHER = 100, 101, 200, 201, 210, 211
MINERAL, EXOTIC, DATACORE = 34, 35, 36

conn = db.get_connection()
for type_id, name in ((T1_BP, "Gun I Blueprint"), (T1, "Gun I"), (T2_BP, "Gun II Blueprint"), (T2, "Gun II"),
                      (OTHER_BP, "Faction Gun Blueprint"), (OTHER, "Faction Gun"),
                      (MINERAL, "Mineral"), (EXOTIC, "Exotic"), (DATACORE, "Datacore - Guns")):
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (?, 'A', 1, 1, 0)", (CHAR,))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, 'Here', ?, 0)", (STATION, SYSTEM))
conn.executemany("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (?, ?, ?, ?, ?)",
                 [(T1_BP, 1, T1, 1, None), (T2_BP, 1, T2, 1, None), (OTHER_BP, 1, OTHER, 1, None),
                  (T1_BP, 8, T2_BP, 10, 0.34), (T1_BP, 8, OTHER_BP, 10, 0.34)])
conn.executemany("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, ?, ?, ?)",
                 [(T1_BP, 1, MINERAL, 1000), (T2_BP, 1, EXOTIC, 500), (OTHER_BP, 1, EXOTIC, 5000), (T1_BP, 8, DATACORE, 2)])
# Rates chosen so that index + tax + surcharge is exactly 0.10.
for activity in ("manufacturing", "invention", "researching_material_efficiency", "researching_time_efficiency"):
    conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, ?, 0.0575, ?)",
                 (SYSTEM, activity, time.time()))
# One original each: ME 0, TE 0; and TE 10%, which is 5 levels of 10.
conn.executemany("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) VALUES (?, ?, ?, ?, -1, 0, ?, -1)",
                 [(1, CHAR, T1_BP, STATION, 0), (2, CHAR, T1_BP, STATION, 10)])
conn.commit()
conn.close()
ic.get_adjusted_prices = pricing.get_adjusted_prices = lambda *a, **k: {MINERAL: 10.0, EXOTIC: 2_000.0, DATACORE: 50_000.0}


def close(a, b):
    return abs(a - b) < 1e-6 * max(1, abs(b))


T1_VALUE, T2_VALUE = 10_000.0, 1_000_000.0

fee = ic.estimate_install_cost(T1_BP, 7, SYSTEM)
assert close(fee["total"], T1_VALUE * 7 * 0.10), fee
print("OK: manufacturing is charged on its own materials, times the runs")

fee = ic.estimate_install_cost(T1_BP, 3, SYSTEM, activity_id=INVENTION_ACTIVITY_ID)
assert close(fee["total"], T2_VALUE * 0.02 * 3 * 0.10), (
    "invention is 2% of what the INVENTED item is made of; the datacores have nothing to do with it", fee)
fee = ic.estimate_install_cost(T1_BP, 1, SYSTEM, activity_id=INVENTION_ACTIVITY_ID, invented_blueprint_type_id=OTHER_BP)
assert close(fee["total"], T2_VALUE * 10 * 0.02 * 0.10), ("and of the one chosen, where there are several", fee)
print("OK: invention is charged on what is being invented")

# The table of running totals: 105 seconds to level 1, 256,000 to level 10.
fee = ic.estimate_research_job_cost(T1_BP, SYSTEM, MATERIAL_EFFICIENCY_ACTIVITY_ID, 0, 1)
assert close(fee["total"], T1_VALUE * 0.02 * 0.10), fee
fee = ic.estimate_research_job_cost(T1_BP, SYSTEM, MATERIAL_EFFICIENCY_ACTIVITY_ID, 0, 10)
assert close(fee["total"], T1_VALUE * 0.02 * 0.10 * 256_000 / 105), fee
assert [step["level"] for step in fee["levels"]] == list(range(1, 11))
assert close(sum(step["cost"] for step in fee["levels"]), fee["total"])
last = ic.estimate_research_job_cost(T1_BP, SYSTEM, MATERIAL_EFFICIENCY_ACTIVITY_ID, 9, 10)
assert close(last["total"], fee["levels"][-1]["cost"]), "one job or ten, the same money"
assert last["total"] > fee["total"] / 2, "the last level is more than half of it"
print("OK: research climbs with the level, and costs the same in one job or several")

job = ic.get_research_job(1, 10, MATERIAL_EFFICIENCY_ACTIVITY_ID, "Jita", for_character_id=CHAR)
assert (job["current_level"], job["num_levels"]) == (0, 10) and close(job["total_cost"], fee["total"]), job
job = ic.get_research_job(2, 10, TIME_EFFICIENCY_ACTIVITY_ID, "Jita", for_character_id=CHAR)
assert (job["current_level"], job["num_levels"]) == (5, 5), (
    "TE 10% is level 5 of 10, not already at 10", job["current_level"], job["num_levels"])
job = ic.get_research_job(2, 3, TIME_EFFICIENCY_ACTIVITY_ID, "Jita", for_character_id=CHAR)
assert job["num_levels"] == 0 and job["total_cost"] == 0, ("already past it: nothing to do, nothing to pay", job)
print("OK: a blueprint's TE percentage is read as levels")

print("ALL CASES PASSED")
