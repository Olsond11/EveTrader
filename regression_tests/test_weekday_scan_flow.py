import sys, types, tempfile, time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA_REGION = 10000002
JITA_STATION = 60003760
JITA_SYSTEM = 30000142

conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (100, 'Tritanium')")
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, ?, 0)",
             (JITA_STATION, "Jita IV - Moon 4 - Caldari Navy Assembly Plant", JITA_SYSTEM))
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
             "VALUES (1, '2026-08-31T10:00:00Z', 100, 100, 5.0, 1, ?)", (JITA_STATION,))
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
             "VALUES (2, '2026-09-02T10:00:00Z', 100, 50, 10.0, 0, ?)", (JITA_STATION,))
now = time.time()
conn.execute("""
    INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume)
    VALUES (?, 100, '2026-08-31', 4.5, 5.0, 4.0, 10, 1000)
""", (JITA_REGION,))
conn.execute("""
    INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume)
    VALUES (?, 100, '2026-09-02', 6.5, 7.0, 6.0, 9, 950)
""", (JITA_REGION,))
conn.execute("INSERT INTO market_history_sync (region_id, type_id, fetched_at) VALUES (?, 100, ?)", (JITA_REGION, now))
conn.commit()
conn.close()

# ESI calls should never be needed here (market_history_sync above is
# fresh) -- fail fast rather than hang on real network if something does
# try, same defensive stub test_movers_scan_flow.py uses.
import requests
def fake_post(*a, **k):
    raise requests.exceptions.ConnectionError("simulated: no network in test sandbox")
def fake_get(*a, **k):
    raise requests.exceptions.ConnectionError("simulated: no network in test sandbox")
requests.post = fake_post
requests.get = fake_get

import app as flaskapp
client = flaskapp.app.test_client()

# --- 1. GET view=weekday before any scan: renders the tab, empty state, no crash ---
resp = client.get("/trends?view=weekday&hub=Jita")
assert resp.status_code == 200, resp.status_code
html = resp.get_data(as_text=True)
assert "Best days to buy" in html
assert "No scan has been run yet" in html
assert 'id="weekday-scan-btn"' in html
print("OK: GET /trends?view=weekday renders the tab with an empty-state prompt before any scan")

# --- 2. Kick off a scan via the route, poll status like the page's own JS does ---
resp2 = client.post("/trends/weekday/scan", data={"hub": "Jita", "limit": "10", "market_days": "365"})
assert resp2.status_code == 200, resp2.status_code
started = resp2.get_json()
assert started["started"] is True, started

deadline = time.time() + 30
status = None
while time.time() < deadline:
    status = client.get("/trends/weekday/status").get_json()
    if status["status"] in ("done", "error"):
        break
    time.sleep(0.3)
else:
    raise AssertionError("BUG: weekday scan never left 'running' within 30s -- Scan button would stay disabled forever")

assert status["status"] == "done", status
print(f"OK: weekday scan reaches 'done' (message: {status['message']!r})")

# --- 3. GET view=weekday again: now shows the populated results ---
resp3 = client.get("/trends?view=weekday&hub=Jita")
assert resp3.status_code == 200
html3 = resp3.get_data(as_text=True)
assert "Tritanium" in html3
assert "Monday" in html3 and "Wednesday" in html3
assert "No scan has been run yet" not in html3
print("OK: GET /trends?view=weekday after a completed scan renders the per-item weekday breakdown")

# --- 4. A second scan can be started right after the first finishes ---
resp4 = client.post("/trends/weekday/scan", data={"hub": "Jita"})
assert resp4.get_json()["started"] is True
print("OK: a second scan can be started immediately once the first reaches a terminal state")

print()
print("ALL WEEKDAY SCAN FLOW CASES PASSED")
