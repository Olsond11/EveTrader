"""
Decryptors (2026-12-24): whether one is worth its price, which, and that it
goes along: in every figure of the row, on the shopping list, and on the Build
Plan with what it changes there.

One Tech 2 item that takes 100 parts at 1,000 and is invented with a datacore
at 100,000 and an even chance, one run to a copy; it sells for 350,000. No fees
anywhere, so everything can be worked out by hand:
    without       98,000 + 100,000 / 0.5  / 1   earns  52,000
    Parity        97,000 + 120,000 / 0.75 / 4   earns 213,000   at 20,000
    Symmetry      97,000 + 105,000 / 0.5  / 3   earns 183,000   at 5,000
    Process       95,000 + 105,000 / 0.55 / 1   earns  64,091   at 5,000
"""
import re

import test_support
test_support.install_stubs()
test_support.new_scratch_db()
test_support.block_market_prices()

import app as flaskapp
import build_plan
import db
import industry_calculator as ic
import my_jobs
import station_trading as st
from industry_calculator import decryptors as d

ANN, HOME, ELSEWHERE = 1, 60011866, 60011867
PARITY, SYMMETRY, PROCESS = (ic.DECRYPTORS[k]["type_id"] for k in ("parity", "symmetry", "process"))
db.register_character(ANN, "Ann", is_primary=True)
conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, 'Dodixie IX', 30002659, 0)", (HOME,))
conn.executemany("INSERT INTO items (type_id, name) VALUES (?, ?)", [
    (100, "Rig I Blueprint"), (200, "Rig II Blueprint"), (300, "Rig II"), (400, "Part"), (500, "Datacore"),
    *[(one["type_id"], one["name"]) for one in ic.DECRYPTORS.values()]])
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (8001, ?, 100, ?, -1, 10, 20, -1)", (ANN, HOME))
conn.executemany("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (?, ?, ?, ?, ?)",
                 [(200, 1, 300, 1, None), (100, 8, 200, 1, 0.5)])
conn.executemany("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, ?, ?, ?)",
                 [(200, 1, 400, 100), (100, 8, 500, 1)])
conn.execute("INSERT INTO sde_activity_times (blueprint_type_id, activity_id, seconds) VALUES (200, 1, 1000)")
conn.commit()
ic.pricing.get_adjusted_prices = lambda *a, **k: {400: 1.0, 500: 1.0}
ic.pricing.get_cost_index = lambda *a, **k: 0.0
ic.pricing.get_facility_tax_rate = ic.pricing.get_scc_surcharge_rate = lambda: 0.0
ic.get_sell_fee_rate = ic.pricing.get_sell_fee_rate = lambda *a, **k: (0.0, 0.0, 0.0, "none")
book = {}
st.peek_full_hub_caches = st.peek_recent_hub_caches = lambda *a, **k: {"Dodixie": book}

ic.market_browser.get_item_order_book = lambda type_id, hub, **k: {
    "sell_orders": (book.get(type_id) or {}).get("sell", []), "buy_orders": [], "best_sell": None}


def on_sale(prices, at=HOME):
    book.clear()
    for type_id, price in {300: 350000.0, 400: 1000.0, 500: 100000.0, **prices}.items():
        book[type_id] = {"liquid": True, "buy": [], "sell": [
            {"price": price, "location_id": at if type_id in prices else HOME, "volume_remain": 99999, "order_id": type_id}]}


def scan():
    row, = ic.scan_potential_inventions("Dodixie", character_id=ANN)
    return row

near = lambda got, want: abs(got - want) < 0.01
each = lambda r: r["net_margin"] / r["total_units_produced"]

print("=" * 72)
print("1. Which one, if any")
print("=" * 72)
on_sale({})
row = scan()
assert row["decryptor"] is None and near(each(row), 52000) and (row["chance"], row["final_runs"], row["final_me"]) == (0.5, 1, 2)
on_sale({PARITY: 20000.0, SYMMETRY: 5000.0, PROCESS: 5000.0})
row = scan()
assert row["decryptor"]["key"] == "parity" and near(each(row), 213000), (row["decryptor"], each(row))
assert (row["chance"], row["final_runs"], row["final_me"], row["final_te"], row["total_units_produced"]) == (0.75, 4, 3, 2, 4)
assert near(row["invention_cost"], 120000 / 0.75) and near(row["manufacturing_material_cost"], 4 * 97000), "every figure is with it"
assert row["decryptor"]["without"] == {"each": 52000.0, "chance": 0.5, "runs": 1}, row["decryptor"]
on_sale({PARITY: 500000.0, SYMMETRY: 5000.0, PROCESS: 5000.0})
assert scan()["decryptor"]["key"] == "symmetry" and near(each(scan()), 183000), "at that price another one is better"
on_sale({PROCESS: 5000.0})
assert scan()["decryptor"]["key"] == "process" and round(each(scan())) == 64091, "a better chance and less material, on as many runs"
on_sale({PROCESS: 9450.0})
assert scan()["decryptor"] is None and near(each(scan()), 52000), "8% more isn't worth another thing to buy"
on_sale({PARITY: 20000.0}, at=ELSEWHERE)
assert scan()["decryptor"] is None, "not for sale at the hub's own station"
assert d.is_better(-90, -100) and not d.is_better(-91, -100) and not d.is_better(0, 0) and d.is_better(1, 0)
assert d.best_guess(book, "Dodixie", 0.5, 1, 1, 1, 0, 9) is None
on_sale({PROCESS: 10.0, SYMMETRY: 10.0})
assert d.best_guess(book, "Dodixie", 0.5, 10, 100, 1000, 0, 2000) == "process", "three more on the ME beats two more runs when it is mostly material"
print("   by what one unit earns, at the hub's prices, and a tenth more at least")

d.set_used(False)
on_sale({PARITY: 20000.0})
assert scan()["decryptor"] is None
d.set_used(True)
assert scan()["decryptor"]["key"] == "parity"
print("   and not at all if he doesn't want them")

print("=" * 72)
print("2. The Build Plan")
print("=" * 72)
ic.get_job_slot_status = lambda who: {f"{pool}_slots_{what}": 3 for pool in ("manufacturing", "science") for what in ("free", "total", "used")}
line = lambda: build_plan.get_plan(with_materials=True, hub_name="Dodixie")[0]
steps = lambda: {s["activity_id"]: s for s in line()["steps"]}
needs = lambda step: {m["name"]: m["to_buy"] for m in step["materials"]}
plain = build_plan.add_item(300, 8)
s = steps()
assert s[8]["detail"].endswith("8 usable copies, no decryptor") and s[8]["runs"] == 16 and s[8]["decryptor"] is None and needs(s[8]) == {"Datacore": 16}, "eight copies of one run"
assert needs(s[1]) == {"Part": 784} and s[1]["invented"] == {"runs": 1, "me": 2, "te": 4}, "at the ME a copy comes out with, not at none"
assert near(s[1]["seconds"], 1000 * 0.96)
build_plan.update_item(plain, decryptor="parity")
s = steps()
assert s[8]["runs"] == 3 and s[5]["runs"] == 3 and "at 75.0% for 2 usable copies, one Parity Decryptor on each" in s[8]["detail"], s[8]["detail"]
assert needs(s[8]) == {"Datacore": 3, "Parity Decryptor": 3} and s[8]["suggested"]["reason"].startswith("75.0% success")
assert needs(s[1]) == {"Part": 776} and s[1]["invented"] == {"runs": 4, "me": 3, "te": 2}
assert near(s[1]["seconds"], 4 * 1000 * 0.98), "four runs to a job"
assert build_plan.committed_materials()[PARITY]["quantity"] == 3, "and what other lists may not count on"
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (8002, ?, 200, ?, -2, 0, 0, 1)", (ANN, HOME))
conn.commit()
assert steps()[1]["invented"] is None and needs(steps()[1]) == {"Part": 800}, "a copy he has is what it is"
conn.execute("DELETE FROM character_blueprints WHERE item_id = 8002")
conn.commit()
product = build_plan.add_from_build([{"product_type_id": 300, "quantity": 5, "decryptor": "symmetry"}])
assert product["already_planned"] and line()["decryptor"] == "parity"
build_plan.delete_item(plain)
build_plan.add_from_build([{"product_type_id": 300, "quantity": 8, "decryptor": "symmetry", "name": "Rig II"}])
assert line()["decryptor"] == "symmetry" and steps()[8]["runs"] == 6, "three copies of three runs"
print("   fewer attempts, one on each, and what the copies will be like")

flaskapp.app.config["TESTING"] = True
flaskapp._sde_data_present = lambda: True
flaskapp.get_or_refresh_character_data = flaskapp.refresh_in_background = lambda *a, **k: None
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200, "ttl_seconds": 300, "age_seconds": 5}
client = flaskapp.app.test_client()
flat = lambda r: " ".join(r.get_data(as_text=True).split())
economics = lambda: db.get_build_economics([300], "Dodixie")[300]
db.set_setting("default_hub", "Dodixie")
on_sale({PARITY: 20000.0, SYMMETRY: 5000.0})
html = flat(client.get("/plan"))
assert '<option value="symmetry" selected>Symmetry</option>' in html
assert near(economics()["per_unit_margin"], 183000), ("today's price of the parts, at the ME of the copies", economics()["per_unit_margin"])
item = line()["id"]
client.post("/plan/update", data={"item_id": item, "target_quantity": 8, "quantity_offset": 0, "decryptor": "parity"})
client.get("/plan")
assert line()["decryptor"] == "parity" and near(economics()["per_unit_margin"], 213000), "worked out again, though it was seconds ago"
client.post("/plan/update", data={"item_id": item, "target_quantity": 9, "quantity_offset": 0})
assert line()["decryptor"] == "parity" and line()["target_quantity"] == 9, "a form without the box leaves it alone"
client.post("/plan/update", data={"item_id": item, "decryptor": "nonsense"})
assert line()["decryptor"] is None
print("   and its profit is with it")

print("=" * 72)
print("3. The lists")
print("=" * 72)
sl = ic.get_invention_shopping_list([8001], "Dodixie", runs_by_item_id={8001: 3}, character_id=ANN, decryptor_by_item_id={8001: "parity"})
assert {m["name"]: m["quantity"] for m in sl["line_items"]} == {"Datacore": 3, "Parity Decryptor": 3} and sl["total_cost"] == 360000.0
assert sl["blueprints"][0]["decryptor"] == "Parity Decryptor"
sl = ic.get_invention_shopping_list([8001], "Dodixie", runs_by_item_id={8001: 3}, character_id=ANN)
assert {m["name"] for m in sl["line_items"]} == {"Datacore"} and sl["blueprints"][0]["decryptor"] is None
build_plan.delete_item(item)
html = flat(client.get("/production?activity=potential_inventions&hub=Dodixie"))
tag = html.split("One Parity Decryptor on every attempt")[1].split("</span>")[0]
assert "4 runs and ME 3, not 1 and ME 2, and the chance is 75%, not 50%" in tag and "earns 213,000 with it and 52,000 without" in tag and tag.endswith(">Parity")
assert 'name="decryptor_8001" value="parity"' in html and 'name="use_decryptors" checked' in html
form = {"hub": "Dodixie", "source_item_id": "8001", "runs_8001": "3"}
html = flat(client.post("/production/potential_inventions/shopping_list", data={**form, "decryptor_8001": "parity"}))
assert "3 attempts with Parity Decryptors" in html
assert "3 attempts with no decryptor" in flat(client.post("/production/potential_inventions/shopping_list", data={**form, "decryptor_8001": "nonsense"}))
for page in ("opportunities", "start", "start&side=invent", "manufacturing", "buildable", "material_buying", "lp_store"):
    assert 'name="use_decryptors" checked' in flat(client.get("/production?hub=Dodixie&activity=" + page)), page
client.post("/settings/use_decryptors", data={})
assert not d.are_used()
html = flat(client.get("/production?activity=potential_inventions&hub=Dodixie"))
assert "decryptor_8001" not in html and 'name="use_decryptors" onchange' in html
assert "/production" in client.post("/settings/use_decryptors", data={"use_decryptors": "on"}, headers={"Referer": "http://localhost/production?activity=start"}).headers["Location"]
assert d.are_used()
print("   on the row, on the shopping list, and off under Options")

print("=" * 72)
print("4. Which goes with which job, and onto the Build Plan")
print("=" * 72)
# The maintainer, 2026-12-26: "Does it make sense to have potential inventions have the
# option to add to jobs? Also the shopping list and job should show which
# decrypter goes with each job".
conn.executemany("INSERT INTO items (type_id, name) VALUES (?, ?)", [(101, "Gun I Blueprint"), (201, "Gun II Blueprint"), (301, "Gun II"),
                                                                  (102, "Shot I Blueprint"), (202, "Shot II Blueprint"), (302, "Shot II")])
conn.executemany("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (?, ?, ?, ?, ?)",
                 [(201, 1, 301, 1, None), (101, 8, 201, 1, 0.5), (202, 1, 302, 100, None), (102, 8, 202, 10, 0.4)])
conn.executemany("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, ?, ?, ?)",
                 [(201, 1, 400, 100), (101, 8, 500, 1), (202, 1, 400, 1), (102, 8, 500, 2)])
conn.executemany("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) "
                 "VALUES (?, ?, ?, ?, -1, 10, 20, -1)", [(8101, ANN, 101, HOME), (8102, ANN, 102, HOME)])
conn.commit()
three = {8001: "parity", 8101: "parity", 8102: "process"}
sl = ic.get_invention_shopping_list([*three], "Dodixie", runs_by_item_id={8001: 3, 8101: 7, 8102: 4}, character_id=ANN, decryptor_by_item_id=three)
lines = {m["name"]: m.get("for_jobs") for m in sl["line_items"]}
assert lines == {"Datacore": None, "Parity Decryptor": [{"name": "Rig II", "attempts": 3}, {"name": "Gun II", "attempts": 7}],
                 "Process Decryptor": [{"name": "Shot II", "attempts": 4}]}, lines
shot = sl["blueprints"][2]
assert (shot["product_type_id"], shot["product_name"], shot["decryptor_key"]) == (302, "Shot II", "process") and near(shot["chance"], 0.44), shot
assert shot["a_copy_makes"] == 1000, "ten runs of a hundred"
ticked = {"hub": "Dodixie", "source_item_id": ["8001", "8101", "8102"], "runs_8001": "3", "runs_8101": "7", "runs_8102": "4", "decryptor_8001": "parity",
          "decryptor_8101": "parity"}
page = flat(client.post("/production/potential_inventions/shopping_list", data=ticked))
assert '>for Rig II &times;3, Gun II &times;7</span></td>' in page and "Rig II &times;3; Gun II &times;7; Shot II &times;4</small>" in page
jobs = page.split('id="list-jobs"')[1].split("</table>")[0]
assert "<td>Gun II</td><td class=\"txt\">Gun I Blueprint</td><td>7</td> <td class=\"txt\"><strong>Parity Decryptor</strong></td> <td>75.0%</td>" in jobs, jobs
assert "<td>Shot II</td><td class=\"txt\">Shot I Blueprint</td><td>4</td> <td class=\"txt\"><span class=\"muted\">none</span></td> <td>40.0%</td>" in jobs, jobs
assert ">Jobs 3</button>" in page
button = page.split('action="/production/potential_inventions/plan"')[1].split("</form>")[0]
fields = dict(re.findall(r'name="(\w+)" value="([^"]*)"', button))
assert fields["invent_8102"] == "302:1000:0.4:Shot II" and fields["decryptor_8101"] == "parity" and "decryptor_8102" not in fields and fields["runs_8101"] == "7", fields

page = flat(client.post("/production/potential_inventions/plan", data={**fields, "source_item_id": ["8001", "8101", "8102"]}))
assert "Added to your build plan: Rig II x8, Gun II x20, Shot II x1,000." in page and 'id="list-jobs"' in page, "and the list is still there"
plan = {item["name"]: item for item in build_plan.get_plan(with_suggestions=False)}
assert {name: (item["target_quantity"], item["decryptor"], item["sell_hub"]) for name, item in plan.items()} == {
    "Rig II": (8, "parity", None), "Gun II": (20, "parity", None), "Shot II": (1000, None, None)}, "two successes of four runs in three attempts, five in seven, one in four"
assert [s["runs"] for name in ("Rig II", "Gun II") for s in plan[name]["steps"] if s["activity_id"] == 8] == [3, 7], "which is as many attempts again"
conn.executemany("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) "
                 "VALUES (?, ?, ?, ?, -2, 10, 20, 50)", [(9001, ANN, 100, HOME), (9101, ANN, 101, HOME), (9102, ANN, 102, HOME)])
conn.commit()
ic.get_job_slot_status = lambda who: {f"{pool}_slots_{what}": 0 if what == "used" else 9 for pool in ("manufacturing", "science") for what in ("free", "total", "used")}
start = {row["item"]["name"]: (row["doing"], row["decryptor"]) for row in my_jobs.by_character("Dodixie")["characters"][0]["start"]}
assert start == {"Rig II": ("Invent", "Parity Decryptor"), "Gun II": ("Invent", "Parity Decryptor"), "Shot II": ("Invent", None)}, start
page = flat(client.get("/jobs"))
assert page.count('Invent <span class="muted" title="One on every attempt.">with Parity Decryptor</span>') == 2 and page.count('Invent <span class="muted">with no decryptor</span>') == 1
for item in plan.values():
    build_plan.delete_item(item["id"])
print("   told on the list, by material and by job, on the plan and on Jobs")

on_sale({PARITY: 20000.0, 301: 350000.0, 302: 5000.0})
page = flat(client.get("/production?activity=potential_inventions&hub=Dodixie"))
assert 'name="invent_8102" value="302:1000:0.4:Shot II"' in page and 'formaction="/production/potential_inventions/plan"' in page
page = flat(client.post("/production/potential_inventions/plan", data={"hub": "Dodixie", "source_item_id": ["8101", "77", "8102"], "invent_8101": "301:4:0.75:Gun II",
                                                                         "invent_8102": "302:1000:0.4:Shot II", "runs_8101": "", "decryptor_8101": "nonsense", "sell_hub_8102": "Hek"}))
assert "Added to your build plan: Gun II x4, Shot II x1,000 for Hek." in page and 'id="list-jobs"' not in page and 'id="potential-inventions-form"' in page, "one success at the least"
assert "Tech 2 copies" not in page and {i["name"]: (i["decryptor"], i["sell_hub"]) for i in build_plan.get_plan(with_suggestions=False)} == {"Gun II": (None, None), "Shot II": (None, "Hek")}
assert "Already planned" in flat(client.post("/production/potential_inventions/plan", data={"hub": "Dodixie", "source_item_id": "8101", "invent_8101": "301:4:0.75:Gun II"}))
conn.execute("DELETE FROM build_plan_items")
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) VALUES (9201, ?, 201, ?, -2, 2, 4, 10)", (ANN, HOME))
conn.commit()
page = flat(client.post("/production/potential_inventions/plan", data={"hub": "Dodixie", "source_item_id": "8101", "invent_8101": "301:4:0.75:Gun II"}))
assert "Added to your build plan: Gun II x4. You have enough Tech 2 copies for Gun II already, so nothing has to be invented first." in page
page = flat(client.post("/production/potential_inventions/plan", data={"hub": "Dodixie"}))
assert "Tick at least one row to put it on your Build Plan." in page and "No blueprints were selected" not in page
page = flat(client.post("/production/potential_inventions/plan", data={"hub": "Dodixie", "tab": "start", "from_list": "1", "source_item_id": "8102", "invent_8102": "302:1000:0.4:Shot II", "sell_hub_8102": "Hek"}))
assert "Added to your build plan: Shot II x1,000 for Hek.</div>" in page and 'name="sell_hub_8102" value="Hek"' in page and '<input type="hidden" name="tab" value="start">' in page, "from What to start it goes back there"
assert '<td class="txt">Manufacture</td>' in flat(client.get("/jobs")), "the gun he has copies for, with nothing to say about decryptors"
print("   and straight from the table")

print("=" * 72)
print("5. What he adds himself gets the best one too")
print("=" * 72)
# 2026-12-29. A line from Running low, the Add box or a shopping list was to be
# invented without one, whatever would have paid.
from industry_calculator import build_economics
import restock
for table in ("build_plan_items", "build_economics_cache", "character_blueprints"):
    conn.execute(f"DELETE FROM {table}")
conn.executemany("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) "
                 "VALUES (?, ?, 100, ?, ?, 10, 20, ?)", [(8001, ANN, HOME, -1, -1), (9001, ANN, HOME, -2, 50)])
conn.commit()
warm = st.peek_recent_hub_caches
cold = lambda *a, **k: None
line = lambda: build_plan.get_plan(with_suggestions=False)[-1]
state = lambda: (line()["decryptor"], line()["decryptor_to_pick"])


def add(**more):
    conn.execute("DELETE FROM build_plan_items")
    conn.commit()
    client.post("/plan/add", data={"product_type_id": 300, "target_quantity": 8, **more})
    return state()


on_sale({PARITY: 20000.0, SYMMETRY: 5000.0})
assert add() == ("parity", False)
assert add(decryptor="symmetry") == ("symmetry", False), "Running low has said which already"
assert add(decryptor="nonsense") == ("parity", False)
on_sale({PROCESS: 9450.0})
assert add() == (None, False), "none is worth it, and that is an answer"
on_sale({PARITY: 20000.0})
build_plan.work_out_prices("Dodixie")
assert state() == (None, False), "which stays, like anything he picks himself"
client.post("/plan/update", data={"item_id": line()["id"], "decryptor": "best"})
assert state() == ("parity", False), "until he asks for the best one"
client.post("/plan/update", data={"item_id": line()["id"], "decryptor": ""})
build_plan.work_out_prices("Dodixie")
assert state() == (None, False), "and without is without"
d.set_used(False)
assert add() == (None, False), "he doesn't want them"
client.post("/plan/update", data={"item_id": line()["id"], "decryptor": "best"})
assert state() == ("parity", False), "but here he does"
d.set_used(True)
build_plan.add_from_build([{"product_type_id": 301, "quantity": 4, "decryptor": None}, {"product_type_id": 302, "quantity": 50}])
assert [(i["name"], i["decryptor"], i["decryptor_to_pick"]) for i in build_plan.get_plan(with_suggestions=False)[1:]] == [
    ("Gun II", None, False), ("Shot II", None, True)], "decided, and not: nobody is selling a shot, so it can't be told"
conn.execute("DELETE FROM build_plan_items")
conn.commit()
build_plan.add_from_build([{"product_type_id": 300, "quantity": 8}])
assert state() == ("parity", False)
print("   as soon as it is on the plan, unless he says which")

st.peek_recent_hub_caches = st.peek_full_hub_caches = cold
assert add() == (None, True) and line()["steps"][0]["detail"].endswith("usable copies, the best decryptor, picked once prices are loaded, on the 50 T1 copy runs you already hold")
html = flat(client.get("/plan"))
assert '<option value="best" selected>the best one</option> <option value="" >no decryptor</option>' in html
assert "decryptor still to be picked</a>" in flat(client.get("/jobs")) and "with no decryptor" not in flat(client.get("/jobs"))
st.peek_recent_hub_caches = st.peek_full_hub_caches = warm
build_plan.work_out_prices("Dodixie")
assert state() == ("parity", False) and near(db.get_build_economics([300], "Dodixie")[300]["per_unit_margin"], 213000), "loading the prices on any page"
assert '<option value="best" >the best one</option>' in flat(client.get("/plan"))
st.peek_recent_hub_caches = st.peek_full_hub_caches = cold
add()
asked, real = [], ic.market_browser.get_item_order_book
ic.market_browser.get_item_order_book = lambda type_id, hub, **k: asked.append(type_id) or (1 / 0 if type_id == SYMMETRY else real(type_id, hub, **k))
client.post("/plan/price", data={"price_hub": "Dodixie"})
assert state() == (None, True) and SYMMETRY in asked, "one that couldn't be looked up isn't one that isn't for sale"
ic.market_browser.get_item_order_book = real
client.post("/plan/price", data={"price_hub": "Dodixie"})
assert state() == ("parity", False), "Price now asks for what it needs"
st.peek_recent_hub_caches = st.peek_full_hub_caches = warm
print("   or as soon as there are prices to pick by")

build_plan.add_item(300, 8, decryptor=build_plan.BEST)
build_plan.add_item(400, 8, decryptor=build_plan.BEST)      # nothing that is invented
real, build_economics.best_decryptor = build_economics.best_decryptor, lambda *a, **k: 1 / 0
build_plan.pick_decryptors()
assert build_plan.get_plan(with_suggestions=False)[1]["decryptor_to_pick"], "a fault in it is no reason to lose the line"
build_economics.best_decryptor = real
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (8002, ?, 200, ?, -2, 2, 4, 20)", (ANN, HOME))
conn.commit()
build_plan.pick_decryptors()
two = lambda: build_plan.get_plan(with_suggestions=False)[1]
assert two()["decryptor_to_pick"], "he has the copies, so there is nothing to invent"
build_plan.update_item(two()["id"], target_quantity=30)
build_plan.pick_decryptors()
assert two()["decryptor"] == "parity" and not two()["decryptor_to_pick"], "until he wants more than those can make"
real, asked = build_plan.get_plan, []
build_plan.get_plan = lambda *a, **k: asked.append(1) or real(*a, **k)
build_plan.pick_decryptors()
assert not asked, "with only the part left there is nothing to look at"
build_plan.get_plan = real
conn.execute("DELETE FROM character_blueprints WHERE item_id = 8002")
cur = conn.cursor()
best = lambda **k: build_economics.best_decryptor(cur, 300, "Dodixie", **{"hub_caches": warm(), "location_id": HOME, **k})
on_sale({PARITY: 20000.0})
assert best() == (True, "parity") and build_economics.best_decryptor(cur, 400, "Dodixie", hub_caches=warm()) == (True, None)
on_sale({PARITY: 110000.0})
assert best() == (True, "parity") and best(sell_hub="Hek") == (False, None), "183,000 to 52,000; and nobody sells one at Hek"
on_sale({PROCESS: 5000.0, 302: 600.0})
assert build_economics.best_decryptor(cur, 302, "Dodixie", hub_caches=warm(), location_id=HOME) == (True, "process"), (
    "over the ten runs of a copy: 9,000 a run without, 12,409 with")
book.pop(400)
assert best() == (False, None), "with no price for the part"
print("   and when there is something to invent")

print("=" * 72)
print("6. Running low says it")
print("=" * 72)
import datetime
for table in ("build_plan_items", "build_economics_cache"):
    conn.execute(f"DELETE FROM {table}")
now = datetime.datetime.now(datetime.timezone.utc)
ago = lambda days: (now - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, blueprint_id, blueprint_type_id, product_type_id, runs, status, "
             "start_date, end_date, facility_id, cost) VALUES (50, ?, 1, 200, 200, 300, 1, 'delivered', '2026-10-01T00:00:00Z', '2026-10-01T04:00:00Z', ?, 0)", (ANN, HOME))
for back in range(1, 16):
    conn.executemany("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (?, ?, 300, 4, 1.0, ?, ?)",
                     [(back * 2, ago(back), 0, HOME), (back * 2 + 1, ago(back), 1, HOME)])
    conn.execute("INSERT INTO flips (type_id, buy_transaction_id, sell_transaction_id, quantity, gross_profit, fees_total, net_profit, closed_date) "
                 "VALUES (300, ?, ?, 4, 1.0, 0, 1.0, ?)", (back * 2 + 1, back * 2, ago(back)))
conn.commit()
restock.set_target_cover_days(7)


def low():
    row, = build_plan.restock_scope(price_hub="Dodixie")["suggestions"]
    return row


on_sale({PARITY: 20000.0, SYMMETRY: 5000.0})
r = low()
assert r["to_invent"] and r["decryptor"] == "parity" and near(r["economics"]["per_unit_margin"], 213000), r
worked_out = lambda: db.get_build_economics([300], "Dodixie")[300]["computed_at"]
before = worked_out()
assert low()["decryptor"] == "parity" and worked_out() == before, "once it knows which, there is nothing to work out again"
steps_of, real = [], build_plan._new_batch
build_plan._new_batch = lambda *a: steps_of.append(real(*a)["steps"]) or real(*a)
low()
build_plan._new_batch = real
assert [s["decryptor"] for s in steps_of[0] if s["activity_id"] == 8] == ["parity"], "how long a batch takes is with it"
pane = flat(client.get("/plan")).split('id="pane-low"')[1]
assert '<input type="hidden" name="decryptor" value="parity">' in pane and "A Parity Decryptor on every attempt is worth its price" in pane and ">Parity</span>" in pane
on_sale({PROCESS: 9450.0})
conn.execute("UPDATE build_economics_cache SET computed_at = 1000")
conn.commit()
r = low()
assert r["decryptor"] is None and near(r["economics"]["per_unit_margin"], 52000), "not at today's prices"
assert r["economics"]["material_cost"] == 98000, "at the ME an invented copy has"
on_sale({PARITY: 20000.0})
d.set_used(False)
conn.execute("UPDATE build_economics_cache SET computed_at = 1000")
conn.commit()
assert low()["decryptor"] is None
d.set_used(True)
assert low()["decryptor"] == "parity"
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (8002, ?, 200, ?, -2, 2, 4, 200)", (ANN, HOME))
conn.commit()
r = low()
assert not r["to_invent"] and r["decryptor"] is None and 'name="decryptor" value' not in flat(client.get("/plan")).split('id="pane-low"')[1], "he has copies for all of them"
print("   and the line it makes has it")

print("\nALL CASES PASSED")
