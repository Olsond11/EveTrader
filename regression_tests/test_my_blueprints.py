"""
the maintainer, 2026-12-29: "Can you give me a list of all the BPOs I own and their
research levels?", and then yes to a page that has it: my_blueprints.py and
Production, My blueprints.
"""
import datetime
import re
import time

import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import app as flaskapp
import app_routes.character_data as character_data
import db
import industry_calculator as ic
import my_blueprints as mb

refreshed = []
character_data.refresh_in_background = lambda *a, **k: None
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
flaskapp.refresh_in_background = lambda *a, **k: refreshed.append(1)

ANN, BEN, STRANGER, CORP = 1, 2, 77, 98000001
HOME, AWAY = 60011929, 60011866
NOW = time.time()
MAKE, TE, ME, COPY, INVENT = 1, 3, 4, 5, 8
BP = {name: 1000 + n for n, name in enumerate(("Ship", "Gun I", "Gun II", "Ammo", "Probe", "Damavik", "Winter Gun", "Formula"))}


def at(hours):
    return datetime.datetime.fromtimestamp(NOW + hours * 3600, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


db.register_character(ANN, "Ann", is_primary=True)
db.register_character(BEN, "Ben", is_primary=False)
conn = db.get_connection()
conn.execute("INSERT INTO corporations (corporation_id, name, fetched_at) VALUES (?, 'Test Corp', 1)", (CORP,))
conn.execute("UPDATE characters SET corporation_id = ?", (CORP,))
conn.executemany("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, 1, 0)",
                 ((HOME, "Aufay V - Moon 1 - Testing Facilities"), (AWAY, "Dodixie IX - Moon 20 - Plant")))
conn.executemany("INSERT INTO items (type_id, name) VALUES (?, ?)",
                 [(type_id, name if name == "Formula" else f"{name} Blueprint") for name, type_id in BP.items()]
                 + [(type_id - 900, name) for name, type_id in BP.items()])
conn.executemany("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity) VALUES (?, 1, ?, 1)",
                 [(type_id, type_id - 900) for name, type_id in BP.items() if name not in ("Winter Gun", "Formula")])
conn.commit()
number = iter(range(1, 999))


def own(name, me, te, quantity=-1, runs=-1, who=None, place=HOME):
    """One more blueprint, the corporation's unless it is somebody's own. Its item_id."""
    item_id = 5000 + next(number)
    whose, table = (CORP, "corporation") if who is None else (who, "character")
    conn.execute(f"INSERT INTO {table}_blueprints (item_id, {table}_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (item_id, whose, BP[name], place, quantity, me, te, runs))
    conn.commit()
    return item_id


def job(name, activity, item_id, start, end, runs=1, who=ANN, status="active"):
    conn.execute("INSERT INTO corporation_industry_jobs (job_id, corporation_id, installer_id, activity_id, blueprint_type_id, blueprint_id, runs, status, "
                 "start_date, end_date, facility_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (next(number), CORP, who, activity, BP[name], item_id, runs, status, at(start), at(end), HOME))
    conn.commit()


db.set_corp_assets_enabled(True)
names = lambda view, **k: [(r["name"], r["me"], r["te"]) for r in mb.listing(view, now=NOW, **k)["rows"]]

print("=" * 72)
print("1. Every original, one row each, and how far it is")
print("=" * 72)
everything = mb.listing(now=NOW)
assert everything["rows"] == [] and everything["originals"] == 0 and everything["not_known"] == []
ship = own("Ship", 10, 20)
gun, spare_gun = own("Gun I", 9, 0), own("Gun I", 10, 20, who=BEN, place=AWAY)
ammo, probe = own("Ammo", 10, 12), own("Probe", 0, 0, quantity=3)       # three as bought, still in one pile
got = mb.listing(now=NOW)
assert [(r["name"], r["me"], r["te"], r["copies"]) for r in got["rows"]] == [
    ("Ammo", 10, 12, 1), ("Gun I", 10, 20, 1), ("Gun I", 9, 0, 1), ("Probe", 0, 0, 3), ("Ship", 10, 20, 1)], got["rows"]
assert (got["originals"], got["done"], got["busy"], got["places"], got["owners"]) == (7, 2, 0, 2, 2), got
assert got["counts"] == {"originals": 7, "me": 4, "te": 5, "done": 2, "busy": 0, "copies": 0}, got["counts"]
assert mb.listing("nonsense", now=NOW)["view"] == mb.ORIGINALS
print("   seven, two of them there already")

print("=" * 72)
print("2. What each is doing, and what comes out of it")
print("=" * 72)
job("Gun I", ME, gun, -5, 24, runs=3)                       # from 9: there is nothing above 10
job("Ammo", TE, ammo, -5, 2, runs=3, who=BEN)               # two for a level
rows = {r["item_id"]: r for r in mb.listing("busy", now=NOW)["rows"]}
assert list(rows) == [ammo, gun], "what ends first is first"
assert (rows[gun]["job"]["doing"], rows[gun]["job"]["then"], rows[gun]["job"]["who"]) == ("ME research", "ME 10", "Ann")
assert (rows[ammo]["job"]["then"], rows[ammo]["job"]["who"], rows[ammo]["job"]["finished"]) == ("TE 18", "Ben", False)
assert abs(rows[gun]["job"]["seconds_left"] - 24 * 3600) < 5
done = {r["item_id"]: r["job"] for r in mb.listing("busy", now=NOW + 3 * 3600)["rows"]}
assert done[ammo]["finished"] and not done[gun]["finished"], "its time is up: collect it"
job("Ship", COPY, ship, -1, 7, who=STRANGER)
theirs = [r["job"] for r in mb.listing("busy", now=NOW)["rows"] if r["item_id"] == ship][0]
assert theirs["doing"] is None and theirs["who"] is None and abs(theirs["seconds_left"] - 7 * 3600) < 5, theirs
assert mb.listing(now=NOW)["busy"] == 3
conn.execute("UPDATE corporation_industry_jobs SET status = 'delivered' WHERE installer_id = ?", (STRANGER,))
conn.commit()
assert mb.listing(now=NOW)["busy"] == 2, "a job that is over holds nothing"
print("   to ME 10 by tomorrow; a corporation mate's job says it is one")

print("=" * 72)
print("3. What could be researched now, the one he builds most first")
print("=" * 72)
assert names("me") == [("Probe", 0, 0)], "the gun is being researched"
assert names("te") == [("Probe", 0, 0)]
low = own("Ship", 10, 4)                                    # another of it is at 20 already
quiet = own("Damavik", 8, 2)
job("Probe", MAKE, None, -100, -90, runs=5, status="delivered")
job("Probe", MAKE, None, -80, -70, runs=2, status="delivered")
job("Probe", MAKE, None, -60, -10, runs=9, status="cancelled")
job("Probe", MAKE, None, -200 * 24, -100 * 24, runs=9, status="delivered")      # long ago
job("Probe", INVENT, None, -60, -10, runs=9, status="delivered")
job("Ship", MAKE, None, -500, -100, runs=1, status="delivered")
assert names("te") == [("Probe", 0, 0), ("Damavik", 8, 2), ("Ship", 10, 4)], names("te")
rows = mb.listing("te", now=NOW)["rows"]
assert (rows[0]["lately_runs"], rows[0]["lately_seconds"]) == (7, 20 * 3600), rows[0]
assert [r["other"] for r in rows] == [False, False, True], "he can build with the other one"
assert names("me") == [("Probe", 0, 0), ("Damavik", 8, 2)]
assert not any(r["other"] for r in mb.listing(now=NOW)["rows"])
almost = own("Ammo", 9, 20)
assert names("done") == [("Gun I", 10, 20), ("Ship", 10, 20)] and names("me")[1:] == [("Damavik", 8, 2), ("Ammo", 9, 20)], "another ammo is at ME 10"
conn.execute("DELETE FROM corporation_blueprints WHERE item_id = ?", (almost,))
conn.commit()
print("   seven runs and twenty hours in ninety days")

print("=" * 72)
print("4. Copies of the same thing are one row")
print("=" * 72)
for runs in (10, 7):
    own("Gun II", 2, 4, quantity=-2, runs=runs)
taken = own("Gun II", 2, 4, quantity=-2, runs=3)
own("Gun II", 4, 4, quantity=-2, runs=1), own("Gun II", 2, 4, quantity=-2, runs=1, place=AWAY)
own("Gun II", 2, 4, quantity=-2, runs=1, who=BEN), own("Ship", 0, 0, quantity=-2, runs=-1)      # one of those that never run out
job("Gun II", MAKE, taken, -1, 5)
got = mb.listing("copies", now=NOW)
assert [(r["name"], r["me"], r["copies"], r["runs"], bool(r["job"])) for r in got["rows"]] == [
    ("Gun II", 4, 1, 1, False), ("Gun II", 2, 2, 17, False), ("Gun II", 2, 1, 3, True), ("Gun II", 2, 1, 1, False),
    ("Gun II", 2, 1, 1, False), ("Ship", 0, 1, None, False)], got["rows"]
assert got["counts"]["copies"] == 7 and got["originals"] == 9 and got["counts"]["busy"] == 3 and got["busy"] == 2, got
print("   two of them have 17 runs together, and the one in a job is by itself")

print("=" * 72)
print("5. What isn't there is said")
print("=" * 72)
own("Winter Gun", 0, 0, quantity=-2, runs=1), own("Formula", 0, 0, quantity=1)
got = mb.listing("copies", now=NOW)
assert got["not_known"] == ["Winter Gun Blueprint"], got["not_known"]
assert "Damavik" not in [name for name, _me, _te in names("originals", exclude_abyssal=True)]
db.set_corp_assets_enabled(False)
got = mb.listing(now=NOW)
assert [(r["name"], r["owner"]) for r in got["rows"]] == [("Gun I", "Ben")] and got["with_corp"] is False and got["not_known"] == []
db.set_corp_assets_enabled(True)
print("   one is newer than the app's list, and a reaction formula is no blueprint")

print("=" * 72)
print("6. The page")
print("=" * 72)
flaskapp._sde_data_present = lambda: True
client = flaskapp.app.test_client()


def page(show=None):
    answer = client.get("/production", query_string={"activity": "blueprints", "hub": "Dodixie", **({"show": show} if show else {})})
    assert answer.status_code == 200, answer.status_code
    return re.sub(r"\s+", " ", answer.get_data(as_text=True))


text = page()
assert refreshed == [1], "its jobs are as fresh as on the Jobs page"
assert 'aria-current="page">My blueprints</a>' in text and "9 originals: 2 fully researched, 2 in a job" in text
assert re.search(r'<option value="te" >TE to do, not in a job \(5\)</option>', text), "three of them the pile of probes"
assert f'activity=me&amp;hub=Dodixie&amp;blueprint_item_id={quiet}"' in text, "what researching it costs"
assert f'activity=me&amp;hub=Dodixie&amp;blueprint_item_id={gun}"' not in text, "not while it is in a job"
assert f'activity=manufacturing&amp;hub=Dodixie&amp;blueprint_item_id={gun}"' in text
assert "Research to ME 10, done <span" in text and "Winter Gun Blueprint" in text and "1 is new to EVE" in text
assert ">Runs left<" not in text and ">Doing now<" in text and ">Owner<" in text and ">Where<" in text
to_do = page("te")
assert "another is at TE 20" in to_do and ">Doing now<" not in to_do
assert ">Runs left<" in page("copies") and ">no limit<" in page("copies") and "Building, done <span" in page("busy")
conn.execute("UPDATE corporation_industry_jobs SET end_date = ? WHERE status = 'active'", (at(-1),))
conn.commit()
assert "Research to ME 10 is done: collect it" in page("busy")
db.set_corp_assets_enabled(False)
assert "is off under Options" in page()
conn.execute("DELETE FROM character_blueprints")
conn.commit()
assert "No blueprints yet" in page() and "the corporation's are left out" in page().replace("&#39;", "'")
db.set_corp_assets_enabled(True)
conn.execute("DELETE FROM corporation_blueprints WHERE material_efficiency < 10 OR time_efficiency < 20")
conn.commit()
assert "Nothing to start" in page("te") and "None." in page("copies")
assert client.get("/production").headers["Location"].endswith("show=copies"), "the menu goes back to where he was"
print("   six lists, what each is doing, and a way to what it costs")
conn.close()
print("All my_blueprints tests passed")
