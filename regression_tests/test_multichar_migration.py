"""
Simulates the maintainer's real pre-existing (single-character) database: old-shape
character_skills (bare skill_type_id PK), and character_blueprints/
character_industry_jobs/character_assets with real rows but no
character_id column at all. Verifies run_schema_migrations() +
migrate_legacy_single_character() correctly and idempotently bring it up
to the new multi-character schema without losing or duplicating data.
"""
import sys, sqlite3, tempfile

import test_support  # noqa: F401 -- import side effect only, puts the project root on sys.path
import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name

# Build the OLD schema by hand (pre-migration shape) with real data.
conn = sqlite3.connect(db.DB_PATH)
conn.execute("""
    CREATE TABLE items (type_id INTEGER PRIMARY KEY, name TEXT NOT NULL, volume REAL)
""")
conn.execute("""
    CREATE TABLE character_skills (
        skill_type_id INTEGER PRIMARY KEY,
        trained_skill_level INTEGER NOT NULL,
        skillpoints_in_skill INTEGER NOT NULL,
        active_skill_level INTEGER
    )
""")
conn.execute("""
    CREATE TABLE character_blueprints (
        item_id INTEGER PRIMARY KEY, type_id INTEGER NOT NULL, location_id INTEGER NOT NULL,
        quantity INTEGER NOT NULL, material_efficiency INTEGER NOT NULL,
        time_efficiency INTEGER NOT NULL, runs INTEGER
    )
""")
conn.execute("""
    CREATE TABLE character_industry_jobs (
        job_id INTEGER PRIMARY KEY, activity_id INTEGER NOT NULL, blueprint_type_id INTEGER NOT NULL,
        product_type_id INTEGER, runs INTEGER NOT NULL, status TEXT NOT NULL,
        start_date TEXT NOT NULL, end_date TEXT NOT NULL, facility_id INTEGER, cost REAL
    )
""")
conn.execute("""
    CREATE TABLE character_assets (
        item_id INTEGER PRIMARY KEY, type_id INTEGER NOT NULL, location_id INTEGER NOT NULL,
        location_flag TEXT NOT NULL, location_type TEXT NOT NULL, quantity INTEGER NOT NULL,
        is_blueprint_copy INTEGER NOT NULL DEFAULT 0, is_singleton INTEGER NOT NULL DEFAULT 0
    )
""")
conn.execute("INSERT INTO items (type_id, name) VALUES (3327, 'Mass Production')")
conn.execute("INSERT INTO character_skills (skill_type_id, trained_skill_level, skillpoints_in_skill, active_skill_level) VALUES (3327, 5, 256000, 5)")
conn.execute("INSERT INTO character_blueprints (item_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) VALUES (9001, 100, 60003760, -1, 10, 20, -1)")
conn.execute("INSERT INTO character_industry_jobs (job_id, activity_id, blueprint_type_id, product_type_id, runs, status, start_date, end_date, facility_id, cost) VALUES (555001, 1, 100, 300, 5, 'delivered', 'x', 'y', 60003760, 1000.0)")
conn.execute("INSERT INTO character_assets (item_id, type_id, location_id, location_flag, location_type, quantity) VALUES (7001, 400, 60003760, 'Hangar', 'station', 50)")
conn.commit()
conn.close()

print("=" * 70)
print("run_schema_migrations() -- adds nullable character_id to 3 tables, leaves character_skills alone")
print("=" * 70)
db.run_schema_migrations()

conn = sqlite3.connect(db.DB_PATH)
cur = conn.cursor()
for table in ("character_blueprints", "character_industry_jobs", "character_assets"):
    cur.execute(f"PRAGMA table_info({table})")
    cols = {row[1] for row in cur.fetchall()}
    assert "character_id" in cols, f"{table} missing character_id after run_schema_migrations"
cur.execute("PRAGMA table_info(character_skills)")
skills_cols = {row[1] for row in cur.fetchall()}
assert "character_id" not in skills_cols, "character_skills should NOT be touched by run_schema_migrations yet"
cur.execute("SELECT COUNT(*) FROM characters")
assert cur.fetchone()[0] == 0
conn.close()
print("OK: character_id added (nullable) to blueprints/jobs/assets; character_skills untouched; characters table empty")

print("=" * 70)
print("migrate_legacy_single_character(character_id=99000001, name='the maintainer Prime')")
print("=" * 70)
db.migrate_legacy_single_character(99000001, "the maintainer Prime")

conn = sqlite3.connect(db.DB_PATH)
conn.execute("PRAGMA foreign_keys = ON")
cur = conn.cursor()

cur.execute("SELECT character_id, name, is_primary, is_active FROM characters")
rows = cur.fetchall()
assert rows == [(99000001, "the maintainer Prime", 1, 1)], rows
print("OK: characters table has exactly the one primary character")

cur.execute("PRAGMA table_info(character_skills)")
skills_cols_after = [row[1] for row in cur.fetchall()]
assert "character_id" in skills_cols_after
cur.execute("SELECT character_id, skill_type_id, trained_skill_level FROM character_skills")
skill_rows = cur.fetchall()
assert skill_rows == [(99000001, 3327, 5)], skill_rows
cur.execute("PRAGMA table_info(character_skills)")
pk_cols = [row[1] for row in cur.fetchall() if row[5] > 0]  # pk index > 0 means part of PK
assert set(pk_cols) == {"character_id", "skill_type_id"}, pk_cols
print("OK: character_skills recreated with (character_id, skill_type_id) PK, data preserved")

cur.execute("SELECT item_id, character_id FROM character_blueprints")
assert cur.fetchall() == [(9001, 99000001)]
cur.execute("SELECT job_id, character_id FROM character_industry_jobs")
assert cur.fetchall() == [(555001, 99000001)]
cur.execute("SELECT item_id, character_id FROM character_assets")
assert cur.fetchall() == [(7001, 99000001)]
print("OK: character_blueprints/character_industry_jobs/character_assets all backfilled with character_id")

# Try inserting a SECOND character's skill for the SAME skill_type_id --
# must NOT collide/overwrite now that the PK is composite. (Register the
# second character first -- character_skills.character_id has a real FK
# to characters(character_id), same as it would via the normal Phase 1
# login flow.)
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (99000002, 'the maintainer Alt', 0, 1, 0)")
cur.execute("""
    INSERT INTO character_skills (character_id, skill_type_id, trained_skill_level, skillpoints_in_skill, active_skill_level)
    VALUES (99000002, 3327, 3, 90000, 3)
""")
conn.commit()
cur.execute("SELECT character_id, trained_skill_level FROM character_skills WHERE skill_type_id = 3327 ORDER BY character_id")
two_char_skills = cur.fetchall()
assert two_char_skills == [(99000001, 5), (99000002, 3)], two_char_skills
print("OK: two characters can each hold their own trained level for the same skill without colliding")
# clean up that probe row before the idempotency check below
cur.execute("DELETE FROM character_skills WHERE character_id = 99000002")
cur.execute("DELETE FROM characters WHERE character_id = 99000002")
conn.commit()
conn.close()

print("=" * 70)
print("Idempotency -- calling migrate_legacy_single_character again changes nothing")
print("=" * 70)
db.migrate_legacy_single_character(99000001, "the maintainer Prime")
conn = sqlite3.connect(db.DB_PATH)
cur = conn.cursor()
cur.execute("SELECT COUNT(*) FROM characters")
assert cur.fetchone()[0] == 1
cur.execute("SELECT COUNT(*) FROM character_skills")
assert cur.fetchone()[0] == 1
cur.execute("SELECT COUNT(*) FROM character_blueprints")
assert cur.fetchone()[0] == 1
conn.close()
print("OK: re-running the migration is a safe no-op, no duplicates")

print()
print("ALL CASES PASSED")
