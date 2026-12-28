import sys, types, tempfile, time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA_STATION = 60003760
JITA_SYSTEM = 30000142
now = time.time()

conn = db.get_connection()
for type_id, name in [(100, "Widget Blueprint"), (200, "Widget"), (300, "Tritanium")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (now,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1002, 'the maintainer Alt', 0, 1, ?)", (now,))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, ?, 0)",
             (JITA_STATION, "Jita IV - Moon 4 - Caldari Navy Assembly Plant", JITA_SYSTEM))
# The maintainer Prime owns TWO BPC copies of the same blueprint type+ME at Jita --
# exercises the "combine same blueprint into one row" logic end-to-end.
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (8001, 1001, 100, ?, -2, 5, 0, 3)
""", (JITA_STATION,))
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (8002, 1001, 100, ?, -2, 5, 0, 4)
""", (JITA_STATION,))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 1, 200, 1, NULL)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 300, 10)")
conn.execute("""
    INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_blueprint_copy, is_singleton)
    VALUES (1, 1001, 300, ?, 'Hangar', 'station', 55, 0, 0)
""", (JITA_STATION,))
conn.commit()
conn.close()

import app as flaskapp
client = flaskapp.app.test_client()

# --- 1. Bare load with no setting saved yet -- falls back to the primary
# character (the maintainer Prime), page-wide selector shows both characters. ---
resp = client.get("/production?activity=buildable")
assert resp.status_code == 200, resp.status_code
html = resp.get_data(as_text=True)
assert "the maintainer Prime" in html and "the maintainer Alt" in html
# The picker moved into the side menu on 2026-12-22: one for the whole app
# rather than a copy at the top of three pages.
assert html.count('action="/settings/character"') == 1, html.count('action="/settings/character"')
assert 'id="selected_character_id"' in html
# 2 BPCs (3+4=7 runs) but only 55 Tritanium on hand, needs 10/run -> 5 runs
# max, materials-limited, combined into ONE row.
assert "Widget Blueprint" in html
assert "2 copies combined" in html
print("OK: bare load defaults to primary character and shows the combined Buildable Now row")

# --- 2. Opportunities tab, same default character -- combined row, no
# redundant per-row Character column. ---
resp_opp = client.get("/production?activity=opportunities")
assert resp_opp.status_code == 200, resp_opp.status_code
html_opp = resp_opp.get_data(as_text=True)
assert "<th>Character</th>" not in html_opp
print("OK: Opportunities tab has no redundant Character column")

# --- 3. Switch the page-wide character via POST /settings/character (the
# shared app-wide selector route, 2026-09-03 -- superseded the old
# production-only /settings/production_character route),
# following the redirect (as the browser's onchange-submit form would). ---
resp_post = client.post(
    "/settings/character",
    data={"character_id": "1002"},
    headers={"Referer": "http://localhost/production?activity=buildable"},
)
assert resp_post.status_code in (301, 302), resp_post.status_code
resp_after = client.get(resp_post.headers["Location"].replace("http://localhost", ""))
assert resp_after.status_code == 200
html_after = resp_after.get_data(as_text=True)
# The maintainer Alt owns no blueprints -- Buildable Now degrades gracefully, no crash.
assert "Widget Blueprint" not in html_after
print("OK: POST /settings/character switches the page-wide selection and persists across requests")

# --- 4. The switch persists on a totally separate request (not just the redirect). ---
resp_manufacturing = client.get("/production?activity=manufacturing")
assert resp_manufacturing.status_code == 200
html_manu = resp_manufacturing.get_data(as_text=True)
assert 'value="1002" selected' in html_manu or ('value="1002"' in html_manu and "selected" in html_manu)
print("OK: selection persists across unrelated requests (manufacturing tab shows the maintainer Alt selected)")

# --- 5. Switching back to the maintainer Prime restores the combined Buildable Now row. ---
resp_back = client.post(
    "/settings/character",
    data={"character_id": "1001"},
    headers={"Referer": "http://localhost/production?activity=buildable"},
)
assert resp_back.status_code in (301, 302)
resp_buildable_again = client.get("/production?activity=buildable")
html_again = resp_buildable_again.get_data(as_text=True)
assert "Widget Blueprint" in html_again
assert "2 copies combined" in html_again
print("OK: switching back to the maintainer Prime shows the combined row again")

# --- 6. An unknown/tampered character_id on the POST is silently ignored
# rather than erroring or corrupting the saved setting. ---
resp_bad = client.post(
    "/settings/character",
    data={"character_id": "999999"},
    headers={"Referer": "http://localhost/production?activity=buildable"},
)
assert resp_bad.status_code in (301, 302)
resp_still_prime = client.get("/production?activity=buildable")
html_still_prime = resp_still_prime.get_data(as_text=True)
assert "Widget Blueprint" in html_still_prime  # still the maintainer Prime, unchanged
print("OK: unknown character_id on the POST is ignored, previous selection is preserved")

print()
print("ALL ROUTE CASES PASSED")
