"""
the maintainer, 2026-08-31 -- PACKAGING_PLAN.md item 4: automatic first-run SDE
import with a progress indicator. Exercises app.py's new
_sde_data_present / start_sde_import_if_needed / SDE_IMPORT_STATUS /
GET /sde_import/status / POST /sde_import/retry, and the /production
route's gate, WITHOUT ever making a real network call -- sde_import's own
_fetch_all_blueprints is monkeypatched to a fast fake.
"""
import sys
import types
import os
import time
import tempfile
import threading

# --- stub external deps not installed in this sandbox ---
oauth_mod = types.ModuleType("requests_oauthlib")
class FakeOAuth2Session:
    def __init__(self, *a, **k):
        pass
oauth_mod.OAuth2Session = FakeOAuth2Session
sys.modules["requests_oauthlib"] = oauth_mod

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name

import app as app_module
import sde_import

client = app_module.app.test_client()

# --- Case 1: fresh DB, nothing imported yet -- GET /production must show
# the importing page, not the real one, and must have kicked off an
# import. ---
assert not app_module._sde_data_present(), "scratch DB should start with no SDE data"

resp = client.get("/production")
assert resp.status_code == 200
body = resp.get_data(as_text=True)
assert "Setting up blueprint data" in body, "expected the importing page, got something else"
assert "production-tabs" not in body, "must NOT have fallen through to the real production page"
print("OK: /production shows the importing page when SDE data is missing")

# The GET above should have started an import (via start_sde_import_if_needed
# inside the route) -- give the background thread's fast fake fetch (below)
# a moment. But since we haven't patched _fetch_all_blueprints yet, this run
# will fail fast against fake aiohttp -- that's fine, it just needs to reach
# 'error' status without crashing the test process. Wait briefly then check.
deadline = time.time() + 5
while time.time() < deadline:
    with app_module.SDE_IMPORT_LOCK:
        status = app_module.SDE_IMPORT_STATUS["status"]
    if status in ("done", "error"):
        break
    time.sleep(0.05)
with app_module.SDE_IMPORT_LOCK:
    status_snapshot = dict(app_module.SDE_IMPORT_STATUS)
assert status_snapshot["status"] == "error", f"expected the unpatched fake aiohttp to fail fast, got {status_snapshot}"
print(f"OK: unpatched network path fails safely into 'error' status ({status_snapshot['message'][:60]}...)")

# --- Case 2: patch _fetch_all_blueprints to a fast, deterministic fake
# that still exercises on_progress, then retry via the real endpoint. ---
FAKE_BLUEPRINT_COUNT = 7

async def fake_fetch_all_blueprints(max_workers=15, on_progress=None, only=None):
    results = []
    for i in range(FAKE_BLUEPRINT_COUNT):
        bp_id = 10000 + i
        results.append((bp_id, {
            "activities": {
                "manufacturing": {
                    "time": 100,
                    "materials": {"34": {"type_id": 34, "quantity": 10}},
                    "products": {str(bp_id + 1): {"type_id": bp_id + 1, "quantity": 1}},
                    "required_skills": {},
                }
            }
        }))
        if on_progress and (i + 1) % 3 == 0:
            on_progress(i + 1, FAKE_BLUEPRINT_COUNT)
    return results

sde_import._fetch_all_blueprints = fake_fetch_all_blueprints
ore_fetches = []


async def fake_fetch_all_ores(max_workers=15, on_progress=None):
    ore_fetches.append(1)
    return [(1230, {"name": {"en": "Veldspar"}, "portion_size": 100, "volume": 0.1, "dogma_attributes": {},
                    "type_materials": {"34": {"material_type_id": 34, "quantity": 400}}})]

sde_import._fetch_all_ores = fake_fetch_all_ores
# Name backfill makes a real ESI call too (fetch_item_names) -- stub it out
# so this test stays fully offline; best-effort per _backfill_item_names's
# own try/except, so a stub raising is a fine, realistic stand-in for "ESI
# unreachable."
sde_import.store_items = lambda *a, **k: None
def _raise(*a, **k):
    raise RuntimeError("no network in this test")
sde_import.fetch_item_names = _raise

resp = client.post("/sde_import/retry")
assert resp.status_code == 200

deadline = time.time() + 10
while time.time() < deadline:
    with app_module.SDE_IMPORT_LOCK:
        status = app_module.SDE_IMPORT_STATUS["status"]
    if status in ("done", "error"):
        break
    time.sleep(0.05)
with app_module.SDE_IMPORT_LOCK:
    status_snapshot = dict(app_module.SDE_IMPORT_STATUS)

assert status_snapshot["status"] == "done", f"expected retry with the fake fetch to succeed, got {status_snapshot}"
assert status_snapshot["percent"] == 100
print("OK: /sde_import/retry with a working fetch reaches 'done' at 100%")

assert app_module._sde_data_present(), "sde_blueprint_materials should now have real rows"
conn = db.get_connection()
cur = conn.cursor()
cur.execute("SELECT COUNT(*) FROM sde_blueprint_materials")
material_count = cur.fetchone()[0]
cur.execute("SELECT COUNT(*) FROM sde_blueprint_products")
product_count = cur.fetchone()[0]
conn.close()
assert material_count == FAKE_BLUEPRINT_COUNT, f"expected {FAKE_BLUEPRINT_COUNT} material rows, got {material_count}"
assert product_count == FAKE_BLUEPRINT_COUNT, f"expected {FAKE_BLUEPRINT_COUNT} product rows, got {product_count}"
print(f"OK: all {FAKE_BLUEPRINT_COUNT} fake blueprints' materials/products actually landed in the DB")

# --- Case 3: GET /production now falls through to the real page. ---
resp = client.get("/production", follow_redirects=True)
body = resp.get_data(as_text=True)
assert "Setting up blueprint data" not in body, "should no longer show the importing page"
assert "production-tabs" in body, "expected the real production page now"
print("OK: /production renders the real page once SDE data is present")

# --- Case 4: start_sde_import_if_needed() is a safe no-op once data is
# present (must not spawn another thread / reset status). ---
started_targets = []
orig_thread_init = threading.Thread.__init__
def fake_init(self, *a, target=None, **k):
    if target is not None:
        started_targets.append(getattr(target, "__name__", str(target)))
    orig_thread_init(self, *a, target=target, **k)
threading.Thread.__init__ = fake_init
app_module.start_sde_import_if_needed()
threading.Thread.__init__ = orig_thread_init
assert started_targets == [], f"expected no new thread once data is present, got {started_targets}"
print("OK: start_sde_import_if_needed() no-ops once SDE data is already present")

# --- Case 5: GET /sde_import/status returns valid JSON matching the last
# known state. ---
resp = client.get("/sde_import/status")
assert resp.status_code == 200
data = resp.get_json()
assert data["status"] == "done"
assert data["percent"] == 100
print("OK: GET /sde_import/status returns the current status as JSON")

# --- Case 6 (2026-12-22): the ores come too, and both can be fetched again
# from the Settings page. Each needed a Python command before. ---


def ores():
    conn = db.get_connection()
    try:
        return conn.execute("SELECT COUNT(*) FROM sde_ores").fetchone()[0]
    finally:
        conn.close()


def wait_for(what, said):
    deadline = time.time() + 10
    while not what():
        assert time.time() < deadline, said
        time.sleep(0.02)

wait_for(lambda: ores() == 1, "the ore table never arrived")
app_module.start_ore_import_if_needed()
time.sleep(0.1)
assert len(ore_fetches) == 1, "it is there already"
conn = db.get_connection()
conn.execute("DELETE FROM sde_ores")
conn.commit()
conn.close()
app_module.start_ore_import_if_needed()
wait_for(lambda: ores() == 1, "a database with blueprints and no ores has to get them at startup")
print("OK: the ore table is fetched without being asked for")

FAKE_BLUEPRINT_COUNT += 1
assert client.post("/sde_import/update").get_json()["status"] == "running"
wait_for(lambda: len(ore_fetches) == 3, "the update has to bring the ores")
assert client.get("/sde_import/status").get_json()["status"] == "done"
conn = db.get_connection()
assert conn.execute("SELECT COUNT(*) FROM sde_blueprint_materials").fetchone()[0] == FAKE_BLUEPRINT_COUNT, (
    "Update has to fetch again although there is data already")
conn.close()
page = client.get("/settings").get_data(as_text=True)
assert "Update game data" in page and time.strftime("%B %Y") in page, "and Settings says when that was"
print("OK: Update game data fetches both again")

sde_import._fetch_all_blueprints = _raise
client.post("/sde_import/update")
wait_for(lambda: client.get("/sde_import/status").get_json()["status"] == "error", "a failure has to show")
assert app_module._sde_data_present(), "and must leave what was there"
print("OK: one that fails leaves the old data alone")

print("ALL CASES PASSED")
