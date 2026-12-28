"""
The second half of the 2026-10-03 audit: bad data written to disk, plus the
failure modes that could stop the app syncing at all.

1. COST BASIS WAS CONTAMINATED BY CORP STOCK (and by a display toggle).
   manufactured_lots.sync_manufactured_lots priced a delivered job's
   materials with no character_id, so "already have it" pooled across every
   synced character -- and once corp hangars arrived on 2026-10-02, across
   every corporation too. Corp material displaced market-priced quantity,
   so the job's unit_price came out understated, and that figure is written
   into a synthetic cost-basis transaction -> lots -> Holdings, capital
   tied up, breakeven, and realized profit on flips. Already-synced jobs
   are never re-priced, so each wrong number was permanent.

   The sharpest part: it made a STORED MONEY FIGURE depend on a display
   checkbox. The same job synced with corp inclusion on vs. off got a
   different cost basis forever. _resolve_material_efficiency in the same
   loop already refused to let the toggle touch a completed job's ME for
   exactly that reason; this was the hole left in that reasoning.

2. THE BACKGROUND REFRESH THREAD COULD DIE PERMANENTLY. character_data_
   watcher was a bare `while True: sleep(); refresh()`. Several sync steps
   catch only requests.exceptions.RequestException while also writing to
   SQLite, so an IntegrityError or OperationalError ("database is locked",
   a recurring failure here) walked straight out and killed the thread --
   until the app was restarted, with nothing in the UI to say refresh had
   stopped.

3. A DB ERROR IN THE CORP SYNC WAS MISREPORTED AS A 403, costing the
   blueprint step and making the caller retry every candidate character
   against the same wall.

4. A PUBLIC LOOKUP WAS GATED BEHIND A TOKEN. The corporation_id lookup
   needs no auth, but sat inside _refresh_industry_data, which only runs
   after get_token() succeeds -- so a character with a dead login never got
   a corp, and scoping Production to it hid a corp hangar it could reach.

5. FEE RATES HAD NO UPPER BOUND in the branch nearly every margin uses.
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
MAT_PER_RUN = 100
UNITS_PER_RUN = 1

conn = db.get_connection()
for tid, n in [(100, "Widget Blueprint"), (300, "Widget"), (400, "Widget Parts")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (tid, n))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, 'Jita IV - Moon 4', ?, 0)", (JITA, SYS))
now = time.time()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at, corporation_id) "
             "VALUES (1001, 'Pilot Alpha', 1, 1, ?, ?)", (now, CORP))
conn.execute("INSERT INTO corporations (corporation_id, name, ticker, fetched_at) VALUES (?, 'Test Corp', 'CID', ?)", (CORP, now))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) "
             "VALUES (100, 1, 300, ?, NULL)", (UNITS_PER_RUN,))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) "
             "VALUES (100, 1, 400, ?)", (MAT_PER_RUN,))
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, "
             "material_efficiency, time_efficiency, runs) VALUES (9001, 1001, 100, ?, -1, 0, 0, -1)", (JITA,))
# A delivered job. Pilot Alpha personally owns NO materials; the CORP hangar has plenty.
conn.execute("""INSERT INTO character_industry_jobs
    (job_id, character_id, activity_id, blueprint_type_id, blueprint_id, product_type_id, runs,
     status, start_date, end_date, facility_id, cost)
    VALUES (555001, 1001, 1, 100, 9001, 300, 1, 'delivered',
            '2026-10-01T00:00:00Z', '2026-10-01T01:00:00Z', ?, 1000.0)""", (JITA,))
conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, location_flag, "
             "location_type, quantity) VALUES (8001, ?, 400, ?, 'CorpSAG1', 'station', 500000)", (CORP, JITA))
conn.commit()
conn.close()

import station_trading as st
# Deliberately TIERED: the corp path prices at the single best ask, the market
# path walks tiers. That difference is what made the contamination measurable.
st.peek_full_hub_caches = lambda: {"Jita": {
    400: {"liquid": True, "sell": [
        {"price": 100.0, "location_id": JITA, "volume_remain": 10},
        {"price": 200.0, "location_id": JITA, "volume_remain": 999999}], "buy": []}}}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}

import industry_calculator as ic
import manufactured_lots
import report

# This fixture's adjusted prices (product 100, material 10) were chosen to
# make the corp contamination measurable, not to resemble the product's
# real worth -- the job costs 20,000 to build something "worth" 100. On
# 2026-11-02 manufactured_lots gained a sanity gate that refuses a cost
# basis more than MAX_COST_TO_ADJUSTED_RATIO times the product's adjusted
# price, and this fixture trips it at 200x. It is right to trip: in real
# data that ratio means a mispriced input. Switched off here so this test
# keeps asserting what it is about (corp stock must never reach a stored
# cost basis), and see test_absurd_cost_basis_guard.py for the gate's own
# cases.
ic.get_adjusted_prices = lambda force_refresh=False: {}

print("=" * 72)
print("1. A completed job's cost basis ignores corp stock, at any toggle setting")
print("=" * 72)

assert db.is_corp_assets_enabled(), "toggle defaults on -- that's the condition the bug needed"
summary = manufactured_lots.sync_manufactured_lots("Jita")
assert summary["created"] == 1, summary

conn = db.get_connection()
unit_price_corp_on = conn.execute(
    "SELECT unit_price FROM transactions WHERE transaction_id = -555001").fetchone()[0]
conn.close()

# 100 units of material: 10 at 100 ISK then 90 at 200 ISK = 19,000, plus the
# 1,000 ISK install, over 1 unit produced.
expected = (10 * 100.0 + 90 * 200.0 + 1000.0) / 1
assert abs(unit_price_corp_on - expected) < 1e-6, (
    f"the job's cost basis is {unit_price_corp_on:,.2f}, expected {expected:,.2f}. With corp stock leaking in, "
    f"the 100 units came out of the corp hangar 'free' at the single best ask instead of being walked across "
    f"real market tiers, understating this job's permanent cost basis -- and therefore overstating profit on "
    f"everything built from it."
)
print(f"OK: unit_price {unit_price_corp_on:,.2f} (materials walked across real tiers, corp stock ignored)")

# Same job, corp toggle OFF, must produce the IDENTICAL figure.
conn = db.get_connection()
conn.execute("DELETE FROM transactions WHERE transaction_id = -555001")
conn.commit(); conn.close()
db.set_corp_assets_enabled(False)
manufactured_lots.sync_manufactured_lots("Jita")
conn = db.get_connection()
unit_price_corp_off = conn.execute(
    "SELECT unit_price FROM transactions WHERE transaction_id = -555001").fetchone()[0]
conn.close()
assert abs(unit_price_corp_on - unit_price_corp_off) < 1e-9, (
    f"the same job got cost basis {unit_price_corp_on:,.2f} with corp inclusion on and "
    f"{unit_price_corp_off:,.2f} with it off. A display checkbox must never change a money figure already "
    f"written to disk -- flipping it would silently rewrite the profit on trades that already happened."
)
print(f"OK: identical with the toggle off ({unit_price_corp_off:,.2f}) -- stored money is toggle-independent")
db.set_corp_assets_enabled(True)

# And the explicit override is what guarantees it, not the toggle's value.
conn = db.get_connection(); cur = conn.cursor()
assert report._corp_ids_in_scope(cur, 1001) == [CORP]
assert report._corp_ids_in_scope(cur, 1001, include_corp=False) == [], (
    "include_corp=False must be absolute, independent of the user's toggle"
)
conn.close()
print("OK: include_corp=False overrides the toggle outright")

print("=" * 72)
print("2. The background watcher survives an exception instead of dying")
print("=" * 72)

import app as flaskapp
import app_routes.character_data as cd

calls = []
def exploding_refresh(*a, **k):
    calls.append(1)
    # Not a RequestException -- the class that was escaping every guard.
    raise sqlite3_error()
def sqlite3_error():
    import sqlite3
    return sqlite3.OperationalError("database is locked")

flaskapp.get_or_refresh_character_data = exploding_refresh
cd.top_up_sales_figures = lambda: None      # asks EVE, after each tick
flaskapp._CHARACTER_DATA_CACHE_TTL_SECONDS = 0.01

import threading
t = threading.Thread(target=cd.character_data_watcher, daemon=True)
t.start()
time.sleep(0.3)
assert len(calls) >= 3, (
    f"the watcher stopped after {len(calls)} tick(s). An unguarded `while True: sleep(); refresh()` dies on the "
    "FIRST exception and never runs again until the app is restarted -- with nothing in the UI to say that "
    "background refresh has stopped and the data is going stale."
)
assert t.is_alive(), "the watcher thread died"
print(f"OK: survived {len(calls)} consecutive failures and is still running")

print("=" * 72)
print("3. A DB error in the corp sync doesn't masquerade as a 403")
print("=" * 72)

import sqlite3
blueprints_called = []
flaskapp.fetch_item_names = lambda ids: []
flaskapp.store_items = lambda names: None
flaskapp.fetch_corporation_info = lambda cid: {"name": "Test Corp", "ticker": "CID"}
# Default stub for the jobs endpoint so the unexercised path doesn't call
# CCP for real (2026-10-30 audit). The section further down that replaces
# this with a failing fetch, on purpose, still does so.
flaskapp.fetch_corporation_industry_jobs = lambda cid, token, **kwargs: []
def db_error_assets(corp_id, token):
    raise sqlite3.IntegrityError("FOREIGN KEY constraint failed")
def ok_blueprints(corp_id, token):
    blueprints_called.append(corp_id)
    return []
flaskapp.fetch_corporation_assets = db_error_assets
flaskapp.fetch_corporation_blueprints = ok_blueprints

result = flaskapp._refresh_corporation_data(CORP, {"access_token": "fake"})
assert blueprints_called == [CORP], (
    "a sqlite error in the ASSETS step stopped the BLUEPRINTS step from running at all. Both steps caught only "
    "requests.exceptions.RequestException while each also performs a DB write, so the error escaped the whole "
    "function -- breaking its own docstring promise that one step's failure doesn't cost the other."
)
# The return value answers "does this character have the Director role?",
# not "did everything work" -- and the blueprint call succeeding proves the
# role, so True is correct here. Retrying the assets step via a different
# character would hit the identical DB error.
assert "blueprints" in result and "assets" not in result, (
    f"returned {result!r}: the blueprint call succeeded and the asset call failed, so exactly 'blueprints' "
    f"should be reported satisfied. Per-endpoint since 2026-10-04 -- the roles differ, so one working call "
    f"no longer proves the others will."
)
print(f"OK: blueprints still synced; satisfied set reported as {sorted(result)}")

# But when BOTH steps fail, the caller MUST be told so it tries the next
# candidate -- that's what makes a non-Director primary fall through.
flaskapp.fetch_corporation_blueprints = db_error_assets
flaskapp.fetch_corporation_industry_jobs = db_error_assets
assert flaskapp._refresh_corporation_data(CORP, {"access_token": "fake"}) == set(), (
    "every authenticated call failed and it still reported something satisfied, so the candidate loop would "
    "stop here and never try the character that actually holds the role"
)
print("OK: all steps failing reports an empty set, so candidate fallback still works")

print("=" * 72)
print("4. The public corporation lookup runs without a token")
print("=" * 72)

conn = db.get_connection()
conn.execute("UPDATE characters SET corporation_id = NULL WHERE character_id = 1001")
conn.commit(); conn.close()
assert db.get_character(1001)["corporation_id"] is None

flaskapp.fetch_character_corporation_id = lambda char_id: CORP
# No token argument anywhere in this call path -- that's the point.
flaskapp._refresh_character_corporation(1001)
assert db.get_character(1001)["corporation_id"] == CORP, (
    "the corporation lookup didn't resolve. It's a PUBLIC endpoint needing no token, scope or role, but it used "
    "to live inside _refresh_industry_data, which only runs after get_token() succeeds -- so a character with an "
    "expired login never got a corporation_id, and scoping Production to that character hid a corp hangar it "
    "could actually reach."
)
print("OK: corporation_id resolved with no token involved")

# A raising lookup must not propagate either.
flaskapp.fetch_character_corporation_id = lambda char_id: (_ for _ in ()).throw(
    requests.exceptions.ConnectionError("no network"))
flaskapp._refresh_character_corporation(1001)
print("OK: a failing lookup is caught, not propagated")

print("=" * 72)
print("5. Fee rates are clamped at the top, in the branch margins actually use")
print("=" * 72)

import arbitrage_calculator as ac
conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (16622, 'Accounting')")
conn.execute("INSERT INTO items (type_id, name) VALUES (3446, 'Broker Relations')")
conn.execute("INSERT INTO character_skills (character_id, skill_type_id, trained_skill_level, skillpoints_in_skill, active_skill_level) "
             "VALUES (1001, 16622, 4, 100000, 4)")
conn.execute("INSERT INTO character_skills (character_id, skill_type_id, trained_skill_level, skillpoints_in_skill, active_skill_level) "
             "VALUES (1001, 3446, 4, 100000, 4)")
conn.commit(); conn.close()

# 150 instead of 1.50 -- accepted by the settings validator (finite, >= 0).
ac.set_default_sales_tax_rate(1.5)
tax, broker, source = ac.get_effective_fee_components()
assert tax <= ac.MAX_SALES_TAX_RATE, (
    f"a mistyped base rate produced a {tax * 100:.1f}% sales tax. The 0.15 cap existed but was only applied to "
    f"the journal-history branch, not the skills branch that nearly every margin goes through -- so every "
    f"Production margin became a fabricated loss."
)
assert broker <= ac.MAX_BROKER_FEE_RATE, broker
print(f"OK: clamped to {tax * 100:.2f}% tax / {broker * 100:.2f}% broker (source '{source}')")

combined, c_tax, c_broker, c_source = ic.get_sell_fee_rate()
assert combined <= ac.MAX_SALES_TAX_RATE + ac.MAX_BROKER_FEE_RATE, combined
assert ic.apply_sell_fees(1_000_000, combined) > 0
print(f"OK: get_sell_fee_rate caps out at {combined * 100:.2f}% combined, not 85.8%")

print()
print("ALL CASES PASSED")
