"""
Repricing costs money, and the figures have to say so.

The maintainer, 2026-10-30: "The cost of reposting orders will add up pretty quick. I
will be adjusting orders as needed, manually."

HOW OFTEN is read off his own orders: of all that were still up after so many
days, how often had they been moved by then. Until 2026-12-25 it was price
changes over orders over the days the LOG had been running, and an order is up
for days and the log for months: a twentieth of the real cost. And only What to
start had it; every other page that prices something to build has it now.
"""
import test_support
test_support.install_stubs()
test_support.new_scratch_db()
test_support.block_location_lookups()
test_support.block_market_prices({1: 10.0, 3: 500.0})

import time
from datetime import datetime, timedelta, timezone

import arbitrage_calculator
import db
import industry_calculator as ic
import market_universe
import restock
import standing_orders as so
import station_trading
from industry_calculator import build_economics

ANN, HUB = 1001, "Dodixie"
REGION, STATION = market_universe.HUBS[HUB], market_universe.HUB_STATIONS[HUB]
db.register_character(ANN, "Ann", is_primary=True)
arbitrage_calculator.get_relist_discount = lambda character_id=None: (0.5, "test")
arbitrage_calculator.get_broker_fee_rate_for = lambda location_id=None, skill_broker_rate=None: {
    "rate": 0.02 if location_id == STATION else 0.04, "source": "test", "owner_rate": None, "surcharge": 0.0}
conn = db.get_connection()
for n, name in {1: "Iron", 3: "Gun", 30: "Gun Blueprint", 9: "Whatever"}.items():
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (n, name))
now = datetime.now(timezone.utc)
stamp = lambda days_ago: (now - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
FAR = 100


def order(number, up, moves, units=lambda day: 100, side=0, ago=FAR):
    """An order for 100 at 10, up for so many days, moved on these ones to 9. units(day) is what is left of it."""
    def seen(day, old, new, issued_before, issued, left):
        conn.execute("INSERT INTO order_change_log (order_id, type_id, detected_at, old_price, new_price, old_volume_remain, new_volume_remain, old_issued, "
                     "new_issued, is_buy_order) VALUES (?, 9, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (number, stamp(ago - day), old, new, None if old is None else left, left, issued_before, issued, side))
    seen(0, None, 10.0, None, stamp(ago), 100)
    before, price = stamp(ago), 10.0
    for day in moves:
        seen(day, price, 9.0 + day / 1000, before, stamp(ago - day), units(day))
        before, price = stamp(ago - day), 9.0 + day / 1000
    seen(up, price, price, before, before, 1)      # sold some more, and that is the last seen of it
    conn.commit()

print("1. Too few of his orders to go by is not the same as none of them moved")
assert so.reprices_in(7) is None and so.reprice_drag(1e6, 7) is None and so.repricing_each(100.0, 10, 1.0, STATION) == 0.0
for n in range(19):
    order(n, 10, [1, 2, 6])
assert so.reprices_in(7) is None, "19"
order(500, 10, [1, 2, 6], side=1)
assert so.reprices_in(7) is None, "a buy order says nothing about selling"
order(19, 10, [1, 2, 6], units=lambda day: 50)

print("2. By how long it is up, not by how long the app has been looking")
near = lambda pair, times, worth: abs(pair[0] - times) < 1e-9 and abs(pair[1] - worth) < 0.01
assert near(so.reprices_in(7), 3, 3 * 0.9 * 19.5 / 20), (so.reprices_in(7), "one of them had half sold, and half costs half as much")
assert so.reprices_in(1.5)[0] == 1 and so.reprices_in(0.5) == (0, 0)
assert so.reprices_in(400) == so.reprices_in(10), "none of them lasted longer than ten days, so that is as far as it knows"
for n in range(20, 60):
    order(n, 2, [])
assert so.reprices_in(1.5)[0] == 20 / 60 and so.reprices_in(7)[0] == 3, "forty that sold in two days say nothing about a week"
for n in range(100, 125):
    order(n, 40, [])
assert so.reprices_in(30)[0] == so.reprices_in(9)[0] == 3 * 20 / 45, ("the ones that last a month are those nobody undercuts. A month doesn't cost less than a week",
                                                                        so.reprices_in(30))
conn.execute("DELETE FROM order_change_log WHERE order_id >= 20")
for n in range(200, 220):       # still up, and not seen to change since
    order(n, 0.1, [], ago=30)
    conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, volume_remain, issued, duration, location_id, region_id) "
                 "VALUES (?, 9, 0, 10.0, 100, ?, 90, ?, ?)", (n, stamp(30), STATION, REGION))
conn.commit()
assert so.reprices_in(7)[0] == 1.5, "they have been up for a month"
conn.execute("DELETE FROM order_change_log WHERE order_id >= 200"), conn.execute("DELETE FROM character_orders")
conn.commit()

print("3. EVE's own relist formula, for what is left of the order each time")
drag = so.reprice_drag(1e6, 7, location_id=STATION)
assert drag["fee_each"] == arbitrage_calculator.relist_fee(1e6, 1e6, 0.02, 0.5) == 1e4
assert drag["expected"] == 3 and abs(drag["total"] - 1e4 * so.reprices_in(7)[1]) < 1e-6 and set(drag) == {"fee_each", "expected", "total"}
assert so.reprice_drag(1e6, 7)["fee_each"] == 2e4, "somewhere else, somewhere else's rate"
assert so.reprice_drag(0, 7) is None and so.reprice_drag(1e6, None) is None and so.reprice_drag(1e6, 0) is None

print("4. For what he would put up for sale, not for one run")
restock.set_target_cover_days(7)
WEEK, LONG = (0.01 * so.reprices_in(d)[1] for d in (7, 10))
close = lambda a, b: abs(a - b) < 1e-9 * max(abs(a), abs(b), 1)
assert LONG == WEEK, "none after day six"
assert close(so.repricing_each(1e6, 1, 5.0, STATION), 1e6 * WEEK), "a week of sales"
assert close(so.repricing_each(1e6, 1, None, STATION), 1e6 * WEEK), "nobody has looked how fast it sells"
restock.set_target_cover_days(1)
assert close(so.repricing_each(1e6, 1, 5.0, STATION), 1e6 * 0.01 * so.reprices_in(1)[1])
assert close(so.repricing_each(1e6, 20, 5.0, STATION), 1e6 * 0.01 * so.reprices_in(4)[1]), "unless what he makes takes longer than that to sell"
assert so.repricing_each(1.0, 1, 5.0, STATION) == 100 * so.reprices_in(1)[1] / 5, "EVE charges 100 ISK at the least"
restock.set_target_cover_days(7)

print("5. On every page that prices something to build")
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, 'Dodixie IX', 30002659, 0)", (STATION,))
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (30002659, 'manufacturing', 0.05, ?)", (time.time(),))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity) VALUES (30, 1, 3, 2)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (30, 1, 1, 10)")
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (900, ?, 30, ?, -1, 0, 0, -1)", (ANN, STATION))
for day in range(1, 31):
    conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume) "
                 "VALUES (?, 3, ?, 1000, 1000, 1000, 20, 500)", (REGION, (now - timedelta(days=day)).date().isoformat()))
conn.execute("INSERT INTO market_history_sync (region_id, type_id, fetched_at) VALUES (?, 3, ?)", (REGION, time.time()))
conn.commit()
sell = lambda price: [{"price": price, "volume_remain": 10 ** 6, "location_id": STATION}]
book = {HUB: {1: {"liquid": True, "sell": sell(20.0), "buy": []}, 3: {"liquid": True, "sell": sell(1000.0), "buy": []}}}
station_trading.peek_full_hub_caches = station_trading.peek_recent_hub_caches = lambda: book
import market_browser
market_browser.get_item_order_book = lambda type_id, hub: {"sell_orders": book[HUB][type_id]["sell"]}

fee_rate = ic.get_sell_fee_rate(STATION)[0]
row = ic.scan_manufacturing_opportunities(HUB)[0]
assert close(row["repricing"], 2000 * WEEK) and close(row["net_margin"], 2000 * (1 - fee_rate) - 2000 * WEEK - row["build_cost"]), row
job = ic.get_build_vs_buy(900, 3, HUB)
assert close(job["repricing"], 6000 * WEEK) and close(job["net_margin"], 6000 * (1 - fee_rate - WEEK) - job["build_cost"])
assert close(job["net_revenue"], 6000 * (1 - fee_rate - WEEK)) and close(job["margin"], 6000 - job["build_cost"]), "before fees is before all of them"
plan = build_economics.product_build_economics(conn.cursor(), 3, HUB, hub_caches=book, location_id=STATION, system_id=30002659)
assert close(plan["repricing"], 2000 * WEEK) and close(plan["margin"], row["net_margin"]), "the same figure as on Production"
assert close(plan["breakeven_price"] * 2 * (1 - fee_rate - WEEK), plan["build_cost"]), "and what it has to sell at pays for it too"
book[HUB].pop(3)
assert ic.get_build_vs_buy.__name__ and build_economics.product_build_economics(conn.cursor(), 3, HUB, hub_caches=book)["priced"] is False

print("6. My Orders")
status = {"type_id": 3, "region_id": REGION, "location_id": STATION, "is_buy_order": False, "my_price": 1200.0, "volume_remain": 500}
found = so.order_economics(status, cost_basis_by_type={3: 1000.0}, share=0.2)
assert found["fill_days"] == 5.25 and found["reprice_drag"]["expected"] == 2
assert close(found["margin_after_reprices"], found["margin_per_unit"] - found["reprice_drag"]["total"] / 500)
assert found["return_per_day"] < so.return_per_day(found["margin_per_unit"], 500, found["capital_locked"], 5)

import app as flaskapp
import app_routes.character_data as cd
import report
import undercut_check
conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, volume_remain, issued, duration, location_id, region_id) "
             "VALUES (9401, 3, 0, 1200.0, 500, ?, 90, ?, ?)", (stamp(0), STATION, REGION))
conn.commit()
undercut_check.get_order_book_for_check = lambda region_id, type_id: None
report.get_cost_basis_by_type = lambda: {3: 1000.0}
station_trading.peek_full_hub_caches = lambda: None
flaskapp.get_or_refresh_character_data = cd.get_or_refresh_character_data = lambda *a, **k: None
cd.top_up_sales_figures = lambda: None      # asks EVE, in the background
flaskapp.app.config["TESTING"] = True
flat = " ".join(flaskapp.app.test_client().get("/orders").get_data(as_text=True).split())
assert "after ~2 reprices" in flat and "by the time they had been up that long" in flat, "on the row, not only in what pops up"
print("\nALL CASES PASSED")
