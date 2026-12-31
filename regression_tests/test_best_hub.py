"""
What to start, for the hub an item earns the most at (what_to_start.at_best_hub,
2026-12-25). Everything went by the one hub at the top, while the next one over
paid a quarter more for a good part of what the maintainer builds. What it must not do:
send him off for a price nobody has looked behind, for a fluke, for more than
sells there, or where Where to sell would then tell him not to go. And the
Build Plan and How they turned out have to remember which hub it was.
"""
import datetime
import time

import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import app as flaskapp
import build_plan
import db
import industry_calculator as ic
import market_history
import market_share
import market_universe as mu
import restock
import standing_orders as so
import station_trading as st
import what_to_invent
import what_to_start as w
import where_to_sell

ANN, HOME, M = 1, mu.HUB_STATIONS["Dodixie"], 1e6
db.register_character(ANN, "Ann", is_primary=True)
conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, 'Dodixie IX', 30002659, 0)", (HOME,))
conn.execute("INSERT INTO items (type_id, name) VALUES (1, 'Thing'), (2, 'Launcher'), (3, 'Probe'), (9000, 'Iron'), (1002, 'Launcher Blueprint'), (1003, 'Probe Blueprint')")
conn.commit()
restock.set_target_cover_days(7)
where_to_sell.set_hubs(["Hek", "Jita"])
FEES = {mu.HUB_STATIONS[hub]: fee for hub, fee in (("Dodixie", 0.05), ("Hek", 0.10), ("Jita", 0.05))}
ic.get_sell_fee_rate = ic.pricing.get_sell_fee_rate = lambda location_id=None: (
    FEES.get(location_id, 0.05), 0.03, FEES.get(location_id, 0.05) - 0.03, "test")
repriced = []
so.repricing_each = lambda price, units, per_day, station: repriced.append((station, units)) or price * 0.01
so.reprice_drag = lambda value, days, location_id=None: {"total": value * 0.01}
# Half of what sells in a day is his, at every hub.
market_share.measure = lambda: {"items": {}, "typical": {0: (0.5, 40), **{(region, 0): (0.5, 40) for region in mu.HUBS.values()}}}
BOOKS = {hub: {} for hub in mu.HUBS}
st.peek_recent_hub_caches = st.peek_full_hub_caches = lambda *a, **k: BOOKS
ids = iter(range(1, 99999))
now = datetime.datetime.now(datetime.timezone.utc)


def at(hub, type_id, price, a_day, normal=None, station=None):
    """On sale at a hub for that much, and that many a day go in its region: None when nobody has looked."""
    BOOKS[hub][type_id] = {"liquid": True, "buy": [], "sell": [{"price": price, "volume_remain": 1000, "location_id": station or mu.HUB_STATIONS[hub]}]}
    region = mu.HUBS[hub]
    conn.execute("DELETE FROM market_history WHERE region_id = ? AND type_id = ?", (region, type_id))
    conn.execute("DELETE FROM market_history_sync WHERE region_id = ? AND type_id = ?", (region, type_id))
    if a_day is not None:
        conn.execute("INSERT INTO market_history_sync (region_id, type_id, fetched_at) VALUES (?, ?, ?)", (region, type_id, time.time()))
        for back in range(1, 91):
            was = price if normal is None or back <= 30 else normal
            conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume) "
                         "VALUES (?, ?, ?, ?, ?, ?, 1, ?)", (region, type_id, (now - datetime.timedelta(days=back)).strftime("%Y-%m-%d"), was, was, was, a_day))
    conn.commit()


def row(type_id, cost, per_run=1):
    return {"product_type_id": type_id, "product_name": f"Thing {type_id}", "units_per_run": per_run, "build_cost": cost,
            **ic.selling("Dodixie", type_id, BOOKS["Dodixie"][type_id], per_run, cost, market_share.measure())}


def pick(type_id, cost, per_run=1, **have):
    have = {"on_hand": 0, "listed": 0, "in_flight": 0, **have}
    return w.at_best_hub("Dodixie", 7)(row(type_id, cost, per_run), {**have, "total": sum(have.values())}, per_run, cost)


def up(type_id, hub, units):
    conn.executemany("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, location_id, region_id, volume_remain) VALUES (?, ?, ?, 1.0, ?, ?, ?)",
                     [(next(ids), type_id, buying, station, mu.HUBS[hub], units) for buying, station in ((0, mu.HUB_STATIONS[hub]), (1, mu.HUB_STATIONS[hub]))])
    conn.commit()


near = lambda got, want: abs(got - want) < 1.0

print("=" * 72)
print("1. Which hub")
print("=" * 72)
at("Dodixie", 1, 1.0 * M, 10), at("Hek", 1, 1.5 * M, 10)
r, have = pick(1, 0.5 * M)
assert r["sell_hub"] == "Hek" and r["sell_price"] == 1.5 * M and r["sell_fee_rate"] == 0.10 and r["yours_per_day"] == 5.0, r
assert near(r["net_margin"], 0.835 * M) and near(r["repricing"], 15000) and r["build_cost"] == 0.5 * M, "that hub's price and fees, and what it costs is what it was"
assert near(r["instead"]["a_week"], 35 * 0.835 * M) and near(r["instead"]["home_a_week"], 35 * 0.44 * M) and r["instead"]["price"] == 1.0 * M, r["instead"]
at("Hek", 1, 1.5 * M, 1)
r, have = pick(1, 0.5 * M)
assert r["sell_hub"] == "Dodixie" and r["instead"] is None and r["sell_price"] == 1.0 * M, "a better price for one every other day"
at("Hek", 1, 1.5 * M, 5.4)
assert pick(1, 0.5 * M)[0]["sell_hub"] == "Dodixie", "half as many, at nearly twice the profit: 400,000 more in a week"
at("Hek", 1, 1.5 * M, 6.4)
assert pick(1, 0.5 * M)[0]["sell_hub"] == "Hek"
r, _have = pick(1, 25.0 * M, per_run=50)
assert r["sell_hub"] == "Hek" and near(r["instead"]["a_week"], 22.4 * 0.835 * M) and near(r["instead"]["home_a_week"], 35 * 0.44 * M), "what is left of a run after that week isn't earned in it"
at("Dodixie", 1, 1.0 * M, 1), at("Hek", 1, 40.0 * M, 0.05)
assert pick(1, 0.5 * M)[0]["sell_hub"] == "Dodixie", "one in forty days is too slow, whatever it brings"
at("Dodixie", 1, 1.0 * M, 10)
at("Hek", 1, 1.15 * M, 10)
assert pick(1, 0.85 * M)[0]["sell_hub"] == "Dodixie", "it would earn nearly twice as much, and sell for 9% more: Where to sell would leave them here"
at("Hek", 1, 1.18 * M, 10)
assert pick(1, 0.85 * M)[0]["sell_hub"] == "Hek", "12% more"
at("Dodixie", 1, 1.0 * M, 1), at("Hek", 1, 0.9 * M, 200)
r, _have = pick(1, 0.5 * M)
assert r["sell_hub"] == "Hek" and r["sell_price"] == 0.9 * M, "less for each, and two hundred times as many"
at("Dodixie", 1, 1.0 * M, 10), at("Hek", 1, 0.62 * M, 2000)
assert pick(1, 0.53 * M)[0]["sell_hub"] == "Dodixie", "4% is not worth a job, however many of them"
at("Dodixie", 1, 1000.0, 10), at("Hek", 1, 2000.0, 100)
assert pick(1, 500.0)[0]["sell_hub"] == "Dodixie", "nor is a trip for less than a million"
at("Dodixie", 1, 1.0 * M, 10), at("Hek", 1, 1.4 * M, 10), at("Jita", 1, 1.6 * M, 10)
assert pick(1, 0.5 * M)[0]["sell_hub"] == "Jita"
at("Hek", 1, 1.9 * M, 10)
assert pick(1, 0.5 * M)[0]["sell_hub"] == "Hek", "the best of them, whichever comes first"
print("   price, fees and how many sell there, in his days of stock")

print("=" * 72)
print("2. When home won't do")
print("=" * 72)
BOOKS["Jita"].clear()
at("Dodixie", 1, 0.4 * M, 10), at("Hek", 1, 1.0 * M, 10)
r, _have = pick(1, 0.5 * M)
assert r["sell_hub"] == "Hek" and r["instead"]["home_a_week"] is None and w.pays(r), "a loss at Dodixie, and not at Hek"
at("Dodixie", 1, 1.0 * M, 0)
assert pick(1, 0.5 * M)[0]["sell_hub"] == "Hek", "nobody buys any here"
at("Dodixie", 1, 0.4 * M, 10), at("Hek", 1, 1.0 * M, 0.1)
r, _have = pick(1, 0.5 * M)
assert r["sell_hub"] == "Dodixie" and not w.pays(r) and not r["unchecked"], "one every three weeks: under a million in seven days"
print("   what only pays elsewhere is made for elsewhere")
# 2026-12-29: what nobody sells at the hub at the top had no row at all.
SCAN = ic.scan_manufacturing_opportunities
BOOKS["Dodixie"].pop(1), at("Hek", 1, 1.0 * M, 10)
bare = lambda cost: {"product_type_id": 1, "product_name": "Thing 1", "units_per_run": 1, "build_cost": cost, "none_here": True,
                     **ic.selling("Hek", 1, BOOKS["Hek"][1], 1, cost, market_share.measure())}
nothing = {"on_hand": 0, "listed": 0, "in_flight": 0, "total": 0}
only = lambda cost: w.at_best_hub("Dodixie", 7)(bare(cost), nothing, 1, cost)[0]
r = only(0.5 * M)
assert r["sell_hub"] == "Hek" and r["instead"]["price"] is None and r["instead"]["home_a_week"] is None and near(r["instead"]["a_week"], 35 * 0.39 * M), r["instead"]
r = only(0.87 * M)
assert r["instead"] is None and not r["unchecked"], "it makes less than 5% there, and there is no here"
assert only(0.86 * M)["instead"] is None, "3.4% neither"
at("Hek", 1, 1.0 * M, None)
r = only(0.5 * M)
assert r["instead"] is None and r["unchecked"], "nobody knows whether it sells there"
out = {"planned": [], "unchecked": [], "none_here": []}
assert w.not_for_here(out, r, False) and w.not_for_here(out, r, True) and w.not_for_here(out, {**r, "unchecked": False}, False)
assert out == {"planned": ["Thing 1"], "unchecked": ["Thing 1"], "none_here": ["Thing 1"]}, out
at("Hek", 1, 1.0 * M, 10)
assert not w.not_for_here(out, only(0.5 * M), True) and not w.not_for_here(out, {"product_name": "x", "instead": None}, True)
print("   and so is what nobody sells here")

print("=" * 72)
print("3. What nobody looked up, and flukes")
print("=" * 72)
at("Dodixie", 1, 1.0 * M, 10), at("Hek", 1, 3.0 * M, None)
assert pick(1, 0.5 * M)[0]["sell_hub"] == "Dodixie", "nobody knows whether it sells at Hek"
at("Dodixie", 1, 0.4 * M, 10)
r, _have = pick(1, 0.5 * M)
assert r["sell_hub"] == "Dodixie" and r["unchecked"], "and it says so"
at("Hek", 1, 0.5 * M, None)
assert not pick(1, 0.5 * M)[0]["unchecked"], "it wouldn't pay there either"
at("Hek", 1, 3.0 * M, 10, station=1)
r, _have = pick(1, 0.5 * M)
assert r["sell_hub"] == "Dodixie" and not r["unchecked"], "only on sale at another station there: no price"
at("Dodixie", 1, 1.0 * M, 10), at("Hek", 1, 3.0 * M, 10, normal=0.9 * M)
assert pick(1, 0.5 * M)[0]["sell_hub"] == "Dodixie", "three times the price this month, and less than here the two before"
at("Hek", 1, 3.0 * M, 10, normal=1.3 * M)
r, _have = pick(1, 0.5 * M)
assert r["sell_hub"] == "Hek" and r["at_normal"]["price"] == 1.3 * M and r["today"]["price"] == 3.0 * M, "better at its normal price too, and the row warns about today's"
assert near(r["sell_price"], (1.3 + 1.7 * 0.67) * M) and near(r["instead"]["a_week"], 35 * (0.657 + (2.17 - 0.657) * 0.67) * M), "it counts for what is usually left of that"
at("Hek", 1, 3.0 * M, 3, normal=1.3 * M)
assert pick(1, 0.5 * M)[0]["sell_hub"] == "Dodixie", "at the normal price a third as many earn half as much"
at("Hek", 1, 3.0 * M, 10, normal=1.12 * M)
assert pick(1, 0.7 * M)[0]["sell_hub"] == "Dodixie", "6% more at the normal price isn't worth the trip"
print("   neither is a reason to go anywhere")

print("=" * 72)
print("4. What he has already")
print("=" * 72)
at("Dodixie", 1, 1.0 * M, 10), at("Hek", 1, 1.5 * M, 10)
r, have = pick(1, 0.5 * M, on_hand=35)
assert r["sell_hub"] == "Dodixie" and have["total"] == 35 and w.enough_or_slow(r, have, 1, 7) == "stocked", "in a hangar it can go to either: enough"
up(1, "Dodixie", 30)
r, have = pick(1, 0.5 * M, listed=30, on_hand=2)
assert r["sell_hub"] == "Hek" and have == {"on_hand": 2, "listed": 0, "in_flight": 0, "total": 2, "elsewhere": 30}, have
assert near(r["instead"]["home_a_week"], 3 * 0.44 * M), "at home there is room for three more"
conn.execute("UPDATE character_orders SET volume_remain = 468")
conn.commit()
r, have = pick(1, 0.5 * M, listed=468)
assert have["total"] == 468 and w.enough_or_slow(r, have, 1, 7) == "stocked", "468 up at Dodixie, where 35 go in a week: take some of those"
assert have["elsewhere"] == 0
conn.execute("UPDATE character_orders SET volume_remain = 50")
conn.commit()
r, have = pick(1, 0.5 * M, listed=50)
assert r["sell_hub"] == "Hek" and (have["listed"], have["elsewhere"]) == (15, 35), have
conn.execute("DELETE FROM character_orders")
at("Hek", 1, 1.11 * M, 10)
assert pick(1, 0.5 * M)[0]["sell_hub"] == "Dodixie", "5% more"
up(1, "Dodixie", 35)
assert pick(1, 0.5 * M, listed=35)[0]["sell_hub"] == "Hek", "but here they would have to wait for a week of his own to go"
at("Hek", 1, 1.5 * M, 10)
conn.execute("DELETE FROM character_orders")
conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, location_id, region_id, volume_remain) VALUES (?, 1, 0, 1.0, 77, 10000032, 6)", (next(ids),))
conn.commit()
assert pick(1, 0.5 * M, listed=6)[1]["listed"] == 6, "up at a station that is no hub: he can take it from there"
conn.execute("DELETE FROM character_orders")
up(1, "Hek", 30)
r, have = pick(1, 0.5 * M, listed=30)
assert r["sell_hub"] == "Dodixie" and (have["total"], have["elsewhere"]) == (0, 30), "Hek has nearly enough, and none of that is here"
up(1, "Rens", 9)
assert pick(1, 0.5 * M, listed=39)[1]["total"] == 9, "nobody looked up what sells at Rens, so nothing is known to be needed there"
conn.execute("DELETE FROM character_orders")
conn.commit()
w.set_other_hubs(False)
r, have = pick(1, 0.5 * M, listed=30)
assert r["sell_hub"] == "Dodixie" and r["instead"] is None and have["total"] == 30 and have["elsewhere"] == 0, "off: only the hub at the top"
at("Dodixie", 1, 1.0 * M, None)
assert pick(1, 0.5 * M)[0]["unchecked"], "whose sales can still be unknown"
at("Dodixie", 1, 3.0 * M, 10, normal=1.0 * M)
assert near(pick(1, 0.5 * M)[0]["sell_price"], 2.34 * M), "and whose price can be high"
at("Dodixie", 1, 1.0 * M, 10)
w.set_other_hubs(True)
where_to_sell.set_hubs([])
assert pick(1, 0.5 * M)[0]["sell_hub"] == "Dodixie", "he picked no others"
where_to_sell.set_hubs(["Hek", "Jita"])
print("   what another hub will need of it doesn't count here, and the rest does")

print("=" * 72)
print("5. Both lists")
print("=" * 72)
for product in (2, 3):
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity) VALUES (?, 1, ?, 1)", (1000 + product, product))
    conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) "
                 "VALUES (?, ?, ?, ?, -1, 0, 0, -1)", (product * 100, ANN, 1000 + product, HOME))
conn.commit()
at("Dodixie", 2, 1.0 * M, 10), at("Hek", 2, 1.5 * M, 10), at("Dodixie", 3, 1.0 * M, 10)
ic.get_job_slot_status = lambda who: {f"{pool}_slots_{what}": 5 for pool in ("manufacturing", "science") for what in ("free", "total", "used")}


def built(product, cost, **more):
    return {**row(product, cost), "product_name": {2: "Launcher", 3: "Probe"}[product], "item_id": product * 100, "blueprint_type_id": 1000 + product,
            "blueprint_name": "Blueprint", "is_bpo": True, "runs_available": None, "in_use": False, "in_use_until": None, "material_efficiency": 0,
            "location_name": "Dodixie IX", "is_corp_owned": False, "character_id": ANN, "built_parts": [], "short_parts": [], "is_invented": False,
            "skill_gate": {"meets_requirements": True, "missing": []}, **more}


ic.cost_of_runs = lambda row, runs, hub: (runs, row)
ic.scan_manufacturing_opportunities = lambda *a, **k: [built(2, 0.5 * M), built(2, 0.6 * M, material_efficiency=1), built(3, 0.5 * M)]
out = w.choose("Dodixie", character_id=ANN)
got = {r["product_name"]: r for r in out["rows"]}
assert (got["Launcher"]["sell_hub"], got["Probe"]["sell_hub"]) == ("Hek", "Dodixie") and got["Launcher"]["build_cost"] == 0.5 * M, "off the cheapest blueprint for it"
assert got["Launcher"]["runs"] == 35 and near(got["Launcher"]["batch_earns"], 35 * 0.835 * M) and near(got["Launcher"]["batch_cost"], 17.5 * M)
assert near(got["Probe"]["batch_earns"], 35 * 0.44 * M) and near(out["earns"], 35 * 1.275 * M)
asked = []
drag, so.reprice_drag = so.reprice_drag, lambda value, days, location_id=None: asked.append(location_id) or drag(value, days)
w.choose("Dodixie", character_id=ANN)
assert set(asked) == {HOME, mu.HUB_STATIONS["Hek"]}, "repricing at the station the order is at"
so.reprice_drag = drag

ic.scan_potential_inventions = lambda *a, **k: [{
    **row(2, 10 * 0.5 * M, per_run=10), "product_name": "Launcher II", "units_per_run": 1, "source_item_id": 200, "source_blueprint_type_id": 1002, "source_blueprint_name": "T1",
    "character_id": ANN, "system_id": 1, "t2_blueprint_type_id": 9, "chance": 0.5, "final_runs": 10, "invention_cost": 1.0 * M, "manufacturing_material_cost": 4.0 * M,
    "manufacturing_install_cost": 0.0, "built_parts": [], "short_parts": [], "total_units_produced": 10, "total_build_cost": 5.0 * M, "decryptor": None}]
build_plan.expand_steps = lambda cur, product, units, corp_ids=(), decryptor=None: wanted.append(units) or [
    {"activity_id": build_plan.INVENTION, "runs": 8, "blueprint_type_id": 1002}]
from industry_calculator import blueprints
blueprints.free_copy_runs = lambda *a, **k: ([20], False)
build_plan.suggest_characters = lambda *a, **k: [{"character_id": ANN, "name": "Ann", "can_do": True, "missing": [], "free_slots": 5}]
wanted = []
repriced.clear()
out = what_to_invent.choose("Dodixie", character_id=ANN)
r, = out["rows"]
assert r["sell_hub"] == "Hek" and wanted == [35] and near(r["batch_earns"], 8 * 0.5 * 10 * 0.835 * M), (r["sell_hub"], wanted, r["batch_earns"])
assert (mu.HUB_STATIONS["Hek"], 1) in repriced and (mu.HUB_STATIONS["Hek"], 10) not in repriced, "repricing goes by a run at a time, as on Potential inventions"
print("   the same hub for the runs, the attempts and what they earn")
real, asked = ic.scan_manufacturing_opportunities, []
elsewhere = lambda cost: {**built(2, cost), "none_here": True, **ic.selling("Hek", 2, BOOKS["Hek"][2], 1, cost, market_share.measure())}
ic.scan_manufacturing_opportunities = lambda *a, **k: asked.append(k["other_hubs"]) or [elsewhere(1.4 * M), built(3, 0.5 * M)]
out = w.choose("Dodixie", character_id=ANN)
assert out["none_here"] == ["Launcher"] and [r["product_name"] for r in out["rows"]] == ["Probe"], out["none_here"]
ic.scan_manufacturing_opportunities = lambda *a, **k: asked.append(k["other_hubs"]) or [elsewhere(0.5 * M), built(3, 0.5 * M)]
out = w.choose("Dodixie", character_id=ANN)
assert {r["product_name"]: r["sell_hub"] for r in out["rows"]} == {"Launcher": "Hek", "Probe": "Dodixie"} and out["none_here"] == []
w.set_other_hubs(False)
w.choose("Dodixie", character_id=ANN)
w.set_other_hubs(True)
assert asked == [["Jita", "Hek"], ["Jita", "Hek"], []], asked
ic.scan_manufacturing_opportunities = real
real, inventing = ic.scan_potential_inventions, []
one, = real()
ic.scan_potential_inventions = lambda *a, **k: inventing.append(k["other_hubs"]) or [
    {**one, "none_here": True, **ic.selling("Hek", 2, BOOKS["Hek"][2], 10, 14.0 * M, market_share.measure(), one_run=1), "total_build_cost": 14.0 * M}]
out = what_to_invent.choose("Dodixie", character_id=ANN)
assert out["none_here"] == ["Launcher II"] and out["rows"] == out["more"] == [] and inventing == [["Jita", "Hek"]]
ic.scan_potential_inventions = real
print("   with what nobody sells here among them, or named under the list")

print("=" * 72)
print("6. The page, and onto the Build Plan")
print("=" * 72)
flaskapp.app.config["TESTING"] = True
flaskapp._sde_data_present = lambda: True
flaskapp.get_or_refresh_character_data = flaskapp.refresh_in_background = lambda *a, **k: None
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200, "ttl_seconds": 300, "age_seconds": 5}
db.set_setting("default_hub", "Dodixie")
client = flaskapp.app.test_client()
flat = lambda r: " ".join(r.get_data(as_text=True).split())
get = lambda url="": flat(client.get("/production?activity=start&hub=Dodixie" + url))
html = get()
assert '>Hek</span>' in html and "It sells for 1,500,000 at Hek and for 1,000,000 at Dodixie. What 7 days would sell there earns about 29,225,000. At Dodixie that is 15,400,000." in html
assert '<input type="hidden" name="sell_hub_200" value="Hek">' in html and "sell_hub_300" not in html, "only what isn't for the one at the top"
assert 'data-sell-fee-rate="0.1"' in html and html.count("feeRateOf(row)") == 3 and "row.dataset.sellFeeRate || row.closest" in html, "typing another number of runs, and the total, go by that station's fees"
assert "in those days: Dodixie, Jita or Hek. You pick those on" in html
side = get("&side=invent")
assert '<input type="hidden" name="sell_hub_200" value="Hek">' in side and ">Sell at</th>" in side
up(2, "Dodixie", 30)
assert "30 more are up for sale at another hub, and will be needed there." in get()
conn.execute("DELETE FROM character_orders")
conn.commit()
assert 'name="start_other_hubs" checked' in html and "start_other_hubs" not in flat(client.get("/production?activity=opportunities&hub=Dodixie"))
back = client.post("/settings/start_other_hubs", data={}, headers={"Referer": "http://localhost/production?activity=start&side=invent"})
assert back.headers["Location"].endswith("side=invent") and not w.other_hubs()
html = get()
assert ">Sell at</th>" not in html and "sell_hub_200" not in html and "Under Options you can have it look at your other hubs too." in html
client.post("/settings/start_other_hubs", data={"start_other_hubs": "on"})
assert w.other_hubs() and client.post("/settings/start_other_hubs", data={"start_other_hubs": "on"}).headers["Location"].endswith("/production")

client.post("/production/start/plan", data={"hub": "Dodixie", "source_item_id": "200", "plan_200": "2:35:8::Launcher II", "sell_hub_200": "Hek"})
line, = build_plan.get_plan(with_suggestions=False)
assert (line["product_type_id"], line["target_quantity"], line["sell_hub"]) == (2, 35, "Hek")
build_plan.delete_item(line["id"])
ic.get_shopping_list = lambda chosen, hub, **k: {
    "hub_name": hub, "blueprints": [{"item_id": i, "name": "Blueprint", "runs": 4, "product_type_id": i // 100, "product_name": "Thing", "product_quantity": 4} for i in chosen],
    "line_items": [], "total_cost": 0.0, "substitutions": [], "hub_comparison": None, "ore_option": None, "ore_option_note": None, "skipped_item_ids": []}
form = {"tab": "start", "hub": "Dodixie", "item_id": ["200", "300"], "runs_200": "4", "runs_300": "4", "sell_hub_200": "Hek", "sell_hub_300": "Nowhere"}
html = flat(client.post("/production/shopping_list", data=form))
button = html.split('action="/production/shopping_list/plan"')[1].split("</form>")[0]
assert 'name="plan_hub_2" value="Hek"' in button and 'name="sell_hub_200" value="Hek"' in button and "_3" not in button.split("plan_hub_2")[1].split(">")[0]
assert "plan_hub_3" not in button and "Nowhere" not in button, "nothing for a hub there isn't"
html = flat(client.post("/production/shopping_list/plan", data={**form, "plan_product": ["2:4:Launcher", "3:4:Probe"], "plan_hub_2": "Hek", "plan_hub_3": "Nowhere"}))
assert "Added to your build plan: Launcher x4 for Hek, Probe x4." in html, "and it says so"
assert {line["product_type_id"]: line["sell_hub"] for line in build_plan.get_plan(with_suggestions=False)} == {2: "Hek", 3: None}
real = ic.scan_manufacturing_opportunities
ic.scan_manufacturing_opportunities = lambda *a, **k: [elsewhere(0.5 * M), {**elsewhere(1.4 * M), "product_type_id": 1, "product_name": "Dud", "blueprint_type_id": 1001}]
conn.execute("DELETE FROM build_plan_items")
conn.commit()
html = get()
assert "It sells for 1,500,000 at Hek, and nobody is selling any at Dodixie. What 7 days would sell there earns about 29,225,000. The materials" in html
assert '<span title="Dud.">1 that nobody sells at Dodixie, not worth taking elsewhere</span>' in html
ic.scan_manufacturing_opportunities = real
build_plan.add_item(2, 4, sell_hub="Hek"), build_plan.add_item(3, 4)
print("   with the number for each, its fees, and the hub kept on the way")

print("=" * 72)
print("7. What it is worth there")
print("=" * 72)
import importlib
importlib.reload(build_plan)
flaskapp.build_plan = build_plan
import app_routes.build_plan_routes as routes
routes.build_plan = build_plan
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (1002, 1, 9000, 5)")
conn.commit()
at("Dodixie", 9000, 0.1 * M, 100), at("Hek", 9000, 9.0 * M, 100)
ic.pricing.get_adjusted_prices = lambda *a, **k: {9000: 1.0}
ic.pricing.get_cost_index = lambda *a, **k: 0.0
ic.pricing.get_facility_tax_rate = ic.pricing.get_scc_surcharge_rate = lambda: 0.0
of = lambda: db.get_build_economics([2], "Dodixie")[2]
html = flat(client.get("/plan"))
e = of()
assert e["sold_at"] == e["sell_hub"] == "Hek" and e["sell_price"] == 1.5 * M and near(e["build_cost"], 0.5 * M), ("sold at Hek, out of what Dodixie sells", e)
assert near(e["margin"], 0.835 * M) and e["fee_rate"] == 0.10
assert '<option value="Hek" selected>Hek</option>' in html and "What it sells for at Hek, after fees" in html and ">Hek</strong>" in html
item = next(line["id"] for line in build_plan.get_plan(with_suggestions=False) if line["product_type_id"] == 2)
client.post("/plan/update", data={"item_id": item, "target_quantity": 4})
assert build_plan.get_plan(with_suggestions=False)[0]["sell_hub"] == "Hek", "a form without the box leaves it alone"
client.post("/plan/update", data={"item_id": item, "sell_hub": "Nowhere"})
assert build_plan.get_plan(with_suggestions=False)[0]["sell_hub"] is None
client.post("/plan/update", data={"item_id": item, "sell_hub": "Hek"})
client.post("/plan/update", data={"item_id": item, "sell_hub": ""})
client.get("/plan")
e = of()
assert build_plan.get_plan(with_suggestions=False)[0]["sell_hub"] is None and e["sold_at"] == "Dodixie" and near(e["margin"], 0.44 * M), "worked out again, though it was seconds ago"
at("Dodixie", 2, 3.0 * M, 10, normal=1.0 * M), at("Hek", 2, 1.5 * M, 10)
cur = conn.cursor()
one = lambda **how: ic.build_economics.product_build_economics(cur, 2, "Dodixie", hub_caches=BOOKS, character_id=ANN, location_id=HOME, **how)
assert one()["at_normal"]["price"] == 1.0 * M and one(sell_hub="Hek")["at_normal"] is None, "the normal price of the hub it is for"
asked = []
real, so.repricing_at = so.repricing_at, lambda hub, *a: asked.append(hub) or 0.0
one(sell_hub="Hek")
assert asked == ["Hek"]
so.repricing_at = real
gone = BOOKS["Dodixie"].pop(2)
assert SCAN("Dodixie", character_id=ANN) == [] and SCAN("Dodixie", character_id=ANN, other_hubs=["Jita"]) == []
r, = SCAN("Dodixie", character_id=ANN, other_hubs=["Jita", "Hek"])
assert r["none_here"] and r["sell_price"] == 1.5 * M and r["sell_fee_rate"] == 0.10 and near(r["build_cost"], 0.5 * M) and near(r["net_margin"], 0.835 * M), r
BOOKS["Dodixie"][2] = gone
r, = SCAN("Dodixie", character_id=ANN, other_hubs=["Jita", "Hek"])
assert not r["none_here"] and r["sell_price"] == 3.0 * M, "here first, when there is a price here"
print("   the sale at the one, the materials at the other")

print("=" * 72)
print("8. How it turned out")
print("=" * 72)
import turned_out
at("Dodixie", 2, 1.0 * M, 10)
start = datetime.datetime(2026, 12, 25, 10, tzinfo=datetime.timezone.utc)
iso = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")


def job(number, hours):
    began = start + datetime.timedelta(hours=hours)
    conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, blueprint_id, blueprint_type_id, product_type_id, runs, status, "
                 "start_date, end_date, facility_id, cost) VALUES (?, ?, 1, 200, 1002, 2, 1, 'active', ?, '2026-12-27T00:00:00Z', ?, 0)", (number, ANN, iso(began), HOME))
    conn.commit()


def expected():
    turned_out.note_batches("Dodixie", now=start.timestamp() + 8 * 3600)
    return {n: (hub, price) for n, hub, price in conn.execute("SELECT job_id, hub_name, price FROM batch_forecasts")}


plan_from = lambda hours: start.timestamp() + hours * 3600
conn.execute("UPDATE build_plan_items SET sell_hub = 'Hek', created_at = ?, archived_at = ? WHERE id = ?", (plan_from(1), plan_from(3), item))
conn.commit()
job(1, 0), job(2, 2), job(3, 4)
assert expected() == {1: ("Dodixie", 1.0 * M), 2: ("Hek", 1.5 * M), 3: ("Dodixie", 1.0 * M)}, ("the one that began while the plan said Hek", expected())
print("   it is held to the price of the hub it was made for")

print("=" * 72)
print("9. The sales figures it needs")
print("=" * 72)
ic.buildable_products = lambda: {1, 2, 3}
BOOKS["Hek"].pop(3, None)
at("Jita", 3, 1.0 * M, 5), at("Jita", 2, 1.0 * M, 5, station=1)
assert w.wants_history("Dodixie") == [(mu.HUBS["Jita"], {3}, 7 * 86400), (mu.HUBS["Hek"], {1, 2}, 7 * 86400)], ("what is for sale there now, once a week", w.wants_history("Dodixie"))
w.set_other_hubs(False)
assert w.wants_history("Dodixie") == []
w.set_other_hubs(True)
st.peek_recent_hub_caches = lambda *a, **k: None
assert w.wants_history("Dodixie") == [], "no prices to say what is for sale: next time"
print("   and none for his own hub, which has its turn first")

print("=" * 72)
print("10. Running low")
print("=" * 72)
# The maintainer, 2026-12-26: "yes", to have it look at every hub he sells at, and to
# list the good sellers he has run out of. His two best had been missing since
# November: with none up for sale he sold none for a month.
st.peek_recent_hub_caches = lambda *a, **k: BOOKS
for table in ("build_plan_items", "character_industry_jobs", "character_orders", "character_assets", "build_economics_cache"):
    conn.execute(f"DELETE FROM {table}")
conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, blueprint_id, blueprint_type_id, product_type_id, runs, status, "
             "start_date, end_date, facility_id, cost) VALUES (50, ?, 1, 200, 1002, 2, 1, 'delivered', '2026-10-01T00:00:00Z', '2026-10-01T04:00:00Z', ?, 0)", (ANN, HOME))
conn.commit()
ago = lambda days: (now - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def sold(days, units):
    """So many on each of those days, and nothing else."""
    conn.execute("DELETE FROM flips")
    conn.execute("DELETE FROM transactions")
    for back in days:
        number = next(ids) * 2
        conn.executemany("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (?, ?, 2, ?, 1.0, ?, ?)",
                         [(number, ago(back), units, 0, HOME), (number + 1, ago(back), units, 1, HOME)])
        conn.execute("INSERT INTO flips (type_id, buy_transaction_id, sell_transaction_id, quantity, gross_profit, fees_total, net_profit, closed_date) "
                     "VALUES (2, ?, ?, ?, 1.0, 0, 1.0, ?)", (number + 1, number, units, ago(back)))
    conn.commit()


def low(**how):
    scope = build_plan.restock_scope(price_hub="Dodixie", **how)
    assert len(scope["suggestions"]) + len(scope["held_out"]) == 1, scope
    return scope["suggestions"][0] if scope["suggestions"] else (scope["held_out"][0]["reason"], scope["held_out"][0]["detail"])

at("Dodixie", 2, 1.0 * M, 10), at("Hek", 2, 0.9 * M, 10)
sold(range(1, 16), 4)                   # 60 in a month
r = low()
assert r["sell_hub"] is None and r["restock"]["suggested_quantity"] == 14 and near(r["economics"]["per_unit_margin"], 0.44 * M), r
assert r["ran_out"] is None and near(r["current_batch_value"], 14 * 0.44 * M)
at("Hek", 2, 1.5 * M, 10)
r = low()
assert r["sell_hub"] == "Hek" and r["economics"]["sold_at"] == "Hek" and near(r["economics"]["per_unit_margin"], 0.835 * M), r
assert r["restock"]["suggested_quantity"] == 14 and near(r["current_batch_value"], 14 * 0.835 * M), ("35 would go at Hek in a week, and he sells 14", r["restock"])
at("Hek", 2, 4.0 * M, 3)
conn.execute("DELETE FROM build_economics_cache")
conn.commit()
r = low()
assert r["sell_hub"] == "Hek" and r["restock"]["suggested_quantity"] == 11, ("ten and a half would", r["restock"])
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_singleton) "
             "VALUES (9, ?, 2, ?, 'Hangar', 'station', 4, 0)", (ANN, HOME))
conn.commit()
assert low()["restock"]["suggested_quantity"] == 7, "less the four he has"
at("Hek", 2, 1.5 * M, 10)
conn.execute("DELETE FROM build_economics_cache")
conn.commit()
assert low()["restock"]["suggested_quantity"] == 10
worked_out = of()["computed_at"]
low()
assert of()["computed_at"] == worked_out, "once it knows the hub, there is nothing to work out again"
html = flat(client.get("/plan"))
pane = html.split('id="pane-low"')[1]
assert '>Hek</span>' in pane and "It sells for 1,500,000 at Hek and for 1,000,000 at Dodixie. What 7 days would sell there earns about 25,885,000. At Dodixie that is 13,640,000." in pane, pane[pane.find("It sells for"):][:300]
assert '<input type="hidden" name="sell_hub" value="Hek">' in pane and "What it sells for at Hek, after fees" in pane and "none for sale</span>" not in pane
# The maintainer, 2026-12-27: "I like that it is giving me the best hub to sell at, but I
# would also like to see the selected hub price."
assert of()["home_price"] == 1.0 * M and ">At Dodixie</th>" in pane and "<td>1,000,000</td>" in pane and "Hek</span> 1,500,000</td>" in pane, pane[pane.find(">Hek</span>") - 900:][:1000]
assert 'action="/plan/price"' in pane and '<input type="hidden" name="price_hub" value="Dodixie">' in pane and "Dodixie prices, just now" in pane, "and a button for new prices, where he looked for it"
client.post("/plan/add", data={"product_type_id": 2, "target_quantity": 31, "sell_hub": "Hek"})
client.post("/plan/add", data={"product_type_id": 3, "target_quantity": 1, "sell_hub": "Nowhere"})
assert [line["sell_hub"] for line in build_plan.get_plan(with_suggestions=False)] == ["Hek", None]
conn.execute("DELETE FROM build_plan_items")
conn.execute("DELETE FROM character_assets")
conn.commit()
print("   for the hub it earns the most at, as many as sell there")

at("Hek", 2, 0.9 * M, 10)               # it isn't any more
st.peek_full_hub_caches = lambda: None
r = low()
assert r["sell_hub"] == "Hek" and r["picked"] is None and r["restock"]["suggested_quantity"] == 14, "the profit can't be worked out for another hub now, so the last answer stands"
pane = flat(client.get("/plan")).split('id="pane-low"')[1]
assert '<span class="muted">Hek</span> 1,500,000</td>' in pane and "<td>1,000,000</td>" in pane, "both as they were then"
# One stored before the price at his own hub was: 0.6.0 of the day before.
import json
stored = json.loads(conn.execute("SELECT payload FROM build_economics_cache").fetchone()[0])
before = {k: v for k, v in stored.items() if k not in ("home_price", "none_for_sale")}
conn.execute("UPDATE build_economics_cache SET payload = ?", (json.dumps(before),))
conn.commit()
assert of()["home_price"] is None and of()["none_for_sale"] == [] and "The app has no price for it at Dodixie. Price now asks again." in flat(client.get("/plan"))
conn.execute("UPDATE build_economics_cache SET payload = ?", (json.dumps({**before, "sold_at": "Dodixie", "sell_hub": None}),))
conn.commit()
assert of()["home_price"] == 1.5 * M, "that is where it was"
conn.execute("UPDATE build_economics_cache SET payload = ?", (json.dumps(stored),))
conn.commit()
st.peek_full_hub_caches = lambda: BOOKS
conn.execute("UPDATE build_economics_cache SET computed_at = 1000")
conn.commit()
assert build_plan.restock_suggestions()[0]["sell_hub"] == "Hek" and of()["computed_at"] == 1000, "nor does the Overview work anything out"
assert low()["sell_hub"] is None
gone = BOOKS["Dodixie"].pop(2)
at("Hek", 2, 1.5 * M, 10)
conn.execute("DELETE FROM build_economics_cache")
conn.commit()
r = low()
assert r["sell_hub"] == "Hek" and near(r["economics"]["per_unit_margin"], 0.835 * M) and r["economics"]["home_price"] is None, ("nobody sells any at Dodixie", r)
assert r["picked"]["instead"]["price"] is None and r["restock"]["suggested_quantity"] == 14
pane = flat(client.get("/plan")).split('id="pane-low"')[1]
assert "It sells for 1,500,000 at Hek, and nobody is selling any at Dodixie." in pane and 'title="The app has no price for it at Dodixie.' in pane
at("Hek", 2, 0.5 * M, 10)
r = low()
assert r["sell_hub"] is None and not r["economics"]["priced"] and r["economics"]["reason"].endswith("at Dodixie"), ("at Hek it isn't worth it", r["economics"])
BOOKS["Dodixie"][2] = gone
at("Dodixie", 2, 0.4 * M, 10), at("Hek", 2, 0.4 * M, 10)
conn.execute("DELETE FROM build_economics_cache")
conn.commit()
r = low()
assert r["economics"]["underwater"] and r["sell_hub"] is None, "what he still sells stays on the list at a loss, and says so"
at("Dodixie", 2, 1.0 * M, 10)
# "2 of the items say they can't be priced": sold out, the material they need.
sells = BOOKS["Dodixie"].pop(9000)
conn.execute("DELETE FROM build_economics_cache")
conn.commit()
r = low()
pane = flat(client.get("/plan")).split('id="pane-low"')[1]
assert r["economics"]["priced"] and r["economics"]["none_for_sale"] and near(r["economics"]["build_cost"], 0.5 * M), r["economics"]
assert ">part sold out</span>" in pane and "right now, so it counts at what people have lately paid." in pane
kept = conn.execute("SELECT * FROM market_history WHERE type_id = 9000").fetchall()
conn.execute("DELETE FROM market_history WHERE type_id = 9000")
conn.execute("DELETE FROM build_economics_cache")
conn.commit()
r = low()
pane = flat(client.get("/plan")).split('id="pane-low"')[1]
real, asked = build_plan.product_economics, []
build_plan.product_economics = lambda *a, **k: asked.append(a) or real(*a, **k)
low()
build_plan.product_economics = real
assert len(asked) == 1, "one that has no price at his own hub isn't tried there twice"
assert not r["economics"]["priced"] and r["economics"]["home_price"] == 1.0 * M and "<td>1,000,000</td>" in pane, "what it sells for is known all the same"
assert "can't price this: nobody is selling" in pane and "at Dodixie, and the app doesn&#39;t know what people usually pay</span>" in pane, "in words, not only when he points at it"
conn.executemany(f"INSERT INTO market_history VALUES ({','.join('?' * len(kept[0]))})", kept)
conn.execute("DELETE FROM build_economics_cache")
conn.commit()
BOOKS["Dodixie"][9000] = sells
real, w.at_best_hub = w.at_best_hub, lambda *a: 1 / 0
assert low()["economics"] is None, "a fault in the prices doesn't take the list away"
w.at_best_hub = real
gone = {"product_type_id": 2, "archived_at": 1.0, "sell_hub": "Hek", "decryptor": None, "effective_location_id": HOME, "steps": []}
assert build_plan.product_economics([2], "Dodixie", lines=[gone])[2]["sold_at"] == "Dodixie" and build_plan.product_economics(None, "Dodixie", lines=[gone]) == {}, (
    "what is archived has no say")
asked, real = [], build_plan.restock_scope
build_plan.restock_scope = lambda **how: asked.append(how) or real(**how)
client.post("/plan/price", data={"price_hub": "Dodixie"})
build_plan.restock_scope = real
assert asked == [{"price_hub": "Dodixie", "allow_live": True}], ("Price now is for these too", asked)
print("   the last answer while prices are old, and never a page without the list")

conn.execute("DELETE FROM build_economics_cache")
sold(range(40, 80), 3)                  # 120 in 40 days, and then nothing
conn.execute("INSERT INTO order_change_log (order_id, type_id, detected_at, new_price, new_volume_remain, new_issued, is_buy_order) VALUES (77, 1, ?, 5, 5, ?, 1)", (ago(95), ago(95)))
conn.commit()
r = low()
assert r["ran_out"] == ago(40)[:10] and near(r["restock"]["rate"]["per_day"] * 40, 120), r["restock"]["rate"]
assert r["restock"]["suggested_quantity"] == 21, "a week of what he sold while he had them"
batch = build_plan._new_batch(conn.cursor(), 2, (), HOME)
assert [step["runs"] for step in batch["steps"]] == [21]
conn.execute("INSERT OR REPLACE INTO sde_activity_times (blueprint_type_id, activity_id, seconds) VALUES (1002, 1, 3600)")
conn.commit()
assert round(low()["restock"]["lead_time"]["days"] * 24, 3) == 21, "and how long that takes is for as many"
pane = flat(client.get("/plan")).split('id="pane-low"')[1]
assert f'The last one sold on {ago(40)[:10]}.">none for sale</span>' in pane and f"120 in 40 sales, on the 40 days of the last 90 that you had it up for sale. The last on {ago(40)[:10]}." in pane
build_plan.add_item(2, 21)
line, = build_plan.get_plan()
assert line["restock"]["rate"] == r["restock"]["rate"], "and the same once it is on the plan"
assert f"You sold 3.0 a day while you had any for sale, until {ago(40)[:10]}, and have 0 left" in flat(client.get("/plan"))
conn.execute("DELETE FROM build_plan_items")
conn.execute("DELETE FROM order_change_log WHERE order_id = 77")
sold((35, 36, 37), 30)
assert low()["restock"]["rate"]["per_day"] == 90 / 56, "nothing says when he had them up, so one good weekend is not thirty a day"
sold(range(31, 71), 3)
assert low()["ran_out"], "a month and a day"
at("Dodixie", 2, 0.4 * M, 10)
conn.execute("DELETE FROM build_economics_cache")
conn.commit()
reason, why = low()
assert reason == "at_a_loss" and why == f"The last one sold on {ago(31)[:10]}. Building one now would lose 124,000 ISK at Dodixie", why
assert "1 you have none of for sale would lose money now:" in flat(client.get("/plan"))
at("Hek", 2, 1.5 * M, 10)
assert low()["sell_hub"] == "Hek", "and at another hub it wouldn't"
at("Dodixie", 2, 1.0 * M, 10)
gone = BOOKS["Hek"].pop(2)
conn.execute("UPDATE build_economics_cache SET computed_at = 1000")
conn.commit()
r = low()
assert r["sell_hub"] is None and r["economics"]["priced"] and r["economics"]["sold_at"] == "Dodixie", ("none for sale at Hek now, so no price there", r)
BOOKS["Hek"][2] = gone
at("Dodixie", 2, 0.4 * M, 10)
conn.execute("DELETE FROM build_economics_cache")
conn.commit()
assert low()["sell_hub"] == "Hek"
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_singleton) "
             "VALUES (9, ?, 2, ?, 'Hangar', 'station', 500, 0)", (ANN, HOME))
conn.commit()
assert low() == ("not_selling", f"40 sales in 90 days, the last on {ago(31)[:10]}. None is up for sale now, and you have 500")
conn.execute("DELETE FROM character_assets")
conn.commit()
up(2, "Jita", 12)
assert low() == ("not_selling", f"40 sales in 90 days, the last on {ago(31)[:10]}. 12 up for sale now"), "he has them, and nobody wants them"
print("   and what he ran out of, at the rate it went while he had it, if it would pay now")

print("=" * 72)
print("11. Prices from long ago, stored by an older version")
print("=" * 72)
# 2026-12-26: the Build Plan wouldn't open. His prices were from the 14th, and
# what stored them didn't say where a thing was sold. Every check of mine had
# loaded prices first, which works them all out again.
import json
THEN = ("basis_below_replacement blueprint_type_id breakeven_price broker_fee_rate build_cost build_cost_basis cost_driver fee_rate fee_source hub_name "
        "install_cost invention_cost is_invented margin margin_basis margin_basis_pct margin_pct material_cost material_cost_basis per_unit_margin priced "
        "product_type_id reason revenue_net runs sales_tax_rate sell_price underwater units").split()


def stored(age, sell_price):
    """What he has from then, and no prices loaded since."""
    st.peek_full_hub_caches = lambda: BOOKS
    at("Hek", 2, 0.4 * M, 10), at("Dodixie", 2, sell_price, 10)
    conn.execute("DELETE FROM build_economics_cache")
    conn.commit()
    build_plan.restock_scope(price_hub="Dodixie")
    (payload,), = conn.execute("SELECT payload FROM build_economics_cache").fetchall()
    conn.execute("UPDATE build_economics_cache SET payload = ?, computed_at = ?", (json.dumps({k: json.loads(payload)[k] for k in THEN}), time.time() - age))
    conn.commit()
    st.peek_full_hub_caches = st.peek_recent_hub_caches = lambda *a, **k: None


conn.execute("DELETE FROM character_orders")
stored(3600, 0.4 * M)
assert low() == ("at_a_loss", f"The last one sold on {ago(31)[:10]}. Building one now would lose 124,000 ISK at Dodixie")
page = client.get("/plan")
assert page.status_code == 200 and "would lose money now:" in flat(page), page.status_code
stored(12.4 * 86400, 0.4 * M)
r = low()
assert r["economics"]["underwater"] and r["ran_out"], "twelve days on, they don't say what it would do now"
pane = lambda: flat(client.get("/plan")).split('id="pane-low"')[1].split("</tbody>")[0]
assert "loses 1,736,000 (" in pane() and "The prices are old, some from 12 days ago.</strong></p>" in pane() and "Dodixie prices, 12 days ago</span>" in pane(), pane()
assert [r["product_type_id"] for r in build_plan.restock_suggestions()] == [2], "and the same on the Overview"
stored(23 * 3600, 1.0 * M)
assert "makes" in pane() and "The prices are old" not in pane(), "today's needn't"
build_plan.add_item(2, 22)
for age, said in ((20, "just now"), (3600, "60 min ago"), (5 * 3600, "5 hours ago"), (47 * 3600, "47 hours ago"), (12.4 * 86400, "12 days ago")):
    conn.execute("UPDATE build_economics_cache SET computed_at = ?", (time.time() - age,))
    conn.commit()
    assert f"Priced {said}.</span>" in flat(client.get("/plan")), (age, said)
print("   it opens, they say how old they are, and they rule nothing out")

real, build_plan.restock_scope = build_plan.restock_scope, lambda **how: {}["a fault"]
page, first = flat(client.get("/plan")), flat(client.get("/"))
build_plan.restock_scope = real
assert "This list couldn't be worked out." in page and "Priced 12 days ago." in page, "his plan is there all the same"
assert "Couldn't be worked out. What went wrong is at the end of the log file." in first and "None of your top earners" not in first, "and an empty list isn't what he is told"
assert "Couldn't be worked out." not in flat(client.get("/"))
print("   and a fault in that list doesn't take the page with it")

# He loads prices several times a day, on other pages. The plan only took them
# up when it was opened within five minutes of that.
import app_routes.scans as scans
scans.build_plan = build_plan


def load():
    assert client.post("/production/opportunities/warm_cache").get_json()["started"]
    until = time.time() + 20
    while client.get("/production/opportunities/warm_status").get_json()["status"] == "running" and time.time() < until:
        time.sleep(0.05)
    return client.get("/production/opportunities/warm_status").get_json()


def loaded(force_refresh=False):
    assert force_refresh
    st.peek_full_hub_caches = st.peek_recent_hub_caches = lambda: BOOKS


real_load, st.get_or_build_full_hub_caches = st.get_or_build_full_hub_caches, loaded
old = time.time() - 12 * 86400
for on_the_plan in (True, False):
    if not on_the_plan:
        conn.execute("DELETE FROM build_plan_items")
    conn.execute("UPDATE build_economics_cache SET computed_at = ?", (old,))
    conn.commit()
    assert load()["status"] == "done"
    assert of()["computed_at"] > old + 86400, ("on the plan" if on_the_plan else "running low", of())
real, build_plan.work_out_prices = build_plan.work_out_prices, lambda: 1 / 0
assert load()["message"] == "Prices loaded.", "they are, whatever becomes of the plan"
build_plan.work_out_prices, st.get_or_build_full_hub_caches = real, real_load
print("   and loading prices on any page works these out too")

print("\nALL CASES PASSED")
