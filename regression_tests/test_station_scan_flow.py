"""
Route-level flow test for the Station Trading scan (start_station_scan /
STATION_SCAN_LOCK / STATION_SCAN_STATUS / STATION_SCAN_RESULTS in app.py) --
written 2026-09-05 ahead of folding this block into a shared BackgroundJob
helper (see MOVERS_SCAN/WEEKDAY_SCAN, which already have this kind of
coverage). This pins down today's behavior through the real Flask routes
first, so a mistake made while migrating this block onto the new helper
shows up as a failing test rather than something only noticed by hand later.

Same reasoning as test_weekday_scan_flow.py for hitting the actual routes
(not calling start_station_scan() directly): the page-render path
(results is none vs. populated) and the JSON status/scan endpoints are
exactly what the browser's own JS depends on, so this exercises the same
surface a real page load and Scan click would.
"""
import os, subprocess, sys, types, tempfile, time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

# Station Trading's scan pays for a real order-book fetch across all 5 hubs
# (station_trading.get_or_build_full_hub_caches -> market_universe.
# build_all_hub_caches) the first time it's called -- fail fast on any
# outbound call instead of hanging on real network in this sandbox, same
# defensive stub test_movers_scan_flow.py / test_weekday_scan_flow.py use.
# That's expected to drive this scan to 'error' (never 'done') here, which
# is fine -- this test is about the state machine never getting stuck, not
# about real ESI connectivity, exactly like test_movers_scan_flow.py.
import requests
def fake_post(*a, **k):
    raise requests.exceptions.ConnectionError("simulated: no network in test sandbox")
def fake_get(*a, **k):
    raise requests.exceptions.ConnectionError("simulated: no network in test sandbox")
requests.post = fake_post
requests.get = fake_get

import app as flaskapp
client = flaskapp.app.test_client()

# --- 1. GET /station-trading before any scan: renders the empty state, no crash ---
resp = client.get("/station-trading")
assert resp.status_code == 200, resp.status_code
html = resp.get_data(as_text=True)
assert "Station Trading" in html
assert "Pick a station and run the scan" in html
assert 'id="station-scan-form"' in html
print("OK: GET /station-trading renders the empty state before any scan")

# --- 2. Kick off a scan via the route, poll status like the page's own JS does ---
resp2 = client.post("/station-trading/scan", data={
    "hub_name": "Jita", "isk_budget": "100000000", "min_margin_pct": "5",
    "min_daily_orders": "1", "max_jumps": "3", "max_units_days_of_volume": "2",
})
assert resp2.status_code == 200, resp2.status_code
started = resp2.get_json()
assert started["started"] is True, started

deadline = time.time() + 30
status = None
while time.time() < deadline:
    status = client.get("/station-trading/status").get_json()
    if status["status"] in ("done", "error"):
        break
    time.sleep(0.3)
else:
    raise AssertionError("BUG: station scan never left 'running' within 30s -- Scan button would stay disabled forever")

assert status["status"] in ("done", "error"), status
print(f"OK: station scan reaches a terminal state (message: {status['message']!r})")

# --- 3. GET /station-trading again: still renders cleanly (no results, since the
# faked network means this scan could only have ended in 'error') ---
resp3 = client.get("/station-trading")
assert resp3.status_code == 200
html3 = resp3.get_data(as_text=True)
assert "Station Trading" in html3
print("OK: GET /station-trading still renders after a completed/failed scan")

# --- 4. A second scan can be started right after the first finishes ---
resp4 = client.post("/station-trading/scan", data={"hub_name": "Jita"})
assert resp4.get_json()["started"] is True
print("OK: a second scan can be started immediately once the first reaches a terminal state")

# --- 5. That second scan is still running as this file ends. It used to print
# its error while Python was closing down, which kills the process (2026-12-28).
# test_support waits for one now, whichever test left it.
ends_early = """
import test_support, threading, time
def worker():
    time.sleep(0.5)
    print("got to the end", flush=True)
threading.Thread(target=worker, daemon=True).start()
"""
left = subprocess.run([sys.executable, "-c", ends_early], cwd=os.path.dirname(os.path.abspath(__file__)),
                      capture_output=True, text=True)
assert left.returncode == 0 and "got to the end" in left.stdout, (left.returncode, left.stdout, left.stderr)
print("OK: and a test that ends first waits for it")

print()
print("ALL STATION SCAN FLOW CASES PASSED")
