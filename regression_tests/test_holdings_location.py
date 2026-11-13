import sys
import types
import tempfile
import time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import report

JITA = 60003760
AMARR = 60008494
DODIXIE = 60011866

conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (34, 'Tritanium')")
conn.execute("INSERT INTO items (type_id, name) VALUES (35, 'Pyerite')")
conn.execute("INSERT INTO items (type_id, name) VALUES (36, 'Mexallon')")
conn.execute("INSERT INTO items (type_id, name) VALUES (37, 'Isogen')")
conn.execute("INSERT INTO items (type_id, name) VALUES (39, 'Container Type (not a holding)')")

conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))
conn.execute("INSERT INTO stations (location_id, name, is_structure) VALUES (?, ?, 0)", (JITA, "Jita IV - Moon 4 - Caldari Navy Assembly Plant"))
conn.execute("INSERT INTO stations (location_id, name, is_structure) VALUES (?, ?, 0)", (AMARR, "Amarr VIII (Oris) - Emperor Family Academy"))
conn.execute("INSERT INTO stations (location_id, name, is_structure) VALUES (?, ?, 0)", (DODIXIE, "Dodixie IX - Moon 20 - Federation Navy Assembly Plant"))

conn.execute("INSERT INTO systems (system_id, name) VALUES (30000142, 'Jita')")

# --- type_id 34: single location, straightforward ---
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (1, '2026-08-01T00:00:00Z', 34, 100, 5.0, 1, 60003760)")
conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) VALUES (34, 1, 100, 5.0, '2026-08-01T00:00:00Z')")
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity) VALUES (1001, 1001, 34, ?, 'Hangar', 'station', 100)", (JITA,))

# --- type_id 35: split across two stations ---
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (2, '2026-08-01T00:00:00Z', 35, 150, 3.0, 1, 60003760)")
conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) VALUES (35, 2, 150, 3.0, '2026-08-01T00:00:00Z')")
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity) VALUES (1002, 1001, 35, ?, 'Hangar', 'station', 100)", (JITA,))
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity) VALUES (1003, 1001, 35, ?, 'Hangar', 'station', 50)", (AMARR,))

# --- type_id 36: nested inside a container, which is inside a station ---
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (3, '2026-08-01T00:00:00Z', 36, 40, 10.0, 1, 60003760)")
conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) VALUES (36, 3, 40, 10.0, '2026-08-01T00:00:00Z')")
# The container itself is an asset row (some arbitrary type_id, e.g. reusing 37 as a stand-in "container" type)
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity) VALUES (2000, 1001, 39, ?, 'Hangar', 'station', 1)", (DODIXIE,))
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity) VALUES (1004, 1001, 36, 2000, 'Locked', 'item', 40)")

# --- type_id 37 ALSO has its own separate direct holding at Jita (in addition to being a "container" above) ---
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (4, '2026-08-01T00:00:00Z', 37, 20, 7.0, 1, 60003760)")
conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) VALUES (37, 4, 20, 7.0, '2026-08-01T00:00:00Z')")
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity) VALUES (1005, 1001, 37, ?, 'Hangar', 'station', 20)", (JITA,))

conn.commit()
conn.close()

holdings_by_type, has_asset_data = report._get_reconciled_holdings_by_type()
assert has_asset_data
summaries = report._get_holdings_location_breakdown(holdings_by_type, has_asset_data)

assert summaries[34] == "Jita IV - Moon 4 - Caldari Navy Assembly Plant", f"unexpected: {summaries[34]}"
print(f"OK: single-location item -> {summaries[34]!r}")

assert summaries[35] == "Jita IV - Moon 4 - Caldari Navy Assembly Plant (100), Amarr VIII (Oris) - Emperor Family Academy (50)", f"unexpected: {summaries[35]}"
print(f"OK: two-location item, sorted by qty desc -> {summaries[35]!r}")

assert summaries[36] == "Dodixie IX - Moon 20 - Federation Navy Assembly Plant", f"unexpected: {summaries[36]}"
print(f"OK: nested (inside a container inside a station) resolves to the station -> {summaries[36]!r}")

assert summaries[37] == "Jita IV - Moon 4 - Caldari Navy Assembly Plant", f"unexpected: {summaries[37]}"
print(f"OK: container's own direct holding unaffected by nested-item lookups -> {summaries[37]!r}")

print("--- shortfall-capped scaling case ---")
db2 = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
db2.close()
db.DB_PATH = db2.name
db.run_schema_migrations()
conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (38, 'Veldspar')")
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))
conn.execute("INSERT INTO stations (location_id, name, is_structure) VALUES (?, ?, 0)", (JITA, "Jita IV - Moon 4 - Caldari Navy Assembly Plant"))
conn.execute("INSERT INTO stations (location_id, name, is_structure) VALUES (?, ?, 0)", (AMARR, "Amarr VIII (Oris) - Emperor Family Academy"))
# lots_total = 30 (upper bound from tracked buys), but real inventory (character_assets) is 100 --
# actual_qty gets capped to 30 (min(lots_total=30, raw_total=100)).
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (5, '2026-08-01T00:00:00Z', 38, 30, 1.0, 1, 60003760)")
conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) VALUES (38, 5, 30, 1.0, '2026-08-01T00:00:00Z')")
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity) VALUES (3001, 1001, 38, ?, 'Hangar', 'station', 70)", (JITA,))
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity) VALUES (3002, 1001, 38, ?, 'Hangar', 'station', 30)", (AMARR,))
conn.commit()
conn.close()

holdings_by_type2, has_asset_data2 = report._get_reconciled_holdings_by_type()
name, actual_qty, avg_cost, value = holdings_by_type2[38]
assert actual_qty == 30, f"expected capped actual_qty=30, got {actual_qty}"
summaries2 = report._get_holdings_location_breakdown(holdings_by_type2, has_asset_data2)
print(f"Scaled summary: {summaries2[38]!r}")
# raw ratio Jita:Amarr is 70:30 (7:3) of the raw 100 total; scaled to sum
# to exactly 30 -> 21 and 9.
import re
qtys = [int(n) for n in re.findall(r"\((\d+)\)", summaries2[38])]
assert sum(qtys) == 30, f"scaled quantities must sum to the capped actual_qty (30), got {qtys} summing to {sum(qtys)}"
assert qtys == [21, 9], f"expected proportional 21/9 split, got {qtys}"
print(f"OK: shortfall-capped item's per-location quantities are scaled to sum EXACTLY to actual_qty (30): {qtys}")

print("--- not-synced fallback ---")
empty_summaries = report._get_holdings_location_breakdown({1: ("Foo", 5, 1.0, 5.0)}, False)
assert empty_summaries == {}, f"expected empty dict when has_asset_data is False, got {empty_summaries}"
print("OK: has_asset_data=False returns {} (caller falls back to 'Not synced yet' placeholder)")

print("ALL CASES PASSED")
