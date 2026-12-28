"""
What a batch was expected to earn against what it did (2026-12-25): the
figure is written down when a job starts, worked out afterwards from the
daily prices for one that started before, and held against the ledger.
"""
import test_support
test_support.install_stubs()
test_support.new_scratch_db()
test_support.block_market_prices({1: 10.0, 3: 500.0, 6: 10.0})

import time
from datetime import datetime, timezone

import app as flaskapp
import build_plan
import db
import market_universe
import matching
import report
import standing_orders
import station_trading
import turned_out

ANN, HUB = 1, "Dodixie"
REGION, STATION = market_universe.HUBS[HUB], market_universe.HUB_STATIONS[HUB]
NOW = datetime(2026, 12, 25, 12, tzinfo=timezone.utc).timestamp()
db.register_character(ANN, "Ann", is_primary=True)
conn = db.get_connection()
add = lambda table, **row: conn.execute(f"INSERT OR REPLACE INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
for n, name in {1: "Iron", 3: "Gun", 30: "Gun Blueprint", 4: "Shot", 40: "Shot Blueprint", 5: "Relic", 50: "Relic Blueprint",
                6: "Datacore", 7: "Gun II", 70: "Gun II Blueprint", 8: "Bolt", 34201: "Accelerant Decryptor"}.items():
    add("items", type_id=n, name=name)
add("corporations", corporation_id=9, name="Us", fetched_at=0)
add("stations", location_id=STATION, name="Dodixie IX", system_id=30002659, is_structure=0)
for activity in ("manufacturing", "invention"):
    add("industry_cost_indices", system_id=30002659, activity_name=activity, cost_index=0.05, fetched_at=time.time())
for bp, makes, per_run, needs in ((30, 3, 1, 1), (40, 4, 100, 1), (50, 5, 1, 8), (70, 7, 1, 1)):
    add("sde_blueprint_products", blueprint_type_id=bp, activity_id=1, product_type_id=makes, quantity=per_run)
    add("sde_blueprint_materials", blueprint_type_id=bp, activity_id=1, material_type_id=needs, quantity=10)
add("sde_blueprint_products", blueprint_type_id=30, activity_id=8, product_type_id=70, quantity=10, probability=0.5)
add("sde_blueprint_materials", blueprint_type_id=30, activity_id=8, material_type_id=6, quantity=2)


def job(number, product, start, end, status="delivered", runs=10, cost=100.0, blueprint=900):
    add("corporation_industry_jobs", job_id=number, corporation_id=9, installer_id=ANN, activity_id=1, blueprint_type_id=product * 10,
        blueprint_id=blueprint, product_type_id=product, runs=runs, status=status, start_date=start, end_date=end, facility_id=STATION, cost=cost)
    conn.commit()


def built(number, product, quantity, each, when):
    add("transactions", transaction_id=-number, date=when, type_id=product, quantity=quantity, unit_price=each, is_buy=1, location_id=STATION)


def history(type_id, day, high):
    add("market_history", region_id=REGION, type_id=type_id, date=day, average_price=1.0, highest_price=high, lowest_price=1.0, order_count=5, volume=30)

noted = lambda: {r[0]: dict(zip(("later", "price", "fee", "materials", "install", "invention", "start", "end", "cost"), r[1:])) for r in conn.execute(
    "SELECT job_id, from_history, price, fee_rate, materials, install, invention, start_date, end_date, job_cost FROM batch_forecasts")}
order = lambda price: {"price": price, "volume_remain": 10 ** 6, "location_id": STATION}
market = lambda **prices: {HUB: {{"iron": 1, "gun": 3, "gun2": 7, "core": 6, "extra": 34201}[n]: {"liquid": True, "sell": [order(p)], "buy": []} for n, p in prices.items()}}

print("1. A job that has just started")
job(1, 3, "2026-12-25T10:00:00Z", "2026-12-26T10:00:00Z", "active")
station_trading.peek_recent_hub_caches = lambda: None
assert turned_out.note_batches(HUB, now=NOW) == 0, "no prices this minute. There may be at the next refresh"
station_trading.peek_recent_hub_caches = lambda: market(iron=20.0)
assert turned_out.note_batches(HUB, now=NOW) == 0, "nobody is selling a gun this hour"
station_trading.peek_recent_hub_caches = lambda: market(iron=20.0, gun=1000.0)
assert turned_out.note_batches(HUB, now=NOW) == 1
one = noted()[1]
fee = one["fee"]
assert one["later"] == 0 and one["price"] == 1000.0 and one["materials"] == 200.0 and one["invention"] == 0 and 0 < fee < 0.2, one
assert one["install"] > 0 and one["install"] != 10.0, "what the app thinks the job costs. What it did cost is on the other side"
assert (one["start"], one["end"], one["cost"]) == ("2026-12-25T10:00:00Z", "2026-12-26T10:00:00Z", 100.0)
station_trading.peek_recent_hub_caches = lambda: market(iron=99.0, gun=9.0)
assert turned_out.note_batches(HUB, now=NOW) == 0 and noted()[1] == one, "written down once"

print("2. One from before: the daily prices of the days before it")
for day, iron, gun in (("2026-10-20", 1.0, 1.0), ("2026-12-01", 30.0, 1100.0), ("2026-12-02", 30.0, 1200.0), ("2026-12-03", 30.0, 1300.0),
                       ("2026-12-04", 77.0, 7777.0), ("2026-12-24", 1.0, 1.0)):
    history(1, day, iron), history(3, day, gun)
job(2, 3, "2026-12-04T08:00:00Z", "2026-12-05T08:00:00Z")
job(3, 3, "2026-12-04T08:01:00Z", "2026-12-05T08:01:00Z")
job(4, 3, "2026-12-04T08:02:00Z", "2026-12-05T08:02:00Z", "cancelled")
job(5, 5, "2026-12-04T08:00:00Z", "2026-12-05T08:00:00Z")
# Today they pay 1 for a gun. Nobody knew that on the 4th.
import market_history
market_history.peek_history = lambda *a, **k: [{"highest": 1.0}]
assert turned_out.note_batches(HUB, now=NOW) == 2 and set(noted()) == {1, 2, 3}, "not the cancelled one, nor what there are no prices for"
two = noted()[2]
assert two["later"] == 1 and two["price"] == 1200.0 and two["materials"] == 300.0, ("not that day's own, not today's, not two months old", two)
assert two["install"] == 10.0, "that is on record"

job(9, 3, "2026-12-25T11:00:00Z", "2026-12-25T11:30:00Z", runs=1)
built(9, 3, 1, 400.0, "2026-12-25T11:30:00Z")
conn.commit()
station_trading.peek_recent_hub_caches = lambda: None
assert turned_out.note_batches(HUB, now=NOW) == 0, "a new one waits for prices of its own, and yesterday's are there"
assert turned_out.note_batches(HUB, now=NOW + 86400) == 1 and noted()[9]["later"] == 1, "for a day. And it is one job, delivered or not"
conn.execute("DELETE FROM transactions WHERE transaction_id = -9")

print("3. One EVE has forgotten: 90 days. It is still in the ledger")
history(1, "2026-08-31", 5.0), history(4, "2026-08-31", 3.0)
built(6, 4, 1000, 2.0, "2026-09-01T00:00:00Z")
conn.commit()
assert turned_out.note_batches(HUB, now=NOW) == 1
six = noted()[6]
assert six["price"] == 3.0 and six["materials"] == 0.5 and six["start"] is None and six["cost"] is None and six["install"] > 0, six
print("   and a job that is forgotten later keeps its own dates")

print("4. An invented one")
job(7, 7, "2026-12-25T10:00:00Z", "2026-12-26T10:00:00Z", "active", cost=50.0)
station_trading.peek_recent_hub_caches = lambda: market(iron=20.0, gun2=5000.0, core=1000.0, extra=9.0)
asked = []
import industry_calculator.build_economics as economics
real = economics.product_build_economics
economics.product_build_economics = lambda *a, **k: asked.append(k) or real(*a, **k)
build_plan.add_item(7, 10, decryptor="accelerant")
turned_out.note_batches(HUB, now=NOW)
assert noted()[7]["invention"] > 0 and asked[-1]["decryptor_key"] == "accelerant", (noted()[7], asked[-1])
assert asked[-1]["location_id"] == STATION, "for the parts he can build himself there"
job(17, 7, "2026-12-01T10:00:00Z", "2026-12-02T10:00:00Z")
history(1, "2026-11-20", 30.0), history(7, "2026-11-20", 4000.0)
conn.commit()
assert turned_out.note_batches(HUB, now=NOW) == 0 and asked[-1]["location_id"] == STATION, "a datacore nobody bought in those days isn't one at today's price"
history(6, "2026-11-20", 900.0)
conn.commit()
turned_out.note_batches(HUB, now=NOW)
assert asked[-1]["decryptor_key"] is None and asked[-1]["location_id"] is None, "nobody knows what he used then, or had"
economics.product_build_economics = lambda *a, **k: {**real(*a, **k), "built_parts": [{"install_cost": 20.0}, {"install_cost": 30.0}]}
standing_orders.repricing_each, unpriced = lambda price, units, per_day, location_id: price / 100, standing_orders.repricing_each
seven, _ = noted()[7], conn.execute("DELETE FROM batch_forecasts WHERE job_id = 7")
conn.commit()
turned_out.note_batches(HUB, now=NOW)
standing_orders.repricing_each = unpriced
assert abs(noted()[7]["fee"] - seven["fee"] - 0.01) < 1e-9, "what repricing usually costs is expected too"
assert noted()[7]["materials"] == seven["materials"] + 5 and abs(noted()[7]["install"] - seven["install"] + 5) < 1e-9, "a part's own job is in what the part costs"
economics.product_build_economics = real
conn.execute("DELETE FROM corporation_industry_jobs WHERE job_id = 17")
conn.commit()

print("5. The prices that are missing are looked up")
add("market_history_sync", region_id=REGION, type_id=5, fetched_at=turned_out._when("2026-12-06T00:00:00Z"))
conn.commit()
assert turned_out.wants_history(REGION) == {8}, "bolts, for the relic. The relic itself was looked at after it started"
add("market_history_sync", region_id=REGION, type_id=8, fetched_at=turned_out._when("2026-10-01T00:00:00Z"))
conn.commit()
assert turned_out.wants_history(REGION) == {8}, "October's prices are no help"
import industry_calculator
industry_calculator.buildable_products = lambda: []
looked_up = []
standing_orders.market_history.ensure_history_synced = lambda region, type_id, max_age: looked_up.append((region, type_id))
standing_orders.esi_client.error_budget = lambda: {"low": False}
assert standing_orders.top_up_buildable_history(REGION) == 1 and looked_up == [(REGION, 8)]

print("6. One that can't be worked out keeps nobody waiting")
def broken(cur, product_type_id, *a, **k):
    if product_type_id == 5:
        raise KeyError("odd")
    return real(cur, product_type_id, *a, **k)
economics.product_build_economics = broken
history(5, "2026-12-02", 100.0), history(8, "2026-12-02", 5.0)
job(8, 3, "2026-12-04T20:00:00Z", "2026-12-05T20:00:00Z", runs=5, cost=50.0)
assert turned_out.note_batches(HUB, now=NOW) == 1 and len(turned_out._SAID) == 1
economics.product_build_economics = real

print("7. What came of them")
# Ten of batch 2, ten of 3 and five of 8 went on the market. The relic sold too.
for number, product, quantity, each in ((2, 3, 10, 400.0), (3, 3, 10, 400.0), (8, 3, 5, 410.0), (5, 5, 10, 70.0)):
    built(number, product, quantity, each, f"2026-12-05T0{number if number < 9 else 9}:00:00Z")


def sold(number, product, quantity, each, when, tax):
    add("transactions", transaction_id=number, date=when, type_id=product, quantity=quantity, unit_price=each, is_buy=0, location_id=STATION)
    add("journal_entries", journal_id=number, date=when, ref_type="transaction_tax", amount=-tax)

sold(101, 3, 14, 900.0, "2026-12-07T08:00:00Z", 140.0)
sold(102, 3, 4, 800.0, "2026-12-15T08:00:00Z", 40.0)
sold(103, 5, 1, 100.0, "2026-12-15T09:00:00Z", 1.0)
sold(104, 4, 1000, 4.0, "2026-09-02T00:00:00Z", 0.0)
conn.commit()
matching.run_matching()
report.get_prorated_sell_fees = lambda since=None: ({3: 1800.0}, {})
items, total = turned_out.by_item()
assert [i["name"] for i in items] == ["Gun", "Shot", "Relic"], "the furthest below what was expected first, and last the ones nobody knows"
gun = items[0]
assert gun["sold"] == 18 and len(gun["batches"]) == 1, "started within minutes of each other: one batch"
batch = gun["batches"][0]
assert (batch["made"], batch["sold"], batch["left"], batch["used"], batch["jobs"]) == (20, 18, 2, 0, 2), batch
close = lambda a, b: abs(a - b) < 0.01
assert close(gun["expected"]["price"], 18 * 1200) and close(gun["expected"]["fees"], 18 * 1200 * fee)
assert close(gun["expected"]["materials"], 18 * 300) and close(gun["expected"]["install"], 18 * 10)
assert close(gun["expected"]["profit"], 18 * (1200 * (1 - fee) - 310))
assert close(gun["got"]["price"], 14 * 900 + 4 * 800) and close(gun["got"]["fees"], 180 + 1800), "the tax, and the item's share of the broker fees"
assert close(gun["got"]["materials"], 18 * 390) and close(gun["got"]["install"], 18 * 10)
assert close(gun["got"]["profit"], 15800 - 1980 - 18 * 400) and close(gun["difference"], gun["got"]["profit"] - gun["expected"]["profit"])
assert gun["why"][0] == "price" and close(gun["why"][1], 15800 - 18 * 1200)
assert batch["afterwards"] and not batch["forgotten"] and close(batch["days"], 10)
shot, relic = items[1:]
assert shot["batches"][0]["forgotten"] and close(shot["got"]["price"], 4000) and close(shot["got"]["materials"] + shot["got"]["install"], 2000)
assert relic["expected"] is None and relic["difference"] is None and relic["unknown"] == 1 and relic["sold"] == 1 and relic["why"] is None
assert total["unknown"] == 1 and close(total["difference"], gun["difference"] + shot["difference"]), "the relic is not in it, and not counted as nothing"
later, _ = turned_out.by_item("2026-12-10T00:00:00Z")
assert {i["name"]: i["sold"] for i in later} == {"Gun": 4, "Relic": 1} and later[0]["batches"][0]["left"] == 2 and later[0]["batches"][0]["used"] == 0
assert turned_out.by_item("2027-01-01T00:00:00Z") == ([], {"sold": 0, "expected": None, "got": None, "unknown": 0, "difference": None, "why": None})
conn.execute("DELETE FROM corporation_industry_jobs")
conn.commit()
assert turned_out.by_item()[0][0] == gun, "EVE has forgotten the jobs, and the page hasn't"

# A batch from before has the fees he was paying then. Fifty days on, a fifth
# of what he sold went on tax and a tenth on brokers, whatever today's rates are.
conn.execute("DELETE FROM journal_entries"), conn.execute("DELETE FROM transactions WHERE transaction_id > 200")
for number, day, type_id, value, tax, broker in ((301, "2026-10-20", 3, 1000.0, 990.0, 990.0), (302, "2026-11-10", 3, 1000.0, 200.0, 50.0),
                                                 (303, "2026-11-20", 3, 1000.0, 200.0, 150.0), (304, "2026-11-25", 8, 8000.0, 1600.0, 5000.0),
                                                 (305, "2026-12-04", 3, 1000.0, 990.0, 990.0)):
    when = day + "T07:00:00Z"
    add("transactions", transaction_id=number, date=when, type_id=type_id, quantity=1, unit_price=value, is_buy=0, location_id=STATION)
    add("journal_entries", journal_id=number, date=when, ref_type="transaction_tax", amount=-tax)
    add("journal_entries", journal_id=number + 1000, date=when, ref_type="brokers_fee", amount=-broker)
    add("order_change_log", id=number, order_id=number, type_id=type_id, detected_at=when, new_price=value, new_volume_remain=1, new_issued=when, is_buy_order=0)
conn.commit()
then = turned_out._fees_in_those_days(conn.cursor())
assert close(then("2026-12-04"), 0.2 + 0.1), ("the month before it, and what a broker took for the things he makes", then("2026-12-04"))
assert then("2026-09-01") == then("2026-11-19") == 0.99 / 2 + 0.2 / 2 + (990 + 50) / 2000 and then("2027-06-01") is None, "nothing to go by before the first month of it, or after the last"
older = next(b for i in turned_out.by_item()[0] if i["name"] == "Gun" for b in i["batches"])
assert close(older["expected"]["fees"], 18 * 1200 * 0.3), older
conn.execute("UPDATE batch_forecasts SET from_history = 0, fee_rate = 0.07 WHERE job_id IN (2, 3)")
conn.commit()
assert close(next(b for i in turned_out.by_item()[0] if i["name"] == "Gun" for b in i["batches"])["expected"]["fees"], 18 * 1200 * 0.07), "and one that was written down has what was written"
conn.execute("UPDATE batch_forecasts SET from_history = 1 WHERE job_id IN (2, 3)"), conn.execute("DELETE FROM order_change_log")
conn.commit()

print("8. Why")
even = {"price": 100.0, "fees": 5.0, "materials": 40.0, "install": 1.0, "invention": 4.0, "profit": 50.0}
but = lambda **k: turned_out._with_profit({**even, **k})
assert turned_out.why(even, even) is None and turned_out.why(even, but(price=95.5)) is None, "a tenth either way is what was expected"
assert turned_out.why(even, but(price=94.0)) == ("price", -6.0) and turned_out.why(even, but(price=110.0)) == ("price", 10.0)
assert turned_out.why(even, but(price=110.0, materials=70.0)) == ("materials", -30.0), "it sold for more, and that is not the reason"
assert turned_out.why(even, but(fees=20.0, materials=30.0)) is None and turned_out.why(even, but(fees=30.0, materials=30.0)) == ("fees", -25.0)

print("9. The page")
flaskapp.app.config["TESTING"] = True
flaskapp.get_or_refresh_character_data = flaskapp.refresh_in_background = lambda *a, **k: None
client = flaskapp.app.test_client()
flat = lambda url: " ".join(client.get(url).get_data(as_text=True).split())
html = flat("/jobs/results?range=all")
assert html.index('title="Gun"') < html.index('title="Shot"') < html.index('title="Relic"')
assert "They sold for 877.78 each, and 1,200 was expected." in html and "<h2>Gun <small>18 sold all time</small></h2>" in html
assert "1 batch not counted above: no prices from when it started" in html and html.count("no prices from then") == 1
assert 'data-is="Finished"' in html and html.count('data-is="Started" data-jobs="2 jobs"') == 1
assert 'href="/jobs/results?range=all" title="Sold at any time" class="active"' in html
assert "Nothing you built was sold in the last 24 hours." in flat("/jobs/results?range=24h")
assert 'href="/jobs/results?range=30d" title="Sold in the last 30 days" class="active"' in flat("/jobs/results?range=nonsense")
assert '<a href="/jobs/results">How they turned out</a>' in flat("/jobs")
conn.execute("DELETE FROM batch_forecasts WHERE job_id = 6")
conn.execute("DELETE FROM sde_blueprint_products WHERE blueprint_type_id = 40")
conn.commit()
bare = next(i for i in turned_out.by_item()[0] if i["name"] == "Shot")
assert bare["expected"] is None and close(bare["got"]["profit"] if bare["got"] else bare["batches"][0]["got"]["profit"], 2000)
assert "Shot" in flat("/jobs/results?range=all"), "and the page can say as much"
print("\nALL CASES PASSED")
