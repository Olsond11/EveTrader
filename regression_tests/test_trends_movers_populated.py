import os
import sys, types, tempfile, re, json

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import app as app_module

# Simulate a completed scan with realistic-looking results, including a
# quoted item name (apostrophe) -- a classic source of broken embedded JS
# if it were ever interpolated unescaped anywhere (it isn't supposed to be,
# this all goes through Jinja's autoescaping / tojson, but let's prove it).
#
# The maintainer, 2026-09-05 -- MOVERS_JOB is a BackgroundJob (background_job.py) now,
# not a bare status dict/results var; reaching into its _status/_result
# directly here (rather than only driving it through start()/snapshot())
# is deliberate, same as this file already monkeypatches other internals
# directly -- it lets this test inject an exact pre-baked result without
# waiting on (or faking) a real scan.
app_module.MOVERS_JOB._status["status"] = "done"
app_module.MOVERS_JOB._status["message"] = "Scanned 42 of 50 candidate items (8 had too little history to score)."
app_module.MOVERS_JOB._result = {
    "candidates_scored": 42,
    "candidates_found": 50,
    "candidates_skipped_no_history": 8,
    "movers": [
        {
            "type_id": 12345,
            "name": "Guardian's Gala Blueprint",  # apostrophe on purpose
            "hub": "Jita",
            "score": 87.3,
            "max_7d_move_pct": 62.1,
            "recent_volatility_pct": 18.4,
            "avg_daily_volume": 120.0,
            "latest_average": 1500000.0,
            "matched_events": ["gala_valentine"],
            "upcoming_events": [{"key": "gala_valentine"}],
        },
    ],
    "upcoming_events": [],
}

client = app_module.app.test_client()
resp = client.get("/trends?view=movers")
print("status:", resp.status_code)
html = resp.get_data(as_text=True)
# Written to the platform's temp directory rather than a hardcoded
# POSIX path. /tmp does not exist on Windows, so this test could only
# ever pass on Linux or macOS -- it failed for the maintainer the first time
# the suite ran on the machine the app is actually developed on, and
# would fail the same way for any tester cloning the repo onto Windows.
#
# encoding='utf-8' is the OTHER half, and it was missed the first
# time: Windows defaults open() to cp1252, and this page contains a
# check mark (U+2713), so the write raised UnicodeEncodeError even
# once the path was right. Two platform assumptions on one line.
_TMP = tempfile.gettempdir()
open(os.path.join(_TMP, "trends_movers_populated.html"), "w", encoding="utf-8").write(html)

m = re.search(r"<script>(.*)</script>", html, re.DOTALL)
assert m
script = m.group(1)
open(os.path.join(_TMP, "trends_script_populated.js"), "w", encoding="utf-8").write(script)
print("script length:", len(script))

# Button should NOT be disabled (status is "done", not "running")
btn_section = re.search(r'<button type="button" class="btn primary" id="movers-scan-btn"[^>]*>', html)
print("button tag:", btn_section.group(0) if btn_section else "NOT FOUND")
assert btn_section and "disabled" not in btn_section.group(0), "button unexpectedly disabled after a completed scan"
print("OK: button not disabled in 'done' state")
