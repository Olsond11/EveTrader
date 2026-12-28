"""
The shopping list must cost materials PER JOB, not per run total
(the maintainer, 2026-11-23: "The shopping list is constantly coming up short a
few items when I am doing multiple runs").

WHAT WAS WRONG. CCP's ME formula is
max(runs, ceil(round(runs * base_quantity * modifier, 2))), and it is
applied once per JOB. get_shopping_list called it once with the whole
requested run count, which prices a single enormous job. The moment
those runs are actually installed as several jobs -- because the
blueprint's max_production_limit caps them, or because they are spread
across copies and slots -- each job rounds up on its own and the real
requirement is strictly higher.

The error is invisible at ME 0 (nothing rounds) and grows with both ME
and run count, which is why it survived so long: it looks like
miscounting by hand rather than a bug.

This was not an oversight so much as a wrong belief, written down in
job_count.py's own docstring: "Nothing here feeds material quantities
(identical however the runs are split)". The parenthesis was false. The
app knew how many jobs a build really was and deliberately kept that
away from the material maths.
"""
import math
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
BP_ITEM = 9001
BP_TYPE = 100
MATERIAL = 400
BASE_PER_RUN = 3
ME = 10
CAP = 3            # max_production_limit: 3 runs per job
REQUESTED = 20     # -> jobs of 3,3,3,3,3,3,2

# One job of 20 rounds once: ceil(20 * 3 * 0.9) = 54.
# Seven jobs round seven times: 6 x ceil(3*3*0.9=8.1)=9, plus
# ceil(2*3*0.9=5.4)=6  ->  60. Six units short, on one material.
ONE_JOB_TOTAL = 54
SPLIT_TOTAL = 60

conn = db.get_connection()
for type_id, name in [(BP_TYPE, "Widget Blueprint"), (300, "Widget"), (MATERIAL, "Widget Part")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', ?, 0)", (JITA, SYS))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (?, 'Main', 1, 1, ?)", (CHAR, time.time()))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) "
             "VALUES (?, 1, 300, 1, NULL)", (BP_TYPE,))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) "
             "VALUES (?, 1, ?, ?)", (BP_TYPE, MATERIAL, BASE_PER_RUN))
# The cap is the whole point: without a max_production_limit row the app
# cannot know the work splits, and would be right to price one job.
conn.execute("INSERT INTO sde_blueprints (blueprint_type_id, max_production_limit) VALUES (?, ?)",
             (BP_TYPE, CAP))
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, "
             "quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (?, ?, ?, ?, -2, ?, 0, 1000)", (BP_ITEM, CHAR, BP_TYPE, JITA, ME))
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) "
             "VALUES (?, 'manufacturing', 0.05, ?)", (SYS, time.time()))
conn.commit()
conn.close()

import json
tmp_prices = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
tmp_prices.close()
with open(tmp_prices.name, "w") as f:
    json.dump({"built_at": time.time(),
               "adjusted_price_by_type_id": {str(MATERIAL): 5.0}}, f)

import station_trading as st
st.peek_full_hub_caches = lambda: {"Jita": {
    300: {"liquid": True, "sell": [{"price": 9000.0, "location_id": JITA, "volume_remain": 999999}], "buy": []},
    MATERIAL: {"liquid": True, "sell": [{"price": 5.0, "location_id": JITA, "volume_remain": 9999999}], "buy": []},
}}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}

import industry_calculator as ic
ic.MARKET_PRICES_CACHE_PATH = tmp_prices.name
ic.market_browser.get_item_order_book = lambda type_id, hub_name: {"best_sell": 9000.0, "best_buy": 8000.0}
ic.esi_client.fetch_industry_cost_indices = lambda: []
test_support.block_market_prices({MATERIAL: 5.0})

from industry_calculator import job_count


print("=" * 72)
print("1. The arithmetic the bug rests on")
print("=" * 72)
mod = 1 - ME / 100
one = ic.material_for_job(REQUESTED, BASE_PER_RUN, mod)
assert one == ONE_JOB_TOTAL, one
split = job_count.job_run_split(REQUESTED, [1000], max_runs_per_job=CAP)
assert split == [3, 3, 3, 3, 3, 3, 2], split
assert sum(split) == REQUESTED, (
    f"the split must cover every run asked for, got {sum(split)} of {REQUESTED}")
many = sum(ic.material_for_job(r, BASE_PER_RUN, mod) for r in split)
assert many == SPLIT_TOTAL, many
print(f"   one job of {REQUESTED}: {one} units")
print(f"   jobs {split}: {many} units  -> short by {many - one}")
assert many > one, "fixture is wrong: it must actually expose a gap"


print("=" * 72)
print("2. get_material_requirements_for_jobs sums per job")
print("=" * 72)
rows = ic.get_material_requirements_for_jobs(BP_TYPE, split, ME)
assert len(rows) == 1, rows
assert rows[0]["quantity"] == SPLIT_TOTAL, (
    f"expected {SPLIT_TOTAL} (rounded once per job), got {rows[0]['quantity']} "
    f"-- {ONE_JOB_TOTAL} would mean it rounded the run total as a single job")
print(f"   {rows[0]['name']}: {rows[0]['quantity']}")


print("=" * 72)
print("3. The shopping list itself buys enough")
print("=" * 72)
sl = ic.get_shopping_list([BP_ITEM], "Jita", runs_by_item_id={BP_ITEM: REQUESTED},
                          character_id=CHAR)
assert sl is not None, "the shopping list came back None"
line = next(m for m in sl["line_items"] if m["type_id"] == MATERIAL)
print(f"   {line['name']}: {line['quantity']}")
assert line["quantity"] == SPLIT_TOTAL, (
    f"the shopping list says buy {line['quantity']}, but installing {REQUESTED} runs as "
    f"{len(split)} jobs consumes {SPLIT_TOTAL}. {ONE_JOB_TOTAL} is the single-job figure -- "
    f"buying it leaves the last job {SPLIT_TOTAL - ONE_JOB_TOTAL} units short.")

bp = sl["blueprints"][0]
assert bp.get("job_count") == len(split), (
    f"the page can't warn about a split it isn't told about: job_count={bp.get('job_count')}")
assert bp.get("max_runs_per_job") == CAP, bp.get("max_runs_per_job")
print(f"   reported as {bp['job_count']} jobs, cap {bp['max_runs_per_job']} runs each")


print("=" * 72)
print("3b. The page states what it assumed")
print("=" * 72)
# The quantities above are a FLOOR -- split the work further than the
# minimum and the list is short again. Saying so on the page is the
# difference between a number he can trust and the same silent
# shortfall in a new disguise, so the notice is asserted, not assumed.
import app as flaskapp

flaskapp.app.config["TESTING"] = True
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
db.set_setting(flaskapp.SELECTED_CHARACTER_SETTING_KEY, str(CHAR))
client = flaskapp.app.test_client()

resp = client.post("/production/shopping_list", data={
    "hub": "Jita", "item_id": str(BP_ITEM), f"runs_{BP_ITEM}": str(REQUESTED)})
assert resp.status_code == 200, resp.status_code
page = resp.get_data(as_text=True)
assert f"Priced as {len(split)} jobs" in page, (
    "the page doesn't say the list was priced as a split, so a build run as "
    "more jobs than the minimum would come up short with no hint why.\n"
    + "\n".join(l for l in page.splitlines() if "job" in l.lower())[:600])
assert f"max {CAP} runs per job" in page, "the cap behind the split isn't shown"
assert str(SPLIT_TOTAL) in page, "the corrected quantity isn't on the page"
print(f"   page states: priced as {len(split)} jobs, max {CAP} runs per job")


print("=" * 72)
print("4. No cap known -> one job, and no silent inflation")
print("=" * 72)
# An unknown max_production_limit must NOT be treated as "split it
# somehow". Inventing a split would overstate the shopping list, which
# is its own kind of wrong answer.
assert job_count.job_run_split(REQUESTED, [1000], max_runs_per_job=None) == [REQUESTED]
assert job_count.job_run_split(REQUESTED, [], has_unlimited=True, max_runs_per_job=None) == [REQUESTED]
print("   unknown cap prices a single job, as before")


print("=" * 72)
print("5. job_run_split and minimum_jobs agree on the count")
print("=" * 72)
# They are separate code paths on purpose (minimum_jobs reports on
# capacities, this reports on allocations), so their agreement is
# asserted rather than assumed -- that is the only thing stopping them
# drifting apart later.
checked = 0
for runs in (1, 2, 7, 20, 100):
    for copies in ([], [5], [5, 5], [10, 3, 1], [100]):
        for cap in (None, 3, 10):
            mj = job_count.minimum_jobs(runs, list(copies), max_runs_per_job=cap)
            sp = job_count.job_run_split(runs, list(copies), max_runs_per_job=cap)
            if mj["short_by"] == 0 and copies:
                assert len(sp) == mj["jobs"], (
                    f"runs={runs} copies={copies} cap={cap}: "
                    f"minimum_jobs says {mj['jobs']}, split says {len(sp)} ({sp})")
                checked += 1
            assert sum(sp) == runs, (
                f"runs={runs} copies={copies} cap={cap}: split covers {sum(sp)}")
print(f"   {checked} covered cases agree; every split totals its runs")

print("=" * 72)
print("6. Several copies are several jobs (2026-12-22)")
print("=" * 72)
# Their runs used to go in as one total, as if five 1-run copies were one
# 5-run copy: "1 job" on the page, and rounded up once instead of five times.
conn = db.get_connection()
conn.execute("UPDATE sde_blueprints SET max_production_limit = 300")
conn.execute("UPDATE character_blueprints SET runs = 1")
conn.executemany("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, "
                 "quantity, material_efficiency, time_efficiency, runs) VALUES (?, ?, ?, ?, -2, ?, 0, 1)",
                 [(BP_ITEM + n, CHAR, BP_TYPE, JITA, ME) for n in range(1, 5)])
conn.commit()
sl = ic.get_shopping_list([BP_ITEM], "Jita", runs_by_item_id={BP_ITEM: 5}, character_id=CHAR)
bp = sl["blueprints"][0]
assert (bp["runs_available"], bp["job_count"]) == (5, 5), bp
line = next(m for m in sl["line_items"] if m["type_id"] == MATERIAL)
assert line["quantity"] == 5 * math.ceil(BASE_PER_RUN * mod) == 15, (
    "five jobs of ceil(2.7) = 3 each; one job of five would be ceil(13.5) = 14", line["quantity"])
conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, blueprint_type_id, "
             "blueprint_id, product_type_id, runs, status, start_date, end_date) VALUES "
             "(1, ?, 1, ?, ?, 300, 1, 'active', '2026-12-20T00:00:00Z', '2027-01-20T00:00:00Z')",
             (CHAR, BP_TYPE, BP_ITEM + 1))
conn.commit()
conn.close()
bp = ic.get_shopping_list([BP_ITEM], "Jita", runs_by_item_id={BP_ITEM: 4}, character_id=CHAR)["blueprints"][0]
assert (bp["runs_available"], bp["job_count"]) == (4, 4), ("the one in a job is not one of them", bp)
print("   five 1-run copies -> 5 jobs, rounded five times")

print("")
print("ALL SHOPPING LIST JOB SPLIT CASES PASSED")
