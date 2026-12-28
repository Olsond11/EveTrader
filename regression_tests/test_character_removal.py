"""
Verifies the new "remove a character" feature (the maintainer, 2026-08-30: "I need
a way to remove characters instead of just deactivating them"):

- db.remove_character() deletes every character-scoped row (skills,
  blueprints, industry_jobs, assets) plus the characters row itself, in
  one transaction, with no FOREIGN KEY violation -- and leaves OTHER
  characters' rows completely untouched.
- auth.delete_token() removes the saved token file and is idempotent.
- The pooled trading ledger (transactions/lots) is never touched by
  removal, even for a synthetic manufactured-lot transaction sourced
  from the removed character's own (now-deleted) industry job.
- The Flask route refuses to remove the primary character (no DB change
  at all) and succeeds for a non-primary one, including cleaning up its
  token file.
- The Characters page renders a Remove button, disabled for the primary
  character.
"""
import sys, types, tempfile, time
from pathlib import Path

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import auth
scratch_dir = tempfile.mkdtemp()
auth.TOKENS_DIR = Path(scratch_dir) / "tokens"

PRIMARY_ID = 1001
OTHER_ID = 2002
now = time.time()

conn = db.get_connection()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (?, 'Primary Toon', 1, 1, ?)", (PRIMARY_ID, now))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (?, 'Alt Toon', 0, 1, ?)", (OTHER_ID, now))
conn.execute("INSERT INTO items (type_id, name) VALUES (100, 'Some Blueprint')")
conn.execute("INSERT INTO items (type_id, name) VALUES (34, 'Tritanium')")
conn.execute("INSERT INTO items (type_id, name) VALUES (300, 'Some Product')")
conn.execute("INSERT INTO stations (location_id, name, is_structure) VALUES (60003760, 'Jita IV - Moon 4', 0)")
# Character-scoped rows for BOTH characters, to prove removal only touches OTHER_ID.
for char_id, item_id_base in [(PRIMARY_ID, 9000), (OTHER_ID, 9100)]:
    conn.execute("INSERT INTO character_skills (character_id, skill_type_id, trained_skill_level, skillpoints_in_skill) VALUES (?, 34, 5, 256000)", (char_id,))
    conn.execute("""
        INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
        VALUES (?, ?, 100, 60003760, -1, 0, 0, -1)
    """, (item_id_base, char_id))
    conn.execute("""
        INSERT INTO character_industry_jobs
        (job_id, character_id, activity_id, blueprint_id, blueprint_type_id, product_type_id, runs, status, start_date, end_date, facility_id, cost)
        VALUES (?, ?, 1, NULL, 100, 300, 1, 'delivered', '2026-08-29T00:00:00Z', '2026-08-29T01:00:00Z', 60003760, 500.0)
    """, (item_id_base + 1, char_id))
    conn.execute("""
        INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity)
        VALUES (?, ?, 34, 60003760, 'Hangar', 'station', 100)
    """, (item_id_base + 2, char_id))
# A synthetic manufactured-lot transaction sourced from OTHER_ID's job above --
# must survive removal untouched (pooled ledger, see db.remove_character docstring).
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (-9101, '2026-08-29T01:00:00Z', 300, 1, 123.45, 1, 60003760)")
conn.commit()
conn.close()

auth.save_token(PRIMARY_ID, {"access_token": "primary-token", "refresh_token": "x", "expires_at": now + 3600})
auth.save_token(OTHER_ID, {"access_token": "other-token", "refresh_token": "y", "expires_at": now + 3600})

def count(table, char_id):
    conn = db.get_connection()
    cur = conn.cursor()
    cur.execute(f"SELECT COUNT(*) FROM {table} WHERE character_id = ?", (char_id,))
    n = cur.fetchone()[0]
    conn.close()
    return n

# ============================================================
# Part 1: db.remove_character() -- direct unit test
# ============================================================
assert count("character_skills", OTHER_ID) == 1
assert count("character_blueprints", OTHER_ID) == 1
assert count("character_industry_jobs", OTHER_ID) == 1
assert count("character_assets", OTHER_ID) == 1
assert db.get_character(OTHER_ID) is not None

db.remove_character(OTHER_ID)

assert count("character_skills", OTHER_ID) == 0
assert count("character_blueprints", OTHER_ID) == 0
assert count("character_industry_jobs", OTHER_ID) == 0
assert count("character_assets", OTHER_ID) == 0
assert db.get_character(OTHER_ID) is None
print("OK: remove_character() deleted every character-scoped row plus the characters row, no FK error")

# The PRIMARY character's own rows must be completely untouched.
assert count("character_skills", PRIMARY_ID) == 1
assert count("character_blueprints", PRIMARY_ID) == 1
assert count("character_industry_jobs", PRIMARY_ID) == 1
assert count("character_assets", PRIMARY_ID) == 1
assert db.get_character(PRIMARY_ID) is not None
print("OK: removing one character leaves another character's data completely untouched")

# The pooled ledger (including the synthetic manufactured-lot transaction
# sourced from the now-deleted character's job) must survive untouched.
conn = db.get_connection()
cur = conn.cursor()
cur.execute("SELECT COUNT(*) FROM transactions WHERE transaction_id = -9101")
assert cur.fetchone()[0] == 1, "the pooled ledger must NOT be touched by character removal"
conn.close()
print("OK: the pooled trading ledger (including a synthetic manufactured-lot transaction) is untouched by removal")

# ============================================================
# Part 2: auth.delete_token() -- removal + idempotency
# ============================================================
assert auth.load_token(OTHER_ID) is not None
auth.delete_token(OTHER_ID)
assert auth.load_token(OTHER_ID) is None
auth.delete_token(OTHER_ID)  # must not raise on an already-missing file
print("OK: delete_token() removes the token file and is idempotent")

assert auth.load_token(PRIMARY_ID) is not None, "removing a DIFFERENT character's token must not touch this one"
print("OK: deleting one character's token doesn't affect another's")

# ============================================================
# Part 3: the Flask route -- primary guard + full removal + rendering
# ============================================================
import app as flaskapp
client = flaskapp.app.test_client()

# Re-seed a fresh second character for the route-level test (Part 1 already deleted OTHER_ID).
ALT_ID = 3003
conn = db.get_connection()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (?, 'Route Test Alt', 0, 1, ?)", (ALT_ID, now))
conn.execute("INSERT INTO character_skills (character_id, skill_type_id, trained_skill_level, skillpoints_in_skill) VALUES (?, 34, 3, 90000)", (ALT_ID,))
conn.commit()
conn.close()
auth.save_token(ALT_ID, {"access_token": "alt-token", "refresh_token": "z", "expires_at": now + 3600})

# --- Refusing to remove the primary character: no DB change at all. ---
resp = client.post(f"/characters/{PRIMARY_ID}/remove")
assert resp.status_code == 200
assert b"primary trading character" in resp.data
assert db.get_character(PRIMARY_ID) is not None, "the primary character must NOT have been removed"
print("OK: the route refuses to remove the primary character, with a clear error, no DB change")

# --- Removing a non-primary character: full cleanup. ---
resp2 = client.post(f"/characters/{ALT_ID}/remove", follow_redirects=True)
assert resp2.status_code == 200
assert db.get_character(ALT_ID) is None
assert count("character_skills", ALT_ID) == 0
assert auth.load_token(ALT_ID) is None
print("OK: the route fully removes a non-primary character (DB rows + token file)")

# --- Unknown character_id: clean error, no crash. ---
resp3 = client.post("/characters/999999999/remove")
assert resp3.status_code == 200
assert b"Unknown character" in resp3.data
print("OK: removing an unknown character_id returns a clean error instead of crashing")

# ============================================================
# Part 4: template rendering -- Remove button present, disabled for primary
# ============================================================
resp4 = client.get("/characters")
html = resp4.data.decode("utf-8")
assert "/characters/1001/remove" in html
assert ">Remove<" in html
# The primary character's Remove form's button must be disabled.
primary_remove_idx = html.index(f"/characters/{PRIMARY_ID}/remove")
button_snippet = html[primary_remove_idx:primary_remove_idx + 900]
assert "disabled" in button_snippet, "the primary character's Remove button should be disabled"
print("OK: Characters page renders a Remove button, disabled for the primary character")

print()
print("ALL CASES PASSED")
