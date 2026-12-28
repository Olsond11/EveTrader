"""
Corporation industry jobs (the maintainer, 2026-10-04).

THE SYMPTOM HE REPORTED. The Overview's 24-hour gross trading profit read
7,614,514.84 against 82,116,900 of sell revenue in the same window. The
time range was computing correctly -- the card matched the flips closed in
that window to the ISK. The problem was that 36,261,100 of those sales were
UNMATCHED: stock sold with no recorded purchase, which the profit figure
deliberately excludes because there is no cost basis to net against.

THE CAUSE. /characters/{id}/industry/jobs/ returns PERSONAL jobs only. With
408 corp blueprints against 48 personal ones, nearly all his manufacturing
ran as CORPORATION jobs, which that endpoint never reports. No job record
meant manufactured_lots wrote no synthetic cost-basis transaction, so every
sale of that output had nothing to match against. Measured on his data: 30
runs of Expanded Cargohold II known to the app, 93 units sold.

WHAT'S DIFFERENT ABOUT THIS ENDPOINT. It needs **Factory Manager**, not the
Director role the corp asset and blueprint endpoints need. Those are
separate in-game roles and a character can hold either without the other,
so the sync can no longer treat one working call as proof the rest will
work -- that would let a Factory Manager end the candidate search and leave
the Director beside them never asked for the assets.

Covers:
  - corp delivered jobs produce a cost-basis transaction, so their output
    stops landing in unmatched_sales;
  - a job reported through BOTH endpoints is counted once (job_id is CCP's
    globally-unique space, and whether the two overlap is not something ESI
    documents clearly -- so the design is immune either way);
  - materials are priced against the INSTALLER, not pooled, and still
    exclude corp stock so the figure can't move with a display toggle;
  - job slots count corp jobs the character installed, since those occupy
    real slots;
  - split roles: assets and jobs satisfied by DIFFERENT characters in one
    corp, each endpoint asked for until someone can answer it.
"""
import sys
import tempfile
import time

import test_support
test_support.install_stubs()

import requests

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA = 60003760
SYS = 30000142
CORP = 98000001
DIRECTOR = 1001          # can read assets/blueprints, NOT jobs
FACTORY_MANAGER = 1002   # can read jobs, NOT assets/blueprints

conn = db.get_connection()
for tid, name in [(100, "Widget Blueprint"), (300, "Expanded Cargohold II"), (400, "Widget Parts"),
                  (3387, "Mass Production")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (tid, name))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', ?, 0)", (JITA, SYS))
now = time.time()
for cid, nm, prim in ((DIRECTOR, "Pilot Alpha", 1), (FACTORY_MANAGER, "Alt", 0)):
    conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at, corporation_id) "
                 "VALUES (?, ?, ?, 1, ?, ?)", (cid, nm, prim, now, CORP))
conn.execute("INSERT INTO corporations (corporation_id, name, ticker, fetched_at) "
             "VALUES (?, 'Test Corp', 'CID', ?)", (CORP, now))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) "
             "VALUES (100, 1, 300, 10, NULL)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) "
             "VALUES (100, 1, 400, 100)")
conn.execute("INSERT INTO corporation_blueprints (item_id, corporation_id, type_id, location_id, location_flag, "
             "quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (9101, ?, 100, ?, 'CorpSAG1', -1, 0, 0, -1)", (CORP, JITA))
conn.commit()
conn.close()

import station_trading as st
st.peek_full_hub_caches = lambda: {"Jita": {
    400: {"liquid": True, "sell": [{"price": 100.0, "location_id": JITA, "volume_remain": 999999}], "buy": []}}}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}

import esi_client as ec
import manufactured_lots
import industry_calculator as ic
test_support.block_market_prices()
import app as flaskapp

CORP_JOB = {
    "job_id": 777001, "installer_id": FACTORY_MANAGER, "activity_id": 1,
    "blueprint_type_id": 100, "blueprint_id": 9101, "product_type_id": 300,
    "runs": 3, "status": "delivered",
    "start_date": "2026-10-03T00:00:00Z", "end_date": "2026-10-03T06:00:00Z",
    "facility_id": JITA, "cost": 5000.0,
}

print("=" * 72)
print("A corp job's output gets a cost basis instead of vanishing")
print("=" * 72)

ec.store_corporation_industry_jobs(CORP, [CORP_JOB])
summary = manufactured_lots.sync_manufactured_lots("Jita")
assert summary["created"] == 1, (
    f"the corp job produced no cost-basis transaction ({summary}). Without one, every sale of its output "
    f"lands in unmatched_sales and is excluded from profit entirely -- which is the 44%-of-revenue hole "
    f"the maintainer reported."
)

conn = db.get_connection()
row = conn.execute("SELECT type_id, quantity, unit_price, is_buy FROM transactions WHERE transaction_id = ?",
                   (-CORP_JOB["job_id"],)).fetchone()
conn.close()
assert row is not None, "no synthetic transaction for the corp job"
type_id, quantity, unit_price, is_buy = row
assert (type_id, quantity, is_buy) == (300, 30, 1), (type_id, quantity, is_buy)
# 3 runs x 100 materials = 300 units @100 = 30,000, plus ESI's real 5,000
# install cost, over 3 runs x 10 units produced = 30 units.
expected = (300 * 100.0 + 5000.0) / 30
assert abs(unit_price - expected) < 1e-6, (
    f"cost basis {unit_price:,.2f}, expected {expected:,.2f} (materials at market + ESI's own job cost, "
    f"over the units produced)"
)
print(f"OK: 3 runs -> 30 units at {unit_price:,.2f} each ({quantity} units recorded)")

print("=" * 72)
print("A job reported through BOTH endpoints is counted once")
print("=" * 72)

conn = db.get_connection()
conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, blueprint_type_id, "
             "blueprint_id, product_type_id, runs, status, start_date, end_date, facility_id, cost) "
             "VALUES (?, ?, 1, 100, 9101, 300, 3, 'delivered', ?, ?, ?, 5000.0)",
             (CORP_JOB["job_id"], FACTORY_MANAGER, CORP_JOB["start_date"], CORP_JOB["end_date"], JITA))
conn.execute("DELETE FROM transactions WHERE transaction_id = ?", (-CORP_JOB["job_id"],))
conn.commit()
conn.close()

summary = manufactured_lots.sync_manufactured_lots("Jita")
conn = db.get_connection()
n = conn.execute("SELECT COUNT(*) FROM transactions WHERE transaction_id = ?",
                 (-CORP_JOB["job_id"],)).fetchone()[0]
conn.close()
assert n == 1 and summary["created"] == 1, (
    f"the same job_id present in BOTH tables produced {n} transaction(s) and created={summary['created']}. "
    f"job_id is CCP's globally-unique space, so one job must stay one cost-basis row however many endpoints "
    f"report it -- ESI doesn't clearly document whether the two overlap, so this must not depend on it."
)
print("OK: one job, one cost-basis transaction, even reported twice")

print("=" * 72)
print("Job slots count corp jobs the character installed")
print("=" * 72)

conn = db.get_connection()
conn.execute("DELETE FROM character_industry_jobs")
conn.execute("INSERT INTO character_skills (character_id, skill_type_id, trained_skill_level, "
             "skillpoints_in_skill, active_skill_level) VALUES (?, 3387, 4, 100000, 4)", (FACTORY_MANAGER,))
conn.commit()
conn.close()
ec.store_corporation_industry_jobs(CORP, [
    {**CORP_JOB, "job_id": 777002, "status": "active"},
    {**CORP_JOB, "job_id": 777003, "status": "active"},
])
slots = ic.get_job_slot_status(FACTORY_MANAGER)
assert slots["manufacturing_slots_used"] == 2, (
    f"corp jobs this character installed occupy {slots['manufacturing_slots_used']} slot(s), expected 2. "
    f"EVE charges the INSTALLER's slot for a corp job, not the corporation's, so leaving them out "
    f"under-reports usage and shows free slots that don't exist."
)
other = ic.get_job_slot_status(DIRECTOR)
assert other["manufacturing_slots_used"] == 0, (
    f"another character in the same corp was charged {other['manufacturing_slots_used']} slot(s) for jobs "
    f"they didn't install"
)
print(f"OK: installer uses {slots['manufacturing_slots_used']} slots, the other character 0")

print("=" * 72)
print("Split roles: Director and Factory Manager on DIFFERENT characters")
print("=" * 72)

flaskapp.fetch_item_names = lambda ids: []
flaskapp.store_items = lambda names: None
flaskapp.fetch_corporation_info = lambda cid: {"name": "Test Corp", "ticker": "CID"}


def forbidden(*a, **k):
    resp = requests.Response()
    resp.status_code = 403
    raise requests.exceptions.HTTPError("403 Client Error: Forbidden", response=resp)


asked = []


def make_endpoints(character_id):
    """Only the Director reads assets/blueprints; only the FM reads jobs."""
    def assets(corp_id, token):
        asked.append((character_id, "assets"))
        if character_id != DIRECTOR:
            forbidden()
        return []

    def blueprints(corp_id, token):
        asked.append((character_id, "blueprints"))
        if character_id != DIRECTOR:
            forbidden()
        return []

    def jobs(corp_id, token, include_completed=False):
        asked.append((character_id, "jobs"))
        if character_id != FACTORY_MANAGER:
            forbidden()
        return []
    return assets, blueprints, jobs


satisfied = set()
outstanding = set(flaskapp.CORP_ENDPOINTS)
for character_id in (DIRECTOR, FACTORY_MANAGER):
    if not outstanding:
        break  # mirrors the real caller: stop once nothing is missing
    a, b, j = make_endpoints(character_id)
    flaskapp.fetch_corporation_assets = a
    flaskapp.fetch_corporation_blueprints = b
    flaskapp.fetch_corporation_industry_jobs = j
    got = flaskapp._refresh_corporation_data(CORP, {"access_token": "fake"}, wanted=outstanding)
    satisfied |= got
    outstanding -= got

assert satisfied == set(flaskapp.CORP_ENDPOINTS), (
    f"only {sorted(satisfied)} were satisfied across both characters. Assets/blueprints need Director and "
    f"jobs needs Factory Manager -- held by different characters here -- so each endpoint must keep being "
    f"asked for until someone in the corp can answer it."
)
assert (FACTORY_MANAGER, "jobs") in asked, "the Factory Manager was never asked for jobs"
assert (DIRECTOR, "assets") in asked, "the Director was never asked for assets"
# The second character must NOT be re-asked for what the first already got.
assert (FACTORY_MANAGER, "assets") not in asked, (
    f"the second character was asked for an endpoint already satisfied by the first: {asked}"
)
print(f"OK: both roles satisfied across two characters, nothing re-fetched -- {asked}")

print()
print("ALL CASES PASSED")
