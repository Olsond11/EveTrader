"""
A copy of what EVE won't give twice (backups.py, 2026-12-25). What must not
happen: a copy with his logins in it, a test's data among his copies, a half
copy that looks like a whole one, and putting one back that leaves him with
neither what he had nor what he wanted.
"""
import datetime
import os
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path

import test_support
test_support.install_stubs()

import db
import backups

assert Path(db.DB_PATH) == Path(db.DATA_DIR) / "eve_trader.db"
db.run_schema_migrations()
UTC = datetime.timezone.utc
conn = db.get_connection()
HERE = backups.folder()
assert HERE == Path(os.environ["EVE_TRADER_BACKUPS"]) and str(HERE).startswith(str(Path(db.DATA_DIR).parent)), (
    "a test's own folder, never his", HERE)


def bought(number):
    conn.execute("INSERT OR IGNORE INTO items (type_id, name) VALUES (34, 'Tritanium')")
    conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
                 "VALUES (?, '2026-08-01T00:00:00Z', 34, 1, 5.0, 1, 60003760)", (number,))
    conn.commit()


def has(what="transactions"):
    return conn.execute(f"SELECT COUNT(*) FROM {what}").fetchone()[0]


def names():
    return [one["name"] for one in backups.kept()]


now = datetime.datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
assert not backups.make_if_due(now) and not HERE.exists(), "just installed: nothing to lose yet"
bought(1)
for day in range(1, 29):
    conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, volume) VALUES (10000002, 34, ?, 5, 5)", (f"2026-11-{day:02}",))
conn.execute("INSERT INTO market_history_sync (region_id, type_id, fetched_at) VALUES (10000002, 34, 1)")
conn.commit()
db.set_setting("kept_setting", "then")
tokens = Path(db.DATA_DIR) / "tokens"
tokens.mkdir(exist_ok=True)
(tokens / "1.json").write_text("SECRET-LOGIN")

# ---- once a day -------------------------------------------------------------
assert backups.make_if_due(now) and len(names()) == 1 and backups.last_error() is None
assert not backups.make_if_due(now + datetime.timedelta(hours=19)) and backups.make_if_due(now + datetime.timedelta(hours=21))
assert len(names()) == 2
with zipfile.ZipFile(HERE / names()[-1]) as pack:
    assert pack.namelist() == ["eve_trader.db"], "only that"
    pack.extract("eve_trader.db", HERE / "look")
inside = sqlite3.connect(str(HERE / "look" / "eve_trader.db"))
assert inside.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1
assert [inside.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("market_history", "market_history_sync")] == [0, 0], "EVE gives those again"
inside.close()
assert b"SECRET-LOGIN" not in (HERE / "look" / "eve_trader.db").read_bytes() and has("market_history") == 28
assert not [name for name in os.listdir(db.DATA_DIR) if name.startswith("backup_")], "nothing left lying about"
print("OK: once a day, without market prices and without his logins")

backups.set_on(False)
assert not backups.make_if_due(now + datetime.timedelta(days=9))
backups.set_on(True)
real = db.DB_PATH
db.DB_PATH = Path(db.DATA_DIR) / "some_other.db"
try:
    assert not backups.make_if_due(now + datetime.timedelta(days=9)), "only his own database"
finally:
    db.DB_PATH = real
print("OK: not when it is off, and not somebody else's")

# ---- which ones stay --------------------------------------------------------
for name in names():
    (HERE / name).unlink()
first = datetime.datetime(2025, 1, 1, 12, 0)
for n in range(0, 700, 5):
    (HERE / f"EVE Trader {first + datetime.timedelta(days=n):%Y-%m-%d %H%M}.zip").write_bytes(b"x")
(HERE / "My own notes.zip").write_bytes(b"x")
backups.make(now=datetime.datetime(2026, 12, 25, 13, 0))
left = backups.kept()
assert len(left) == backups.KEEP_DAILY + backups.KEEP_MONTHLY == 26 and left[0]["when"] == datetime.datetime(2026, 12, 25, 13, 0)
months = [one["when"].strftime("%Y-%m") for one in left[backups.KEEP_DAILY:]]
assert len(set(months)) == 12 and months == sorted(months, reverse=True), months
assert all(one["when"].day > 20 for one in left[backups.KEEP_DAILY + 1:]), "the newest of each month"
assert (HERE / "My own notes.zip").exists(), "nothing that isn't one of ours"
print("OK: the newest fourteen, then one for each month")

# ---- when it can't ----------------------------------------------------------
for name in names():
    (HERE / name).unlink()
blocked = Path(db.DATA_DIR) / "a_file"
blocked.write_text("not a folder")
db.set_setting(backups.FOLDER_SETTING_KEY, str(blocked / "backups"))
late = now + datetime.timedelta(days=30)
assert not backups.make_if_due(late) and "No copy could be made in" in backups.last_error(), backups.last_error()
backups.set_folder("")
assert not backups.make_if_due(late + datetime.timedelta(minutes=30)) and backups.make_if_due(late + datetime.timedelta(minutes=61)), "again in an hour, not in a day"
assert backups.last_error() is None
for bad, why in (("backups", "whole path"), (str(blocked / "x"), "can't be written to")):
    try:
        backups.set_folder(bad)
        raise AssertionError(bad)
    except backups.CantBackUp as exc:
        assert why in str(exc), exc
assert backups.folder() == HERE, "a folder that won't do isn't kept"
real_check, backups._whole = backups._whole, lambda c: (_ for _ in ()).throw(backups.CantBackUp("damaged"))
before = names()
try:
    backups.make(now=datetime.datetime(2027, 2, 1))
    raise AssertionError("a damaged copy")
except backups.CantBackUp:
    assert names() == before and not list(HERE.glob("*.part")), "not kept"
backups._whole = real_check
print("OK: it says what is wrong, tries again, and keeps no half ones")

# ---- and putting one back ---------------------------------------------------
kept = backups.make(now=datetime.datetime(2027, 3, 1, 9, 0)).name
bought(2)
conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, volume) VALUES (10000002, 34, '2026-12-24', 6, 6)")
conn.commit()
db.set_setting("kept_setting", "now")
conn.close()
backups.put_back(kept)
conn = db.get_connection()
assert has() == 1 and db.get_setting("kept_setting") == "then", "as it was"
assert has("market_history") == 29, "with the market data it had by now"
undo = [one for one in backups.kept() if one["before"]]
assert len(undo) == 1
conn.close()
backups.put_back(undo[0]["name"])
conn = db.get_connection()
assert has() == 2 and db.get_setting("kept_setting") == "now", "and back again"
moved = Path(tempfile.mkdtemp())
(HERE / kept).replace(moved / kept)
backups.set_folder(str(moved)), backups.set_on(False)
conn.close()
backups.put_back(kept)
assert backups.folder() == moved and not backups.is_on() and sorted(one["before"] for one in backups.kept()) == [False, True], (
    "where they go is not part of it: the one to undo it with would be off the list")
backups.put_back(next(one["name"] for one in backups.kept() if one["before"]))
(moved / kept).replace(HERE / kept)
backups.set_folder(""), backups.set_on(True)
conn = db.get_connection()
print("OK: everything as it was, and that can be undone")


def refused(name, why):
    try:
        backups.put_back(name)
        raise AssertionError(name)
    except backups.CantBackUp as exc:
        assert why in str(exc), (exc, why)
    assert has() == 2, "nothing changed"


refused("..\\..\\eve_trader.db", "isn't in the folder")
broken = "EVE Trader 2027-04-01 0900.zip"
(HERE / broken).write_bytes(b"not a zip")
refused(broken, "can't be opened")
other = "EVE Trader 2027-04-02 0900.zip"
stranger = Path(db.DATA_DIR) / "stranger.db"
s = sqlite3.connect(str(stranger))
s.execute("CREATE TABLE recipes (name TEXT)")
s.commit()
s.close()
with zipfile.ZipFile(HERE / other, "w") as pack:
    pack.write(stranger, "eve_trader.db")
refused(other, "isn't a copy of this app's data")
os.unlink(HERE / broken)
os.unlink(HERE / other)
# One from a version that didn't have all the columns yet.
old = "EVE Trader 2027-04-03 0900.zip"
with zipfile.ZipFile(HERE / kept) as pack:
    pack.extract("eve_trader.db", Path(db.DATA_DIR) / "older")
s = sqlite3.connect(str(Path(db.DATA_DIR) / "older" / "eve_trader.db"))
s.execute("ALTER TABLE order_change_log DROP COLUMN gone_at")
s.commit()
s.close()
with zipfile.ZipFile(HERE / old, "w") as pack:
    pack.write(Path(db.DATA_DIR) / "older" / "eve_trader.db", "eve_trader.db")
conn.close()
backups.put_back(old)
conn = db.get_connection()
assert has() == 1 and "gone_at" in [row[1] for row in conn.execute("PRAGMA table_info(order_change_log)")], "brought up to date"
print("OK: nothing is touched for one that isn't right, and an old one is brought up to date")

# ---- from the pages ---------------------------------------------------------
import app as flaskapp
from app_routes import character_data as cd
flaskapp.app.config["TESTING"] = True
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
cd.top_up_sales_figures = lambda: None      # asks EVE, in the background
client = flaskapp.app.test_client()
page = lambda url="/settings": " ".join(client.get(url).get_data(as_text=True).split())
html = page()
assert str(HERE) in html and html.count("Put it back</button>") == len(names()) and "Your EVE logins aren't in it" in html
count = len(names())
time.sleep(0.01)
answer = client.post("/settings/backups/now")
assert answer.location.endswith("?backup=made#backups") and "Made a copy." in page(answer.location.split("#")[0]) and len(names()) == count + 1
answer = client.post("/settings/backups", data={"folder": "nowhere"})
assert not backups.is_on() and "whole+path" in answer.location and "Give the whole path" in page(answer.location.split("#")[0])
other_folder = Path(db.DATA_DIR) / "elsewhere"
assert client.post("/settings/backups", data={"on": "1", "folder": f'"{other_folder}"'}).location.endswith("?backup=saved#backups")
assert backups.is_on() and backups.folder() == other_folder and "None yet." in page()
client.post("/settings/backups", data={"on": "1", "folder": ""})
bought(3)
answer = client.post("/settings/backups/put_back", data={"name": kept})
assert answer.location.endswith("?backup=back#backups") and "close EVE Trader and start it again" in page(answer.location.split("#")[0]) and has() == 1
flaskapp._CHARACTER_DATA_LOCK.acquire(timeout=1)
flaskapp._CHARACTER_DATA_LOCK.release()
assert "error=" in client.post("/settings/backups/put_back", data={"name": "x"}).location
assert flaskapp._CHARACTER_DATA_LOCK.acquire(timeout=1), "and lets go of the refresh"
flaskapp._CHARACTER_DATA_LOCK.release()
ran = []
backups.make_if_due = lambda: ran.append(1) or 1 / 0
cd._background_refresh(False)
assert ran == [1], "after a refresh, and what goes wrong stays there"
print("OK: from Settings, and after a refresh")

print("\nALL CASES PASSED")
