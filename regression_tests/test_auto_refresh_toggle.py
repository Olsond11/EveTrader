import sys, types, tempfile, time

import test_support
test_support.install_stubs()

jwt_mod = types.ModuleType("jwt")
jwt_mod.decode = lambda access_token, options=None: {"sub": f"CHARACTER:EVE:{access_token}"}
sys.modules["jwt"] = jwt_mod

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()
# The maintainer, 2026-08-29 -- multi-character support: get_or_refresh_character_data
# now needs a registered PRIMARY character before it will do anything at
# all (see db.get_primary_character_id/app._get_primary_token) -- a brand
# new, never-logged-in install is a real "nothing to refresh yet" state,
# not something the auto-refresh toggle itself is responsible for. Register
# one here so this test exercises the on/off gating logic exactly the way
# it would once someone's actually logged in via the Characters page.
db.register_character(12345, "the maintainer Prime", is_primary=True)

print("=" * 70)
print("db.get_setting / set_setting")
print("=" * 70)
assert db.get_setting("auto_refresh_enabled", "1") == "1", "unset key must fall back to the given default"
db.set_setting("auto_refresh_enabled", "0")
assert db.get_setting("auto_refresh_enabled", "1") == "0"
db.set_setting("auto_refresh_enabled", "1")
assert db.get_setting("auto_refresh_enabled", "1") == "1"
# ON CONFLICT overwrite, not a duplicate-key error, on repeated writes.
db.set_setting("auto_refresh_enabled", "0")
db.set_setting("auto_refresh_enabled", "0")
assert db.get_setting("auto_refresh_enabled", "1") == "0"
print("OK: get_setting/set_setting round-trip, default fallback, and repeated overwrite all work")

# Reset to the on-by-default state before importing app.py, so its own
# module-level behavior (background watcher gating) starts from a clean
# slate for the tests below.
db.set_setting("auto_refresh_enabled", "1")

import os
os.environ["EVE_TRADER_NO_BACKGROUND_WATCHERS"] = "1"  # best-effort; see below if app.py uses a different flag

import app as flaskapp

# NO LIVE ESI FROM THE TEST SUITE (2026-10-30). Each refresh resolves
# which corp the character is in through ESI's PUBLIC /characters/{id}/
# endpoint -- no token, no scope, so none of this test's other stubs
# covered it, and every run made a real call to CCP. Trading and industry
# are stubbed below; this is the third thing a refresh does.
#
# None is the documented "no corp" answer, which downstream treats as a
# quiet no-op -- the same outcome the blocked call already produced, and
# the right one here, since this test is about the auto-refresh toggle
# and owns no corp data.
flaskapp.fetch_character_corporation_id = lambda character_id: None

print("=" * 70)
print("app.is_auto_refresh_enabled / set_auto_refresh_enabled")
print("=" * 70)
assert flaskapp.is_auto_refresh_enabled() is True, "must default to True/on for a fresh DB"
flaskapp.set_auto_refresh_enabled(False)
assert flaskapp.is_auto_refresh_enabled() is False
flaskapp.set_auto_refresh_enabled(True)
assert flaskapp.is_auto_refresh_enabled() is True
print("OK: on by default, toggles both ways, persisted via db.app_settings")

print("=" * 70)
print("get_or_refresh_character_data -- auto path suppressed when disabled, manual unaffected")
print("=" * 70)
calls = {"n": 0}
def fake_refresh_trading(char_id, token):
    calls["n"] += 1
def fake_refresh_industry(char_id, token):
    pass
flaskapp._refresh_trading_data = fake_refresh_trading
flaskapp._refresh_industry_data = fake_refresh_industry
flaskapp.get_token = lambda character_id, allow_interactive=True: "fake-token"
flaskapp.manufactured_lots.sync_manufactured_lots = lambda hub_name: {"created": 0}
flaskapp.run_matching = lambda: None

flaskapp.set_auto_refresh_enabled(False)
flaskapp._CHARACTER_DATA_CACHE["has_run"] = False
flaskapp._CHARACTER_DATA_CACHE["expires_at"] = 0.0
flaskapp.get_or_refresh_character_data(force_refresh=False)
assert calls["n"] == 0, "auto (non-forced) refresh must be a no-op while disabled"
flaskapp.get_or_refresh_character_data(force_refresh=True)
assert calls["n"] == 1, "the manual Refresh Now path must always work regardless of the setting"
print("OK: disabled -> automatic path skipped, manual force_refresh=True still runs")

flaskapp.set_auto_refresh_enabled(True)
flaskapp._CHARACTER_DATA_CACHE["has_run"] = False
flaskapp._CHARACTER_DATA_CACHE["expires_at"] = 0.0
flaskapp.get_or_refresh_character_data(force_refresh=False)
assert calls["n"] == 2, "automatic path must run again once re-enabled"
print("OK: re-enabling restores the automatic path")

print("=" * 70)
print("get_character_data_status exposes auto_refresh_enabled")
print("=" * 70)
flaskapp.set_auto_refresh_enabled(False)
status = flaskapp.get_character_data_status()
assert status["auto_refresh_enabled"] is False
flaskapp.set_auto_refresh_enabled(True)
status = flaskapp.get_character_data_status()
assert status["auto_refresh_enabled"] is True
print("OK:", status)

print()
print("ALL CASES PASSED")
