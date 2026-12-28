"""
A Tech 1 item he builds and puts into a Tech 2 one counts at what building it
cost, not at its market price (the maintainer, 2026-12-25: "fix that"). Most of his
Gas Cloud Scoop II were on record at 350,000 each too much for it.
"""
import test_support
test_support.install_stubs()
test_support.new_scratch_db()
test_support.block_market_prices({1: 10.0, 2: 10.0, 3: 500.0, 7: 900.0})

import time

import db
import manufactured_lots as ml
import market_browser
import market_universe
import station_trading
import turned_out

ANN, HUB = 1, "Dodixie"
REGION, STATION = market_universe.HUBS[HUB], market_universe.HUB_STATIONS[HUB]
db.register_character(ANN, "Ann", is_primary=True)
conn = db.get_connection()
add = lambda table, **row: conn.execute(f"INSERT OR REPLACE INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
for n, name in {1: "Iron", 2: "Tin", 3: "Gun", 30: "Gun Blueprint", 7: "Gun II", 70: "Gun II Blueprint"}.items():
    add("items", type_id=n, name=name)
add("stations", location_id=STATION, name="Dodixie IX", system_id=30002659, is_structure=0)
add("industry_cost_indices", system_id=30002659, activity_name="manufacturing", cost_index=0.05, fetched_at=time.time())
for bp, makes, needs in ((30, 3, {1: 10}), (70, 7, {3: 1, 2: 5})):
    add("sde_blueprint_products", blueprint_type_id=bp, activity_id=1, product_type_id=makes, quantity=1)
    for part, quantity in needs.items():
        add("sde_blueprint_materials", blueprint_type_id=bp, activity_id=1, material_type_id=part, quantity=quantity)


def job(number, product, runs, start, end, status="delivered", cost=0.0):
    add("character_industry_jobs", job_id=number, character_id=ANN, activity_id=1, blueprint_type_id=product * 10, blueprint_id=None, product_type_id=product,
        runs=runs, status=status, start_date=f"2026-12-{start}T00:00:00Z", end_date=f"2026-12-{end}T00:00:00Z", facility_id=STATION, cost=cost)
    conn.commit()


def ledger(number, type_id, quantity, each, day, buy=1):
    add("transactions", transaction_id=number, date=f"2026-12-{day}T00:00:00Z", type_id=type_id, quantity=quantity, unit_price=each, is_buy=buy, location_id=STATION)
    conn.commit()


def clear():
    conn.execute("DELETE FROM transactions"), conn.execute("DELETE FROM character_industry_jobs")
    conn.commit()

made = lambda type_id=3: ml.parts_he_made(conn.cursor(), type_id)
each = lambda number: (conn.execute("SELECT unit_price FROM transactions WHERE transaction_id = ?", (-number,)).fetchone() or [None])[0]

print("1. Out of the ledger, the oldest first")
ledger(1, 3, 5, 300.0, "01")
job(20, 7, 2, "02", "03")
assert made() == {}, "he has never made one. What it was priced at stands"
ledger(-10, 3, 10, 100.0, "05")          # ten built
ledger(2, 3, 4, 500.0, "06", buy=0)      # four sold: the last three he bought, and one of his own
job(21, 7, 6, "07", "08")
job(22, 7, 9, "09", "10", "cancelled")
ledger(3, 3, 2, 250.0, "11")             # two more bought
job(23, 7, 8, "12", "13", "active")
ledger(-11, 3, 50, 90.0, "14")           # built too late for any of them
assert made() == {20: (2, 600.0), 21: (6, 600.0), 23: (5, 3 * 100.0 + 2 * 250.0)}, made()
assert ml.parts_he_made(conn.cursor(), 2) == {}
clear()
ledger(4, 3, 10, 500.0, "01", buy=0)     # looted, and sold before he built any
ledger(-10, 3, 10, 100.0, "05")
job(21, 7, 6, "07", "08")
assert made() == {21: (6, 600.0)}

print("2. In what a new batch costs")
order = lambda price: {"price": price, "volume_remain": 10 ** 6, "location_id": STATION}
caches = {HUB: {t: {"liquid": True, "sell": [order(p)], "buy": []} for t, p in ((1, 5.0), (2, 20.0), (3, 400.0))}}
station_trading.peek_full_hub_caches = lambda: caches
clear()
job(21, 7, 10, "07", "08", cost=50.0)
job(30, 3, 10, "03", "05", cost=100.0)   # what it is made of, stored after it and collected with it
assert ml.sync_manufactured_lots(HUB)["created"] == 2
assert each(30) == (100 * 5 + 100) / 10 == 60.0 and each(21) == (10 * 60.0 + 50 * 20 + 50) / 10, (each(30), each(21))
job(22, 7, 10, "09", "10", cost=50.0)
job(24, 7, 10, "15", "16", cost=50.0)
job(12, 3, 4, "10", "11", cost=80.0)
assert ml.sync_manufactured_lots(HUB)["created"] == 3
assert each(22) == (10 * 400.0 + 50 * 20 + 50) / 10, "the ten he made are in the other one, so these he bought"
assert each(24) == (4 * 70.0 + 6 * 400.0 + 50 * 20 + 50) / 10, "four of his own, collected in the same refresh, and six more"

station_trading.peek_full_hub_caches = lambda: None


def refused(type_id, hub):
    if type_id == 3:
        raise market_browser.RateLimited("429")
    return {"sell_orders": [order({1: 5.0, 2: 20.0}[type_id])]}

market_browser.get_item_order_book = refused
clear()
ledger(-10, 3, 10, 60.0, "05")
job(21, 7, 10, "07", "08", cost=50.0)
job(22, 7, 10, "09", "10", cost=50.0)
out = ml.sync_manufactured_lots(HUB)
assert out["created"] == 1 and out["skipped_no_price"] == 1, "no price is needed for what he made, and one is for what he didn't"
assert each(21) == (10 * 60.0 + 50 * 20 + 50) / 10 and each(22) is None

print("3. In the old ones")
station_trading.peek_recent_hub_caches = lambda: None
for type_id, price in ((1, 5.0), (2, 20.0), (3, 400.0), (7, 2000.0)):
    for day in ("06", "07"):
        add("market_history", region_id=REGION, type_id=type_id, date=f"2026-12-{day}", average_price=price, highest_price=price, lowest_price=price,
            order_count=5, volume=30)
AT_MARKET, HIS_OWN = (10 * 400.0 + 50 * 20 + 50) / 10, (10 * 60.0 + 50 * 20 + 50) / 10


def on_record(price, cost=50.0, t1=60.0):
    """What a batch on record at `price` is on record for once it has been looked at."""
    clear()
    conn.execute("DELETE FROM batch_forecasts")
    ledger(-10, 3, 10, t1, "05")
    job(21, 7, 10, "08", "09", cost=cost)
    ledger(-21, 7, 10, price, "09")
    turned_out.note_batches(HUB, now=turned_out._when("2026-12-25T00:00:00Z"))
    assert conn.execute("SELECT COUNT(*) FROM batch_forecasts WHERE job_id = 21").fetchone() == (1,)
    return each(21)

assert on_record(AT_MARKET) == HIS_OWN
assert on_record(AT_MARKET + 7) == HIS_OWN + 7, "only the part is taken for what it is"
assert on_record(HIS_OWN) == HIS_OWN and on_record(HIS_OWN + 9) == HIS_OWN + 9, "already right: it was in his own hangar"
assert on_record(AT_MARKET, t1=390.0) == AT_MARKET, "two percent. That could be anything"
assert on_record(AT_MARKET, t1=300.0) == AT_MARKET - 100, "and dearer or cheaper, it is what it cost"
assert on_record(AT_MARKET, cost=None) == AT_MARKET, "EVE has forgotten what the job cost, so there is nothing to go by"
assert on_record(40.0) == HIS_OWN, "a material that was free, put right with his own part in it"
conn.execute("DELETE FROM market_history WHERE type_id = 2")
conn.commit()
parts = {}
assert ml.corrected_cost(conn.cursor(), ml.all_jobs(conn.cursor())[0], HUB, parts) is None and parts == {}, "nor without all the prices"
print("\nALL CASES PASSED")
