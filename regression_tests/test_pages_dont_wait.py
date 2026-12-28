"""
Pages open at once and catch up afterwards (2026-12-22).

Opening the app used to mean waiting 44 to 52 seconds (the maintainer's log) for six
characters' data before the first page was drawn, and any page opened during
a later refresh waited for the rest of it. Now a page shows what is stored,
says it is updating, and brings in the new figures when they come: by
itself if nobody has touched the page, and by offering if they have.
"""
import threading
import time

import test_support
test_support.install_stubs()
test_support.new_scratch_db()
test_support.block_location_lookups()

import db
db.run_schema_migrations()

import app as flaskapp
import app_routes.character_data as cd
import undercut_check

conn = db.get_connection()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1, 'Trader', 1, 1, 0)")
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (2, 'Builder', 0, 1, 0)")
conn.commit()
conn.close()

gate, runs, answer = threading.Event(), [], {"problems": [], "finishes": True}


def slow_refresh(force_refresh):
    runs.append(force_refresh)
    gate.wait(20)
    cd._REFRESH["problems"] = list(answer["problems"])
    flaskapp._CHARACTER_DATA_CACHE.update(has_run=True, expires_at=time.time() + 300)
    return answer["finishes"]

cd._refresh_everything = slow_refresh
client = flaskapp.app.test_client()


def status():
    return client.get("/refresh/status").get_json()


def wait_until(running):
    for _ in range(200):
        if status()["running"] == running:
            return
        time.sleep(0.02)
    raise SystemExit(f"still not {'running' if running else 'finished'}: {status()}")

print("1. The page and the refresh")
started = time.time()
for path in ("/", "/orders", "/"):
    assert client.get(path).status_code == 200
assert time.time() - started < 10, "a page waited for the refresh"
wait_until(True)
time.sleep(0.1)
assert runs == [False], ("three pages want it; it runs once", runs)
assert client.post("/refresh").status_code == 302 and runs == [False], "pressing Refresh joins the one already running"
assert status() == {"running": True, "completed": 0, "problems": [], "seconds_since_sync": None}
gate.set()
wait_until(False)
after = status()
assert after["completed"] == 1 and after["seconds_since_sync"] < 5, after
print("   pages are drawn while it runs, and it runs once")
client.get("/")
time.sleep(0.1)
assert len(runs) == 1, "not due yet"
client.post("/refresh")
wait_until(False)
assert runs == [False, True], ("the button does it anyway", runs)
print("   not again until it is due, unless asked")

answer.update(problems=["orders"])
db.set_setting(cd.SYNCED_AT_SETTING_KEY, "1000")
client.post("/refresh")
wait_until(False)
assert status()["problems"] == ["orders"] and status()["seconds_since_sync"] > 1e6, (
    "a refresh that couldn't get the orders is not an update", status())
answer.update(problems=["login"], finishes=False)
n = status()["completed"]
client.post("/refresh")
wait_until(False)
assert status()["completed"] == n, "nothing was fetched, so there is nothing new to show"
print("   and only counts as an update if it was one")

cd._refresh_everything = lambda force: (_ for _ in ()).throw(RuntimeError("bug"))
client.post("/refresh")
wait_until(False)
cd._refresh_everything = slow_refresh
answer.update(problems=[], finishes=True)
print("   a crash in it doesn't leave the page saying 'updating' for ever")

db.set_setting(flaskapp.AUTO_REFRESH_SETTING_KEY, "0")
flaskapp._CHARACTER_DATA_CACHE["expires_at"] = 0
n = len(runs)
client.get("/")
time.sleep(0.1)
assert len(runs) == n
db.set_setting(flaskapp.AUTO_REFRESH_SETTING_KEY, "1")
print("   switched off means off")

print("2. The character picker keeps you where you are")
for path in ("/orders?show=undercut", "/plan", "/production?activity=me&hub=Jita", "/settings", "/contracts"):
    back = client.post("/settings/character", data={"character_id": "2"}, headers={"Referer": f"http://localhost{path}"})
    assert back.headers["Location"] == path, (path, back.headers["Location"])
for elsewhere in ("http://evil.example/orders", "http://localhost/refresh", "http://localhost/nothing", "junk"):
    back = client.post("/settings/character", data={"character_id": "2"}, headers={"Referer": elsewhere})
    assert back.headers["Location"] == "/", (elsewhere, back.headers["Location"])
print("   on any page of the app, and nowhere else")

print("3. Changing who trades")
flaskapp._CHARACTER_DATA_CACHE["expires_at"] = time.time() + 300
assert client.post("/characters/2/set_primary").headers["Location"] == "/characters", (
    "drawn at the address of the button, a reload would press it again")
assert flaskapp._CHARACTER_DATA_CACHE["expires_at"] == 0, "the orders on screen are the last character's"
client.post("/characters/1/set_primary")
print("   goes back to the page, and the next one fetches that character's orders")

print("4. In a real browser")
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    print("   SKIPPED: playwright isn't installed")
    raise SystemExit(0)
from werkzeug.serving import make_server

server = make_server("127.0.0.1", 0, flaskapp.app, threaded=True)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_port}"
said = "document.querySelector('.side-status').textContent"


def start_one():
    gate.clear()
    flaskapp._CHARACTER_DATA_CACHE["expires_at"] = 0

with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    start_one()
    page.goto(base + "/")
    assert page.evaluate(said).startswith("Updating"), page.evaluate(said)
    page.evaluate("window.same = true")
    gate.set()
    page.wait_for_function("window.same === undefined", timeout=15000)
    page.wait_for_function(f"{said} === 'Updated just now'")
    print("   untouched, it shows the new figures by itself")

    start_one()
    page.goto(base + "/orders")
    page.evaluate("window.same = true")
    page.mouse.wheel(0, 50)
    gate.set()
    page.wait_for_selector("#wallet-new:not([hidden])", timeout=15000)
    assert page.evaluate("window.same"), "it reloaded under someone who was using it"
    page.click("#wallet-new")
    page.wait_for_function("window.same === undefined")
    assert page.is_hidden("#wallet-new")
    print("   touched, it offers, and reloads when told to")

    start_one()
    page.goto(base + "/settings")
    page.evaluate("window.same = true")
    gate.set()
    page.wait_for_function(f"{said} === 'Updated just now'", timeout=15000)
    assert page.evaluate("window.same") and page.is_hidden("#wallet-new"), "nothing on this page comes from the wallet"
    print("   a page with nothing new to show is left alone")

    # The page this replaces could not be saved at all: see settings_save.
    page.fill("#hauler_max_cargo_m3", "61250")
    page.select_option("#default_hub", "Jita")
    page.click("#section-general button:has-text('Save')")
    page.wait_for_selector("text=Settings saved")
    assert page.input_value("#hauler_max_cargo_m3") == "61250" and page.input_value("#default_hub") == "Jita"
    page.click("#sections button:has-text('Undercut alerts')")
    page.fill("#undercut_tolerance_pct", "1.5")
    page.uncheck("#alert_respect_floor")
    page.click("#section-alerts button:has-text('Save')")
    page.wait_for_selector("text=Settings saved")
    assert page.input_value("#hauler_max_cargo_m3") == "61250", "one form's Save wiped the other's fields"
    assert page.input_value("#undercut_tolerance_pct") == "1.5" and not page.is_checked("#alert_respect_floor")
    print("   and the Settings page saves")
    bad = page.evaluate("""() => { const bad = [];
        document.querySelectorAll('input').forEach(e => { if (!e.validity.valid && !e.validity.valueMissing) bad.push(e.name + '=' + e.value); });
        return bad; }""")
    assert not bad, ("the browser refuses to submit a box it thinks is wrong", bad)
    assert not errors, errors
    browser.close()
server.shutdown()
print("ALL CASES PASSED")
