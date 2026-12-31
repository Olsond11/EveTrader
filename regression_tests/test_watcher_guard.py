import sys
import types
import os
import threading
import tempfile

# --- stub external deps not installed in this sandbox ---
oauth_mod = types.ModuleType("requests_oauthlib")
class FakeOAuth2Session:
    def __init__(self, *a, **k):
        pass
oauth_mod.OAuth2Session = FakeOAuth2Session
sys.modules["requests_oauthlib"] = oauth_mod

import test_support
test_support.install_stubs()
# This one is about what starts, and nothing it starts really runs.
os.environ.pop("EVE_TRADER_NO_UPDATE_CHECK", None)

# --- point db.DB_PATH at a fresh scratch db before app.py imports db and
# runs run_schema_migrations() at module level ---
import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name

# Pre-seed one dummy sde_blueprint_materials row (the maintainer, 2026-08-31 --
# PACKAGING_PLAN.md item 4, app.start_sde_import_if_needed) so this test's
# scratch DB reads as "SDE data already present." Without this, every
# app.py import/run below (this test intentionally does several) would see
# an empty sde_blueprint_materials table and spawn a REAL background
# thread that tries to hit ref-data.everef.net over the network -- pure
# noise for a test that's actually about the alert/character-data watcher
# guard, not the SDE import feature (that has its own dedicated test).
db.run_schema_migrations()
_seed_conn = db.get_connection()
_seed_conn.execute(
    "INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (1, 1, 1, 1)"
)
# The same for the ore table (start_ore_import_if_needed, 2026-12-22).
_seed_conn.execute("INSERT INTO sde_ores (type_id, name, portion_size) VALUES (1, 'x', 1)")
_seed_conn.commit()
_seed_conn.close()

# --- capture Thread.start() calls instead of actually running watchers ---
started_targets = []
orig_thread_init = threading.Thread.__init__
def fake_init(self, *a, target=None, **k):
    if target is not None:
        started_targets.append(getattr(target, "__name__", str(target)))
    orig_thread_init(self, *a, target=(lambda *a_, **k_: None), **k)
threading.Thread.__init__ = fake_init


def run_case(label, env_value):
    started_targets.clear()
    if "app" in sys.modules:
        del sys.modules["app"]
    old_name = None
    if env_value is None:
        os.environ.pop("WERKZEUG_RUN_MAIN", None)
    else:
        os.environ["WERKZEUG_RUN_MAIN"] = env_value
    import app as app_module
    print(f"{label}: started_targets={started_targets}")
    # __name__ will be 'app' since imported as a module, not '__main__'
    print(f"  _START_BACKGROUND_WATCHERS={app_module._START_BACKGROUND_WATCHERS}")
    # NAMES, not a count (2026-12-11). This asserted "== 2" and broke when
    # the daily update check joined the same guard -- a true failure
    # reported as if a watcher had gone missing. The point of this test is
    # that each background job starts exactly once, and only in the process
    # that serves requests; a set of names says that, a number doesn't.
    # No market scan among them: the arbitrage alert watcher scanned every
    # hub every five minutes whether or not anyone was looking, and was
    # removed on 2026-12-22.
    expected = {"character_data_watcher", "_keep_looking", "finished_jobs_watcher"}
    assert set(started_targets) == expected, (
        f"expected {sorted(expected)} started on import, got {sorted(started_targets)}")
    assert len(started_targets) == len(expected), (
        f"something started twice: {started_targets}")
    return started_targets


# Case 1: plain import, no WERKZEUG_RUN_MAIN set at all (simulates a test
# suite importing app.py directly, or app.py imported as a submodule) --
# __name__ != "__main__" so watchers should start.
run_case("plain import (no WERKZEUG_RUN_MAIN)", None)

# Case 2: WERKZEUG_RUN_MAIN=true set (simulates the reloader's serving
# child) -- watchers should also start (both conditions true here since
# __name__ is still 'app', but this confirms the child-process path works).
run_case("import with WERKZEUG_RUN_MAIN=true", "true")

print("--- import-based cases passed ---")

# --- Now the real bug scenario: __name__ == "__main__" via runpy, which is
# what actually happens when Werkzeug's reloader parent/child re-execute the
# script. Patch Flask's app.run so run_path doesn't actually try to bind a
# port and block. ---
import runpy
import flask

orig_flask_run = flask.Flask.run
run_calls = []
def fake_run(self, *a, **k):
    run_calls.append(k)
flask.Flask.run = fake_run

def run_main_case(label, env_value, source_path):
    started_targets.clear()
    run_calls.clear()
    if "app" in sys.modules:
        del sys.modules["app"]
    if env_value is None:
        os.environ.pop("WERKZEUG_RUN_MAIN", None)
    else:
        os.environ["WERKZEUG_RUN_MAIN"] = env_value
    runpy.run_path(source_path, run_name="__main__")
    print(f"{label}: started_targets={started_targets}, app.run called={len(run_calls) == 1}")
    return started_targets

# Resolved from test_support.PROJECT_ROOT (computed from test_support.py's
# own location) rather than hardcoded. This was an absolute
# "/mnt/user-data/uploads/..." sandbox path, so the test only passed in the
# one scratch environment it was written in -- never on the maintainer's own machine,
# and not even in that sandbox once the project was restaged under a
# slightly different folder name. This test genuinely needs a real path on
# disk (runpy.run_path below executes app.py as __main__, and the debug-mode
# case writes a modified copy of the file), so it can't avoid naming one --
# it just has to derive it instead of assuming it.
REAL_APP_PATH = os.path.join(test_support.PROJECT_ROOT, "app.py")
app_source = open(REAL_APP_PATH).read()
assert "_DEBUG_MODE = False" in app_source, (
    "expected _DEBUG_MODE = False in app.py (2026-08-31, PACKAGING_PLAN.md "
    "item 3) -- if this legitimately changed, this whole test needs "
    "re-thinking, not just patching"
)

# Case C: the REAL, current, shipped file -- _DEBUG_MODE=False. app.run()
# never spawns a reloader child at all in this configuration, so
# WERKZEUG_RUN_MAIN is never set by anything. The single `python app.py`
# process IS the one process that will ever serve traffic, so watchers
# MUST start here despite WERKZEUG_RUN_MAIN being unset -- this is exactly
# the gap that would have silently killed wallet auto-refresh and alerts
# the moment debug flipped to False, if _START_BACKGROUND_WATCHERS still
# only checked WERKZEUG_RUN_MAIN the old way.
os.environ.pop("WERKZEUG_RUN_MAIN", None)
targets_c = run_main_case(
    "REAL FILE: __main__, no WERKZEUG_RUN_MAIN, _DEBUG_MODE=False (production, no reloader)",
    None, REAL_APP_PATH,
)
# Names again, and note this case expects two more: running as __main__ also
# opens the browser, which the plain-import case does not. That asymmetry
# is deliberate -- a test suite importing app.py must not launch a window
# -- so it is worth pinning rather than counting past.
expected_main = {"character_data_watcher", "_keep_looking", "finished_jobs_watcher",
                 "open_browser_when_ready", "watch_for_close"}
assert set(targets_c) == expected_main, (
    f"production run (debug=False, no reloader) must start {sorted(expected_main)}, "
    f"got {sorted(targets_c)}")
# (That importing app.py must NOT open a browser is already covered: the
# set equality in run_case above would fail if open_browser_when_ready
# appeared on a plain import.)

# Cases A/B below cover the OTHER branch of the same guard formula -- the
# reloader parent/child split that matters if _DEBUG_MODE is ever flipped
# back to True for local troubleshooting. Since that's not what's actually
# shipped, exercise it against a scratch copy of the real file with just
# that one line toggled, rather than duplicating the guard's logic here by
# hand (which could quietly drift from the real formula and pass even if
# the real code broke).
debug_true_source = app_source.replace("_DEBUG_MODE = False", "_DEBUG_MODE = True", 1)
assert debug_true_source != app_source, "the replace above must actually hit"
debug_true_path = tempfile.NamedTemporaryFile(suffix="_app_debugtrue.py", delete=False)
debug_true_path.write(debug_true_source.encode())
debug_true_path.close()

# Case A: reloader PARENT process. With _DEBUG_MODE=True, app.run(debug=True)
# defaults use_reloader=True, so the ONLY way this script runs as __main__
# is via the reloader. The parent is the initial `python app.py`
# invocation: __name__=='__main__', but WERKZEUG_RUN_MAIN is NOT set yet
# (only the subprocess it spawns gets that env var). This parent process
# becomes a pure file-watcher and never serves traffic -- this is exactly
# the double-start bug. Watchers must NOT start here.
os.environ.pop("WERKZEUG_RUN_MAIN", None)
targets_a = run_main_case("_DEBUG_MODE=True: __main__, no WERKZEUG_RUN_MAIN (reloader PARENT)", None, debug_true_path.name)
assert len(targets_a) == 0, f"reloader parent must NOT start watchers, got {targets_a}"

# Case B: reloader CHILD process (the one that actually serves HTTP) --
# re-executes the same script with __name__=='__main__' AND
# WERKZEUG_RUN_MAIN=true set in its environment. Watchers must start here,
# exactly once.
targets_b = run_main_case("_DEBUG_MODE=True: __main__, WERKZEUG_RUN_MAIN=true (reloader CHILD)", "true", debug_true_path.name)
# The reloader CHILD is the process that serves, so it starts everything
# the production __main__ case does -- including the browser opener, which
# is the point: a debug run should still open a window.
assert set(targets_b) == expected_main, (
    f"reloader child should start {sorted(expected_main)}, got {sorted(targets_b)}")

os.unlink(debug_true_path.name)
flask.Flask.run = orig_flask_run
os.environ.pop("WERKZEUG_RUN_MAIN", None)

print("ALL CASES PASSED")
