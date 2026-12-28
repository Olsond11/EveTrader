"""
run_all.py

Runs every regression_tests/test_*.py script and prints a clean pass/fail
summary -- one command instead of remembering to loop over each file by
hand (which is literally how these were being run during recent feature
work: a bash loop typed out fresh each time, in a scratch folder that
never made it into this project at all). The maintainer, 2026-09-05: "streamline
the app... it's kind of bloated and spread out" -- this is the low-risk
first piece of that: get the tests actually saved here, runnable with one
command, without changing how any of them work.

Each script runs in its OWN subprocess, deliberately -- these tests
monkeypatch things at module level (reassigning a function on another
module, sometimes even requests.get/requests.post directly) and never
restore them, which is fine and safe as long as each one gets a fresh
Python process, but would leak between tests and cause bogus failures if
they all ran in one shared process instead (see test_support.py's own
docstring for the fuller reasoning, and why these aren't ordinary pytest
test functions). Don't be tempted to "simplify" this into importing and
calling each test's module in-process -- that's exactly the bug this
avoids.

Usage:
    python run_all.py            # every test_*.py in this folder
    python run_all.py test_foo.py test_bar.py   # just these two
"""

import subprocess
import sys
import time
from pathlib import Path

THIS_DIR = Path(__file__).resolve().parent


def discover_tests():
    return sorted(
        p for p in THIS_DIR.glob("test_*.py")
        if p.name != "test_support.py"
    )


def main():
    requested = sys.argv[1:]
    if requested:
        tests = [THIS_DIR / name for name in requested]
    else:
        tests = discover_tests()

    if not tests:
        print("No test_*.py files found.")
        return 1

    results = []
    for test_path in tests:
        # Flushed, or into a pipe (publish.py) it all comes after the tests' own.
        print(f"\n{'=' * 70}\n{test_path.name}\n{'=' * 70}", flush=True)
        start = time.time()
        proc = subprocess.run([sys.executable, str(test_path)], cwd=str(THIS_DIR))
        elapsed = time.time() - start
        # Exit 2 means "this test cannot run here and knows why" -- see
        # test_trade_timing_localtz, which needs POSIX time.tzset(). It
        # is reported as SKIP rather than PASS on purpose: a test that
        # quietly does nothing while counting as a pass is worse than
        # one that fails, because nobody ever looks at it again.
        if proc.returncode == 0:
            status = "PASS"
        elif proc.returncode == 2:
            status = "SKIP"
        else:
            status = "FAIL"
        results.append((test_path.name, status, elapsed))
        if status == "FAIL":
            print(f"[FAILED] {test_path.name} (exit code {proc.returncode})", flush=True)

    print(f"\n{'=' * 70}\nSUMMARY\n{'=' * 70}")
    passed = [r for r in results if r[1] == "PASS"]
    skipped = [r for r in results if r[1] == "SKIP"]
    failed = [r for r in results if r[1] == "FAIL"]
    for name, status, elapsed in results:
        print(f"  [{status}] {name} ({elapsed:.1f}s)")
    tail = f", {len(skipped)} skipped" if skipped else ""
    print(f"\n{len(passed)} passed, {len(failed)} failed{tail}, "
          f"{len(results)} total")
    if skipped:
        print("Skipped (cannot run on this platform, see each test's own message):")
        for name, _, _ in skipped:
            print(f"  {name}")

    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
