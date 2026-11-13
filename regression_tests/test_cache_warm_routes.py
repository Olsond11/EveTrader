"""
Route-level flow test for the two cache-warm background jobs in app.py --
start_opportunities_cache_warm/OPPORTUNITIES_WARM_LOCK/_STATUS (Production
Opportunities tab) and start_trends_item_cache_warm/TRENDS_WARM_LOCK/_STATUS
(Trends item search catalog) -- written 2026-09-05 ahead of folding both
onto the same shared BackgroundJob helper as MOVERS_SCAN/WEEKDAY_SCAN.

Neither of these had a regression test before this file (unlike the scans
above) -- this is the "write the missing tests first" step the maintainer asked for
before touching either of them, so a mistake in the migration shows up here
first. Both warm jobs share the exact {status, message, updated_at} shape
with no separate results object (the "warm" IS the whole point -- nothing
to render afterward beyond the message), so this only needs to check the
scan/status endpoints reach a terminal state and can be restarted, not any
page render.
"""
import sys, types, tempfile, time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

# Both warm jobs pay for a real network fetch on a cold cache
# (station_trading.get_or_build_full_hub_caches / market_browser.
# warm_full_item_cache) -- fail fast instead of hanging on real network in
# this sandbox, same defensive stub the scan-flow tests use. Expected to
# drive both to 'error' here; this test is about the state machine never
# getting stuck, not real ESI/SDE connectivity.
import requests
def fake_post(*a, **k):
    raise requests.exceptions.ConnectionError("simulated: no network in test sandbox")
def fake_get(*a, **k):
    raise requests.exceptions.ConnectionError("simulated: no network in test sandbox")
requests.post = fake_post
requests.get = fake_get

import app as flaskapp
client = flaskapp.app.test_client()


def _run_warm_flow(label, scan_path, status_path):
    resp = client.post(scan_path)
    assert resp.status_code == 200, (label, resp.status_code)
    started = resp.get_json()
    assert started["started"] is True, (label, started)

    deadline = time.time() + 30
    status = None
    while time.time() < deadline:
        status = client.get(status_path).get_json()
        if status["status"] in ("done", "error"):
            break
        time.sleep(0.3)
    else:
        raise AssertionError(
            f"BUG: {label} never left 'running' within 30s -- its button would stay disabled forever"
        )
    assert status["status"] in ("done", "error"), (label, status)
    print(f"OK: {label} reaches a terminal state (message: {status['message']!r})")

    resp2 = client.post(scan_path)
    assert resp2.get_json()["started"] is True, label
    print(f"OK: a second {label} can be started immediately once the first reaches a terminal state")


# --- 1. Production Opportunities tab's "warm cache now" action ---
_run_warm_flow(
    "opportunities cache warm",
    "/production/opportunities/warm_cache",
    "/production/opportunities/warm_status",
)

# --- 2. Trends item search catalog warm ---
_run_warm_flow(
    "trends item catalog warm",
    "/trends/warm_cache",
    "/trends/warm_status",
)

print()
print("ALL CACHE WARM ROUTE CASES PASSED")
