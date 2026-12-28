"""
The Jobs page (2026-12-24): every character's slots, one login at a time. What
has finished, what the Build Plan has for the free slots and who starts it,
what is running; and the message when a job ends.
"""
import datetime
import sys
import threading
import types

import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import app as flaskapp
import app_window
import build_plan
import db
import industry_calculator as ic
import my_jobs

ANN, BEN, CAT, GONE, CORP, HOME = 1, 2, 3, 4, 98000001, 60011866
MAKE, ME, COPY, INVENT = 1, 4, 5, 8
INDUSTRY, ELECTRONICS = 3380, 11453
NOW = datetime.datetime(2026, 12, 24, 18, 0, tzinfo=datetime.timezone.utc).timestamp()
conn = db.get_connection()
for who, name, active in ((ANN, "Ann", 1), (BEN, "Ben", 1), (CAT, "Cat", 1), (GONE, "Gone", 0)):
    db.register_character(who, name, is_primary=who == ANN)
    conn.execute("UPDATE characters SET is_active = ? WHERE character_id = ?", (active, who))
    conn.commit()
conn.execute("INSERT INTO corporations (corporation_id, name, fetched_at) VALUES (?, 'Test Corp', 1)", (CORP,))
conn.execute("UPDATE characters SET corporation_id = ?", (CORP,))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, 'Aufay V - Moon 1 - Office', 30002641, 0)", (HOME,))
items = {10: "Railgun I", 11: "Railgun II", 12: "Ammo", 13: "Scanner II", 110: "Railgun I Blueprint", 111: "Railgun II Blueprint", 112: "Ammo Blueprint",
         113: "Scanner II Blueprint", 114: "Scanner I Blueprint", 34: "Tritanium", 900: "Datacore", INDUSTRY: "Industry", ELECTRONICS: "Electronic Engineering",
         34204: "Parity Decryptor"}
conn.executemany("INSERT INTO items (type_id, name) VALUES (?, ?)", items.items())
conn.executemany("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (?, ?, ?, ?, ?)",
                 [(110, MAKE, 10, 1, None), (111, MAKE, 11, 1, None), (112, MAKE, 12, 100, None), (113, MAKE, 13, 1, None),
                  (110, INVENT, 111, 10, 0.5), (114, INVENT, 113, 10, 0.5)])
conn.executemany("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, ?, ?, ?)",
                 [(110, MAKE, 34, 10), (111, MAKE, 34, 100), (112, MAKE, 34, 1), (113, MAKE, 34, 7), (110, INVENT, 900, 2)])
conn.executemany("INSERT INTO sde_blueprints (blueprint_type_id, max_production_limit) VALUES (?, ?)", [(110, 50), (112, 30)])
conn.executemany("INSERT INTO sde_activity_skills (blueprint_type_id, activity_id, skill_type_id, level) VALUES (?, ?, ?, ?)",
                 [(111, MAKE, ELECTRONICS, 1), (113, MAKE, ELECTRONICS, 1), (110, INVENT, ELECTRONICS, 1)])
conn.executemany("INSERT INTO character_skills (character_id, skill_type_id, active_skill_level, trained_skill_level, skillpoints_in_skill) VALUES (?, ?, 0, ?, 0)",
                 [(ANN, ELECTRONICS, 5), (ANN, INDUSTRY, 5), (BEN, INDUSTRY, 5), (CAT, INDUSTRY, 1)])
conn.executemany("INSERT INTO sde_activity_times (blueprint_type_id, activity_id, seconds) VALUES (?, ?, ?)", [(110, MAKE, 3600), (112, MAKE, 60)])
conn.commit()
db.set_corp_assets_enabled(True)
slots = {ANN: (2, 2), BEN: (2, 1), CAT: (2, 1)}


def status(who):
    make, science = slots[who]
    used = [conn.execute(f"SELECT COUNT(*) FROM corporation_industry_jobs WHERE installer_id = ? AND status = 'active' AND activity_id {a}", (who,)).fetchone()[0]
            for a in ("= 1", "!= 1")]
    return {"manufacturing_slots_total": make, "manufacturing_slots_used": used[0], "manufacturing_slots_free": max(0, make - used[0]),
            "science_slots_total": science, "science_slots_used": used[1], "science_slots_free": max(0, science - used[1])}

ic.get_job_slot_status = status


def job(number, who, activity, blueprint, product, runs, hours, state="active", mine=False, place=HOME):
    """One that ends that many hours from now."""
    ends = datetime.datetime.fromtimestamp(NOW + hours * 3600, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    table, owner = ("character_industry_jobs", "character_id") if mine else ("corporation_industry_jobs", "installer_id")
    conn.execute(f"INSERT INTO {table} (job_id, {owner}, {'' if mine else 'corporation_id, '}activity_id, blueprint_type_id, blueprint_id, product_type_id, runs, "
                 f"status, start_date, end_date, facility_id) VALUES (?, ?, {'' if mine else f'{CORP}, '}?, ?, ?, ?, ?, ?, '2026-12-20T00:00:00Z', ?, ?)",
                 (number, who, activity, blueprint, 9000 + number, product, runs, state, ends, place))
    conn.commit()


def blueprint(number, type_id, runs=-1):
    conn.execute("INSERT INTO corporation_blueprints (item_id, corporation_id, type_id, location_id, location_flag, quantity, material_efficiency, "
                 "time_efficiency, runs) VALUES (?, ?, ?, ?, 'CorpSAG1', ?, 0, 0, ?)", (number, CORP, type_id, HOME, -1 if runs == -1 else -2, runs))
    conn.commit()


def clear():
    for table in ("corporation_industry_jobs", "character_industry_jobs", "corporation_blueprints", "build_plan_items", "character_assets"):
        conn.execute(f"DELETE FROM {table}")
    conn.commit()


print("=" * 72)
print("1. What is in the slots")
print("=" * 72)
job(1, ANN, MAKE, 112, 12, 20, -2)
job(2, ANN, MAKE, 110, 10, 5, 3)
job(3, BEN, INVENT, 110, 111, 8, 1.5)
job(4, BEN, ME, 110, None, 10, 30, place=1)
job(5, CAT, MAKE, 110, 10, 1, -1, state="paused")
job(6, CAT, MAKE, 110, 10, 1, 5, state="ready")            # EVE noticed before the clock did
job(7, 777, MAKE, 110, 10, 1, -5)                         # somebody else in the corporation
job(8, GONE, MAKE, 110, 10, 1, -5)
job(9, ANN, MAKE, 110, 10, 1, -9, state="delivered")
job(2, ANN, MAKE, 110, 10, 5, 3, mine=True)               # the same job through the other list
got = my_jobs.in_slots(NOW)
assert [j["job_id"] for j in got] == [1, 5, 3, 2, 6, 4], [j["job_id"] for j in got]
by = {j["job_id"]: j for j in got}
assert [j["job_id"] for j in got if j["finished"]] == [1, 6], "ended, or EVE says so; not one on hold"
assert (by[1]["name"], by[1]["makes"], by[1]["who"], by[1]["doing"], by[1]["place"]) == ("Ammo", 2000, "Ann", "Manufacture", "Aufay V - Moon 1 - Office")
assert (by[3]["name"], by[3]["makes"], by[3]["doing"]) == ("Railgun II Blueprint", None, "Invent")
assert (by[4]["name"], by[4]["doing"], by[4]["place"]) == ("Railgun I Blueprint", "ME research", None)
assert by[1]["seconds_left"] == -7200 and by[3]["seconds_left"] == 5400
my_jobs.time.time = lambda: NOW
assert my_jobs.how_many_finished() == 2
print("   finished, running, on hold; his characters' and nobody else's")

print("=" * 72)
print("2. What to start, and who")
print("=" * 72)
clear()
page = lambda: my_jobs.by_character("Dodixie", NOW)
who = lambda out: {c["name"]: c for c in out["characters"]}
started = lambda c: [(r["doing"], r["item"]["name"], r["jobs"], r["runs"]) for r in c["start"]]
job(1, ANN, MAKE, 112, 12, 20, -2)
job(2, ANN, MAKE, 110, 10, 5, 3)
job(3, ANN, COPY, 110, None, 1, -1)
blueprint(1, 112)
blueprint(2, 113, 10)
build_plan.add_item(12, 11000)                            # 2,000 are waiting to be collected: three jobs of thirty runs more
build_plan.add_item(13, 5)                                # only Ann can
out = page()
c = who(out)
assert [j["job_id"] for j in c["Ann"]["collect"]] == [1, 3] and [j["job_id"] for j in c["Ann"]["running"]] == [2]
assert c["Ann"]["manufacturing"] == {"total": 2, "free": 1, "spare": 0}, "the slot of the finished one is free once he has collected it"
assert c["Ann"]["science"] == {"total": 2, "free": 2, "spare": 2}
assert started(c["Ann"]) == [("Manufacture", "Scanner II", 1, 5)], "her slot is for what only she can build, though it is last on the plan"
assert started(c["Ben"]) == [("Manufacture", "Ammo", 2, 30)] and started(c["Cat"]) == [("Manufacture", "Ammo", 1, 30)], "the quicker one's slots first"
assert c["Ben"]["manufacturing"]["spare"] == 0 and c["Cat"]["manufacturing"]["spare"] == 1
assert (out["finished"], out["running"], out["next"]["job_id"], out["no_slot"]) == (2, 1, 2, 0)
assert c["Ben"]["start"][0]["seconds"] == 30 * 60 * 0.8 and c["Cat"]["start"][0]["seconds"] == 30 * 60 * 0.96, "each by their own skills"
conn.execute("UPDATE build_plan_items SET target_quantity = 20000 WHERE product_type_id = 12")
conn.commit()
out = page()
assert out["no_slot"] == 2 and started(who(out)["Cat"]) == [("Manufacture", "Ammo", 2, 30)], "six jobs, four slots"
slots.update({ANN: (4, 2), BEN: (0, 1), CAT: (0, 1)})
assert [r[1] for r in started(who(page())["Ann"])] == ["Ammo", "Scanner II"], "in the order of the plan"
slots.update({ANN: (1, 2), BEN: (2, 1), CAT: (2, 1)})
assert who(page())["Ann"]["manufacturing"]["free"] == 0
slots[ANN] = (2, 2)
print("   whoever can, what only one can first, in the slots there will be")

clear()
build_plan.add_item(11, 10)                               # one copy at one in two: two attempts
blueprint(3, 110)
c = who(page())
assert started(c["Ann"]) + started(c["Ben"]) + started(c["Cat"]) == [("Copy", "Railgun II", 1, 2)], "nothing to invent from yet"
assert not c["Ann"]["start"], "a copy anybody can make isn't hers to make: she is the only one who can invent"
blueprint(4, 110, 1)
c = who(page())
assert started(c["Ann"]) == [("Invent", "Railgun II", 1, 1)] and started(c["Ben"]) == [("Copy", "Railgun II", 1, 1)], "one attempt now, and a copy for the other"
job(1, BEN, ME, 110, None, 10, 5)
conn.execute("UPDATE corporation_industry_jobs SET blueprint_id = 3")
conn.commit()
c = who(page())
assert [started(c[n]) for n in ("Ann", "Ben", "Cat")] == [[("Invent", "Railgun II", 1, 1)], [], []], "an original in research can't be copied"
conn.execute("DELETE FROM corporation_industry_jobs")
conn.commit()
blueprint(5, 110, 5)
c = who(page())
assert started(c["Ann"]) == [("Invent", "Railgun II", 1, 2)], "on the bigger copy, in one job"
blueprint(6, 111, 10)
c = who(page())
assert started(c["Ann"]) == [("Manufacture", "Railgun II", 1, 10)], "and once there is a copy, it is built"
conn.execute("UPDATE build_plan_items SET archived_at = 1")
conn.commit()
assert not any(x["start"] for x in page()["characters"]), "not what he has put away"
print("   copy, invent, build: whichever step is next")

print("=" * 72)
print("3. The page")
print("=" * 72)
clear()
flaskapp.app.config["TESTING"] = True
flaskapp.get_or_refresh_character_data = flaskapp.refresh_in_background = lambda *a, **k: None
client = flaskapp.app.test_client()
flat = lambda url: " ".join(client.get(url).get_data(as_text=True).split())
html = flat("/jobs")
assert "Nothing is running on Ann." in html and "nav-count good" not in html.split("</style>")[-1]
assert "2 manufacturing slots and 2 science slots are still free." in html and "side=invent" in html
job(1, ANN, MAKE, 112, 12, 20, -2)
job(2, ANN, MAKE, 110, 10, 5, 3)
job(5, CAT, MAKE, 110, 10, 1, -1, state="paused")
blueprint(1, 112)
assert page()["next"]["job_id"] == 2, "not the one on hold, whose end has come and gone"
item = build_plan.add_item(12, 6000)
html = flat("/jobs")
assert "1 to collect" in html and "&times;2,000" in html and "2 h ago" in html and "in 3 h" in html and ">paused<" in html
assert 'waiting for you to collect them.">1</span>' in flat("/plan"), "the menu says so on every page"
assert f'href="/plan?added={item}">Ammo</a>' in html and "Copy 1 material to buy" in html and "40 Tritanium" in html
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_singleton) "
             "VALUES (1, ?, 34, ?, 'Hangar', 'station', 40, 0)", (ANN, HOME))
conn.commit()
assert "you have it all" in flat("/jobs")
slots.update({ANN: (1, 0), BEN: (0, 0), CAT: (0, 0)})
html = flat("/jobs")
assert "2 jobs on your Build Plan could start too, but no character who can run them has a slot left." in html and "Every slot Ben has is in use." in html, html[-3000:]
slots.update({ANN: (2, 2), BEN: (2, 1), CAT: (2, 1)})
print("   says it, for each of them")

print("=" * 72)
print("4. The message")
print("=" * 72)
clear()
told, pages = [], set()
app_window.notify = lambda title, text, page: (told.append((title, text)), pages.add(page))
job(1, ANN, MAKE, 112, 12, 20, -0.001)
job(2, BEN, INVENT, 110, 111, 8, -5)
my_jobs.tell_since(NOW - 30, NOW)
assert told == [("A job has finished", "Ann: Ammo, 2,000")] and pages == {"/jobs"}, (told, pages)
my_jobs.tell_since(NOW, NOW + 30)
assert len(told) == 1, "once"
job(9, ANN, MAKE, 110, 10, 1, 1 / 60)
my_jobs.tell_since(NOW + 30, NOW + 60)
my_jobs.tell_since(NOW + 60, NOW + 90)
assert told[1:] == [("A job has finished", "Ann: Railgun I, 1")], "to the second, and still once"
del told[1]
for n in range(3, 8):
    job(n, BEN, INVENT, 110, 111, 8, 1)
my_jobs.tell_since(NOW + 3590, NOW + 3620)
assert told[-1] == ("5 jobs have finished", "\n".join(["Ben: Railgun II Blueprint (Invent)"] * 4 + ["and 1 more"])), told[-1]
assert client.post("/settings/tell_when_jobs_finish", data={}).status_code == 302 and not my_jobs.is_telling()
my_jobs.tell_since(NOW - 30, NOW)
assert len(told) == 2, "not if he doesn't want them"
assert 'id="tell_when_jobs_finish" value="1" >' in flat("/settings")
client.post("/settings/tell_when_jobs_finish", data={"on": "1"})
assert my_jobs.is_telling() and 'id="tell_when_jobs_finish" value="1" checked>' in flat("/settings")
assert client.post("/settings/tell_when_jobs_finish", data={"try": "1"}).headers["Location"].endswith("/settings?shown=1") and len(told) == 3 and my_jobs.is_telling()
html = flat("/settings?shown=1")
assert "It is in the bottom right corner" in html and "Settings saved" not in html, "nothing was, and it should say where to look"
app_window.notify = lambda title, text, page: False
assert "error=" in client.post("/settings/tell_when_jobs_finish", data={"try": "1"}).headers["Location"], "and says when it can't"
print("   when one ends, once, four of them by name")

# The window it is shown in, against stand-ins for Windows Forms: what is asked
# of it and in what order. Only Windows can say what it looks like.
import importlib
importlib.reload(app_window)
calls = []


class Event:
    def __init__(self): self.handlers = []
    def __iadd__(self, handler): self.handlers.append(handler); return self
    def fire(self): [h(None, None) for h in list(self.handlers)]


class Part:
    made = []

    def __init__(self):
        self.Click, self.Tick, self.log, self.children = Event(), Event(), [], []
        self.Controls = types.SimpleNamespace(Add=self.children.append)
        self.Handle = types.SimpleNamespace(ToInt64=lambda: 4711)
        Part.made.append(self)

    def GetPreferredSize(self, room): return types.SimpleNamespace(Height=20 * len(self.Text.split(chr(10))))
    def Close(self): self.log.append("closed")
    def Dispose(self): self.log.append("gone")
    def Start(self): calls.append("clock")
    def Stop(self): self.log.append("stopped")
    def Show(self): raise AssertionError("that takes the keyboard from the game")


class Form(Part): pass
class Label(Part): pass
class Panel(Part): pass
class Timer(Part): pass


class Main:
    on_its_thread = 0
    def Invoke(self, call): Main.on_its_thread += 1; call()

box_of = lambda name: lambda *n: (name, *n)
system, drawing, windows, forms = (types.ModuleType(n) for n in ("System", "System.Drawing", "System.Windows", "System.Windows.Forms"))
system.Type, system.Func = object, {object: lambda f: f}
drawing.ColorTranslator = types.SimpleNamespace(FromHtml=lambda code: code)
drawing.Font, drawing.Point, drawing.Rectangle, drawing.Size = box_of("font"), box_of("point"), lambda *n: n, box_of("size")
drawing.FontStyle = types.SimpleNamespace(Bold="bold", Regular="regular")
forms.Form, forms.Label, forms.Panel, forms.Timer = Form, Label, Panel, Timer
forms.Cursors, forms.FormStartPosition = types.SimpleNamespace(Hand="hand"), types.SimpleNamespace(Manual="manual")
forms.FormBorderStyle = types.SimpleNamespace(**{"None": "none"})
forms.Screen = types.SimpleNamespace(FromControl=lambda form: types.SimpleNamespace(WorkingArea=types.SimpleNamespace(Right=5000, Bottom=1000)))
sys.modules.update({"System": system, "System.Drawing": drawing, "System.Windows": windows, "System.Windows.Forms": forms})
call = lambda name, answer=1: lambda handle, *rest: calls.append((name, handle.value, *(getattr(r, "value", r) for r in rest))) or answer
user32 = types.SimpleNamespace(GetDpiForWindow=lambda handle: 192, GetWindowLongW=call("get", 0x100), SetWindowLongW=call("set"),
                               ShowWindow=call("show"), SetWindowPos=call("place"))
app_window.ctypes = types.SimpleNamespace(windll=types.SimpleNamespace(user32=user32), c_void_p=app_window.ctypes.c_void_p)
app_window._windows_is_dark = lambda: True
show = lambda text="Ann: Ammo, 2,000": app_window.notify("A job has finished", text, "/jobs")
assert show() is False, "no window, no message"
mine = app_window._OPEN = app_window._AppWindow("http://x:5000", None)
opened = []
mine.handle, mine.window = 99, types.SimpleNamespace(native=Main(), load_url=opened.append)
assert show() is False, "nor before its first page"
mine.page_is_up = True
assert show("Ann: Ammo & more\nBen: Guns") is True and Main.on_its_thread == 1
box, clock = mine.message
labels = [p for p in Part.made if isinstance(p, Label)]
assert [p.Text for p in labels] == ["A job has finished", "Ann: Ammo & more\nBen: Guns"] and not any(p.UseMnemonic for p in labels)
x, y, width, height = box.Bounds
assert width == 680 and x + width == 5000 - 32 and y + height == 1000 - 32, ("twice the size on a screen at 200%, in the corner", box.Bounds)
assert labels[1].Location[2] > labels[0].Location[2] + 20 and height > labels[1].Location[2] + 40, "with room for both lines"
assert box.BackColor == app_window.MESSAGE_COLORS["dark"]["line"] and not box.ShowInTaskbar and box.StartPosition == "manual"
assert [c[0] if isinstance(c, tuple) else c for c in calls] == ["get", "set", "show", "place", "clock"], calls
assert calls[1] == ("set", 4711, -20, 0x100 | 0x08000000 | 0x80) and calls[2] == ("show", 4711, 4), "never the active window"
assert calls[3][:3] == ("place", 4711, app_window.ctypes.c_void_p(-1).value) and calls[3][-1] & 0x10, "over everything, and still not active"
show()
assert box.log == ["closed", "gone"] and clock.log == ["stopped", "gone"], "one at a time"
box, clock = mine.message
assert clock.Interval == app_window.MESSAGE_SECONDS * 1000
clock.Tick.fire()
assert box.log == ["closed", "gone"] and mine.message is None and not opened, "it goes by itself"
came = []
mine.bring_forward = lambda: came.append(1) or True
show()
[p for p in Part.made if isinstance(p, Label)][-1].Click.fire()
for thread in threading.enumerate():
    if thread.name == "open-page":
        thread.join(5)
assert came == [1] and opened == ["http://x:5000/jobs"] and mine.message is None, "clicking anywhere on it opens the page it is about"
Main.Invoke = lambda self, call: 1 / 0
assert show() is False, "Windows saying no stops nothing"
print("   in a window of its own that never takes the keyboard")

print("\nALL CASES PASSED")
