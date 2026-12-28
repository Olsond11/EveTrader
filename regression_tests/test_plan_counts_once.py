"""
Each unit is counted once: in the plan, and in what he has "bought" (2026-12-22).
"""
import time

import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import db
db.run_schema_migrations()

import build_plan
import esi_client
import trade_timing

T1, T2 = 1000, 2000                 # products
T1_PRINT, T2_PRINT = 1001, 2001     # their blueprints
CHAR = 1

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name) VALUES (5, 'Home')")
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1, 'Builder', 1, 1, 0)")
conn.executemany("INSERT INTO items (type_id, name) VALUES (?, ?)",
                 [(T1, "Thing I"), (T2, "Thing II"), (T1_PRINT, "Thing I Blueprint"), (T2_PRINT, "Thing II Blueprint")])
conn.executemany("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability)"
                 " VALUES (?, ?, ?, ?, ?)",
                 [(T1_PRINT, 1, T1, 1, None), (T2_PRINT, 1, T2, 1, None), (T1_PRINT, 8, T2_PRINT, 1, 0.5)])
conn.commit()


def iso(hours_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600 * hours_ago))


def job(job_id, runs, status, ended, delivered=None, blueprint=None, product=T2, print_=T2_PRINT):
    return {"job_id": job_id, "activity_id": 1, "blueprint_type_id": print_, "blueprint_id": blueprint,
            "product_type_id": product, "runs": runs, "status": status, "start_date": iso(ended + 5),
            "end_date": iso(ended), **({"completed_date": iso(delivered)} if delivered is not None else {})}


def line():
    (item,) = build_plan.get_plan(with_suggestions=False)
    return item["done"], item["in_flight"], item["remaining"]

print("1. A finished job he hasn't collected yet")
esi_client.store_character_industry_jobs(CHAR, [job(1, 10, "active", ended=3)])
item = build_plan.add_item(T2, 10)
assert line() == (0, 10, 0), line()
esi_client.store_character_industry_jobs(CHAR, [job(1, 10, "delivered", ended=3, delivered=-0.01)])
assert line() == (10, 0, 0), ("delivering it must not make the plan ask for it again", line())
esi_client.store_character_industry_jobs(CHAR, [job(1, 10, "delivered", ended=3, delivered=2)])
assert line() == (0, 0, 10), ("collected before the line was written is not part of it", line())
esi_client.store_character_industry_jobs(CHAR, [job(1, 10, "delivered", ended=-0.01)])
assert line() == (10, 0, 0), "a job stored before this column existed still goes by when it ended"
print("   still counts for the plan once he has")

conn.execute("INSERT INTO corporations (corporation_id, name, fetched_at) VALUES (9, 'Corp', 0)")
conn.commit()
esi_client.store_character_industry_jobs(CHAR, [])
esi_client.store_corporation_industry_jobs(9, [job(2, 7, "delivered", ended=3, delivered=-0.01)])
cur = conn.cursor()
assert build_plan._delivered_output(cur, T2, build_plan._iso(time.time() - 60), (9,)) == 7
esi_client.store_corporation_industry_jobs(9, [])
print("   the corp's too")

print("2. A copy that is already in a job")


def own(item_id, quantity, runs, type_id=T2_PRINT):
    conn.execute("INSERT INTO character_blueprints (item_id, type_id, location_id, quantity, material_efficiency,"
                 " time_efficiency, runs, character_id) VALUES (?, ?, 5, ?, 2, 4, ?, 1)", (item_id, type_id, quantity, runs))
    conn.commit()

own(50, -2, 10)
assert build_plan._owned_blueprint(cur, T2_PRINT) == (0, 10)
esi_client.store_character_industry_jobs(CHAR, [job(3, 10, "active", ended=-5, blueprint=50)])
assert build_plan._owned_blueprint(cur, T2_PRINT) == (0, 0), "those ten runs are what the job in flight is making"
build_plan.update_item(item, target_quantity=20)
(planned,) = build_plan.get_plan(with_suggestions=False)
assert planned["remaining"] == 10, planned["remaining"]
assert build_plan.INVENTION in [s["activity_id"] for s in planned["steps"]], (
    "ten more to make and no copy left to make them from: it has to say invent", planned["steps"])
esi_client.store_character_industry_jobs(CHAR, [job(3, 4, "active", ended=-5, blueprint=50)])
assert build_plan._owned_blueprint(cur, T2_PRINT) == (0, 6), "what the job leaves on the copy is still his"
esi_client.store_character_industry_jobs(CHAR, [job(3, 4, "delivered", ended=1, blueprint=50)])
assert build_plan._owned_blueprint(cur, T2_PRINT) == (0, 10), "ESI's own count is right again once it is delivered"
own(51, -1, -1)
esi_client.store_character_industry_jobs(CHAR, [job(4, 4, "active", ended=-5, blueprint=51)])
assert build_plan._owned_blueprint(cur, T2_PRINT) == (1, 10), "an original is an original, busy or not"
print("   can't be counted on for the next one")

print("3. Building isn't buying")
rows = [(1, iso(10), T1, 5, 100.0, 1), (2, iso(9), T1, 5, 200.0, 0), (3, iso(8), T2, 1, 900.0, 0)]
rows += [(-n, iso(20 + n), T2, 10, 50.0, 1) for n in range(1, 8)]
conn.executemany("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id)"
                 " VALUES (?, ?, ?, ?, ?, ?, 5)", rows)
conn.commit()
traded = {r["type_id"]: r for r in trade_timing.get_most_traded_items()}
assert list(traded) == [T1, T2] and traded[T2]["buy_count"] == 0 and traded[T2]["sell_count"] == 1, traded
days = trade_timing.get_personal_weekday_breakdown(T2)
assert sum(d["buy_count"] for d in days) == 0 and sum(d["sell_count"] for d in days) == 1, days
assert sum(d["buy_count"] for d in trade_timing.get_personal_weekday_breakdown(T1)) == 1
conn.close()
print("   so his jobs are not in what he buys, or when, or for how much")

print("ALL CASES PASSED")
