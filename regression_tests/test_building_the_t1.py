"""
the maintainer, 2026-12-24: "How does potential inventions weigh t2 items when I can
create the t1 cheaper? example is 425mm railgun 1 and 2."

It didn't, and looking at his example turned up three more things:

1. What the market can't supply was free. One T1 on sale at 2.8 million and
   ten needed came to 2.8 million.
2. A corp blueprint is stored at its Office, not at a station. The job page
   and Potential inventions took the install cost of the hub's system
   instead, and "build parts that save 10%" never found a corp blueprint.
3. That rule counted the stock of every character, whoever was building.
4. And the question itself: the T1 is built when that is cheaper. First on
   Potential inventions, and after he said yes to it on Opportunities, the
   job page and the Build Plan too.
5. The Build Plan took every job's install cost from the system he sells in.
6. "Yes price R.A.M as built": it couldn't price an item whose R.A.M. nobody
   was selling, though he makes them himself, 100 to a run.
"""
import test_support
test_support.install_stubs()
test_support.new_scratch_db()
test_support.block_market_prices({34: 5.0, 35: 10.0, 300: 900.0, 301: 1500.0, 500: 50.0})

import db
import industry_calculator as ic
import industry_calculator.substitution as substitution
import market_universe as mu
import report
import station_trading as st

CHAR, ALT, CORP = 1001, 1002, 98000001
DODIXIE, AUFAY, OFFICE, OTHER_OFFICE = mu.HUB_STATIONS["Dodixie"], 60011929, 1055882378119, 1055882378120
DODIXIE_SYSTEM, AUFAY_SYSTEM = mu.TRADE_HUB_IDS["Dodixie"]["system"], 30002641
TRIT, PYE, GUN1, GUN2, CORE = 34, 35, 300, 301, 500
BP1, BP2 = 1300, 1301

db.register_character(CHAR, "the maintainer Prime", is_primary=True)
db.register_character(ALT, "the maintainer Alt", is_primary=False)
conn = db.get_connection()
conn.executemany("INSERT INTO items (type_id, name) VALUES (?, ?)", (
    (TRIT, "Tritanium"), (PYE, "Pyerite"), (GUN1, "Gun I"), (GUN2, "Gun II"), (CORE, "Datacore"), (BP1, "Gun I Blueprint"),
    (BP2, "Gun II Blueprint"), (27, "Office"), (60, "Asset Safety Wrap")))
conn.executemany("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, ?, 0)", (
    (AUFAY, "Aufay V - Moon 1 - Testing Facilities", AUFAY_SYSTEM), (DODIXIE, "Dodixie IX - Moon 20 - Plant", DODIXIE_SYSTEM)))
conn.execute("INSERT INTO corporations (corporation_id, name, fetched_at) VALUES (?, 'Test Corp', 1)", (CORP,))
conn.execute("UPDATE characters SET corporation_id = ? WHERE character_id = ?", (CORP, CHAR))
conn.executemany("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) "
                 "VALUES (?, ?, ?, ?, ?)", ((BP1, 1, GUN1, 1, None), (BP2, 1, GUN2, 1, None), (BP1, 8, BP2, 10, 0.5)))
conn.executemany("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, ?, ?, ?)", (
    (BP1, 1, TRIT, 100), (BP2, 1, GUN1, 1), (BP2, 1, PYE, 10), (BP1, 8, CORE, 2)))
for system, making in ((DODIXIE_SYSTEM, 0.0776), (AUFAY_SYSTEM, 0.0349)):
    for activity in ("manufacturing", "invention", "copying"):
        conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, ?, ?, strftime('%s','now'))",
                     (system, activity, making))
conn.commit()


def corp_asset(item, type_id, place, kind="item", quantity=1, flag="CorpSAG1"):
    conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, location_flag, location_type, quantity, "
                 "is_singleton) VALUES (?, ?, ?, ?, ?, ?, ?, 0)", (item, CORP, type_id, place, flag, kind, quantity))
    conn.commit()


def corp_blueprint(item, type_id, place, me, quantity=-1, runs=-1):
    conn.execute("INSERT INTO corporation_blueprints (item_id, corporation_id, type_id, location_id, location_flag, quantity, "
                 "material_efficiency, time_efficiency, runs) VALUES (?, ?, ?, ?, 'CorpSAG1', ?, ?, 0, ?)",
                 (item, CORP, type_id, place, quantity, me, runs))
    conn.commit()


corp_asset(OFFICE, 27, AUFAY, "station", flag="OfficeFolder")
db.set_corp_assets_enabled(True)
order = lambda price, left, place=DODIXIE: {"price": price, "volume_remain": left, "location_id": place}
BOOK = {}


def on_sale(**guns):
    BOOK.clear()
    BOOK.update({TRIT: {"liquid": True, "sell": [order(5.0, 10 ** 9)]}, PYE: {"liquid": True, "sell": [order(10.0, 10 ** 9)]},
                 CORE: {"liquid": True, "sell": [order(50.0, 10 ** 6)]}, GUN2: {"liquid": True, "sell": [order(5000.0, 1)]}})
    if guns.get("t1"):
        BOOK[GUN1] = {"liquid": True, "sell": guns["t1"]}


st.peek_recent_hub_caches = st.peek_full_hub_caches = lambda *a, **k: {"Dodixie": BOOK}
ic.market_browser.get_item_order_book = lambda type_id, hub: {
    "sell_orders": BOOK.get(type_id, {}).get("sell", []), "buy_orders": [], "best_sell": None}
close = lambda a, b: abs(a - b) < 0.01

print("=" * 72)
print("1. What isn't for sale isn't free")
print("=" * 72)
on_sale(t1=[order(900.0, 2), order(1000.0, 1), order(1.0, 50, place=AUFAY)])
need = [{"type_id": GUN1, "name": "Gun I", "quantity": 10, "base_quantity": 10}]
(line,), total = ic.price_materials(need, "Dodixie", hub_caches={"Dodixie": BOOK})
assert close(total, 2 * 900 + 1000 + 7 * 1000) and close(line["line_cost"], total), (total, line)
assert close(line["market_unit_cost"], total / 10) and line["market_depth_short"] == 7
assert ic.short_parts([line]) == [{"name": "Gun I", "short": 7, "price": 1000.0, "none": False}]
elsewhere = ic.price_materials_cheapest_hub(need, "Dodixie")
assert close(elsewhere["total_cost"], total) and close(elsewhere["line_items"][0]["market_unit_cost"], total / 10)
(line,), total = ic.price_materials(need[:1], "Dodixie", hub_caches={"Dodixie": {}})
assert total == 0.0 and line["market_unavailable"], "none at all is still 'can't say', not a price"
print("   3 for sale and 10 needed: the other 7 at the dearest one, and marked")

print("=" * 72)
print("2. Where a corp blueprint is")
print("=" * 72)
corp_blueprint(1, BP1, OFFICE, me=10)
assert report.station_of(OFFICE) == AUFAY and report.station_of(DODIXIE) == DODIXIE and report.station_of(OTHER_OFFICE) == OTHER_OFFICE
assert ic._get_blueprint_system_id(OFFICE) == AUFAY_SYSTEM and ic._get_blueprint_system_id(OTHER_OFFICE) is None
job = ic.get_build_vs_buy(1, 1, "Dodixie", for_character_id=CHAR)
assert not job["system_id_is_estimated"], "it is at Aufay, and the job page has to know"
assert close(job["install_cost"], ic.estimate_install_cost(BP1, 1, AUFAY_SYSTEM)["total"])
assert job["install_cost"] < ic.estimate_install_cost(BP1, 1, DODIXIE_SYSTEM)["total"] * 0.7
(original,) = ic.list_owned_bpos_with_invention_potential(character_id=CHAR)
assert (original["location_id"], original["location_name"][:5], original["material_efficiency"]) == (AUFAY, "Aufay", 10), original
print("   at the station its Office is in: the job page's install cost, Potential inventions, its name")

cur = conn.cursor()
found = lambda at=AUFAY: substitution._owned_blueprints_for_products(cur, [GUN1], at, character_id=CHAR).get(GUN1)
assert found()["item_id"] == 1 and found()["location_id"] == AUFAY and found(DODIXIE) is None
conn.execute("DELETE FROM corporation_blueprints")
corp_blueprint(0, BP1, OFFICE, me=10, quantity=-2, runs=3)       # the first one it comes to
corp_blueprint(1, BP1, OFFICE, me=10)
assert found()["is_bpo"], "same research: the one that doesn't run out"
conn.execute("DELETE FROM corporation_blueprints")
corp_asset(70, 60, AUFAY, "station", flag="AssetSafety")
corp_blueprint(3, BP1, 70, me=10)
corp_asset(71, 27, 70)
corp_blueprint(4, BP1, 71, me=10)
assert found() is None, "in asset safety, or in something that is: nowhere he can use it"
conn.execute("DELETE FROM corporation_blueprints")
corp_blueprint(1, BP1, OFFICE, me=10)
print("   and the rule that builds parts finds it there, but not in asset safety")

print("=" * 72)
print("3. Whose minerals")
print("=" * 72)
on_sale(t1=[order(600.0, 1000)])
gun = {"type_id": GUN1, "name": "Gun I", "quantity": 10, "base_quantity": 10}
swap = lambda: substitution.price_with_substitutions([gun], "Dodixie", AUFAY, character_id=CHAR, substitute_buildable=True,
                                                     hub_caches={"Dodixie": BOOK})[3]
(before,) = swap()
assert close(before["materials_cost"], 900 * 5.0), ("ten at ME 10", before)
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_singleton) "
             "VALUES (900, ?, ?, ?, 'Hangar', 'station', 5000, 0)", (ALT, TRIT, AUFAY))
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_singleton) "
             "VALUES (901, ?, ?, ?, 'Hangar', 'station', 1, 0)", (CHAR, CORE, AUFAY))      # his hangar has been read
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
             "VALUES (1, '2026-12-01T00:00:00Z', ?, 5000, 1.0, 1, ?)", (TRIT, DODIXIE))
conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) VALUES (?, 1, 5000, 1.0, '2026-12-01T00:00:00Z')", (TRIT,))
conn.commit()
assert close(swap()[0]["materials_cost"], 900 * 5.0), "another character's Tritanium isn't his to build with"
conn.execute("UPDATE character_assets SET character_id = ? WHERE item_id = 900", (CHAR,))
conn.commit()
assert close(swap()[0]["materials_cost"], 900 * 1.0), "his own is, at what he paid"
conn.execute("DELETE FROM character_assets WHERE item_id = 900")
conn.commit()
print("   the builder's own, at what was paid for them")

print("=" * 72)
print("4. The T1 in a T2")
print("=" * 72)
rows = lambda: ic.scan_potential_inventions("Dodixie", character_id=CHAR)
install = ic.estimate_install_cost(BP1, 10, AUFAY_SYSTEM)["total"]
each = (900 * 5.0 + install) / 10

on_sale(t1=[order(each * 1.05, 1000)])
(bought,) = rows()
assert bought["built_parts"] == [] and not bought["short_parts"], "5% cheaper isn't worth a job"
on_sale(t1=[order(each * 2, 1000)])
(built,) = rows()
t1 = built["built_parts"][0]
assert (t1["name"], t1["runs"], t1["qty_needed"]) == ("Gun I", 10, 10) and close(t1["build_cost"], each * 10) and close(t1["saving"], each * 10)
assert close(built["manufacturing_material_cost"], 900 * 5.0 + 98 * 10.0), built["manufacturing_material_cost"]
assert close(built["manufacturing_install_cost"], install + ic.estimate_install_cost(BP2, 10, AUFAY_SYSTEM)["total"]), "both jobs"
parts = built["invention_cost"] + built["manufacturing_material_cost"] + built["manufacturing_install_cost"]
assert close(built["total_build_cost"], parts) and close(built["margin"], built["revenue"] - parts)
assert close(built["total_build_cost"], bought["total_build_cost"] - each * 10.5 + each * 10)
on_sale(t1=[order(each * 0.5, 3)])
(short,) = rows()
assert short["built_parts"] == [] and short["short_parts"][0]["short"] == 7, "short, and still cheaper to buy at that price"
on_sale()
(unbuyable,) = rows()
assert unbuyable["built_parts"][0]["saving"] is None and close(unbuyable["total_build_cost"], built["total_build_cost"]), "none for sale: built, not left out"

corp_blueprint(0, BP1, OTHER_OFFICE, me=0)
assert rows()[0]["built_parts"][0]["material_efficiency"] == 10, "the better researched one"
on_sale(t1=[order(each * 2, 1000)])
BOOK.pop(TRIT)
assert rows()[0]["built_parts"] == [], "a mineral with no price: can't say what building costs, so it is bought"
print("   built when it saves 10%, or when there is none to buy; both jobs paid for")

import app as flaskapp
import app_routes.production_routes  # noqa: F401
flaskapp.app.config["TESTING"] = True
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200, "ttl_seconds": 300}
client = flaskapp.app.test_client()
page = lambda: " ".join(client.get("/production?activity=potential_inventions&hub=Dodixie").get_data(as_text=True).split())
on_sale(t1=[order(each * 2, 1000)])
html = page()
assert "T1 built" in html and "Gun I &times;10 is built, not bought: " in html and "One more job, 10 runs." in html and ">short<" not in html
on_sale(t1=[order(each * 0.5, 3)])
html = page()
assert "T1 built</span>" not in html and "7 more Gun I needed than there are" in html
on_sale()
assert "No Gun I is for sale at Dodixie, so 10 are built, for" in page()
print("   and the row says so")


print("=" * 72)
print("5. Opportunities")
print("=" * 72)
conn.execute("DELETE FROM corporation_blueprints")
corp_blueprint(1, BP1, OFFICE, me=10)
corp_blueprint(20, BP2, OFFICE, me=2, quantity=-2, runs=10)
fee = lambda blueprint, runs, system=AUFAY_SYSTEM: ic.estimate_install_cost(blueprint, runs, system)["total"]
one = 90 * 5.0 + fee(BP1, 1)                                     # what building one of them costs him
opportunity = lambda name="Gun II": next((r for r in ic.scan_manufacturing_opportunities("Dodixie", character_id=CHAR)
                                          if r["product_name"] == name), None)
on_sale(t1=[order(one * 1.05, 1000)])
bought = opportunity()
assert bought["built_parts"] == [] and close(bought["install_cost"], fee(BP2, 1))
assert close(bought["material_cost"], one * 1.05 + 100.0), bought["material_cost"]
on_sale(t1=[order(one * 2, 1000)])
row = opportunity()
assert (row["built_parts"][0]["name"], row["built_parts"][0]["runs"]) == ("Gun I", 1) and close(row["built_parts"][0]["saving"], one)
assert close(row["material_cost"], 90 * 5.0 + 100.0) and close(row["install_cost"], fee(BP1, 1) + fee(BP2, 1)), row
assert close(row["build_cost"], bought["build_cost"] - one * 0.05) and row["net_margin"] > bought["net_margin"]
assert opportunity("Gun I")["built_parts"] == [], "it is a T1 item itself"
on_sale()
assert close(opportunity()["build_cost"], row["build_cost"]) and opportunity()["built_parts"][0]["saving"] is None, "used to be left out of the list"
on_sale(t1=[order(one * 2, 1000)])
conn.execute("UPDATE corporation_blueprints SET location_id = ? WHERE item_id = 1", (DODIXIE,))
conn.commit()
assert opportunity()["built_parts"] == [], "his blueprint for it is at another station"
conn.execute("UPDATE corporation_blueprints SET location_id = ? WHERE item_id = 1", (OFFICE,))
conn.execute("INSERT INTO corporation_industry_jobs (job_id, corporation_id, installer_id, activity_id, blueprint_id, blueprint_type_id, "
             "product_type_id, runs, status, start_date, end_date, facility_id) VALUES "
             "(1, ?, ?, 1, 1, ?, ?, 5, 'active', '2026-12-20T00:00:00Z', '2099-01-01T00:00:00Z', ?)", (CORP, CHAR, BP1, GUN1, AUFAY))
conn.commit()
assert opportunity()["built_parts"] == [], "it is in a job"
conn.execute("DELETE FROM corporation_industry_jobs")
conn.commit()
get = lambda url: " ".join(client.get(url).get_data(as_text=True).split())
html = get("/production?activity=opportunities&hub=Dodixie")
assert "Gun I is built, not bought: " in html and "One more job, 1 run." in html and html.count("T1 built</span>") == 1
db.set_substitute_min_saving(0.6)
assert opportunity()["built_parts"] == [] and "building it saves 60% or more" in get("/production?activity=opportunities&hub=Dodixie")
db.set_substitute_min_saving(0.1)
print("   the same: built when it saves enough, tagged, both jobs paid for")

print("=" * 72)
print("6. The job page")
print("=" * 72)
job = lambda **k: ic.get_build_vs_buy(20, 10, "Dodixie", for_character_id=CHAR, **k)
full = job()
assert {m["type_id"]: m["quantity"] for m in full["material_line_items"]} == {TRIT: 900, PYE: 98}, full["material_line_items"]
assert close(full["material_cost"], 900 * 5.0 + 98 * 10.0) and close(full["install_cost"], fee(BP2, 10)), full
assert close(full["built_parts"][0]["install_cost"], fee(BP1, 10)) and full["built_parts"][0]["runs"] == 10
assert close(full["build_cost"], full["material_cost"] + fee(BP2, 10) + fee(BP1, 10) + full["invention_cost"]), "both jobs"
typed = job(install_cost_override=1000.0)
assert close(typed["build_cost"], full["build_cost"] - fee(BP2, 10) + 1000.0), "what he types in is this job's, not the T1's"
html = get("/production?activity=manufacturing&hub=Dodixie&runs=10&blueprint_item_id=20")
assert "Gun I &times;10 is built, not bought: " in html and "T1's install cost" in html
on_sale(t1=[order(one * 0.5, 1000)])
assert job()["built_parts"] == [] and GUN1 in {m["type_id"] for m in job()["material_line_items"]}
html = get("/production?activity=manufacturing&hub=Dodixie&runs=10&blueprint_item_id=20")
assert "is built, not bought: " not in html and "T1's install cost" not in html
print("   its minerals in the list, its job beside this one's, and a typed-in cost leaves it alone")

print("=" * 72)
print("7. The Build Plan")
print("=" * 72)
from industry_calculator import build_economics
import build_plan
economics = lambda at=AUFAY, product=GUN2: build_economics.product_build_economics(
    cur, product, "Dodixie", material_efficiency=2 if product == GUN2 else 10, hub_caches={"Dodixie": BOOK}, character_id=CHAR, location_id=at)
on_sale(t1=[order(one * 2, 1000)])
e = economics(product=GUN1)
assert close(e["install_cost"], fee(BP1, 1)), "the station he builds at, not the one he sells at"
assert close(economics(None, GUN1)["install_cost"], fee(BP1, 1, DODIXIE_SYSTEM)), "nobody said where: the hub is all there is to go by"
e = economics()
assert close(e["material_cost"], 90 * 5.0 + 100.0) and close(e["install_cost"], fee(BP1, 1) + fee(BP2, 1)), e
assert close(e["build_cost"], e["material_cost"] + e["install_cost"] + e["invention_cost"]) and close(e["built_parts"][0]["saving"], one)
assert "requirements" not in e["built_parts"][0], "it is stored for every product"
assert economics(DODIXIE)["built_parts"] == [], "no blueprint for it there"

# One in the hangar, and Tritanium he paid less for. Neither is in the headline.
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_singleton) "
             "VALUES (902, ?, ?, ?, 'Hangar', 'station', 5000, 0)", (CHAR, TRIT, AUFAY))
conn.commit()
held = economics()
assert close(held["material_cost"], e["material_cost"]) and close(held["build_cost"], e["build_cost"]), "today's price, whatever he holds"
assert close(held["built_parts"][0]["saving"], one), "and that is what decides it too"
assert close(held["material_cost_basis"], 90 * 1.0 + 100.0) and close(held["build_cost_basis"], e["build_cost"] - 90 * 4.0), held
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_singleton) "
             "VALUES (903, ?, ?, ?, 'Hangar', 'station', 1, 0)", (CHAR, GUN1, AUFAY))
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
             "VALUES (2, '2026-12-02T00:00:00Z', ?, 1, 7.0, 1, ?)", (GUN1, DODIXIE))
conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) VALUES (?, 2, 1, 7.0, '2026-12-02T00:00:00Z')", (GUN1,))
conn.commit()
held = economics()
assert close(held["build_cost"], e["build_cost"]) and held["built_parts"][0]
assert close(held["material_cost_basis"], 7.0 + 100.0) and close(held["build_cost_basis"], 107.0 + fee(BP2, 1) + e["invention_cost"]), "that one is used: no T1 job"
print("   today's prices for its minerals, and what he paid only in the second figure")

priced = lambda at: build_economics.economics_for_products([GUN2], "Dodixie", me_by_product={GUN2: 2}, location_by_product={GUN2: at})[GUN2]
first = priced(AUFAY)
assert first["built_parts"][0] and first["location_id"] == AUFAY
again = priced(AUFAY)
assert again["computed_at"] == first["computed_at"], "ten minutes old at most is good enough"
moved = priced(DODIXIE)
assert moved["computed_at"] > first["computed_at"] and moved["built_parts"] == [], "but not when it is planned for another station"
print("   priced again when the station of the line changes")

conn.execute("INSERT INTO corporation_industry_jobs (job_id, corporation_id, installer_id, activity_id, blueprint_id, blueprint_type_id, "
             "product_type_id, runs, status, start_date, end_date, facility_id) VALUES "
             "(2, ?, ?, 1, 1, ?, ?, 5, 'delivered', '2026-12-01T00:00:00Z', '2026-12-02T00:00:00Z', ?)", (CORP, CHAR, BP1, GUN1, AUFAY))
conn.commit()
assert build_plan.last_built_location(cur, GUN2, (CORP,)) is None and build_plan.last_built_location(cur, None, (CORP,)) == AUFAY
build_plan.add_item(GUN2, 5)
db.set_build_plan_price_hub("Dodixie")
html = get("/plan")
assert "This counts building the Gun I too, which saves" in html and "Counted as built, not bought: Gun I." in html, "never built one, so: where he builds"
assert db.get_build_economics([GUN2], "Dodixie")[GUN2]["location_id"] == AUFAY
on_sale()
conn.execute("DELETE FROM build_economics_cache")
conn.commit()
assert "No Gun I is for sale, so this counts building it." in get("/plan")
conn.execute("UPDATE build_plan_items SET build_location_id = ?", (DODIXIE,))
conn.commit()
assert "so this counts building it" not in get("/plan") and "No Gun I is for sale" not in get("/plan")
assert db.get_build_economics([GUN2], "Dodixie")[GUN2]["location_id"] == DODIXIE, "the station he picked for the line"
print("   and the plan's page says so")

print("=" * 72)
print("8. A R.A.M., 100 to a run")
print("=" * 72)
RAM, BP3 = 400, 1400
conn.executemany("INSERT INTO items (type_id, name) VALUES (?, ?)", ((RAM, "R.A.M."), (BP3, "R.A.M. Blueprint")))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity) VALUES (?, 1, ?, 100)", (BP3, RAM))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, 1, ?, 2000)", (BP3, TRIT))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, 1, ?, 1)", (BP2, RAM))
conn.commit()
on_sale(t1=[order(one * 2, 1000)])
assert economics()["reason"].startswith("nobody is selling R.A.M. at Dodixie, and"), economics()
assert opportunity() is None and not rows(), "and so it wasn't in either list"
corp_blueprint(30, BP3, OFFICE, me=0)
each_ram = (2000 * 5.0 + fee(BP3, 1)) / 100         # 5.0 is today's Tritanium. What he holds cost him 1.0
now = economics()
assert close(now["material_cost"], e["material_cost"] + each_ram) and close(now["install_cost"], e["install_cost"]), (now, each_ram)
assert now["made_in_batches"] == ["R.A.M."] and now["built_parts"][0]["name"] == "Gun I"
assert close(now["material_cost_basis"], 7.0 + 100.0 + each_ram), "not out of stock the rest may be counting on"
assert economics(DODIXIE)["reason"].startswith("nobody is selling R.A.M. at Dodixie, and"), "he makes them at Aufay"
conn.execute("INSERT INTO corporation_industry_jobs (job_id, corporation_id, installer_id, activity_id, blueprint_id, blueprint_type_id, "
             "product_type_id, runs, status, start_date, end_date, facility_id) VALUES "
             "(3, ?, ?, 1, 30, ?, ?, 5, 'active', '2026-12-20T00:00:00Z', '2099-01-01T00:00:00Z', ?)", (CORP, CHAR, BP3, RAM, AUFAY))
conn.commit()
assert close(economics()["build_cost"], now["build_cost"]), "it costs the same while he is making some"
print("   counted at a hundredth of a run, install cost and all, also while he is making some")

conn.execute("DELETE FROM character_assets WHERE item_id = 903")            # the Gun I he had
conn.commit()
ram = lambda result: next(m for m in result["material_line_items"] if m["type_id"] == RAM)
full = job()
assert close(ram(full)["market_unit_cost"], each_ram) and close(ram(full)["line_cost"], each_ram * 10) and ram(full)["quantity"] == 10
assert close(full["material_cost"], sum(m["line_cost"] for m in full["material_line_items"])), "the table still adds up"
assert ">as built</span>" in get("/production?activity=manufacturing&hub=Dodixie&runs=10&blueprint_item_id=20")
assert close(opportunity()["build_cost"], opportunity()["material_cost"] + opportunity()["install_cost"] + opportunity()["invention_cost"])
assert opportunity()["built_parts"][0]["name"] == rows()[0]["built_parts"][0]["name"] == "Gun I", "these two stay in their lists"
for asked, counted in ((each_ram * 0.95, each_ram * 0.95), (each_ram * 1.05, each_ram * 1.05), (each_ram * 1.2, each_ram)):
    BOOK[RAM] = {"liquid": True, "sell": [order(asked, 1000)]}
    assert close(ram(job())["line_cost"], counted * 10), (asked, counted)
BOOK[RAM] = {"liquid": True, "sell": [order(each_ram * 1.2, 3)]}
assert ram(job())["market_depth_short"] == 0 and close(ram(job())["line_cost"], each_ram * 10), "nothing is short of what he makes"
print("   on every page, unless buying it is about as cheap")

db.set_build_plan_price_hub("Dodixie")
BOOK.pop(RAM)
conn.execute("UPDATE build_plan_items SET build_location_id = NULL")
conn.execute("DELETE FROM build_economics_cache")
conn.commit()
assert "Counted as built, not bought: Gun I, R.A.M.." in get("/plan")
read = ic.market_browser.get_item_order_book
def broken(type_id, hub):
    if type_id == GUN1:
        raise RuntimeError("EVE didn't answer")
    return read(type_id, hub)
ic.market_browser.get_item_order_book = broken
assert job()["built_parts"] == [] and next(m for m in job()["material_line_items"] if m["type_id"] == GUN1)["market_lookup_failed"]
ic.market_browser.get_item_order_book = read
print("   and a price nobody could look up isn't 'none for sale'")

print("=" * 72)
print("9. Its components")
print("=" * 72)
# The maintainer, 2026-12-27: "I know it take T1 if those are profitable to build, but
# what about smaller components?"
CHIP, BP4 = 410, 1410
conn.executemany("INSERT INTO items (type_id, name) VALUES (?, ?)", ((CHIP, "Chip"), (BP4, "Chip Blueprint")))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity) VALUES (?, 1, ?, 1)", (BP4, CHIP))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, 1, ?, 10)", (BP4, PYE))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, 1, ?, 30)", (BP2, CHIP))
conn.commit()
corp_blueprint(40, BP4, OFFICE, me=0)


def chips(price=None, t1=2.0):
    on_sale(t1=[order(one * t1, 1000)])
    if price:
        BOOK[CHIP] = {"liquid": True, "sell": [order(price, 10 ** 6)]}


names = lambda what: [part["name"] for part in what["built_parts"]]
chips(200.0)
db.set_substitute_buildable_enabled(False)
bought = opportunity()
assert names(bought) == names(rows()[0]) == names(job()) == names(economics()) == ["Gun I"], "only while he builds parts for his shopping lists"
assert "Its components count as bought. Tick" in get("/production?activity=opportunities&hub=Dodixie")
db.set_substitute_buildable_enabled(True)
built = opportunity()
assert names(built) == names(rows()[0]) == names(job()) == names(economics()) == ["Gun I", "Chip"], [p["name"] for p in built["built_parts"]]
# Thirty chips at 200, or thirty runs of ten Pyerite and their job.
assert close(built["build_cost"], bought["build_cost"] - 30 * 200.0 + 30 * 100.0 + fee(BP4, 30)) and close(
    built["install_cost"], fee(BP1, 1) + fee(BP2, 1) + fee(BP4, 30)), (built["build_cost"], bought["build_cost"])
assert [part["is_t1"] for part in built["built_parts"]] == [True, False]
html = get("/production?activity=opportunities&hub=Dodixie")
assert "T1 and parts built</span>" in html and "Chip &times;30 is built, not bought: " in html and "The same goes for its components" in html
chips(200.0, t1=0.1)
assert names(opportunity()) == ["Chip"] and ">parts built</span>" in get("/production?activity=opportunities&hub=Dodixie")
chips(105.0)
assert names(opportunity()) == ["Gun I"], "5% cheaper isn't worth a job"
chips()
assert names(opportunity()) == ["Gun I", "Chip"], "nobody is selling any: built, not left out"
chips(200.0)
full = job()
assert close(full["parts_install_cost"], fee(BP1, 10) + fee(BP4, 294)) and close(
    full["build_cost"], full["material_cost"] + fee(BP2, 10) + fee(BP1, 10) + fee(BP4, 294) + full["invention_cost"]), "all three jobs"
html = get("/production?activity=manufacturing&hub=Dodixie&runs=10&blueprint_item_id=20")
assert "Parts' install cost" in html and "Gun I &times;10 is built, not bought: " in html and "Chip &times;294 is built, not bought: " in html
e = economics()
assert close(e["install_cost"], fee(BP1, 1) + fee(BP2, 1) + fee(BP4, 30)) and not [p for p in e["built_parts"] if "requirements" in p]
conn.execute("DELETE FROM build_economics_cache")
conn.commit()
html = get("/plan")
saved = sum(part["saving"] for part in economics(product=GUN2)["built_parts"])
assert f"This counts building the Gun I and Chip too, which saves {saved:,.0f} ISK on each one." in html, html[html.find("This counts"):][:200]
steps = lambda: [(step["part"] or {}).get("name") for step in build_plan.get_plan(with_materials=True, hub_name="Dodixie")[0]["steps"]
                 if step["activity_id"] == 1 and "part" in step]
assert sorted(steps()) == ["Chip", "Gun I"], steps()
fresh, st.peek_recent_hub_caches = st.peek_recent_hub_caches, lambda *a, **k: None
assert sorted(steps()) == ["Chip", "Gun I"], "and with the prices gone, what the profit was worked out with"
db.set_substitute_buildable_enabled(False)
assert steps() == ["Gun I"]
db.set_substitute_buildable_enabled(True)
st.peek_recent_hub_caches = fresh
conn.execute("INSERT INTO corporation_industry_jobs (job_id, corporation_id, installer_id, activity_id, blueprint_id, blueprint_type_id, "
             "product_type_id, runs, status, start_date, end_date, facility_id) VALUES "
             "(4, ?, ?, 4, 40, ?, NULL, 10, 'active', '2026-12-25T00:00:00Z', '2099-01-01T00:00:00Z', ?)", (CORP, CHAR, BP4, AUFAY))
conn.commit()
assert names(opportunity()) == ["Gun I"], "its blueprint is being researched"
conn.execute("DELETE FROM corporation_industry_jobs WHERE job_id = 4")
conn.commit()
chips(200.0, t1=40.0)
assert "No Gun I is for sale at Dodixie at a sensible price, so it is built, for" in get("/production?activity=opportunities&hub=Dodixie")
print("   built when that saves enough, on every page, with a job of their own")

print("=" * 72)
print("10. What he has and nobody is selling")
print("=" * 72)
# It was free. 1,065 Phenolic Composites in the hangar, none for sale at
# Dodixie, and a component made of them looked like a 68% profit.
import datetime
conn.execute("UPDATE corporation_blueprints SET location_id = ? WHERE item_id = 40", (DODIXIE,))
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_singleton) "
             "VALUES (904, ?, ?, ?, 'Hangar', 'station', 100, 0)", (CHAR, CHIP, AUFAY))
conn.commit()
chips()
assert opportunity() is None, "nobody can say what these are worth"
yesterday = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)).date().isoformat()
conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume) "
             "VALUES (?, ?, ?, 400.0, 500.0, 300.0, 5, 50)", (mu.HUBS["Dodixie"], CHIP, yesterday))
conn.commit()
priced = lambda **k: ic.price_materials([{"type_id": CHIP, "name": "Chip", "quantity": 30}], "Dodixie", character_id=CHAR, **k)[0][0]
line = priced(hub_caches={"Dodixie": BOOK})
assert (line["untracked_unit_cost"], line["line_cost"], line["untracked_price_unavailable"]) == (500.0, 15000.0, False) and ic.unpriced([line]) == []
assert close(opportunity()["build_cost"], bought["build_cost"] - 30 * 200.0 + 30 * 500.0), "what people paid for one lately"
ic.market_browser.get_item_order_book = lambda type_id, hub: 1 / 0
line = priced()
assert line["untracked_price_unavailable"] and line["line_cost"] == 0.0 and ic.unpriced([line]) == ["Chip"], "one nobody could look up can be at the next refresh"
ic.market_browser.get_item_order_book = read
chips(200.0)
assert priced(hub_caches={"Dodixie": BOOK})["line_cost"] == 30 * 200.0
conn.execute("DELETE FROM market_history")
conn.execute("UPDATE corporation_blueprints SET location_id = ? WHERE item_id = 40", (OFFICE,))
conn.commit()
chips()
assert close(opportunity()["build_cost"], bought["build_cost"] - 30 * 200.0 + 30 * 100.0 + fee(BP4, 30)), "or what it costs him to make one"
conn.execute("INSERT INTO items (type_id, name) VALUES (430, 'Goo')")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, 1, 430, 1)", (BP4,))
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_singleton) "
             "VALUES (905, ?, 430, ?, 'Hangar', 'station', 9000, 0)", (CHAR, AUFAY))
conn.execute("UPDATE character_assets SET quantity = 0 WHERE item_id = 904")
conn.commit()
chips(200.0)
assert names(opportunity()) == ["Gun I"], "nobody knows what the Goo in a Chip is worth, so nobody knows that building it saves"
conn.execute("DELETE FROM sde_blueprint_materials WHERE material_type_id = 430")
conn.execute("DELETE FROM character_assets WHERE item_id = 905")
conn.execute("UPDATE character_assets SET quantity = 100 WHERE item_id = 904")
conn.commit()
print("   counts at what people last paid, or at what it costs him to make")

print("=" * 72)
print("11. A batch, and not one run times so many")
print("=" * 72)
conn.execute("UPDATE corporation_blueprints SET location_id = ? WHERE item_id = 40", (DODIXIE,))
conn.commit()
chips(200.0)
row = opportunity()
runs, batch = ic.cost_of_runs(row, 10, "Dodixie")
together = ic.cost_build_from_type(BP2, 10, 2, "Dodixie", AUFAY_SYSTEM, hub_caches={"Dodixie": BOOK}, character_id=CHAR,
                                   parts_from=substitution.part_blueprints([BP2], AUFAY, CHAR))
assert runs == 10 and close(batch["build_cost"], together["total"] / 10 + row["invention_cost"]) and batch["build_cost"] < row["build_cost"]
assert close(batch["net_margin"] - row["net_margin"], row["build_cost"] - batch["build_cost"]) and batch["built_parts"][0]["runs"] == 10
fake = {**row, "at_normal": {"price": 1.0, "net_margin": 7.0}, "today": {"price": 2.0, "net_margin": 9.0}}
_runs, batch = ic.cost_of_runs(fake, 10, "Dodixie")
cheaper = row["build_cost"] - batch["build_cost"]
assert close(batch["at_normal"]["net_margin"], 7.0 + cheaper) and close(batch["today"]["net_margin"], 9.0 + cheaper), "and what it says of other prices"
conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume) "
             "VALUES (?, ?, ?, 400.0, 500.0, 300.0, 5, 50)", (mu.HUBS["Dodixie"], CHIP, yesterday))
conn.commit()
chips()
row = opportunity()
runs, batch = ic.cost_of_runs(row, 10, "Dodixie")
assert runs == 3, ("a hundred chips, 30 a gun, and nobody is selling more", runs)
assert ic.cost_of_runs(row, 3, "Dodixie")[0] == 3 and ic.cost_of_runs(row, 4, "Dodixie")[0] == 3
conn.execute("DELETE FROM character_assets WHERE item_id = 904")
conn.commit()
assert ic.cost_of_runs(row, 10, "Dodixie") == (0, row)
print("   what he has covers the first few, and there may be no more")

print("=" * 72)
print("12. Sold out")
print("=" * 72)
# The maintainer, 2026-12-27: "2 of the items say they can't be priced". Nobody was
# selling Quantum Microprocessor at Dodixie that morning, and both have some.
chips(200.0)
on_sale_then = opportunity()
chips()
line = priced(hub_caches={"Dodixie": BOOK})
assert (line["market_unavailable"], line["market_unit_cost"], line["usual_unit_cost"], line["line_cost"]) == (True, None, 500.0, 15000.0), line
assert ic.unpriced([line]) == [] and ic.short_parts([line]) == [{"name": "Chip", "short": 30, "price": 500.0, "none": True}]
line = priced(hub_caches={"Dodixie": {}})
assert line["usual_unit_cost"] is None and ic.unpriced([line]) == ["Chip"] and ic.short_parts([line]) == [], "none of its prices are loaded, so nobody knows"
ic.market_browser.get_item_order_book = lambda type_id, hub: 1 / 0
assert priced()["usual_unit_cost"] is None, "and one that couldn't be looked up can be in a minute"
ic.market_browser.get_item_order_book = read
row = opportunity()
assert close(row["build_cost"], on_sale_then["build_cost"] - 30 * 200.0 + 30 * 500.0) and row["short_parts"][0]["none"]
assert "Nobody is selling Chip: 30 needed, counted at what people have lately paid, 500.00 each." in get("/production?activity=opportunities&hub=Dodixie")
assert rows()[0]["short_parts"][0]["none"] and job()["material_line_items"] and economics()["priced"] and economics()["none_for_sale"] == ["Chip"]

assert ic.materials_within_reach() == {TRIT, PYE, GUN1, CORE, RAM, CHIP}, ("what it knows to look up what people pay for", ic.materials_within_reach())
html = " ".join(client.post("/production/shopping_list", data={"hub": "Dodixie", "tab": "opportunities", "item_id": row["item_id"], f"runs_{row['item_id']}": 1}).get_data(as_text=True).split())
assert "no sell orders</span>" in html and ">usually 500.00</span>" in html and "15,000" in html, "and the shopping list has it in the total"
db.set_substitute_buildable_enabled(True)       # the list was made without that box

# It is no place to buy them, and leaving them out doesn't make it cheaper.
need = [{"type_id": CHIP, "name": "Chip", "quantity": 30, "base_quantity": 30}]
ic.market_browser.get_item_order_book = lambda type_id, hub: {
    "sell_orders": [order(900.0, 10 ** 6, place=mu.HUB_STATIONS["Jita"])] if hub == "Jita" else [], "buy_orders": [], "best_sell": None}
for hubs, dearer in ((("Dodixie", "Jita"), "b"), (("Jita", "Dodixie"), "a")):
    found = ic.price_materials_at_hubs(need, *hubs)
    assert found["line_items"][0]["cheaper_hub"] == dearer and sorted((found["total_cost_a"], found["total_cost_b"])) == [15000.0, 27000.0], found
ic.market_browser.get_item_order_book = read
assert ic.price_materials_cheapest_hub(need, "Dodixie")["total_cost"] == ic.price_materials(need, "Dodixie")[1] == 15000.0
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_singleton) "
             "VALUES (906, ?, ?, ?, 'Hangar', 'station', 10, 0)", (CHAR, CHIP, AUFAY))
conn.commit()
assert ic.price_materials_cheapest_hub(need, "Dodixie", character_id=CHAR)["total_cost"] == 15000.0, "nor the ten he has"
conn.execute("DELETE FROM character_assets WHERE item_id = 906")

# What can't be bought today can't be built with today.
usually = lambda type_id, price: conn.execute(
    "INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume) "
    "VALUES (?, ?, ?, 1.0, ?, 1.0, 5, 50)", (mu.HUBS["Dodixie"], type_id, yesterday, price))
conn.execute("UPDATE corporation_blueprints SET location_id = ? WHERE item_id = 40", (OFFICE,))
usually(PYE, 10.0), usually(CORE, 50.0)
conn.commit()
chips(200.0)
assert names(opportunity()) == ["Gun I", "Chip"]
BOOK.pop(PYE)
row = opportunity()
assert names(row) == ["Gun I"] and [p["name"] for p in row["short_parts"]] == ["Pyerite"], (names(row), row["short_parts"])
assert ic.cost_of_runs(row, 5, "Dodixie") == (0, row)
chips(200.0)
BOOK.pop(CORE)
assert opportunity() and economics()["none_for_sale"] == ["Datacore"] and economics()["priced"], "the copy is there already"
assert rows() == [], "but nobody can start inventing one"
print("   counts at what people have lately paid, marked, and is never something to start with")

print("\nALL CASES PASSED")
