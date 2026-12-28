"""
Integration test for app.get_or_refresh_character_data's ordering (the maintainer,
2026-08-29 -- multi-character support split _refresh_character_data into
_refresh_trading_data/_refresh_industry_data, with manufactured_lots.
sync_manufactured_lots + run_matching() now living in
get_or_refresh_character_data itself, run ONCE after every character's
industry data has synced -- see that function's docstring). Verifies:
industry jobs fetched with include_completed=True, manufactured_lots ->
run_matching runs after industry sync, and the synthetic manufactured-lot
transaction is reflected in Holdings by the time the call returns. Mocks
every ESI network call so this runs fully offline.
"""
import sys, types, tempfile, json, time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA_STATION = 60003760
JITA_SYSTEM = 30000142

CHAR_ID = 12345

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, ?, 0)",
             (JITA_STATION, "Jita IV - Moon 4", JITA_SYSTEM))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (?, 'the maintainer Prime', 1, 1, ?)", (CHAR_ID, time.time()))
for type_id, name in [(100, "Widget I Blueprint"), (400, "Widget Parts"), (300, "Widget")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 400, 10)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 1, 300, 1, NULL)")
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (9001, ?, 100, ?, -1, 0, 0, -1)
""", (CHAR_ID, JITA_STATION))
now = time.time()
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, 'manufacturing', 0.05, ?)", (JITA_SYSTEM, now))
conn.commit()
conn.close()

import industry_calculator as ic
tmp_prices = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
tmp_prices.close()
with open(tmp_prices.name, "w") as f:
    json.dump({"built_at": now, "adjusted_price_by_type_id": {"400": 100.0}}, f)
ic.MARKET_PRICES_CACHE_PATH = tmp_prices.name

import station_trading as st
st.peek_full_hub_caches = lambda: {"Jita": {400: {"liquid": True, "sell": [{"price": 100.0, "volume_remain": 99999, "location_id": JITA_STATION}], "buy": []}}}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}

import app as flaskapp

# Contract sync reaches ESI otherwise -- see
# test_support.block_contract_sync for why this is not optional.
test_support.block_contract_sync()

# --- Mock every ESI call get_or_refresh_character_data's trading/industry
# helpers make, plus get_token itself (no real OAuth in this test). ---
flaskapp.get_token = lambda character_id, allow_interactive=True: {"access_token": "fake"}
# 2026-10-02: _refresh_industry_data now also resolves each character's
# corporation_id from the PUBLIC /characters/{id}/ endpoint (corp-hangar
# support). Stubbed here like every other ESI call -- unstubbed it still
# PASSES, because the real call raises a RequestException that the sync
# catches and logs by design, but it pays a pointless network round-trip
# per character on every run of this file.
flaskapp.fetch_character_corporation_id = lambda char_id: None
flaskapp.sync_character_orders = lambda char_id, token: None
flaskapp.fetch_wallet_transactions = lambda char_id, token: []
flaskapp.fetch_wallet_journal = lambda char_id, token: []
flaskapp.fetch_item_names = lambda ids: []
flaskapp.fetch_character_skills = lambda char_id, token: {"skills": []}
flaskapp.fetch_character_blueprints = lambda char_id, token: []

include_completed_calls = []
def fake_fetch_industry_jobs(char_id, token, include_completed=False):
    include_completed_calls.append(include_completed)
    return [{
        "job_id": 555001, "activity_id": 1, "blueprint_type_id": 100,
        "blueprint_id": 9001, "product_type_id": 300, "runs": 5,
        "status": "delivered", "start_date": "2026-08-20T00:00:00Z",
        "end_date": "2026-08-20T01:00:00Z", "facility_id": JITA_STATION,
        "cost": 1000.0,
    }]
flaskapp.fetch_character_industry_jobs = fake_fetch_industry_jobs
flaskapp.fetch_character_assets = lambda char_id, token: []

run_matching_calls = []
real_run_matching = flaskapp.run_matching
def counting_run_matching():
    run_matching_calls.append(True)
    real_run_matching()
flaskapp.run_matching = counting_run_matching

print("=" * 70)
print("get_or_refresh_character_data -- full orchestration (single primary character)")
print("=" * 70)
flaskapp.set_default_hub("Jita")
noted = []
turned_out = sys.modules["turned_out"]
turned_out.note_batches = lambda hub: noted.append((hub, len(run_matching_calls)))
flaskapp.get_or_refresh_character_data(force_refresh=True)

assert include_completed_calls == [True], include_completed_calls
print("OK: industry jobs fetched with include_completed=True")

assert len(run_matching_calls) == 1, run_matching_calls
print("OK: run_matching() called exactly once for the whole refresh")
assert noted == [("Jita", 0)], "what to expect of a new job is noted, before the ledger is worked out"

conn = db.get_connection()
cur = conn.cursor()
cur.execute("SELECT job_id, blueprint_id FROM character_industry_jobs WHERE job_id = 555001")
row = cur.fetchone()
assert row == (555001, 9001), row
print("OK: character_industry_jobs stored blueprint_id correctly")

cur.execute("SELECT type_id, quantity, unit_price, is_buy FROM transactions WHERE transaction_id = -555001")
txn_row = cur.fetchone()
conn.close()
assert txn_row is not None, "synthetic transaction was never created during the refresh"
type_id, quantity, unit_price, is_buy = txn_row
assert type_id == 300 and quantity == 5 and is_buy == 1
# 50 parts at 100 and the job's 1,000. Until 2026-12-25 the order above was at
# no station, so the parts had no price, and this test passed at 200 each.
assert unit_price == 1200.0, unit_price
print(f"OK: synthetic manufactured-lot transaction created during refresh (unit_price={unit_price})")

import report
holdings, _ = report._get_reconciled_holdings_by_type()
assert 300 in holdings, "the manufactured lot never made it through matching by the time refresh finished"
print("OK: by the time _refresh_character_data returns, the manufactured lot is already reflected in Holdings")

print()
print("ALL CASES PASSED")
