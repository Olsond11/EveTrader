"""
A diagnostic must bring the schema up to date itself.

WHAT WENT WRONG. public_contract_passes and public_contracts.last_listed_at
were added, shipped, and then every diagnostic that touched them failed:

    sqlite3.OperationalError: no such table: public_contract_passes

run_schema_migrations() was only ever called from app.py, so the schema
was current exactly when the Flask app had been restarted since the last
change. The documented workaround was "restart the app first" -- a manual
step, trivially forgotten, whose only symptom is a bare OperationalError
raised four frames inside the query layer. Nothing in that message says
what to do.

The migration is idempotent by construction: every statement in
Schema.sql is CREATE ... IF NOT EXISTS and each ALTER is guarded. So
there was never a reason NOT to call it.

This runs the real script in a subprocess against a deliberately STALE
database, because that is the only way to test the thing that actually
broke. Asserting that the source contains a call would pass against a
call placed after the dispatch, or inside a branch, or wrapped in a
try/except that swallows the failure.
"""
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = HERE.parent

print("=" * 72)
print("1. A stale database is upgraded by the diagnostic itself")
print("=" * 72)

data_root = tempfile.mkdtemp(prefix="evetrader_stale_")
db_dir = Path(data_root) / "EveTrader"
db_dir.mkdir(parents=True, exist_ok=True)
db_file = db_dir / "eve_trader.db"

# A database as it looked BEFORE this feature: public_contracts exists
# but without last_listed_at, and public_contract_passes doesn't exist
# at all. Both failure modes in one file -- a missing column on an
# existing table (which CREATE TABLE IF NOT EXISTS will not fix) and a
# missing table (which the guarded ALTERs will not fix). They need
# different halves of the migration, so a fix that only did one would
# pass a test that only built the other.
stale = sqlite3.connect(db_file)
stale.executescript("""
    CREATE TABLE items (type_id INTEGER PRIMARY KEY, name TEXT);
    CREATE TABLE public_contracts (
        contract_id       INTEGER PRIMARY KEY,
        region_id         INTEGER NOT NULL,
        type              TEXT,
        price             REAL,
        volume            REAL,
        date_issued       TEXT,
        date_expired      TEXT,
        start_location_id INTEGER,
        first_seen_at     REAL NOT NULL,
        items_fetched_at  REAL,
        items_unavailable INTEGER NOT NULL DEFAULT 0
    );
    INSERT INTO items (type_id, name)
    VALUES (99001, 'Megathron Navy Issue Blueprint');
""")
stale.commit()

cols = [r[1] for r in stale.execute("PRAGMA table_info(public_contracts)")]
assert "last_listed_at" not in cols, "fixture is wrong: the column already exists"
tables = [r[0] for r in stale.execute(
    "SELECT name FROM sqlite_master WHERE type='table'")]
assert "public_contract_passes" not in tables, "fixture is wrong: table exists"
stale.close()
print("   built a database missing BOTH the column and the table")

# The subprocess is a FRESH interpreter, so it does not inherit the
# optional-dependency stubs test_support installs in-process. On a real
# install those packages are present and none of this matters; in a bare
# environment the script would die on `import requests_oauthlib` long
# before reaching any migration, and the test would be reporting on the
# environment rather than on the code. sitecustomize is imported by the
# interpreter at startup, before the script runs, which is the only hook
# early enough to matter here.
stub_dir = Path(tempfile.mkdtemp(prefix="evetrader_stubs_"))
(stub_dir / "sitecustomize.py").write_text(
    # test_support gives itself an empty data folder; this run needs the
    # stale one below.
    "import os, sys\n"
    "data = os.environ['APPDATA']\n"
    f"sys.path.insert(0, {str(HERE)!r})\n"
    f"sys.path.insert(0, {str(APP)!r})\n"
    "try:\n"
    "    import test_support\n"
    "    test_support.install_stubs()\n"
    "except Exception:\n"
    "    pass\n"
    "os.environ['APPDATA'] = data\n",
    encoding="utf-8")

env = dict(os.environ)
env["APPDATA"] = data_root          # db.py resolves DATA_DIR from this
env["PYTHONIOENCODING"] = "utf-8"
env["PYTHONPATH"] = os.pathsep.join(
    [str(stub_dir), str(APP), str(HERE)] + [env.get("PYTHONPATH", "")]).rstrip(os.pathsep)

proc = subprocess.run(
    [sys.executable, str(APP / "diagnose_blueprint.py"),
     "--copy-price", "Megathron Navy Issue Blueprint", "1"],
    cwd=str(APP), env=env, capture_output=True, text=True, timeout=300)

combined = proc.stdout + proc.stderr
assert "OperationalError" not in combined, (
    "the diagnostic still fails on a stale database:\n" + combined[-1500:])
assert "no such table" not in combined, (
    "a table is still missing:\n" + combined[-1500:])
assert proc.returncode == 0, (
    f"exit {proc.returncode}:\n" + combined[-1500:])
print(f"   ran against it and exited {proc.returncode}, no OperationalError")

# It must report "nothing observed" -- the honest answer for an empty
# table -- rather than a price, and rather than a crash.
assert "seen on contract" in proc.stdout, proc.stdout[-800:]
print("   reported 'not seen on contract' rather than inventing a price")

print("=" * 72)
print("2. The upgrade actually happened, it wasn't just tolerated")
print("=" * 72)
# Swallowing the error in a try/except would also produce a clean exit
# and the same message, so the database itself is checked.
after = sqlite3.connect(db_file)
cols = [r[1] for r in after.execute("PRAGMA table_info(public_contracts)")]
tables = [r[0] for r in after.execute(
    "SELECT name FROM sqlite_master WHERE type='table'")]
after.close()
assert "last_listed_at" in cols, (
    "the missing COLUMN was never added -- the guarded ALTER didn't run")
assert "public_contract_passes" in tables, (
    "the missing TABLE was never created -- Schema.sql wasn't re-executed")
print("   last_listed_at added to public_contracts")
print("   public_contract_passes created")

print("=" * 72)
print("3. Running it again is a no-op, not an error")
print("=" * 72)
# Migrating on every invocation is only acceptable if it is genuinely
# idempotent; a second run is where a non-guarded ALTER would surface.
proc2 = subprocess.run(
    [sys.executable, str(APP / "diagnose_blueprint.py"),
     "--copy-price", "Megathron Navy Issue Blueprint", "1"],
    cwd=str(APP), env=env, capture_output=True, text=True, timeout=300)
combined2 = proc2.stdout + proc2.stderr
assert proc2.returncode == 0, (
    f"a second run failed with exit {proc2.returncode}:\n" + combined2[-1500:])
assert "duplicate column" not in combined2.lower(), combined2[-800:]
assert "OperationalError" not in combined2, combined2[-800:]
print(f"   second run exited {proc2.returncode} with no duplicate-column error")

print("")
print("ALL DIAGNOSTIC MIGRATION CASES PASSED")
