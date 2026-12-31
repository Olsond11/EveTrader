"""
Small things that each took a page, or the database, down with them (2026-12-22).
"""
import sqlite3
import threading

import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import db
import restock
db.run_schema_migrations()

import app as flaskapp

client = flaskapp.app.test_client()

print("1. Who may talk to it")
assert client.get("/settings").status_code == 200
assert client.get("/settings", headers={"Host": "eve.attacker.example:5000"}).status_code == 403, (
    "a name someone else owns, pointed at this machine, could read the wallet")
for path in ("/characters/1/remove", "/refresh", "/settings"):
    assert client.post(path, headers={"Origin": "http://attacker.example"}).status_code == 403, path
    assert client.post(path, headers={"Origin": "http://localhost"}).status_code != 403, path
print("   only this machine, and only its own pages")

print("2. Numbers that aren't")
for value in ("inf", "-Infinity", "nan", "1e400", "9" * 30):
    assert client.post("/plan/cover_days", data={"target_cover_days": value}).status_code == 400, value
assert client.post("/plan/cover_days", data={"target_cover_days": "7.5"}).status_code == 302
for value in ("0", "-3", "366", "x", ""):
    assert client.post("/plan/cover_days", data={"target_cover_days": value}).status_code == 302 and restock.get_target_cover_days() == 7.5, value
assert client.get("/plan").status_code == 200
page = client.post("/settings", data={"hauler_max_cargo_m3": "inf"}).get_data(as_text=True)
assert "Hauler max cargo" in page, "Settings says which box it was"
print("   are turned away before one is saved")

print("3. A page that breaks")
flaskapp.app.config["PROPAGATE_EXCEPTIONS"] = False


held = []


def write_then_fail():
    conn = db.get_connection()
    conn.execute("INSERT INTO app_settings (key, value) VALUES ('half', 'done')")
    held.append(RuntimeError("bug"))    # and with it this frame, and the connection
    raise held[0]

flaskapp.app.view_functions["trends"] = write_then_fail
broken = client.get("/trends")
assert broken.status_code == 500 and b"Something went wrong on this page" in broken.data, broken.data[:200]
conn = sqlite3.connect(str(db.DB_PATH), timeout=0.2)
conn.execute("INSERT INTO app_settings (key, value) VALUES ('after', '1')")      # "database is locked", before
conn.commit()
assert conn.execute("SELECT COUNT(*) FROM app_settings WHERE key = 'half'").fetchone() == (0,)
print("   says so, and doesn't leave the database locked behind it")
assert client.get("/favicon.ico").status_code == 200

print("4. Keeping connections for the length of a page")
outside = db.get_connection()
outside.close()
try:
    outside.execute("SELECT 1")
    raise SystemExit("outside of a page, closed is closed")
except sqlite3.ProgrammingError:
    pass
with db.reuse_connections():
    first = db.get_connection()
    second = db.get_connection()
    assert first is not second, "two in use at once are two"
    first.execute("INSERT INTO app_settings (key, value) VALUES ('uncommitted', '1')")
    first.close()
    first.close()
    again = db.get_connection()
    assert again is first, "one that has been finished with is used again"
    assert again.execute("SELECT * FROM app_settings WHERE key = 'uncommitted'").fetchall() == [], (
        "and what was never committed is gone, as it always was")
    assert db.get_connection() is not again, "closing twice must not lend it out twice"
    others = []
    thread = threading.Thread(target=lambda: others.append(db.get_connection()) or others[0].close())
    thread.start()
    thread.join()
    assert others[0] is not first and others[0].idle is False, "another thread has its own"
try:
    first.execute("SELECT 1")
    raise SystemExit("and at the end they are all really closed")
except sqlite3.ProgrammingError:
    pass
conn = db.get_connection()
assert conn.execute("PRAGMA synchronous").fetchone() == (1,), "a setting of the connection, so every one of them needs it"
conn.close()
print("   changes nothing else about them")

asked = []
work_out = lambda: asked.append(1) or len(asked)
assert (db.remembered("k", work_out), db.remembered("k", work_out)) == (1, 2), "nothing is remembered between pages"
with db.reuse_connections():
    assert (db.remembered("k", work_out), db.remembered("k", work_out)) == (3, 3)
    db.set_setting("anything", "new")
    assert db.remembered("k", work_out) == 4, "or past a change"
print("   and an answer about the whole page is worked out once")

print("ALL CASES PASSED")
