"""
An item that sells for far more than it normally does (2026-12-25). The maintainer
started 27 batches at a price like that, and they came in 155M short. The page
says so, says what the normal price would make of it, and counts nothing
differently.
"""
import test_support
test_support.install_stubs()
test_support.new_scratch_db()
test_support.block_market_prices({1: 10.0, 3: 500.0, 6: 10.0, 7: 900.0})

import datetime
import time

import app as flaskapp
import build_plan
import db
import industry_calculator as ic
import market_browser
import market_history as mh
import market_universe
import station_trading
from industry_calculator import build_economics

ANN, HUB = 1001, "Dodixie"
REGION, STATION = market_universe.HUBS[HUB], market_universe.HUB_STATIONS[HUB]
db.register_character(ANN, "Ann", is_primary=True)
conn = db.get_connection()
today = datetime.datetime.now(datetime.timezone.utc).date()
for n, name in {1: "Iron", 3: "Gun", 30: "Gun Blueprint", 6: "Datacore", 7: "Gun II", 70: "Gun II Blueprint"}.items():
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (n, name))


def history(type_id, *highs):
    """The daily highs, the latest last and yesterday's."""
    conn.execute("DELETE FROM market_history WHERE type_id = ?", (type_id,))
    for i, high in enumerate(reversed(highs)):
        conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume) "
                     "VALUES (?, ?, ?, 1, ?, 1, 20, 500)", (REGION, type_id, (today - datetime.timedelta(days=i + 1)).isoformat(), high))
    conn.execute("INSERT OR REPLACE INTO market_history_sync (region_id, type_id, fetched_at) VALUES (?, ?, ?)", (REGION, type_id, time.time()))
    conn.commit()

print("1. Against the last three months")
high = lambda price, type_id=3: mh.normal_price_if_high(REGION, type_id, price)
assert high(1e9) is None, "nobody has looked"
history(3, *[100.0] * 14)
assert high(1e9) is None, "two weeks of trading don't make a normal price"
history(3, *[1.0] * 120, *[100.0] * 60, *[500.0] * 29)
assert high(130.0) == 100.0 and high(129.9) is None and high(500.0) == 100.0, "the middle one of ninety days, whatever it did before that or last month"
assert high(None) is None and mh.normal_price_if_high(None, 3, 500.0) is None

print("2. On everything that prices something to build")
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, 'Dodixie IX', 30002659, 0)", (STATION,))
for activity in ("manufacturing", "invention", "copying"):
    conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (30002659, ?, 0.05, ?)", (activity, time.time()))
for bp, activity, makes, per_run, chance, needs in ((30, 1, 3, 2, None, 1), (70, 1, 7, 1, None, 3), (30, 8, 70, 10, 0.5, 6)):
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (?, ?, ?, ?, ?)",
                 (bp, activity, makes, per_run, chance))
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, ?, ?, 1)", (bp, activity, needs))
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (900, ?, 30, ?, -1, 0, 0, -1)", (ANN, STATION))
history(3, *[100.0] * 60, *[500.0] * 29)
history(7, *[1000.0] * 60, *[3000.0] * 29)
conn.commit()
sell = lambda price: {"liquid": True, "buy": [], "sell": [{"price": price, "volume_remain": 10 ** 6, "location_id": STATION}]}
book = {HUB: {1: sell(300.0), 3: sell(500.0), 6: sell(50.0), 7: sell(3000.0)}}
station_trading.peek_full_hub_caches = station_trading.peek_recent_hub_caches = lambda: book
market_browser.get_item_order_book = lambda type_id, hub: {"sell_orders": book[HUB][type_id]["sell"]}
fee_rate = ic.get_sell_fee_rate(STATION)[0]
close = lambda a, b: abs(a - b) < 1e-6 * max(abs(a), abs(b), 1)

row = ic.scan_manufacturing_opportunities(HUB)[0]
assert row["sell_price"] == 500.0 and close(row["net_margin"], 1000 * (1 - fee_rate) - row["build_cost"]), "today's price is what counts"
assert row["at_normal"]["price"] == 100.0 and close(row["at_normal"]["net_margin"], 200 * (1 - fee_rate) - row["build_cost"]) and row["at_normal"]["net_margin"] < 0 < row["net_margin"]
gun2 = ic.scan_potential_inventions(HUB)[0]
units = gun2["total_units_produced"]
assert gun2["at_normal"]["price"] == 1000.0 and close(gun2["at_normal"]["net_margin"], units * 1000 * (1 - fee_rate) - gun2["total_build_cost"])
job = ic.get_build_vs_buy(900, 3, HUB)
assert close(job["at_normal"]["net_margin"], 600 * (1 - fee_rate) - job["build_cost"])
plan = build_economics.product_build_economics(conn.cursor(), 3, HUB, hub_caches=book, location_id=STATION, system_id=30002659)
assert plan["at_normal"] == row["at_normal"], "and the Build Plan has the same"
# With what repricing costs him in there as well.
import standing_orders
standing_orders.repricing_each = lambda price, units, per_day, location_id: price / 10
row, gun2, job = ic.scan_manufacturing_opportunities(HUB)[0], ic.scan_potential_inventions(HUB)[0], ic.get_build_vs_buy(900, 3, HUB)
assert close(row["at_normal"]["net_margin"], 200 * (0.9 - fee_rate) - row["build_cost"]) and close(row["repricing"], 100)
assert close(gun2["repricing"], units * 300) and close(gun2["net_margin"], units * 3000 * (0.9 - fee_rate) - gun2["total_build_cost"])
assert close(gun2["at_normal"]["net_margin"], units * 1000 * (0.9 - fee_rate) - gun2["total_build_cost"])
assert close(job["at_normal"]["net_margin"], 600 * (0.9 - fee_rate) - job["build_cost"])

print("3. The pages say it")
flaskapp.app.config["TESTING"] = True
flaskapp.get_or_refresh_character_data = flaskapp.refresh_in_background = lambda *a, **k: None
import app_routes.character_data
app_routes.character_data.top_up_sales_figures = lambda: None
client = flaskapp.app.test_client()
flat = lambda url: " ".join(client.get(url).get_data(as_text=True).split())
tag = lambda url: flat(url).split('class="tag warn" title="It sells for about')[1].split("</span>")[0]
found = tag("/production?activity=opportunities&hub=Dodixie")
assert found.startswith(" 500.00 now. The normal price over the last three months is 100.00. At the normal price a run would lose ") and found.endswith(">price is high"), found
assert "one success would make" in tag("/production?activity=potential_inventions&hub=Dodixie")
assert "this job would lose" in tag("/production?activity=manufacturing&hub=Dodixie&runs=3&blueprint_item_id=900")
import what_to_start
import restock
restock.set_target_cover_days(7)
assert "a run would lose" in tag("/production?activity=start&hub=Dodixie")
assert "one success would make" in tag("/production?activity=start&side=invent&hub=Dodixie")
build_plan.add_item(3, 10)
db.set_setting("build_plan_price_hub", HUB)
html = flat("/plan")
assert "10 to start, price is high" in html and "The price is unusually high:</strong> about 500.00, and 100.00 is normal. At the normal price it would lose" in html
assert html.split("At the normal price it would lose ")[1].split(".")[0] == "{:,.0f} ISK on 10".format(-5 * row["at_normal"]["net_margin"]), "for all ten of them"
history(3, *[500.0] * 89)
assert "price is high" not in flat("/production?activity=opportunities&hub=Dodixie").split("<tbody>")[1], "the price it has always had"
print("\nALL CASES PASSED")
