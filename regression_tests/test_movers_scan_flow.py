import sys, types, tempfile, time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

# Make ESI calls fail FAST instead of hanging on DNS/connect in this
# sandboxed, likely network-restricted environment -- we're testing the
# state machine's correctness (does it ever get stuck?), not real ESI
# connectivity.
import requests
def fake_post(*a, **k):
    raise requests.exceptions.ConnectionError("simulated: no network in test sandbox")
def fake_get(*a, **k):
    raise requests.exceptions.ConnectionError("simulated: no network in test sandbox")
requests.post = fake_post
requests.get = fake_get

import app as app_module

print("Calling start_movers_scan()...")
t0 = time.time()
started = app_module.start_movers_scan()
print(f"started={started}")

# Poll like the real JS does, with a hard test timeout so this can't hang
# the test suite even if the app itself has a real bug.
deadline = t0 + 30
while time.time() < deadline:
    status, _ = app_module.MOVERS_JOB.snapshot()
    print(f"[{time.time()-t0:.1f}s] status={status['status']!r} message={status['message']!r}")
    if status["status"] in ("done", "error"):
        break
    time.sleep(0.5)
else:
    raise AssertionError("BUG: MOVERS_SCAN_STATUS never left 'running' within 30s -- this would leave the Scan button permanently disabled")

print(f"Finished in {time.time()-t0:.1f}s with status={status['status']!r}")
assert status["status"] in ("done", "error")
print("OK: scan reaches a terminal state (done/error), never hangs at 'running' forever")

# Confirm a second scan can be started right after (button re-enabled + re-clickable)
started2 = app_module.start_movers_scan()
assert started2, "expected a second scan to be startable once the first reached a terminal state"
print("OK: a second scan can be started immediately after the first finishes")
