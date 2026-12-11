"""
Verifies the new "untracked assets" feature: material stock physically
sitting in character_assets with no buy/manufactured lot behind it (NPC
drops, mission rewards, salvage, gifts -- anything that never generated
a wallet transaction) is now folded into the shopping list as stock that
doesn't need buying, valued at the hub's current market rate for the
cost total. The maintainer, 2026-08-30:
  "Does the shopping list ever look at inventory obtained outside the
   market? Like NPC drops?"
  "I would like to include them at market rate"

Covers:
  - report._get_untracked_asset_qty_by_type(): zero lots at all (pure
    loot), some lots + surplus on top, lots >= assets (no surplus), no
    asset data synced at all.
  - industry_calculator.price_materials(): untracked qty reduces
    qty_from_market, is valued at best-ask "market rate" (not walked
    across tiers), and both qty_from_cost_basis and
    qty_from_untracked_assets can be nonzero on the SAME line together.
  - price_materials_cheapest_hub(): untracked valued at the cheapest of
    the 5 hubs, no hauler fee charged for it.
  - price_materials_at_hubs(): untracked valuation can differ between
    hub_a/hub_b (same physical qty, different "what would replacing it
    cost here" number), and cheaper_hub reflects that.
"""
import sys, types, tempfile, time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA_STATION = 60003760
AMARR_STATION = 60008494

conn = db.get_connection()
# type 400: PURE LOOT -- zero lots, 300 units in character_assets.
# type 401: MIXED -- 20 units bought (lot, cost 10 ISK/ea) + 15 units of
#           loot surplus on top (character_assets totals 35).
# type 402: fully explained by lots (50 bought, 50 in assets) -- no surplus.
# type 403: MIXED, used only in the price_materials_at_hubs case.
for type_id, name in [(400, "Loot Widget"), (401, "Mixed Widget"), (402, "Bought Widget"), (403, "Hub Compare Widget")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA_STATION,))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, 'Amarr VIII', 30002187, 0)", (AMARR_STATION,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))

# character_assets: the physical inventory snapshot.
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity) VALUES (90001, 1001, 400, ?, 'Hangar', 'station', 300)", (JITA_STATION,))
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity) VALUES (90002, 1001, 401, ?, 'Hangar', 'station', 35)", (JITA_STATION,))
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity) VALUES (90003, 1001, 402, ?, 'Hangar', 'station', 50)", (JITA_STATION,))
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity) VALUES (90004, 1001, 403, ?, 'Hangar', 'station', 40)", (JITA_STATION,))

# lots: the cost-basis ledger (only for 401 and 402, and 403).
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (1, '2026-01-01T00:00:00Z', 401, 20, 10.0, 1, ?)", (JITA_STATION,))
conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) VALUES (401, 1, 20, 10.0, '2026-01-01T00:00:00Z')")
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (2, '2026-01-01T00:00:00Z', 402, 50, 7.0, 1, ?)", (JITA_STATION,))
conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) VALUES (402, 2, 50, 7.0, '2026-01-01T00:00:00Z')")
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (3, '2026-01-01T00:00:00Z', 403, 10, 5.0, 1, ?)", (JITA_STATION,))
conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) VALUES (403, 3, 10, 5.0, '2026-01-01T00:00:00Z')")
conn.commit()
conn.close()

import report

print("=" * 70)
print("_get_untracked_asset_qty_by_type()")
print("=" * 70)
untracked = report._get_untracked_asset_qty_by_type()
print(untracked)
assert untracked.get(400) == 300, "pure loot: entire quantity should be untracked"
assert untracked.get(401) == 15, "mixed: 35 assets - 20 lots = 15 untracked surplus"
assert 402 not in untracked, "fully explained by lots: no surplus, shouldn't appear"
assert untracked.get(403) == 30, "hub-compare item: 40 assets - 10 lots = 30 untracked"
print("OK: pure loot (400)=300, mixed (401)=15, fully-explained (402) absent, (403)=30")

print("=" * 70)
print("_get_untracked_asset_qty_by_type() -- no asset data synced at all")
print("=" * 70)
scratch2 = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch2.close()
real_db_path = db.DB_PATH
db.DB_PATH = scratch2.name
db.run_schema_migrations()
assert report._get_untracked_asset_qty_by_type() == {}, "no character_assets rows at all -> nothing to call untracked"
print("OK: empty dict when has_asset_data is False")
db.DB_PATH = real_db_path

import industry_calculator as ic

print("=" * 70)
print("price_materials -- pure loot (never bought at all)")
print("=" * 70)
def fake_get_item_order_book(type_id, hub_name):
    prices = {400: 2.5, 401: 100.0, 402: 999.0}
    price = prices.get(type_id)
    sell_orders = [] if price is None else [{"price": price, "location_id": JITA_STATION, "volume_remain": 99999}]
    return {"best_sell": price, "sell_orders": sell_orders, "buy_orders": []}
ic.market_browser.get_item_order_book = fake_get_item_order_book

requirements = [{"type_id": 400, "name": "Loot Widget", "quantity": 120, "base_quantity": 120}]
line_items, total_cost = ic.price_materials(requirements, "Jita")
li = line_items[0]
print(li)
assert li["qty_from_cost_basis"] == 0
assert li["qty_from_untracked_assets"] == 120, "all 120 needed should come from the 300 units of loot on hand"
assert li["untracked_unit_cost"] == 2.5
assert li["qty_from_market"] == 0, "nothing left to actually buy"
assert li["market_unavailable"] is False
assert abs(li["line_cost"] - (120 * 2.5)) < 0.001
assert abs(total_cost - (120 * 2.5)) < 0.001
print("OK: pure-loot material needs zero market purchase, valued at 2.5/unit market rate")

print("=" * 70)
print("price_materials -- mixed: cost basis + untracked + still some real market need")
print("=" * 70)
# type 401: needs 50. 20 from cost basis (@10), 15 from untracked loot (@100 market rate), remaining 15 truly needs buying (@100).
requirements2 = [{"type_id": 401, "name": "Mixed Widget", "quantity": 50, "base_quantity": 50}]
line_items2, total_cost2 = ic.price_materials(requirements2, "Jita")
li2 = line_items2[0]
print(li2)
assert li2["qty_from_cost_basis"] == 20
assert abs(li2["cost_basis_unit_cost"] - 10.0) < 0.001
assert li2["qty_from_untracked_assets"] == 15
assert abs(li2["untracked_unit_cost"] - 100.0) < 0.001
assert li2["qty_from_market"] == 15, "50 - 20 cost-basis - 15 untracked = 15 still needs buying"
assert li2["market_unavailable"] is False
expected_cost = 20 * 10.0 + 15 * 100.0 + 15 * 100.0
assert abs(li2["line_cost"] - expected_cost) < 0.001, (li2["line_cost"], expected_cost)
print(f"OK: cost_basis=20@10, untracked=15@100(market rate), still-to-buy=15@100, line_cost={li2['line_cost']:.2f}")

print("=" * 70)
print("price_materials -- fully explained by lots: untracked must be 0")
print("=" * 70)
requirements3 = [{"type_id": 402, "name": "Bought Widget", "quantity": 50, "base_quantity": 50}]
line_items3, total_cost3 = ic.price_materials(requirements3, "Jita")
li3 = line_items3[0]
assert li3["qty_from_cost_basis"] == 50
assert li3["qty_from_untracked_assets"] == 0
assert li3["untracked_unit_cost"] is None
assert li3["qty_from_market"] == 0
print("OK: fully-lot-explained material has zero untracked contribution")

print("=" * 70)
print("price_materials -- untracked stock exists but no live sell order to value it")
print("=" * 70)
def fake_get_item_order_book_no_price(type_id, hub_name):
    return {"best_sell": None, "sell_orders": [], "buy_orders": []}
ic.market_browser.get_item_order_book = fake_get_item_order_book_no_price
requirements4 = [{"type_id": 400, "name": "Loot Widget", "quantity": 50, "base_quantity": 50}]
line_items4, _ = ic.price_materials(requirements4, "Jita")
li4 = line_items4[0]
print(li4)
assert li4["qty_from_untracked_assets"] == 50, "still shouldn't ask to buy stock you physically have"
assert li4["untracked_unit_cost"] is None
assert li4["untracked_price_unavailable"] is True
assert li4["qty_from_market"] == 0
assert abs(li4["line_cost"] - 0.0) < 0.001, "unpriceable untracked stock contributes 0, not a guess"
print("OK: untracked stock with no live sell order still isn't shown as needing to be bought, priced 0")
ic.market_browser.get_item_order_book = fake_get_item_order_book  # restore

print("=" * 70)
print("price_materials_cheapest_hub -- untracked valued at cheapest of 5 hubs, no hauler fee")
print("=" * 70)
import station_trading as st
st.peek_full_hub_caches = lambda: {
    "Jita": {401: {"liquid": True, "sell": [{"price": 100.0, "location_id": JITA_STATION, "volume_remain": 99999}], "buy": []}},
    "Amarr": {401: {"liquid": True, "sell": [{"price": 60.0, "location_id": AMARR_STATION, "volume_remain": 99999}], "buy": []}},
}
result = ic.price_materials_cheapest_hub(requirements2, "Jita")
li5 = result["line_items"][0]
print(li5)
assert li5["qty_from_untracked_assets"] == 15
assert abs(li5["untracked_unit_cost"] - 60.0) < 0.001, "should value untracked stock at the CHEAPEST hub (Amarr, 60), not the build hub"
assert li5["qty_from_market"] == 15
assert li5["source_hub"] == "Amarr"
# COURIER FEE REMOVED (2026-12-01). hauler_config now carries only
# max_cargo_m3 -- a fact about ships, not a service -- after the maintainer
# dropped the third-party-hauling model he wasn't using. These
# assertions covered base_fee/collateral_pct and have been rewritten
# rather than deleted: what survived still needs testing.
assert "hauler_fee" not in li5, (
    f"a hauler fee is back on the line item: {li5.get('hauler_fee')!r}. Transport is NOT "
    "costed -- see price_materials_cheapest_hub's docstring -- so a fee here would inflate "
    "every build estimate with a charge for a service that is not bought.")
expected_line_cost = 20 * 10.0 + 15 * 60.0 + 15 * 60.0
assert abs(li5["line_cost"] - expected_line_cost) < 0.01, (li5["line_cost"], expected_line_cost)
print(f"OK: untracked valued @ cheapest hub (60.0), line cost is materials only")

print("=" * 70)
print("price_materials_at_hubs -- untracked valuation differs by hub, cheaper_hub reflects it")
print("=" * 70)
def fake_get_item_order_book_2hub(type_id, hub_name):
    prices = {("Jita", 403): 50.0, ("Amarr", 403): 20.0}
    price = prices.get((hub_name, type_id))
    sell_orders = [] if price is None else [{"price": price, "location_id": {"Jita": JITA_STATION, "Amarr": AMARR_STATION}[hub_name], "volume_remain": 99999}]
    return {"best_sell": price, "sell_orders": sell_orders, "buy_orders": []}
ic.market_browser.get_item_order_book = fake_get_item_order_book_2hub

requirements5 = [{"type_id": 403, "name": "Hub Compare Widget", "quantity": 40, "base_quantity": 40}]
cmp_result = ic.price_materials_at_hubs(requirements5, "Jita", "Amarr")
li6 = cmp_result["line_items"][0]
print(li6)
# 10 from cost basis (@5), 30 untracked (all of it -- nothing left to actually buy).
assert li6["qty_from_cost_basis"] == 10
assert li6["qty_from_untracked_assets"] == 30
assert li6["qty_from_market"] == 0
assert abs(li6["untracked_unit_cost_a"] - 50.0) < 0.001
assert abs(li6["untracked_unit_cost_b"] - 20.0) < 0.001
assert li6["cheaper_hub"] == "b", "Amarr's cheaper untracked valuation should make it the cheaper hub even though nothing is actually being bought"
print("OK: untracked-only line still compares correctly across hubs (Amarr's lower valuation wins)")

print()
print("ALL CASES PASSED")
