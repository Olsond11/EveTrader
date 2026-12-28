"""
What a batch cost is written down once and stays. A material nobody could
price counted as free in it (found 2026-12-25, 13 of the maintainer's batches: 200 Warp
Scrambler I at 5,815 each instead of 72,000, while EVE was refusing price
lookups). Now it waits for a price, and the old ones are put right.
"""
import test_support
test_support.install_stubs()
test_support.new_scratch_db()
test_support.block_market_prices({1: 10.0, 2: 10.0, 3: 500.0})

import db
import industry_calculator as ic
import manufactured_lots as ml
import market_browser
import market_universe
import station_trading
import turned_out

ANN, HUB = 1, "Dodixie"
REGION, STATION = market_universe.HUBS[HUB], market_universe.HUB_STATIONS[HUB]
db.register_character(ANN, "Ann", is_primary=True)
conn = db.get_connection()
conn.executemany("INSERT INTO items (type_id, name) VALUES (?, ?)", ((1, "Iron"), (2, "Tin"), (3, "Gun"), (30, "Gun Blueprint")))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, 'Dodixie IX', 30002659, 0)", (STATION,))
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (30002659, 'manufacturing', 0.05, strftime('%s','now'))")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity) VALUES (30, 1, 3, 1)")
conn.executemany("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (30, 1, ?, ?)", ((1, 10), (2, 5)))
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (900, ?, 30, ?, -1, 0, 0, -1)", (ANN, STATION))


def job(number, start="2026-12-10T00:00:00Z", end="2026-12-11T00:00:00Z", blueprint=900):
    conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, blueprint_type_id, blueprint_id, product_type_id, runs, status, "
                 "start_date, end_date, facility_id, cost) VALUES (?, ?, 1, 30, ?, 3, 10, 'delivered', ?, ?, ?, 100.0)",
                 (number, ANN, blueprint, start, end, STATION))
    conn.commit()


def history(type_id, day, high, low=None):
    conn.execute("INSERT OR REPLACE INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume) "
                 "VALUES (?, ?, ?, ?, ?, ?, 5, 30)", (REGION, type_id, day, high, high, low or high))
    conn.commit()


each = lambda number: (conn.execute("SELECT unit_price FROM transactions WHERE transaction_id = ?", (-number,)).fetchone() or [None])[0]
order = lambda price: {"price": price, "volume_remain": 10 ** 6, "location_id": STATION}
on_sale = lambda **prices: {HUB: {t: {"liquid": True, "sell": [order(p)], "buy": []} for t, p in ((1, prices.get("iron")), (2, prices.get("tin"))) if p}}

print("1. A price that couldn't be looked up")
station_trading.peek_full_hub_caches = lambda: None


def refused(type_id, hub):
    if type_id == 2:
        raise market_browser.RateLimited("429")
    return {"sell_orders": [order(10.0)]}

market_browser.get_item_order_book = refused
history(2, "2099-01-01", 20.0)
job(1)
out = ml.sync_manufactured_lots(HUB)
assert out["created"] == 0 and out["skipped_no_price"] == 1 and each(1) is None, "it can be at the next refresh, so it waits"
market_browser.get_item_order_book = lambda type_id, hub: {"sell_orders": [order({1: 10.0, 2: 20.0}[type_id])]}
assert ml.sync_manufactured_lots(HUB)["created"] == 1 and each(1) == (100 * 10 + 50 * 20 + 100) / 10

print("2. One nobody is selling")
station_trading.peek_full_hub_caches = lambda: on_sale(iron=10.0)
conn.execute("DELETE FROM market_history")
job(2)
assert ml.sync_manufactured_lots(HUB)["skipped_no_price"] == 1 and each(2) is None
import datetime
yesterday = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)).date().isoformat()
history(2, yesterday, 30.0)
assert ml.sync_manufactured_lots(HUB)["created"] == 1 and each(2) == (100 * 10 + 50 * 30 + 100) / 10, "what people paid for it lately"
print("3. ...of which he has some himself")
conn.execute("DELETE FROM market_history")
line = {"type_id": 2, "name": "Tin", "quantity": 10, "line_cost": 0.0, "qty_from_market": 3, "qty_from_untracked_assets": 7,
        "market_unavailable": True, "usual_unit_cost": None, "untracked_price_unavailable": True}
some, _total = ml._with_his_own_parts(conn.cursor(), [line], 9, {2: {9: (4, 80.0)}})
assert ml.ic.unpriced(some) == ["Tin"], "four of the ten he made, and nobody knows what the rest cost"
all_of_it, total = ml._with_his_own_parts(conn.cursor(), [line], 9, {2: {9: (10, 200.0)}})
assert ml.ic.unpriced(all_of_it) == [] and total == 200.0 and line["market_unavailable"], "all of them"

print("4. The ones written down before")
station_trading.peek_recent_hub_caches = lambda: None
conn.execute("DELETE FROM market_history")
for day in ("2026-12-08", "2026-12-09"):
    history(1, day, 10.0, 8.0), history(2, day, 30.0, 25.0), history(3, day, 500.0)
history(2, "2026-09-01", 1.0)     # too long ago to say anything
history(2, "2026-12-12", 1.0)     # and this is afterwards


def on_record(number, unit_price, **kw):
    job(number, **kw)
    conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
                 "VALUES (?, '2026-12-11T00:00:00Z', 3, 10, ?, 1, ?)", (-number, unit_price, STATION))
    conn.commit()

least = (100 * 8 + 50 * 25 + 100) / 10
on_record(3, 110.0)                   # the tin was free
on_record(4, least)                   # cheap, but it can be
on_record(5, 400.0)                   # dear, and none of our business
on_record(6, least * 0.92, blueprint=12345)     # its copy is gone: perhaps it was a good one
conn.execute("DELETE FROM transactions WHERE transaction_id IN (-1, -2)")
conn.commit()
turned_out.note_batches(HUB)
assert each(3) == (100 * 10 + 50 * 30 + 100) / 10, ("at the usual prices of the days before", each(3))
assert (each(4), each(5), each(6)) == (least, 400.0, least * 0.92)
assert ml.is_counted_short(conn.cursor(), {"job_id": 77, "blueprint_id": None}, HUB) is False, "nothing on record, nothing to put right"
conn.execute("UPDATE transactions SET unit_price = 110 WHERE transaction_id = -3")
conn.commit()
turned_out.note_batches(HUB)
assert each(3) == 110.0, "looked at once, when it is first noted"

print("5. Unless he did get it that cheap")
conn.execute("DELETE FROM batch_forecasts")
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (9, '2026-12-01T00:00:00Z', 2, 50, 0.0, 1, ?)", (STATION,))
conn.commit()
turned_out.note_batches(HUB)
assert each(3) == 110.0
print("\nALL CASES PASSED")
