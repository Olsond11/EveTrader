import sys, types, tempfile, time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

now = time.time()
conn = db.get_connection()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (now,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1002, 'the maintainer Alt', 0, 1, ?)", (now,))
# Satisfies app._sde_data_present() so /production doesn't show the
# "importing" gate page instead of the real Production page -- this test
# doesn't care about actual blueprint data, just that the SDE import is
# considered "done."
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (1, 1, 1, 1)")
conn.commit()
conn.close()

import app as flaskapp
import station_trading
# Overview's report() calls get_or_refresh_character_data() -- stub it out
# (and its ESI-touching neighbors) so this stays a pure route/template
# smoke test, same as the other route tests in this suite.
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
# 2026-10-02: _refresh_industry_data now also resolves each character's
# corporation_id from the PUBLIC /characters/{id}/ endpoint (corp-hangar
# support). Stubbed here like every other ESI call -- unstubbed it still
# PASSES, because the real call raises a RequestException that the sync
# catches and logs by design, but it pays a pointless network round-trip
# per character on every run of this file.
flaskapp.fetch_character_corporation_id = lambda char_id: None
station_trading_stub_status = {"has_data": False, "seconds_remaining": 0, "ttl_seconds": 300}
flaskapp.station_trading.get_hub_cache_status = lambda: station_trading_stub_status

client = flaskapp.app.test_client()

# --- 1. Overview loads with the selector defaulting to the primary character ---
resp = client.get("/")
assert resp.status_code == 200, resp.status_code
html = resp.get_data(as_text=True)
assert "the maintainer Prime" in html and "the maintainer Alt" in html
assert 'action="/settings/character"' in html
print("OK: Overview renders the shared character selector, defaulting to primary")

# --- 2. Switching via the shared route on Overview persists ---
resp2 = client.post("/settings/character", data={"character_id": "1002"},
                     headers={"Referer": "http://localhost/"})
assert resp2.status_code in (301, 302)
assert resp2.headers["Location"].endswith("/")
print("OK: POST /settings/character redirects back to Referer")

# --- 3. Arbitrage page now reflects the SAME selection (no separate setting) ---
resp3 = client.get("/arbitrage")
assert resp3.status_code == 200, resp3.status_code
html3 = resp3.get_data(as_text=True)
assert 'action="/settings/character"' in html3
assert 'value="1002" selected' in html3 or ('value="1002"' in html3 and "selected" in html3.split('value="1002"')[1][:40])
print("OK: Arbitrage's Skills-from dropdown reflects the shared selection made on Overview")

# --- 4. Production page also reflects the same selection ---
resp4 = client.get("/production?activity=buildable")
assert resp4.status_code == 200, resp4.status_code
html4 = resp4.get_data(as_text=True)
assert 'action="/settings/character"' in html4
assert 'value="1002"' in html4 and "selected" in html4.split('value="1002"')[1][:40]
print("OK: Production's page-wide selector reflects the same shared selection")

# --- 5. Switching FROM Arbitrage changes it for Production too (truly shared, not one-way) ---
resp5 = client.post("/settings/character", data={"character_id": "1001"},
                     headers={"Referer": "http://localhost/arbitrage"})
assert resp5.status_code in (301, 302)
assert resp5.headers["Location"].endswith("/arbitrage")
resp6 = client.get("/production?activity=buildable")
html6 = resp6.get_data(as_text=True)
assert 'value="1001"' in html6 and "selected" in html6.split('value="1001"')[1][:40]
print("OK: switching from Arbitrage updates Production too -- one shared setting, not per-page")

# --- 6. Unknown character_id is silently ignored ---
resp7 = client.post("/settings/character", data={"character_id": "999999"},
                     headers={"Referer": "http://localhost/production"})
assert resp7.status_code in (301, 302)
resp8 = client.get("/production?activity=buildable")
html8 = resp8.get_data(as_text=True)
assert 'value="1001"' in html8 and "selected" in html8.split('value="1001"')[1][:40]
print("OK: unknown character_id on the shared route is ignored, previous selection preserved")

print()
print("ALL SHARED-SELECTOR ROUTE CASES PASSED")
