import sys, types, tempfile, time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import app as flaskapp
# Avoid any live ESI activity from the auto-refresh path during this render test.
flaskapp.get_or_refresh_character_data = lambda force_refresh=False: None
# 2026-10-02: _refresh_industry_data now also resolves each character's
# corporation_id from the PUBLIC /characters/{id}/ endpoint (corp-hangar
# support). Stubbed here like every other ESI call -- unstubbed it still
# PASSES, because the real call raises a RequestException that the sync
# catches and logs by design, but it pays a pointless network round-trip
# per character on every run of this file.
flaskapp.fetch_character_corporation_id = lambda char_id: None

client = flaskapp.app.test_client()

print("=" * 70)
print("Overview page renders with auto-refresh ON (default) -- checkbox checked")
print("=" * 70)
resp = client.get("/")
assert resp.status_code == 200, resp.status_code
html = resp.get_data(as_text=True)
assert 'name="auto_refresh_enabled"' in html
assert 'data-auto-refresh-enabled="true"' in html
# The checkbox itself must carry `checked` when enabled.
import re
m = re.search(r'<input type="checkbox" name="auto_refresh_enabled"\s*([^>]*)>', html)
assert m and "checked" in m.group(1), f"expected checked attribute, got: {m.group(1) if m else None}"
print("OK: checkbox is checked, data-auto-refresh-enabled=true, by default")

print("=" * 70)
print("POST /settings/auto_refresh with the box unchecked -- persists off, redirects to Overview")
print("=" * 70)
resp2 = client.post("/settings/auto_refresh", data={}, follow_redirects=False)  # unchecked box = omitted field
assert resp2.status_code == 302
assert resp2.headers["Location"] in ("/", "http://localhost/")
assert flaskapp.is_auto_refresh_enabled() is False
print("OK: omitted field (unchecked box) persists as disabled, redirects to Overview")

resp3 = client.get("/")
html3 = resp3.get_data(as_text=True)
assert 'data-auto-refresh-enabled="false"' in html3
m3 = re.search(r'<input type="checkbox" name="auto_refresh_enabled"\s*([^>]*)>', html3)
assert m3 and "checked" not in m3.group(1)
print("OK: page re-renders with checkbox unchecked and data-auto-refresh-enabled=false after disabling")

print("=" * 70)
print("POST /settings/auto_refresh with the box checked -- persists back on")
print("=" * 70)
resp4 = client.post("/settings/auto_refresh", data={"auto_refresh_enabled": "on"}, follow_redirects=False)
assert resp4.status_code == 302
assert flaskapp.is_auto_refresh_enabled() is True
print("OK: checked box persists as enabled again")

print()
print("ALL CASES PASSED")
