"""
app_routes.sde_import_routes -- Automatic first-run SDE import + its status/retry routes.

Pulled out of the original flat app.py during the 2026-09 package
split (see PACKAGING_PLAN.md) -- purely a physical move, no behavior
changed.
`import app as _app` below is NOT a normal cross-module import -- it is
how this file reaches back into app.py's own namespace for: (1) every
name regression tests monkeypatch directly on `app` (e.g.
`flaskapp.get_token = fake_get_token`, `flaskapp._refresh_industry_data =
fake_refresh_industry`) -- patching `app.X` only rewrites app.py's own
copy, not a bare reference living in a different file, so any such call
made from here has to go through `_app.X(...)`; (2) the two genuinely
REBOUND globals, ALERTS and SCAN_RESULTS (reassigned via `global ALERTS`/
`global SCAN_RESULTS` elsewhere in app.py) -- a plain `from app import
ALERTS` would only capture a stale one-time snapshot; and (3), for
simplicity and to avoid needing to prove case-by-case which references
are "safe" to import directly, every other name this file uses that's
defined in app.py itself or in a *different* app_routes file (shared
state, BackgroundJob instances, locks, and helper functions like
get_default_hub/_selected_character_context). This is the same
"self-import so a patch is always observed" discipline
industry_calculator.py's own split uses for its 9 monkeypatched names,
applied here to app.py's larger and more varied monkeypatch/shared-state
surface. Safe regardless of load order or whether app.py is run directly
(`python app.py`) or imported (`import app as flaskapp` in tests) --
app.py registers itself in `sys.modules["app"]` before importing any of
these files (see the comment there), so `import app as _app` here always
resolves to that one real, shared module object.
"""
from db import get_connection
from flask import jsonify
import blueprints_to_get
import db
import industry_calculator
import sde_import
import threading
import time
import traceback
import app as _app




SDE_IMPORTED_AT_SETTING_KEY = "sde_imported_at"


def _sde_data_present():
    """
    True if sde_import.py has ever completed successfully against this
    database. sde_blueprint_materials is empty on a totally fresh
    install/checkout and holds tens of thousands of rows after a
    successful import; nothing else ever writes to it. Checking just this
    one table is enough to know all three sde_* tables are populated --
    import_sde() writes all three in one atomic transaction (see its own
    comment on why), so they're never partially populated relative to
    each other.
    """
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM sde_blueprint_materials LIMIT 1")
    present = cur.fetchone() is not None
    conn.close()
    return present


def start_sde_import_if_needed():
    """
    Kicks off sde_import.import_sde() in a background thread if (and only
    if) this database has never had it run -- called once at startup (see
    the _START_BACKGROUND_WATCHERS-gated call at the bottom of this file)
    and again, defensively, by the /production route itself on every
    request while data is still missing (see _sde_data_present) so the
    import still happens even if the startup call was somehow skipped, and
    so an /sde_import/retry POST after a failure has an obvious function
    to call. Safe to call from multiple places / multiple times: no-ops
    immediately if an import is already running, and no-ops (after one
    cheap single-row check) if the data's already there -- so this never
    burns the ~4,500-request budget more than once per real install.
    """
    with _app.SDE_IMPORT_LOCK:
        if _app.SDE_IMPORT_STATUS["status"] == "running":
            return
    if _sde_data_present():
        return
    start_sde_import()


def start_sde_import():
    """
    Fetch the lot whether or not it is here already: the first time, or
    from the button on the Settings page after EVE has changed something.
    The old rows stay in use until the new ones are all in. False if one is
    already running.

    The ore table comes along (2026-12-22). It used to need
    `python sde_import.py --ores`, which nobody who installed this can run.
    """
    with _app.SDE_IMPORT_LOCK:
        if _app.SDE_IMPORT_STATUS["status"] == "running":
            return False
        _app.SDE_IMPORT_STATUS["status"] = "running"
        _app.SDE_IMPORT_STATUS["done"] = 0
        _app.SDE_IMPORT_STATUS["total"] = 0
        _app.SDE_IMPORT_STATUS["percent"] = 0
        _app.SDE_IMPORT_STATUS["message"] = "Starting blueprint data import from EVE Ref..."
        _app.SDE_IMPORT_STATUS["updated_at"] = time.time()

    def on_progress(done, total):
        with _app.SDE_IMPORT_LOCK:
            _app.SDE_IMPORT_STATUS["done"] = done
            _app.SDE_IMPORT_STATUS["total"] = total
            _app.SDE_IMPORT_STATUS["percent"] = round(100 * done / total) if total else 0
            if total and done >= total:
                _app.SDE_IMPORT_STATUS["message"] = f"Fetched all {total} blueprints -- writing to the database..."
            else:
                _app.SDE_IMPORT_STATUS["message"] = f"Fetching blueprint data from EVE Ref: {done}/{total}..."
            _app.SDE_IMPORT_STATUS["updated_at"] = time.time()

    def worker():
        try:
            sde_import.import_sde(on_progress=on_progress)
            db.set_setting(SDE_IMPORTED_AT_SETTING_KEY, str(time.time()))
            with _app.SDE_IMPORT_LOCK:
                _app.SDE_IMPORT_STATUS["status"] = "done"
                _app.SDE_IMPORT_STATUS["percent"] = 100
                _app.SDE_IMPORT_STATUS["message"] = "Blueprint data import complete."
                _app.SDE_IMPORT_STATUS["updated_at"] = time.time()
        except Exception as exc:
            # Deliberately NOT printing the full traceback to the (now
            # debug=False, no in-browser debugger) console beyond str(exc)
            # -- this is a background thread with nothing else watching
            # it, so the error still needs to reach SOMEWHERE visible;
            # the Production page's importing banner surfaces this exact
            # message, and offers a Retry button that just calls this
            # same function again (see /sde_import/retry).
            with _app.SDE_IMPORT_LOCK:
                _app.SDE_IMPORT_STATUS["status"] = "error"
                _app.SDE_IMPORT_STATUS["message"] = f"Blueprint data import failed: {exc}"
                _app.SDE_IMPORT_STATUS["updated_at"] = time.time()
            print(f"SDE import failed: {exc}")
            return
        # After "done", because only one comparison on one page needs these
        # and Production needn't wait for them.
        _import_ores()

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    return True


def _import_ores():
    try:
        sde_import.import_ores()
    except Exception:
        # Asked again the next time the app starts.
        print("Ore data import failed:")
        traceback.print_exc()


def start_ore_import_if_needed():
    """
    At startup, for a database that has the blueprints but not the ores:
    one from before the two came together, or whose ore half failed.
    """
    if not _sde_data_present():
        return                      # start_sde_import_if_needed's job
    conn = get_connection()
    present = conn.execute("SELECT 1 FROM sde_ores LIMIT 1").fetchone()
    conn.close()
    if not present:
        threading.Thread(target=_import_ores, daemon=True, name="ore-import").start()


def start_times_import_if_needed():
    """
    At startup: the job times of the blueprints he has, for a database from
    before 0.6.0, and of whatever he has got since then that nobody has
    asked about. A few hundred small requests at most, once. And when he has
    Production show blueprints he doesn't have, those of all others: some
    4,500, once, which takes a few minutes.
    """
    if not _sde_data_present():
        return                      # the whole import brings them
    missing = industry_calculator.blueprints_without_times(blueprints_to_get.shown() != blueprints_to_get.MINE)
    if missing and _TIMES.acquire(blocking=False):
        threading.Thread(target=_import_times, args=(missing,), daemon=True, name="job-times").start()


_TIMES = threading.Lock()


def _import_times(blueprint_type_ids):
    try:
        sde_import.import_times(blueprint_type_ids)
    except Exception:
        # Asked again the next time the app starts.
        print("Job time import failed:")
        traceback.print_exc()
    finally:
        _TIMES.release()


@_app.app.route("/sde_import/status")
def sde_import_status():
    with _app.SDE_IMPORT_LOCK:
        return jsonify(dict(_app.SDE_IMPORT_STATUS))


@_app.app.route("/sde_import/update", methods=["POST"])
def sde_import_update():
    start_sde_import()
    with _app.SDE_IMPORT_LOCK:
        return jsonify(dict(_app.SDE_IMPORT_STATUS))


@_app.app.route("/sde_import/retry", methods=["POST"])
def sde_import_retry():
    start_sde_import_if_needed()
    with _app.SDE_IMPORT_LOCK:
        return jsonify(dict(_app.SDE_IMPORT_STATUS))
