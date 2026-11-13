import sys, types, tempfile, time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA_REGION = 10000002

conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (100, 'Tritanium')")
conn.execute("INSERT INTO items (type_id, name) VALUES (101, 'Pyerite')")

# --- Item 100: two Monday buys (different prices -- exercises volume-
# weighting) and one Wednesday sell. ---
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
             "VALUES (1, '2026-08-31T10:00:00Z', 100, 100, 5.0, 1, 60003760)")   # Monday
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
             "VALUES (2, '2026-09-07T10:00:00Z', 100, 300, 6.0, 1, 60003760)")   # Monday
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
             "VALUES (3, '2026-09-02T10:00:00Z', 100, 50, 10.0, 0, 60003760)")   # Wednesday

# --- Item 101: a single Friday buy -- fewer trades than item 100, and
# deliberately no market_history rows at all (tests the "no priced market
# history" branch). ---
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
             "VALUES (4, '2026-09-04T10:00:00Z', 101, 20, 2.0, 1, 60003760)")   # Friday

# --- Market history for item 100 at Jita, spread across several weekdays
# (two Mondays, one each of Tue/Wed/Thu/Fri) -- Monday's average (4.6) is
# the cheapest, Wednesday's (6.5) is the richest. ---
market_rows = [
    ("2026-08-31", 4.5, 5.0, 4.0, 10, 1000),  # Monday
    ("2026-09-07", 4.7, 5.2, 4.2, 12, 1100),  # Monday
    ("2026-09-01", 5.5, 6.0, 5.0, 8, 900),    # Tuesday
    ("2026-09-02", 6.5, 7.0, 6.0, 9, 950),    # Wednesday
    ("2026-09-03", 6.0, 6.5, 5.5, 7, 800),    # Thursday
    ("2026-09-04", 5.8, 6.2, 5.4, 6, 700),    # Friday
]
now = time.time()
for date, avg, high, low, orders, vol in market_rows:
    conn.execute("""
        INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume)
        VALUES (?, 100, ?, ?, ?, ?, ?, ?)
    """, (JITA_REGION, date, avg, high, low, orders, vol))
conn.execute("INSERT INTO market_history_sync (region_id, type_id, fetched_at) VALUES (?, 100, ?)", (JITA_REGION, now))
# item 101 gets a sync marker but NO history rows, so get_history sees it
# as "fresh, checked, genuinely nothing here" rather than stale -- same
# convention ensure_history_synced itself documents.
conn.execute("INSERT INTO market_history_sync (region_id, type_id, fetched_at) VALUES (?, 101, ?)", (JITA_REGION, now))
conn.commit()
conn.close()

import trade_timing as tt

# --- 1. get_most_traded_items: ranked by trade_count, item 100 (3 trades) before item 101 (1) ---
top = tt.get_most_traded_items(limit=10)
assert [i["type_id"] for i in top] == [100, 101], top
assert top[0]["trade_count"] == 3 and top[0]["buy_count"] == 2 and top[0]["sell_count"] == 1, top[0]
assert top[0]["total_quantity"] == 450, top[0]
assert top[1]["trade_count"] == 1 and top[1]["buy_count"] == 1 and top[1]["sell_count"] == 0, top[1]
print("OK: get_most_traded_items ranks by trade count, most-traded first, with correct buy/sell/quantity totals")

# --- 2. limit is respected ---
top1 = tt.get_most_traded_items(limit=1)
assert len(top1) == 1 and top1[0]["type_id"] == 100, top1
print("OK: get_most_traded_items respects the limit")

# --- 3. get_personal_weekday_breakdown: volume-weighted, not transaction-averaged ---
personal = tt.get_personal_weekday_breakdown(100)
by_weekday = {row["weekday"]: row for row in personal}
mon = by_weekday["Monday"]
assert mon["buy_count"] == 2, mon
# (100*5.0 + 300*6.0) / 400 = 5.75, NOT (5.0+6.0)/2 = 5.5
assert abs(mon["buy_avg_price"] - 5.75) < 1e-9, mon
wed = by_weekday["Wednesday"]
assert wed["sell_count"] == 1 and abs(wed["sell_avg_price"] - 10.0) < 1e-9, wed
# no buys ever landed on Sunday for this item
assert by_weekday["Sunday"]["buy_count"] == 0 and by_weekday["Sunday"]["buy_avg_price"] is None
print("OK: get_personal_weekday_breakdown volume-weights same-weekday trades and leaves untouched weekdays as None")

# --- 4. get_market_weekday_breakdown: per-weekday averages from market_history ---
market = tt.get_market_weekday_breakdown(JITA_REGION, 100, market_days=365)
mby = {row["weekday"]: row for row in market}
assert mby["Monday"]["sample_days"] == 2, mby["Monday"]
assert abs(mby["Monday"]["avg_price"] - 4.6) < 1e-9, mby["Monday"]   # (4.5+4.7)/2
assert mby["Wednesday"]["sample_days"] == 1 and abs(mby["Wednesday"]["avg_price"] - 6.5) < 1e-9
assert mby["Saturday"]["sample_days"] == 0 and mby["Saturday"]["avg_price"] is None
print("OK: get_market_weekday_breakdown averages market_history rows per weekday, leaving unsampled weekdays as None")

# --- 5. scan_weekday_patterns: picks Monday as cheapest, Wednesday as richest for item 100 ---
scan = tt.scan_weekday_patterns("Jita", JITA_REGION, limit=10, market_days=365)
assert scan["hub_name"] == "Jita" and scan["market_days"] == 365 and scan["limit"] == 10
items_by_id = {i["type_id"]: i for i in scan["results"]}
it100 = items_by_id[100]
assert it100["best_buy_weekday"] == "Monday", it100["best_buy_weekday"]
assert abs(it100["best_buy_price"] - 4.6) < 1e-9
assert it100["best_sell_weekday"] == "Wednesday", it100["best_sell_weekday"]
assert abs(it100["best_sell_price"] - 6.5) < 1e-9
expected_spread = (6.5 - 4.6) / 4.6 * 100
assert abs(it100["weekday_spread_pct"] - expected_spread) < 1e-6
assert it100["priced_weekday_count"] == 5, it100["priced_weekday_count"]  # Mon/Tue/Wed/Thu/Fri, no Sat/Sun
print("OK: scan_weekday_patterns picks the lowest-average weekday to buy and highest-average weekday to sell, with a correct spread")

# --- 6. thin-sample flagging: every weekday here has < THIN_SAMPLE_DAYS(4) sample days ---
rows_by_weekday = {row["weekday"]: row for row in it100["weekday_rows"]}
assert rows_by_weekday["Monday"]["is_thin_sample"] is True, rows_by_weekday["Monday"]   # 2 < 4
assert rows_by_weekday["Saturday"]["is_thin_sample"] is False  # 0 samples -- "no data" is not "thin data"
print("OK: weekday_rows flags a low-but-nonzero sample as thin, and a zero sample as not-thin (no data, different case)")

# --- 7. an item with NO market history at this hub still appears, with None best-day fields ---
it101 = items_by_id[101]
assert it101["best_buy_weekday"] is None and it101["best_sell_weekday"] is None
assert it101["priced_weekday_count"] == 0
fri_row = {row["weekday"]: row for row in it101["weekday_rows"]}["Friday"]
assert fri_row["buy_count"] == 1 and abs(fri_row["buy_avg_price"] - 2.0) < 1e-9
assert fri_row["market_avg_price"] is None
print("OK: an item with no market history at this hub still shows its personal weekday data, with market/best-day fields left None")

# --- 8. scan respects limit ---
scan_top1 = tt.scan_weekday_patterns("Jita", JITA_REGION, limit=1, market_days=365)
assert len(scan_top1["results"]) == 1 and scan_top1["results"][0]["type_id"] == 100
print("OK: scan_weekday_patterns respects the limit, scanning only the top N most-traded items")

print()
print("ALL TRADE_TIMING CASES PASSED")
