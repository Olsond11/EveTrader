"""
The five-minute refresh that was running continuously.

The maintainer's log, 2026-12-18, on what was meant to be a 300-second timer:

    00:10:22 Matching complete.
    00:10:46 Matching complete.
    00:10:48 Matching complete.

Three complete refresh cycles in 26 seconds. And in the middle of them a
429 on `characters/.../wallet/journal/` -- a different ESI rate-limit
group from the market one entirely, which is what finally said the
problem was not the market scan at all.

THE BUG WAS ONE WORD. `get_or_refresh_character_data` captured
`now = time.time()` at the top, before the lock and before any work, and
then set `expires_at = now + TTL` at the very END. So the next refresh
became due 300 seconds after the cycle BEGAN, making the real interval
300 minus the cycle duration. A cycle is six characters' wallet,
journal, transactions, orders, assets, contracts, blueprints and
industry jobs, plus every corporation's assets/blueprints/jobs, plus
manufactured lots, plus a full matching run.

Once that takes longer than the TTL, `expires_at` is already in the past
at the moment it is written, and the next page view starts another cycle
at once. Each thread queued on the lock re-checks against its own clock,
so several run back to back.

IT IS SELF-SUSTAINING, which is why four rounds of market-side fixes did
nothing: the refreshes drain every ESI limit group, the resulting 429s
make each cycle slower, and slower cycles make the expiry staler. The
market-order budget could never recover, because the app was never
actually idle.

Driven on a fake clock: a real slow cycle cannot be simulated in a test,
and the assertion is about arithmetic on timestamps rather than about
elapsed wall time.
"""
import sys
import tempfile
import time as real_time
import types

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

CHAR, CORP = 2112000001, 98000100

conn = db.get_connection()
conn.execute("INSERT INTO corporations (corporation_id, name, fetched_at) "
             "VALUES (?, 'Test Corp', ?)", (CORP, real_time.time()))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, "
             "added_at, corporation_id) VALUES (?, 'Pilot Alpha', 1, 1, ?, ?)",
             (CHAR, real_time.time(), CORP))
conn.commit()
conn.close()

import app as flaskapp
import app_routes.character_data as cd

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"   OK  {label}")
    else:
        print(f"   FAIL {label}")
        if detail:
            print(f"        {detail}")
        failures.append(label)


# ---- a clock we control, and a cycle that takes a long time ----
clock = [1_000_000.0]
CYCLE_SECONDS = 400.0          # longer than the 300s TTL, which is the case
                               # that turns a timer into a loop


def fake_time():
    return clock[0]


def _advance_then(*a, **k):
    """A sync step that takes CYCLE_SECONDS of (fake) wall time."""
    clock[0] += CYCLE_SECONDS


flaskapp.get_token = lambda cid, allow_interactive=True: {
    "access_token": "t", "refresh_token": "r", "expires_at": clock[0] + 1200}
flaskapp._refresh_trading_data = _advance_then
flaskapp._refresh_industry_data = lambda *a, **k: None
flaskapp._refresh_character_corporation = lambda cid: None
flaskapp._refresh_corporation_data = lambda *a, **k: set(cd.CORP_ENDPOINTS)
flaskapp.get_default_hub = lambda: "Jita"
flaskapp.run_matching = lambda: None
flaskapp.record_corporation_sync_failure = lambda corporation_id: None
cd.is_corp_assets_enabled = lambda: True
cd.is_auto_refresh_enabled = lambda: True
cd.report = types.SimpleNamespace(prune_orphaned_corporation_data=lambda: 0)
cd.manufactured_lots = types.SimpleNamespace(
    sync_manufactured_lots=lambda hub: {"created": 0})

TTL = flaskapp._CHARACTER_DATA_CACHE_TTL_SECONDS

print("=" * 72)
print("1. The next refresh is due TTL seconds after the cycle FINISHES")
print("=" * 72)

real_clock, cd.time.time = cd.time.time, fake_time
try:
    flaskapp._CHARACTER_DATA_CACHE["has_run"] = False
    flaskapp._CHARACTER_DATA_CACHE["expires_at"] = 0.0
    started = clock[0]
    cd.get_or_refresh_character_data(force_refresh=True)
    finished = clock[0]
    expires_at = flaskapp._CHARACTER_DATA_CACHE["expires_at"]
finally:
    cd.time.time = real_clock

check("the cycle really did outlast the TTL in this fixture",
      finished - started > TTL,
      f"cycle took {finished - started}s against a {TTL}s TTL -- if it did not, "
      "this case proves nothing")
check("the expiry is in the FUTURE when the cycle ends",
      expires_at > finished,
      f"expires_at={expires_at} but the cycle ended at {finished} -- an expiry "
      "already in the past means the next page view starts another full cycle, "
      "which is the loop")
check("and it is a full TTL away from completion",
      abs(expires_at - (finished + TTL)) < 1.0,
      f"expires_at={expires_at}, expected about {finished + TTL}")
print(f"      cycle {started:.0f} -> {finished:.0f} ({finished - started:.0f}s), "
      f"next due {expires_at:.0f} (+{expires_at - finished:.0f}s)")

print("=" * 72)
print("2. ...so a second caller right afterwards is turned away")
print("=" * 72)

# The symptom in the log: three cycles in 26 seconds. With the expiry
# measured from the start, the one written above was already stale, so
# the next caller ran the whole thing again.
ran_again = []
flaskapp._refresh_trading_data = lambda *a, **k: ran_again.append(clock[0])
cd.time.time = fake_time
try:
    clock[0] += 1.0                       # one second later, as in the log
    cd.get_or_refresh_character_data(force_refresh=False)
finally:
    cd.time.time = real_clock

check("a refresh one second later does no work",
      ran_again == [],
      f"ran again at {ran_again!r} -- this is 00:10:46 and 00:10:48 in the log")

print("=" * 72)
print("3. A FAILED cycle backs off from completion too")
print("=" * 72)

# Same shape, smaller blast radius: a 30-second backoff measured from the
# start of a cycle that has already taken minutes has elapsed before it
# is written, so a failing primary token retried on every page view.
def _boom_token(cid, allow_interactive=True):
    clock[0] += CYCLE_SECONDS
    raise RuntimeError("no token for the primary character")


flaskapp.get_token = _boom_token
cd.time.time = fake_time
try:
    flaskapp._CHARACTER_DATA_CACHE["has_run"] = False
    flaskapp._CHARACTER_DATA_CACHE["expires_at"] = 0.0
    started = clock[0]
    cd.get_or_refresh_character_data(force_refresh=False)
    finished = clock[0]
    expires_at = flaskapp._CHARACTER_DATA_CACHE["expires_at"]
finally:
    cd.time.time = real_clock

backoff = flaskapp._CHARACTER_DATA_FAILURE_BACKOFF_SECONDS
check("the failure backoff is measured from completion",
      expires_at > finished and abs(expires_at - (finished + backoff)) < 1.0,
      f"expires_at={expires_at}, cycle ended {finished}, backoff {backoff}s")
print(f"      failed cycle took {finished - started:.0f}s, next attempt in "
      f"{expires_at - finished:.0f}s")

print()
if failures:
    print(f"{len(failures)} CASE(S) FAILED: {failures}")
    sys.exit(1)
print("ALL CASES PASSED")
