"""
The Tech 1 item in a Tech 2 one, as a job of its own on the Build Plan
(build_plan._attach_materials, 2026-12-25). The profit of a line counted
building it while the line said to buy forty; or, with a station to look for
the blueprint at, had the minerals for it on the list and not a word about the
job. What it must not do: tell him to buy what is in a job already, start the
Tech 2 job before the parts are there, or change its mind when the prices are
an hour old.
"""
import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import app as flaskapp
import build_plan
import db
import industry_calculator as ic
import my_jobs
import restock
import station_trading as st
import what_to_start

ANN, HOME, AWAY = 1, 60011866, 60008494
IRON, GUN, GUN2, RAM, COIL, PIN, SHOE = 34, 200, 300, 400, 250, 251, 500
names = {PIN: "Pin", IRON: "Iron", GUN: "Gun I", GUN2: "Gun II", RAM: "R.A.M.", COIL: "Coil", SHOE: "Shoe II", 35: "Steel"}
bp = lambda item: item + 1000
db.register_character(ANN, "Ann", is_primary=True)
conn = db.get_connection()
conn.executemany("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, 30002659, 0)", ((HOME, "Dodixie IX"), (AWAY, "Amarr VIII")))
conn.executemany("INSERT INTO items (type_id, name) VALUES (?, ?)", [*names.items(), *((bp(t), n + " Blueprint") for t, n in names.items())])
conn.executemany("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (?, ?, ?, ?, ?)",
                 [(bp(GUN), 1, GUN, 1, None), (bp(GUN2), 1, GUN2, 1, None), (bp(RAM), 1, RAM, 100, None), (bp(COIL), 1, COIL, 1, None),
                  (bp(PIN), 1, PIN, 1, None), (bp(SHOE), 1, SHOE, 1, None), (bp(GUN), 8, bp(GUN2), 10, 0.5)])
conn.executemany("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, 1, ?, ?)",
                 [(bp(GUN), IRON, 100), (bp(GUN2), GUN, 1), (bp(GUN2), 35, 10), (bp(GUN2), RAM, 1), (bp(RAM), IRON, 50), (bp(COIL), IRON, 10),
                  (bp(PIN), IRON, 1), (bp(SHOE), RAM, 2)])
conn.executemany("INSERT INTO sde_blueprints (blueprint_type_id, max_production_limit) VALUES (?, 1000)", [(bp(t),) for t in names])
conn.executemany("INSERT INTO sde_activity_times (blueprint_type_id, activity_id, seconds) VALUES (?, 1, 3600)", [(bp(GUN),), (bp(GUN2),), (bp(RAM),)])
conn.commit()
ic.pricing.get_adjusted_prices = lambda *a, **k: {t: 1.0 for t in names}
ic.pricing.get_cost_index = lambda *a, **k: 0.0
ic.pricing.get_facility_tax_rate = ic.pricing.get_scc_surcharge_rate = lambda: 0.0
ic.get_sell_fee_rate = ic.pricing.get_sell_fee_rate = lambda location_id=None: (0.0, 0.0, 0.0, "none")
slots = {"manufacturing": 10}
ic.get_job_slot_status = lambda who: {f"{pool}_slots_{what}": slots["manufacturing"] if what != "used" else 0 for pool in ("manufacturing", "science") for what in ("free", "total", "used")}
book = {}
# As they are between five minutes and an hour after they came in.
st.peek_full_hub_caches = lambda: None
st.peek_recent_hub_caches = lambda: {"Dodixie": book} if book else None
flaskapp.set_default_hub("Jita")
db.set_build_plan_price_hub("Nowhere")
assert build_plan.price_hub() == "Jita", "one there isn't any more"
db.set_build_plan_price_hub("Dodixie")
ids = iter(range(1, 9999))


def on_sale(**prices):
    book.clear()
    for name, price in {"iron": 10.0, "steel": 100.0, "gun": 5000.0, "gun2": 90000.0, "ram": 1.0, "coil": 9.0, "pin": 9.0, **prices}.items():
        type_id = {"iron": IRON, "steel": 35, "gun": GUN, "gun2": GUN2, "ram": RAM, "coil": COIL, "pin": PIN}[name]
        book[type_id] = {"liquid": True, "buy": [], "sell": [] if price is None else [
            {"price": price, "location_id": HOME, "volume_remain": 10 ** 9, "order_id": type_id}]}


def blueprint(item, runs=-1, me=0, place=HOME):
    conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) "
                 "VALUES (?, ?, ?, ?, ?, ?, 0, ?)", (number := next(ids), ANN, bp(item), place, -1 if runs < 0 else -2, me, runs))
    conn.commit()
    return number


def hangar(item, units, place=HOME):
    conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_singleton) "
                 "VALUES (?, ?, ?, ?, 'Hangar', 'station', ?, 0)", (next(ids), ANN, item, place, units))
    conn.commit()


def job(item, runs, status="active", blueprint_id=0, activity=1):
    conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, blueprint_id, blueprint_type_id, product_type_id, runs, status, "
                 "start_date, end_date, facility_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '2026-12-20T00:00:00Z', ?, ?)",
                 (next(ids), ANN, activity, blueprint_id, bp(item), item, runs, status, "2026-12-21T00:00:00Z" if status == "delivered" else "2099-01-01T00:00:00Z", HOME))
    conn.commit()


def clear(*tables):
    for table in tables:
        conn.execute(f"DELETE FROM {table}")
    conn.commit()


def lines(**how):
    return {item["name"]: item["steps"] for item in build_plan.get_plan(with_materials=True, **how)}


def told(step):
    """What it says of each material: (from stock, coming, to build, to buy)."""
    return {m["name"]: (m["from_stock"], m["coming"], m["to_build"], m["to_buy"]) for m in step["materials"]}


print("=" * 72)
print("1. A job of its own, before the one that needs it")
print("=" * 72)
on_sale()
job(COIL, 1, status="delivered")                    # the only thing he ever built, and where
gun_original = blueprint(GUN)
for _ in range(5):
    blueprint(GUN2, runs=10)
plan_line = build_plan.add_item(GUN2, 50)
first, second = lines()["Gun II"]
assert first["part"] == {"type_id": GUN, "name": "Gun I", "me": 0, "units": 50, "buy_cost": 250000.0, "build_cost": 50000.0}, first["part"]
assert first["blueprint_type_id"] == bp(GUN) and first["runs"] == 50 and first["detail"] == "50 runs of Gun I" and told(first) == {"Iron": (0, 0, 0, 5000)}
assert first["suggested"]["name"] == "Ann" and first["activity_label"] == "Manufacture" and first["job_count"]["jobs"] == 1 and first["seconds"] == 50 * 3600
assert told(second) == {"Gun I": (0, 0, 50, 0), "Steel": (0, 0, 0, 500), "R.A.M.": (0, 0, 0, 50)}, told(second)
assert second["to_buy_count"] == 2 and [m["name"] for m in second["waits_for"]] == ["Gun I"] and second["waiting_runs"] == 50 and not second.get("part")
assert first["waits_for"] == [] and first["waiting_runs"] == 0
on_sale(gun=1080.0)
alone, = lines()["Gun II"]
assert told(alone)["Gun I"] == (0, 0, 0, 50) and alone["waits_for"] == [], "7% less than buying them isn't worth a job"
on_sale(gun=None)
first, second = lines()["Gun II"]
assert first["part"]["units"] == 50 and first["part"]["buy_cost"] is None, "nobody is selling any: there is no other way"
on_sale()
conn.execute("UPDATE character_blueprints SET location_id = ? WHERE item_id = ?", (AWAY, gun_original))
conn.commit()
alone, = lines()["Gun II"]
assert told(alone)["Gun I"][3] == 50, "his blueprint for it is somewhere else"
best = blueprint(GUN, me=0)
conn.execute("UPDATE character_blueprints SET material_efficiency = 10, quantity = -2, runs = 3 WHERE item_id = ?", (gun_original,))
conn.commit()
first, second = lines()["Gun II"]
assert told(first) == {"Iron": (0, 0, 0, 5000)} and first["job_count_detail"] == "1 job", ("on the one that is there, not on a better one that isn't", first["job_count_detail"])
conn.execute("DELETE FROM character_blueprints WHERE item_id = ?", (best,))
conn.execute("UPDATE character_blueprints SET location_id = ?, material_efficiency = 0, quantity = -1, runs = -1 WHERE item_id = ?", (HOME, gun_original))
conn.commit()
print("   when it is cheaper, at the station the line is built at")

print("=" * 72)
print("2. What he has, and what is in a job")
print("=" * 72)
hangar(GUN, 24)
first, second = lines()["Gun II"]
assert first["runs"] == 26 and told(second)["Gun I"] == (24, 0, 26, 0) and second["waiting_runs"] == 26
job(GUN, 20)
first, second = lines()["Gun II"]
assert first["runs"] == 6 and told(second)["Gun I"] == (24, 20, 6, 0) and second["waiting_runs"] == 26, told(second)
job(GUN, 100)
alone, = lines()["Gun II"]
assert told(alone)["Gun I"] == (24, 26, 0, 0) and alone["waiting_runs"] == 26, "all of them are coming: nothing to build and nothing to buy"
guns = build_plan.add_item(GUN, 100)
steps = lines()["Gun II"]
assert told(steps[-1])["Gun I"] == (24, 20, 6, 0), ("a hundred of the 120 are for the line that is about Gun I itself", told(steps[-1]))
build_plan.update_item(guns, target_quantity=200)
assert told(lines()["Gun II"][-1])["Gun I"] == (24, 0, 26, 0), "and it could do with more than there are"
twice = build_plan.add_item(GUN, 200)
assert told(lines()["Gun II"][-1])["Gun I"] == (24, 0, 26, 0), "nor two of them with more than that"
build_plan.delete_item(twice)
build_plan.update_item(guns, archived=True)
assert told(lines(include_archived=True)["Gun II"][-1])["Gun I"] == (24, 26, 0, 0), "an old line is waiting for nothing"
build_plan.delete_item(guns)
clear("character_assets")
conn.execute("DELETE FROM character_industry_jobs WHERE status = 'active'")
conn.commit()
job(GUN, 5, blueprint_id=gun_original)
alone, = lines()["Gun II"]
assert told(alone)["Gun I"] == (0, 5, 0, 45), "its blueprint is in a job: no other can start on it"
conn.execute("DELETE FROM character_industry_jobs WHERE status = 'active'")
conn.commit()
print("   comes off first, less what a line for the part itself is waiting for")

print("=" * 72)
print("3. The other parts he could build")
print("=" * 72)
blueprint(RAM)
on_sale(ram=1000.0)
shoes = build_plan.add_item(SHOE, 15)
blueprint(SHOE)
db.set_substitute_buildable_enabled(False)
assert [s["detail"] for s in lines()["Gun II"]] == ["50 runs of Gun I", "50 runs"], "not with 'Build parts' off. The Tech 1 item is anyway"
db.set_substitute_buildable_enabled(True)
plan = lines()
assert [s["detail"] for s in plan["Gun II"]] == ["50 runs of Gun I", "1 run of R.A.M., 100 of them", "50 runs"], [s["detail"] for s in plan["Gun II"]]
assert [m["name"] for m in plan["Gun II"][-1]["waits_for"]] == ["Gun I", "R.A.M."] and plan["Gun II"][-1]["to_buy_count"] == 1
shoe, = plan["Shoe II"]
assert told(shoe) == {"R.A.M.": (0, 0, 30, 0)} and shoe["waiting_runs"] == 15, ("the other 50 of that run will do", told(shoe))
build_plan.update_item(shoes, target_quantity=30)
part, shoe = lines()["Shoe II"]
assert part["part"]["units"] == 10 and told(shoe) == {"R.A.M.": (0, 0, 60, 0)}, told(shoe)
job(RAM, 1)
plan = lines()
assert told(plan["Gun II"][-1])["R.A.M."] == (0, 50, 0, 0) and told(plan["Shoe II"][-1]) == {"R.A.M.": (0, 50, 10, 0)}, "a hundred in a job, for the two of them"
conn.execute("DELETE FROM character_industry_jobs WHERE status = 'active'")
conn.commit()
build_plan.delete_item(shoes)
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, 1, ?, 1)", (bp(GUN), COIL))
blueprint(COIL)
on_sale(coil=9000.0, gun=90000.0)
steps = lines()["Gun II"]
assert [s["detail"] for s in steps] == ["50 runs of Coil", "50 runs of Gun I", "50 runs"] and told(steps[1])["Coil"] == (0, 0, 50, 0), "a part of the part, before it"
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, 1, ?, 1)", (bp(COIL), PIN))
blueprint(PIN)
on_sale(coil=9000.0, gun=90000.0, pin=900.0)
steps = lines()["Gun II"]
assert [s["detail"] for s in steps] == ["50 runs of Coil", "50 runs of Gun I", "50 runs"] and told(steps[0])["Pin"] == (0, 0, 0, 50), "and no further, like the list"
conn.execute("DELETE FROM sde_blueprint_materials WHERE material_type_id IN (?, ?)", (COIL, PIN))
conn.commit()
print("   as on the shopping list, and what one run has over covers the next line")

print("=" * 72)
print("4. Prices over an hour old, and none at all")
print("=" * 72)
on_sale()
book.clear()
alone, = lines()["Gun II"]
assert told(alone)["Gun I"] == (0, 0, 0, 50), "it was never priced: nobody knows"
db.save_build_economics(GUN2, "Dodixie", {"priced": True, "t1_built": {"type_id": GUN, "name": "Gun I"}})
first, second = lines()["Gun II"]
assert first["runs"] == 50 and first["part"]["build_cost"] is None and told(second)["Gun I"] == (0, 0, 50, 0), "as the line's profit was last worked out"
hangar(GUN, 50)
assert told(lines()["Gun II"][0])["Gun I"] == (50, 0, 0, 0), "when there is any to build"
clear("character_assets")
conn.execute("UPDATE character_blueprints SET location_id = ? WHERE item_id = ?", (AWAY, gun_original))
conn.commit()
assert len(lines()["Gun II"]) == 1, "and the blueprint is still there"
conn.execute("UPDATE character_blueprints SET location_id = ? WHERE item_id = ?", (HOME, gun_original))
conn.commit()
db.save_build_economics(GUN2, "Dodixie", {"priced": True, "t1_built": None})
assert len(lines()["Gun II"]) == 1, "it said to buy it"
db.save_build_economics(GUN2, "Dodixie", {"priced": True, "t1_built": {"type_id": GUN, "name": "Gun I"}})
conn.execute("UPDATE character_blueprints SET quantity = -2, runs = 49 WHERE item_id = ?", (gun_original,))
conn.commit()
assert len(lines()["Gun II"]) == 1, "49 runs on the copy don't make 50"
conn.execute("UPDATE character_blueprints SET runs = 50 WHERE item_id = ?", (gun_original,))
conn.commit()
assert len(lines()["Gun II"]) == 2
conn.execute("UPDATE character_blueprints SET quantity = -1, runs = -1 WHERE item_id = ?", (gun_original,))
conn.commit()
on_sale()
print("   the last answer stands")

print("=" * 72)
print("5. What the plan has a claim on")
print("=" * 72)
committed = {t: c["quantity"] for t, c in build_plan.committed_materials().items()}
assert committed == {IRON: 5000, 35: 500, RAM: 50}, ("the iron for the guns, and no guns", committed)
hangar(GUN, 24)
job(GUN, 20)
committed = {t: c["quantity"] for t, c in build_plan.committed_materials().items()}
assert committed == {GUN: 24, IRON: 600, 35: 500, RAM: 50}, ("those in the hangar, and iron for the last six", committed)
assert build_plan.committed_materials(exclude_product_type_ids=(GUN2,)) == {}
print("   is what the parts are made of")

print("=" * 72)
print("6. What can start now")
print("=" * 72)
free = {ANN: 10}
given, left, could = build_plan.hand_out(build_plan.get_plan(with_materials=True), (1,), free)
assert [(j["step"]["detail"], j["runs"]) for j in given] == [("6 runs of Gun I", 6), ("50 runs", 10), ("50 runs", 10)] and could == 3, (
    "two copies of ten runs have their guns, a third doesn't", [(j["step"]["detail"], j["runs"]) for j in given])
clear("character_assets")
conn.execute("DELETE FROM character_industry_jobs WHERE status = 'active'")
conn.commit()
given, left, could = build_plan.hand_out(build_plan.get_plan(with_materials=True), (1,), free)
assert [j["step"]["detail"] for j in given] == ["50 runs of Gun I"] and left == {ANN: 9} and could == 1, "only the parts"
ic.scan_manufacturing_opportunities = lambda *a, **k: []
assert what_to_start.choose("Dodixie", character_id=ANN)["plan_jobs"] == 1, "and What to start keeps as many slots"
build_plan.update_item(plan_line, target_quantity=10)
hangar(GUN, 0)
rows = my_jobs.by_character("Dodixie")["characters"][0]["start"]
assert [(r["step"]["part"]["name"], r["runs"], r["jobs"]) for r in rows] == [("Gun I", 10, 1)], rows
hangar(GUN, 10)
build_plan.update_item(plan_line, target_quantity=20)
rows = my_jobs.by_character("Dodixie")["characters"][0]["start"]
assert [(bool(r["step"].get("part")), r["runs"], r["jobs"]) for r in rows] == [(True, 10, 1), (False, 10, 1)], "ten runs of the one are not ten runs of the other"
print("   the parts first, and then as much as there are parts for")

print("=" * 72)
print("7. How long it all takes")
print("=" * 72)


def lead(**how):
    """(hours from start to finish, what the last job waits for the longest and how many hours longer)"""
    item, = build_plan.get_plan(with_materials=True, **how)
    took = item["restock"]["lead_time"]
    return round(took["days"] * 24, 1), took["part"] and (took["part"]["name"], round(took["part"]["days"] * 24, 1))


def ends_in(hours):
    conn.execute("UPDATE character_industry_jobs SET end_date = strftime('%Y-%m-%dT%H:%M:%SZ', 'now', ?) WHERE status = 'active'", (f"{hours} hours",))
    conn.commit()

tables = "character_assets", "character_blueprints"
before = {table: conn.execute(f"SELECT * FROM {table}").fetchall() for table in tables}
clear("character_assets")
build_plan.update_item(plan_line, target_quantity=50)
assert lead() == (60.0, ("Gun I", 50.0)), ("fifty hours for the guns, and ten for the ten runs on each copy, side by side", lead())
job(GUN, 30)
ends_in(4)
conn.execute("UPDATE character_industry_jobs SET status = 'paused' WHERE status = 'active'")
job(GUN, 20)
ends_in(8)
assert lead() == (18.0, ("Gun I", 8.0)), ("they are in a job, with eight hours to go", lead())
job(GUN, 5)
conn.execute("UPDATE character_industry_jobs SET status = 'active' WHERE status = 'paused'")
ends_in(-3)
assert lead() == (10.0, None), ("ready to be collected is no wait", lead())
conn.execute("DELETE FROM character_industry_jobs WHERE status = 'active'")
hangar(GUN, 50)
assert lead() == (10.0, None), "and in the hangar even less"
clear("character_assets")
# No copies left: copying and inventing, with the guns built meanwhile.
conn.execute("DELETE FROM character_blueprints WHERE type_id = ?", (bp(GUN2),))
conn.executemany("INSERT INTO sde_activity_times (blueprint_type_id, activity_id, seconds) VALUES (?, ?, ?)",
                 [(bp(GUN), 5, 7200), (bp(GUN), 8, 14400)])
conn.commit()
steps = lines()["Gun II"]
kinds = [("part " if s.get("part") else "") + s["activity_label"] for s in steps]
assert kinds == ["Copy", "Invent", "part Manufacture", "Manufacture"], kinds
copying, inventing, guns, last = (s["seconds"] / 3600 for s in steps)
assert lead() == (max(copying + inventing, guns) + last, None) and copying + inventing > guns, (
    "the guns are done before the blueprints are", lead(), copying, inventing, guns, last)
conn.execute("UPDATE sde_activity_times SET seconds = 3600 WHERE activity_id = 8")
conn.commit()
steps = lines()["Gun II"]
copying, inventing, guns, last = (s["seconds"] / 3600 for s in steps)
assert copying + inventing < guns and lead() == (guns + last, ("Gun I", guns - copying - inventing)), (
    "and here the last job waits for the guns, after it has its blueprints", lead())
job(GUN, 100, activity=8)
ends_in(5)
conn.execute("UPDATE character_industry_jobs SET product_type_id = ? WHERE activity_id = 8", (bp(GUN2),))
conn.commit()
steps = lines()["Gun II"]
assert [s["runs"] for s in steps if s["activity_label"] == "Invent"] == [0], steps
db.save_build_economics(GUN2, "Dodixie", {"priced": True, "t1_built": None})
prices = dict(book)
book.clear()                            # and buying the guns
assert lead() == (5 + last, None), ("the invention has five hours to go, and nothing to start", lead())
conn.execute("UPDATE character_industry_jobs SET runs = 2 WHERE activity_id = 8")
conn.commit()
copying, inventing, last = (s["seconds"] / 3600 for s in lines()["Gun II"])
assert lead() == (copying + inventing + last, None), ("two of the ten attempts are running: the rest take longer", lead())
book.update(prices)
clear("build_economics_cache")
conn.execute("DELETE FROM character_industry_jobs WHERE status = 'active'")
made = lambda hours, name=None, *parts: {"activity_id": 1, "blueprint_type_id": 1, "seconds": hours * 3600, "parts": list(parts),
                                         **({"part": {"name": name}} if name else {})}
pin, barrel, sight = made(3, "Pin"), made(1, "Barrel"), made(2, "Sight")
barrel["parts"].append(pin)
took = restock.lead_time_days(None, [pin, barrel, sight, made(10, None, barrel, sight)])
assert round(took["days"] * 24, 6) == 14 and took["part"]["name"] == "Barrel", ("a pin, then a barrel, then the gun", took)
assert build_plan._new_batch(conn.cursor(), PIN, (), HOME)["steps"][0]["runs"] == 1, "at least one, of what he has never sold"
print("   what can run side by side does, and what is running has only the rest to go")

# With nothing left to start, and off the plan: the batch after this one, a
# week of what he sells.
for _ in range(9):
    blueprint(GUN2, runs=10)
conn.executemany("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
                 "VALUES (?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now', ?), ?, 60, 90000.0, 0, ?)",
                 [(500 + n, f"-{n} days", GUN2, HOME) for n in range(5)])         # 10 a day
conn.commit()
build_plan.update_item(plan_line, target_quantity=10)
job(GUN2, 10)
item, = build_plan.get_plan(with_materials=True)
assert item["steps"] == [] and lead() == (80.0, ("Gun I", 70.0)), ("70 guns, then ten hours", lead())
assert "restock" not in build_plan.get_plan(with_suggestions=False)[0], "nobody reads it there"
build_plan.delete_item(plan_line)
conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, blueprint_id, blueprint_type_id, product_type_id, runs, status, "
             "start_date, end_date, facility_id) VALUES (777, ?, 1, 0, ?, ?, 1, 'delivered', '2026-12-20T00:00:00Z', '2026-12-20T09:00:00Z', ?)",
             (ANN, bp(GUN2), GUN2, HOME))
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (600, '2026-12-01T00:00:00Z', ?, 60, 1.0, 1, ?)", (GUN2, HOME))
conn.execute("INSERT INTO flips (type_id, buy_transaction_id, sell_transaction_id, quantity, gross_profit, fees_total, net_profit, closed_date) "
             "VALUES (?, 600, 500, 60, 9e6, 0, 9e6, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))", (GUN2,))
conn.commit()
hangar(GUN2, 50)                        # five days of it, and ten more in a job
low = build_plan.restock_scope(price_hub="Dodixie")["suggestions"]
assert [(s["name"], round(s["restock"]["lead_time"]["days"] * 24)) for s in low] == [("Gun II", 80)], (
    "six days left is running low when it takes three and a third, and he wants three to spare", low)
on_sale(gun=100.0)
scope = build_plan.restock_scope(price_hub="Dodixie")
assert not scope["suggestions"] and scope["held_out"][0]["reason"] == "stock_fine", "and isn't, when the guns are cheap to buy"
on_sale()
print("   and so it does on Running low")
clear("character_assets", "character_blueprints", "flips", "transactions", "build_economics_cache")
conn.execute("DELETE FROM character_industry_jobs WHERE status = 'active' OR job_id = 777")
for table, rows in before.items():
    conn.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(rows[0]))})", rows)
conn.commit()
plan_line = build_plan.add_item(GUN2, 20)

print("=" * 72)
print("8. The pages")
print("=" * 72)
flaskapp.app.config["TESTING"] = True
clear("build_economics_cache")
st.peek_full_hub_caches = st.peek_recent_hub_caches
flaskapp._sde_data_present = lambda: True
flaskapp.get_or_refresh_character_data = flaskapp.refresh_in_background = lambda *a, **k: None
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200, "ttl_seconds": 300, "age_seconds": 5}
client = flaskapp.app.test_client()
flat = lambda url: " ".join(client.get(url).get_data(as_text=True).split())
html = flat("/plan")
assert 'title="Building them costs 10,000, buying them 50,000.">10 runs of Gun I <' in html and "20 runs of Gun II" in html and "waits for 10 Gun I to be built</span>" in html, html[html.find("runs of Gun I") - 200:][:900]
job(GUN, 4)
assert "waits for 10 Gun I, 4 of them in a job now</span>" in flat("/plan")
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
             "VALUES (500, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), ?, 300, 90000.0, 0, ?)", (GUN2, HOME))
conn.commit()
build_plan.update_item(plan_line, target_quantity=50)
conn.execute("UPDATE character_industry_jobs SET end_date = strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '12 hours') WHERE status = 'active'")
conn.commit()
takes = "What is left to start takes 1 day 22 h, 1 day 12 h of it waiting for the Gun I."
assert takes in flat("/plan"), flat("/plan").split("What is left to start")[1][:200]
clear("transactions")
assert "there is nothing to say about when to build more. " + takes in flat("/plan"), "also when he has never sold one"
build_plan.update_item(plan_line, target_quantity=20)
job(GUN, 6)
html = flat("/plan")
assert "waits for 10 Gun I, in a job now</span>" in html and "runs of Gun I <" not in html
hangar(35, 9999), hangar(RAM, 2020)
assert ">you have the rest</span>" in flat("/plan")
on_sale(ram=1000.0)
shoes = build_plan.add_item(SHOE, 1010)             # 2,000 of the R.A.M. there are left, and 20 to build
pair = flat("/plan").split(f'id="line-{shoes}"')[1].split('class="bar actions"')[0]
assert "waits for 20 R.A.M. to be built" in pair and "you have the rest" not in pair and "you have it all" not in pair, "there is no rest"
assert "you have the rest" not in flat("/jobs").split(">Shoe II</a>")[1].split("</tr>")[0]
build_plan.delete_item(shoes)
conn.execute("DELETE FROM character_industry_jobs WHERE status = 'active'")
conn.commit()
html = flat("/jobs")
assert '>Gun I</a> <span class="muted">for Gun II</span>' in html and '<span title="Gun II"><a' in html and ">you have the rest</span>" in html
build_plan.update_item(plan_line, build_location_id=HOME)
assert '<option value="">where I last built</option>' in flat("/plan")
on_sale(gun=990_000_000.0)
db.save_build_economics(GUN2, "Dodixie", {**db.get_build_economics([GUN2], "Dodixie")[GUN2], "built_parts": [{
    "type_id": GUN, "name": "Gun I", "saving": 989_999_000.0, "buy_cost": 990_000_000.0, "build_cost": 1000.0}]})
assert "No Gun I is for sale at a sensible price, so this counts building it." in flat("/plan"), "and nothing about saving a billion"
print("   say what is a part of what, and what it waits for")

print("\nALL CASES PASSED")
