"""
Standalone unit test for background_job.BackgroundJob (the maintainer, 2026-09-05 --
the shared lock+status+thread helper for app.py's Top Movers/Best Days/
Station Trading/cache-warm blocks). No Flask, no db -- this only needs
test_support for the sys.path fix so `import background_job` resolves to
the project root regardless of where this script is run from.
"""
import time

import test_support  # noqa: F401 -- import side effect only, puts the project root on sys.path
from background_job import BackgroundJob

# --- 1. idle by default, no message override ---
job = BackgroundJob()
status, result = job.snapshot()
assert status == {"status": "idle", "message": "Ready", "updated_at": None}, status
assert result is None
print("OK: a fresh job starts idle with the default message and no result")

# --- 2. successful run: done message built from the result, result stored ---
job2 = BackgroundJob()
started = job2.start(
    lambda: {"found": 3},
    running_message="Scanning...",
    done_message_fn=lambda r: f"Found {r['found']} thing(s).",
)
assert started is True

deadline = time.time() + 5
status = None
while time.time() < deadline:
    status, result = job2.snapshot()
    if status["status"] != "running":
        break
    time.sleep(0.02)
else:
    raise AssertionError("BUG: job never left 'running'")

assert status["status"] == "done", status
assert status["message"] == "Found 3 thing(s).", status
assert result == {"found": 3}, result
print("OK: a successful work_fn produces status='done', the custom message, and the stored result")

# --- 3. a second start() while running is refused ---
job3 = BackgroundJob()
gate = {"release": False}

def slow_work():
    while not gate["release"]:
        time.sleep(0.01)
    return "done-value"

assert job3.start(slow_work, "Running...") is True
assert job3.start(slow_work, "Running...") is False, "a second start() while the first is still running should be refused"
gate["release"] = True
deadline = time.time() + 5
while time.time() < deadline and job3.snapshot()[0]["status"] == "running":
    time.sleep(0.02)
assert job3.snapshot()[0]["status"] == "done"
print("OK: start() while already running is refused; a later start() after it finishes works again")

# --- 4. failure: default error message, default clear_result_on_error=False keeps the last result ---
job4 = BackgroundJob()
job4.start(lambda: {"found": 1}, "Scanning...", done_message_fn=lambda r: "first scan ok")
deadline = time.time() + 5
while time.time() < deadline and job4.snapshot()[0]["status"] == "running":
    time.sleep(0.02)
assert job4.snapshot()[0]["status"] == "done"

def failing_work():
    raise ValueError("boom")

job4.start(failing_work, "Scanning again...")
deadline = time.time() + 5
while time.time() < deadline and job4.snapshot()[0]["status"] == "running":
    time.sleep(0.02)
status, result = job4.snapshot()
assert status["status"] == "error", status
assert status["message"] == "Scan failed: boom", status["message"]
assert result == {"found": 1}, "clear_result_on_error=False (the default) should keep the last successful result"
print("OK: a failed run sets status='error' with the default message and keeps the prior result by default")

# --- 5. failure with clear_result_on_error=True (Station Trading's original behavior) ---
job5 = BackgroundJob()
job5.start(lambda: {"found": 1}, "Scanning...", done_message_fn=lambda r: "ok")
deadline = time.time() + 5
while time.time() < deadline and job5.snapshot()[0]["status"] == "running":
    time.sleep(0.02)
job5.start(failing_work, "Scanning again...", clear_result_on_error=True)
deadline = time.time() + 5
while time.time() < deadline and job5.snapshot()[0]["status"] == "running":
    time.sleep(0.02)
status, result = job5.snapshot()
assert status["status"] == "error"
assert result is None, "clear_result_on_error=True should discard the prior result on a later failure"
print("OK: clear_result_on_error=True discards the prior result on failure")

# --- 6. clear_result_on_start=True (Station Trading's original behavior):
# a NEW scan immediately drops the old result, even before it finishes ---
job7 = BackgroundJob()
job7.start(lambda: {"found": 5}, "Scanning...", done_message_fn=lambda r: "ok")
deadline = time.time() + 5
while time.time() < deadline and job7.snapshot()[0]["status"] == "running":
    time.sleep(0.02)
assert job7.snapshot()[1] == {"found": 5}

gate2 = {"release": False}
def slow_work2():
    while not gate2["release"]:
        time.sleep(0.01)
    return {"found": 9}

job7.start(slow_work2, "Scanning again...", clear_result_on_start=True)
# Even while still "running", the old result should already be gone.
status, result = job7.snapshot()
assert status["status"] == "running", status
assert result is None, "clear_result_on_start=True should wipe the old result immediately, not wait for completion"
gate2["release"] = True
deadline = time.time() + 5
while time.time() < deadline and job7.snapshot()[0]["status"] == "running":
    time.sleep(0.02)
assert job7.snapshot()[1] == {"found": 9}
print("OK: clear_result_on_start=True wipes the previous result the moment a new scan starts")

# --- 7. on_confirmed_start: runs only when the job actually starts, never
# when a call is refused because one is already running (Station Trading's
# "don't overwrite the form's last-used params on a refused request") ---
job8 = BackgroundJob()
calls = []
gate3 = {"release": False}
def slow_work3():
    while not gate3["release"]:
        time.sleep(0.01)
    return "value"

assert job8.start(slow_work3, "Running...", on_confirmed_start=lambda: calls.append("first")) is True
assert calls == ["first"]
# A second start() while still running must be refused AND must not call
# on_confirmed_start -- this is the exact behavior Station Trading's
# original code relied on to leave LAST_STATION_SCAN_PARAMS untouched.
refused = job8.start(slow_work3, "Running...", on_confirmed_start=lambda: calls.append("second-should-not-happen"))
assert refused is False
assert calls == ["first"], "on_confirmed_start must not run for a refused (already-running) start() call"
gate3["release"] = True
deadline = time.time() + 5
while time.time() < deadline and job8.snapshot()[0]["status"] == "running":
    time.sleep(0.02)
print("OK: on_confirmed_start runs exactly once per successful start(), never for a refused one")

# --- 8. custom error_message_fn (the two cache-warm jobs' own wording) ---
job6 = BackgroundJob()
job6.start(failing_work, "Warming...", error_message_fn=lambda exc: f"Cache warm failed: {exc}")
deadline = time.time() + 5
while time.time() < deadline and job6.snapshot()[0]["status"] == "running":
    time.sleep(0.02)
status, _ = job6.snapshot()
assert status["message"] == "Cache warm failed: boom", status["message"]
print("OK: a custom error_message_fn overrides the default 'Scan failed:' wording")

print()
print("ALL BACKGROUND JOB CASES PASSED")
