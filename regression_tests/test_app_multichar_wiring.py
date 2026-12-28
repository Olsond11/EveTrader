"""
Integration smoke test for the app.py multi-character wiring (Phase 1+2):
- app.py imports cleanly and registers all expected routes, including the
  new /characters ones.
- get_or_refresh_character_data() correctly threads character_id through
  to store_character_* (via monkeypatched fetch_* functions), refreshes
  trading data ONLY for the primary character, and industry data for
  every active character.
- The Characters admin routes (add/set_primary/set_active) work against a
  real (scratch) DB via Flask's test client.
"""
import sys, types, tempfile, time
from pathlib import Path

# ---- fake third-party modules (same pattern as the other test scripts) ----

import test_support
test_support.install_stubs()

# auth.py decodes the JWT ESI hands back to read the character_id out of
# it -- fake just enough of the `jwt` package to satisfy that import and
# call, matching whatever access_token this test's own fakes hand in.
jwt_mod = types.ModuleType("jwt")
def _fake_decode(access_token, options=None):
    return {"sub": f"CHARACTER:EVE:{access_token}"}
jwt_mod.decode = _fake_decode
sys.modules["jwt"] = jwt_mod

# ---- point db at a scratch file BEFORE importing app ----
import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name

tmp_dir = Path(tempfile.mkdtemp())
import auth
auth.TOKENS_DIR = tmp_dir / "tokens"
auth.LEGACY_TOKEN_PATH = tmp_dir / "token.json"

import app as app_module

# Contract sync reaches ESI otherwise -- see
# test_support.block_contract_sync for why this is not optional.
test_support.block_contract_sync()

print("=" * 70)
print("app.py imported cleanly; checking route registration")
print("=" * 70)
rules = {r.rule for r in app_module.app.url_map.iter_rules()}
for expected in ["/characters", "/characters/add", "/characters/<int:character_id>/set_primary",
                  "/characters/<int:character_id>/set_active"]:
    assert expected in rules, f"missing route: {expected}"
print("OK: all Characters routes registered")

print("=" * 70)
print("Register two characters (1001 primary, 1002 secondary) directly via db")
print("=" * 70)
db.register_character(1001, "the maintainer Prime", is_primary=True)
db.register_character(1002, "the maintainer Alt", is_primary=False)
assert db.get_primary_character_id() == 1001
print("OK")

# ---- monkeypatch every ESI-calling function _refresh_trading_data /
# _refresh_industry_data touch, so this test never makes a real network
# call, and to record exactly which character_id each was called with ----
calls = []

def fake_sync_character_orders(char_id, token):
    calls.append(("orders", char_id))

def fake_fetch_wallet_transactions(char_id, token):
    calls.append(("wallet_tx", char_id))
    return []

def fake_fetch_wallet_journal(char_id, token):
    calls.append(("journal", char_id))
    return []

def fake_fetch_item_names(type_ids):
    return {}

def fake_store_items(names_data):
    pass

def fake_store_transactions(transactions):
    pass

def fake_store_journal_entries(journal):
    pass

def fake_fetch_character_skills(char_id, token):
    calls.append(("skills", char_id))
    return {"skills": []}

def fake_store_character_skills(char_id, skills_data):
    calls.append(("store_skills", char_id))

def fake_fetch_character_blueprints(char_id, token):
    calls.append(("blueprints", char_id))
    return []

def fake_store_character_blueprints(char_id, blueprints_data):
    calls.append(("store_blueprints", char_id))

def fake_fetch_character_industry_jobs(char_id, token, include_completed=False):
    calls.append(("industry_jobs", char_id))
    return []

def fake_store_character_industry_jobs(char_id, jobs_data):
    calls.append(("store_industry_jobs", char_id))

def fake_fetch_character_assets(char_id, token):
    calls.append(("assets", char_id))
    return []

def fake_store_character_assets(char_id, assets_data):
    calls.append(("store_assets", char_id))

def fake_run_matching():
    calls.append(("run_matching", None))

def fake_sync_manufactured_lots(hub_name):
    calls.append(("manufactured_lots", None))
    return {"created": 0}

def fake_get_token(character_id, allow_interactive=True):
    return {"access_token": str(character_id)}

app_module.sync_character_orders = fake_sync_character_orders
# 2026-10-02: _refresh_industry_data now also resolves each character's
# corporation_id from the PUBLIC /characters/{id}/ endpoint (corp-hangar
# support). Stubbed like every other ESI call here -- unstubbed it still
# PASSES, because the real call raises a RequestException the sync catches
# and logs by design, but it pays a pointless network round-trip per
# character on every run of this file.
app_module.fetch_character_corporation_id = lambda char_id: None
app_module.fetch_wallet_transactions = fake_fetch_wallet_transactions
app_module.fetch_wallet_journal = fake_fetch_wallet_journal
app_module.fetch_item_names = fake_fetch_item_names
app_module.store_items = fake_store_items
app_module.store_transactions = fake_store_transactions
app_module.store_journal_entries = fake_store_journal_entries
app_module.fetch_character_skills = fake_fetch_character_skills
app_module.store_character_skills = fake_store_character_skills
app_module.fetch_character_blueprints = fake_fetch_character_blueprints
app_module.store_character_blueprints = fake_store_character_blueprints
app_module.fetch_character_industry_jobs = fake_fetch_character_industry_jobs
app_module.store_character_industry_jobs = fake_store_character_industry_jobs
app_module.fetch_character_assets = fake_fetch_character_assets
app_module.store_character_assets = fake_store_character_assets
app_module.run_matching = fake_run_matching
app_module.manufactured_lots.sync_manufactured_lots = fake_sync_manufactured_lots
app_module.get_token = fake_get_token

print("=" * 70)
print("get_or_refresh_character_data(force_refresh=True): trading only for primary, industry for both")
print("=" * 70)
app_module.get_or_refresh_character_data(force_refresh=True)

trading_char_ids = {c for name, c in calls if name in ("orders", "wallet_tx", "journal")}
industry_char_ids = {c for name, c in calls if name in ("store_skills", "store_blueprints", "store_industry_jobs", "store_assets")}
assert trading_char_ids == {1001}, f"trading should ONLY touch primary (1001), got {trading_char_ids}"
assert industry_char_ids == {1001, 1002}, f"industry should touch BOTH characters, got {industry_char_ids}"
assert ("run_matching", None) in calls
assert ("manufactured_lots", None) in calls
# manufactured_lots/run_matching must run AFTER both characters' industry
# sync, not interleaved -- find last industry-store call's index vs.
# manufactured_lots'/run_matching's index.
last_industry_idx = max(i for i, (name, _) in enumerate(calls) if name.startswith("store_"))
mats_idx = next(i for i, (name, _) in enumerate(calls) if name == "manufactured_lots")
matching_idx = next(i for i, (name, _) in enumerate(calls) if name == "run_matching")
assert mats_idx > last_industry_idx, "manufactured_lots ran before all industry data synced"
assert matching_idx > mats_idx, "run_matching ran before manufactured_lots"
print(f"OK: trading={trading_char_ids}, industry={industry_char_ids}, ordering correct")
print(f"    call sequence: {[c[0] for c in calls]}")

print("=" * 70)
print("Deactivating character 1002 excludes it from the next industry sync")
print("=" * 70)
db.set_character_active(1002, False)
calls.clear()
app_module._CHARACTER_DATA_CACHE["has_run"] = False  # force a fresh cycle
app_module.get_or_refresh_character_data(force_refresh=True)
industry_char_ids = {c for name, c in calls if name in ("store_skills", "store_blueprints", "store_industry_jobs", "store_assets")}
assert industry_char_ids == {1001}, f"deactivated character should be skipped, got {industry_char_ids}"
print("OK: deactivated character skipped")
db.set_character_active(1002, True)

print("=" * 70)
print("Characters admin routes via Flask test client")
print("=" * 70)
client = app_module.app.test_client()

resp = client.get("/characters")
assert resp.status_code == 200
assert b"the maintainer Prime" in resp.data and b"the maintainer Alt" in resp.data
print("OK: GET /characters renders both characters")

# set_active guard: can't deactivate the primary
resp = client.post("/characters/1001/set_active", data={"active": "0"})
assert resp.status_code == 200
assert b"primary trading character" in resp.data
char = db.get_character(1001)
assert char["is_active"], "primary should NOT have been deactivated"
print("OK: deactivating the primary character is refused")

# set_primary guard: can't promote a deactivated character
db.set_character_active(1002, False)
resp = client.post("/characters/1002/set_primary")
assert resp.status_code == 200
assert b"deactivated" in resp.data
assert db.get_primary_character_id() == 1001, "primary should not have changed"
print("OK: promoting a deactivated character to primary is refused")

# reactivate then promote successfully
resp = client.post("/characters/1002/set_active", data={"active": "1"}, follow_redirects=True)
assert resp.status_code == 200
resp = client.post("/characters/1002/set_primary", follow_redirects=True)
assert resp.status_code == 200
assert db.get_primary_character_id() == 1002
print("OK: reactivate + promote works; primary switched to 1002")

print()
print("ALL CASES PASSED")
