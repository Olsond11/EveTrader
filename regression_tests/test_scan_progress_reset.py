import sys
import types
import tempfile

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import app as app_module

client = app_module.app.test_client()

# --- Case 1: a scan that finished ("done") should render idle, and the
# reset should stick for a subsequent load. ---
app_module.SCAN_PROGRESS["status"] = "done"
app_module.SCAN_PROGRESS["percent"] = 100
app_module.SCAN_PROGRESS["step"] = "complete"
app_module.SCAN_PROGRESS["message"] = "Scan complete"
app_module.SCAN_PROGRESS["hub_total"] = 5
app_module.SCAN_PROGRESS["hub_done"] = 5

resp = client.get("/arbitrage")
assert resp.status_code == 200, f"expected 200, got {resp.status_code}"
html = resp.get_data(as_text=True)

# The scan-progress-wrap div's class attribute must NOT include "visible"
# once status has been reset to idle before rendering.
import re
m = re.search(r'<span id="scan-progress" class="([^"]*)"', html)
assert m, "could not find scan-progress div in rendered HTML"
classes = m.group(1)
assert "visible" not in classes, f"BUG STILL PRESENT: scan-progress-wrap still has 'visible' class after a 'done' scan: class=\"{classes}\""
print(f"OK: scan-progress-wrap class=\"{classes}\" (no 'visible') after rendering a finished scan")

# The in-memory SCAN_PROGRESS must have actually been reset to idle, not
# just masked for this one render.
assert app_module.SCAN_PROGRESS["status"] == "idle", f"expected SCAN_PROGRESS reset to idle, got {app_module.SCAN_PROGRESS['status']}"
assert app_module.SCAN_PROGRESS["percent"] == 0
assert app_module.SCAN_PROGRESS["message"] == "Ready"
print("OK: global SCAN_PROGRESS was reset to idle in place, not just masked for one render")

# A second, unrelated later page load must also show idle (this is the
# "days afterward" case from the bug report, not just the immediate
# post-scan redirect).
resp2 = client.get("/arbitrage")
html2 = resp2.get_data(as_text=True)
m2 = re.search(r'<span id="scan-progress" class="([^"]*)"', html2)
assert "visible" not in m2.group(1), f"BUG STILL PRESENT on a later, unrelated page load: class=\"{m2.group(1)}\""
print("OK: a later, unrelated page load also stays idle (not just the immediate post-scan one)")

# --- Case 2: an "error" status must reset the same way as "done". ---
app_module.SCAN_PROGRESS["status"] = "error"
app_module.SCAN_PROGRESS["percent"] = 100
app_module.SCAN_PROGRESS["message"] = "Scan failed: boom"
resp3 = client.get("/arbitrage")
html3 = resp3.get_data(as_text=True)
m3 = re.search(r'<span id="scan-progress" class="([^"]*)"', html3)
assert "visible" not in m3.group(1), f"BUG STILL PRESENT for 'error' status: class=\"{m3.group(1)}\""
assert app_module.SCAN_PROGRESS["status"] == "idle"
print("OK: an 'error'-status scan also resets to idle, same as 'done'")

# --- Case 3: a genuinely in-progress scan must NOT be reset/hidden --
# only a terminal (done/error) status gets reset. ---
app_module.SCAN_PROGRESS["status"] = "running"
app_module.SCAN_PROGRESS["percent"] = 42
app_module.SCAN_PROGRESS["message"] = "Scanning hub routes..."
app_module.SCAN_PROGRESS["hub_total"] = 8
app_module.SCAN_PROGRESS["hub_done"] = 3
resp4 = client.get("/arbitrage")
html4 = resp4.get_data(as_text=True)
m4 = re.search(r'<span id="scan-progress" class="([^"]*)"', html4)
assert "visible" in m4.group(1), f"a genuinely running scan's progress bar should stay visible: class=\"{m4.group(1)}\""
assert app_module.SCAN_PROGRESS["status"] == "running", f"a running scan must not be reset, got {app_module.SCAN_PROGRESS['status']}"
assert app_module.SCAN_PROGRESS["percent"] == 42
print("OK: a genuinely in-progress ('running') scan is left untouched and stays visible")

print("ALL CASES PASSED")
