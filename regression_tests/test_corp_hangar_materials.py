"""
Corp-hangar MATERIALS. The maintainer, 2026-10-02:
  "Does this app ever look at the corp hanger for items?"  -- it didn't.
  "I do want the ability to see corp hangars and I also agree with the
   toggle option as I will mostly pull the items all from the corp
   hangar, but I want the option to turn it off as well."

Before this, every asset path in the app read character_assets, populated
from GET /characters/{id}/assets/. Corp-owned stock never appears there at
all -- moving something into a corp hangar transfers ownership to the
corporation in EVE, so it leaves the character's asset list entirely.
The maintainer's stated workflow pulls materials mostly FROM the corp hangar, which
meant every shopping list was telling him to go buy things he was already
standing on.

Why the untracked-asset pool is the seam, rather than cost-basis
holdings: this app never syncs the corp wallet, so corp stock has no lots
and no purchase price on record. It is structurally "real inventory with
no cost basis", which is exactly what _get_untracked_asset_qty_by_type
already means -- so it's priced at market rate and, critically, stays out
of personal Holdings and every profit figure. Corp ISK isn't the maintainer's.

Covers:
  - corp stock folded into _get_untracked_asset_qty_by_type, scoped
    per character via characters.corporation_id;
  - an alt in a DIFFERENT corp seeing none of the main corp's stock;
  - the pooled (character_id=None) case;
  - the containment walk in _get_character_holdings_at_location
    resolving material nested inside a CORP container (the case that
    silently vanished in a first draft that built the parent map from
    character rows only);
  - the staleness dedupe when one item_id sits in both tables;
  - the toggle switching all of it off, and corp rows surviving on disk
    so switching it back on is instant;
  - corp stock NOT reaching get_holdings_with_cost_basis / capital tied
    up / price_materials' cost-basis quantity;
  - price_materials actually reducing qty_from_market by corp stock.
"""
import json
import sys
import tempfile
import time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA = 60003760
MAIN_CORP = 98000001
ALT_CORP = 98000002

# type 400: the material. The maintainer personally holds 100 (all bought, so a lot
#           explains it), the corp hangar holds 5000 loose.
# type 401: corp-only, and sitting INSIDE a corp container.
# type 402: in the ALT's corp only -- must never show up for the main.
conn = db.get_connection()
for type_id, name in [(400, "Widget Parts"), (401, "Widget Casing"),
                      (402, "Alt Corp Material"), (1, "Station Container"),
                      (100, "Widget Blueprint"), (300, "Widget")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
now = time.time()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at, corporation_id) "
             "VALUES (1001, 'the maintainer Prime', 1, 1, ?, ?)", (now, MAIN_CORP))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at, corporation_id) "
             "VALUES (1002, 'Alt In Holding Corp', 0, 1, ?, ?)", (now, ALT_CORP))
conn.execute("INSERT INTO corporations (corporation_id, name, ticker, fetched_at) "
             "VALUES (?, 'Main Corp', 'MC', ?)", (MAIN_CORP, now))
conn.execute("INSERT INTO corporations (corporation_id, name, ticker, fetched_at) "
             "VALUES (?, 'Holding Corp', 'HC', ?)", (ALT_CORP, now))

# The maintainer personally: 100 of type 400, fully explained by a real buy lot.
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, "
             "location_flag, location_type, quantity) VALUES (7001, 1001, 400, ?, 'Hangar', 'station', 100)", (JITA,))
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
             "VALUES (1, '2026-09-01T00:00:00Z', 400, 100, 90.0, 1, ?)", (JITA,))
conn.execute("INSERT INTO lots (type_id, date, quantity_remaining, unit_price, transaction_id) "
             "VALUES (400, '2026-09-01T00:00:00Z', 100, 90.0, 1)")

# Main corp hangar: 5000 of type 400 loose, and 40 of type 401 inside a container.
conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, "
             "location_flag, location_type, quantity) VALUES (8001, ?, 400, ?, 'CorpSAG1', 'station', 5000)",
             (MAIN_CORP, JITA))
conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, "
             "location_flag, location_type, quantity) VALUES (8002, ?, 1, ?, 'CorpSAG1', 'station', 1)",
             (MAIN_CORP, JITA))
conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, "
             "location_flag, location_type, quantity) VALUES (8003, ?, 401, 8002, 'Unlocked', 'item', 40)",
             (MAIN_CORP,))
# Alt's holding corp.
conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, "
             "location_flag, location_type, quantity) VALUES (8101, ?, 402, ?, 'CorpSAG1', 'station', 999)",
             (ALT_CORP, JITA))
conn.commit()
conn.close()

import report
from industry_calculator.blueprints import _get_character_holdings_at_location

print("=" * 70)
print("Corp stock counts as material on hand (toggle defaults ON)")
print("=" * 70)

assert db.is_corp_assets_enabled(), (
    "the corp toggle should default ON -- the maintainer said he mostly pulls materials from the corp hangar, so a "
    "default of OFF would keep telling him to buy things he already has"
)

untracked = report._get_untracked_asset_qty_by_type(character_id=1001)
assert untracked.get(400) == 5000, (
    f"expected the corp hangar's 5000 units of type 400 as untracked stock, got {untracked.get(400)}. "
    "the maintainer's own 100 units are fully explained by a buy lot, so they contribute 0 surplus here and are "
    "counted on the cost-basis side instead -- the 5000 is purely the corp's."
)
assert untracked.get(401) == 40, (
    f"corp material nested inside a corp CONTAINER was dropped (got {untracked.get(401)})"
)
assert 402 not in untracked, (
    "the ALT's holding-corp stock leaked into the main character. Corp membership is per character "
    "(characters.corporation_id) -- an alt parked in its own corp must not credit the main with its stock, "
    "and vice versa."
)
print(f"OK: corp stock on hand for the maintainer Prime: {untracked}")

alt_untracked = report._get_untracked_asset_qty_by_type(character_id=1002)
assert alt_untracked == {402: 999}, (
    f"the alt should see only its OWN corp's stock, got {alt_untracked}"
)
print(f"OK: the alt sees only its own corp: {alt_untracked}")

pooled = report._get_untracked_asset_qty_by_type()
assert pooled.get(400) == 5000 and pooled.get(401) == 40 and pooled.get(402) == 999, pooled
print(f"OK: pooled across every character covers both corps: {pooled}")

print("=" * 70)
print("Buildable Now's location walk reaches into corp containers")
print("=" * 70)

at_jita = _get_character_holdings_at_location(1001, JITA)
assert at_jita.get(400) == 5100, (
    f"expected 100 personal + 5000 corp at Jita, got {at_jita.get(400)}"
)
assert at_jita.get(401) == 40, (
    "material inside a CORP container didn't resolve to the station. The containment walk builds its parent "
    "map from the asset rows it was given -- if corp rows aren't in that map, a nested corp item stops at its "
    "container's item_id, which never equals a station location_id, and is silently dropped rather than counted."
)
assert 402 not in at_jita, "another corp's stock resolved at this character's station"
print(f"OK: reachable at Jita: {at_jita}")

print("=" * 70)
print("Corp stock stays OUT of personal holdings and cost basis")
print("=" * 70)

holdings, total_value, has_asset_data = None, None, None
rows = report.get_holdings_with_cost_basis()
# get_holdings_with_cost_basis' exact return shape has grown over time;
# pull the per-type quantities out of whatever it hands back rather than
# unpacking positionally, so this assertion survives that shape changing.
flat = json.dumps(rows, default=str)
assert "5000" not in flat and "5100" not in flat, (
    "corp quantity reached personal Holdings. That table is 'capital tied up' -- the maintainer's own ISK -- and corp "
    "ISK isn't his. Crediting the corp hangar there would inflate holdings value, breakeven prices and every "
    "profit figure derived from them with value he doesn't own.\n"
    f"Holdings payload was: {flat[:600]}"
)
print("OK: Holdings/cost-basis never sees corp quantity")

holdings_by_type, _has_assets = report._get_reconciled_holdings_by_type(character_id=1001)
assert holdings_by_type[400][1] == 100, (
    f"cost-basis holdings for type 400 should stay at the maintainer's own 100 units, got {holdings_by_type[400][1]}"
)
print("OK: _get_reconciled_holdings_by_type still reports only personally-owned quantity (100)")

print("=" * 70)
print("price_materials: corp stock reduces what you're told to buy")
print("=" * 70)

import industry_calculator as ic
import station_trading as st
st.peek_full_hub_caches = lambda: {
    "Jita": {400: {"liquid": True, "sell": [{"price": 100.0, "location_id": JITA, "volume_remain": 99999}], "buy": []},
             401: {"liquid": True, "sell": [{"price": 50.0, "location_id": JITA, "volume_remain": 99999}], "buy": []}}
}

# Need 3000 of type 400: 100 from cost basis, the rest from the corp hangar,
# nothing left to buy.
line_items, total = ic.price_materials(
    [{"type_id": 400, "name": "Widget Parts", "quantity": 3000}],
    "Jita", hub_caches=st.peek_full_hub_caches(), character_id=1001)
line = line_items[0]
assert line["qty_from_cost_basis"] == 100, line
assert line["qty_from_untracked_assets"] == 2900, (
    f"expected the corp hangar to cover the remaining 2900, got {line['qty_from_untracked_assets']}"
)
assert line["qty_from_market"] == 0, (
    f"shopping list still wants to buy {line['qty_from_market']} units that are sitting in the corp hangar"
)
print(f"OK: 3000 needed -> {line['qty_from_cost_basis']} cost basis + "
      f"{line['qty_from_untracked_assets']} corp + {line['qty_from_market']} to buy")

# And past what the corp has, it does still tell you to buy the shortfall.
line_items, _ = ic.price_materials(
    [{"type_id": 400, "name": "Widget Parts", "quantity": 6000}],
    "Jita", hub_caches=st.peek_full_hub_caches(), character_id=1001)
line = line_items[0]
assert line["qty_from_market"] == 900, (
    f"6000 needed with 5100 on hand should leave 900 to buy, got {line['qty_from_market']}"
)
print(f"OK: 6000 needed -> {line['qty_from_market']} still to buy (no over-crediting)")

print("=" * 70)
print("Staleness: the same item_id in both tables is counted ONCE")
print("=" * 70)

# item_id is CCP's own globally-unique space, so a stack moved into the
# corp hangar keeps its item_id. The two tables sync independently (the
# corp one needs Director), so if the corp sync lands and the character's
# own 403s in the same cycle, the identical stack sits in both.
conn = db.get_connection()
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, "
             "location_flag, location_type, quantity) VALUES (8001, 1001, 400, ?, 'Hangar', 'station', 5000)", (JITA,))
conn.commit()
conn.close()

untracked = report._get_untracked_asset_qty_by_type(character_id=1001)
assert untracked.get(400) == 5000, (
    f"double-counted a stack present in BOTH tables: got {untracked.get(400)}, expected 5000. Reporting twice "
    "the material actually present would tell the maintainer a build is ready when he has half the materials."
)
at_jita = _get_character_holdings_at_location(1001, JITA)
assert at_jita.get(400) == 5100, (
    f"double-counted at the location too: {at_jita.get(400)}, expected 5100"
)
print("OK: counted once in both the pooled and the per-location path")

conn = db.get_connection()
conn.execute("DELETE FROM character_assets WHERE item_id = 8001")
conn.commit()
conn.close()

print("=" * 70)
print("The toggle switches it all off -- and back on")
print("=" * 70)

db.set_corp_assets_enabled(False)
assert not db.is_corp_assets_enabled()

untracked = report._get_untracked_asset_qty_by_type(character_id=1001)
assert untracked == {}, (
    f"corp stock survived the toggle being switched off: {untracked}. The maintainer's own 100 units are explained by a "
    "lot, so with corp excluded there is genuinely no untracked stock left."
)
at_jita = _get_character_holdings_at_location(1001, JITA)
assert at_jita == {400: 100}, f"expected only the personal 100 with the toggle off, got {at_jita}"
assert report._get_untracked_asset_qty_by_type(character_id=1002) == {}
assert report._corp_ids_in_scope(db.get_connection().cursor(), 1001) == [], (
    "_corp_ids_in_scope must return [] with the toggle off -- it's the single gate both the material and the "
    "blueprint paths share"
)

line_items, _ = ic.price_materials(
    [{"type_id": 400, "name": "Widget Parts", "quantity": 3000}],
    "Jita", hub_caches=st.peek_full_hub_caches(), character_id=1001)
assert line_items[0]["qty_from_market"] == 2900, (
    f"with the toggle off the shopping list should want all 2900 uncovered units, got "
    f"{line_items[0]['qty_from_market']}"
)
print("OK: everything corp-sourced withdraws cleanly when switched off")

# The rows must still be on disk, so switching back on is instant rather
# than waiting for a refresh cycle.
conn = db.get_connection()
assert conn.execute("SELECT COUNT(*) FROM corporation_assets").fetchone()[0] == 4, (
    "switching the toggle off must not delete synced corp rows -- switching it back on would then show "
    "nothing until the next refresh"
)
conn.close()

db.set_corp_assets_enabled(True)
untracked = report._get_untracked_asset_qty_by_type(character_id=1001)
assert untracked.get(400) == 5000 and untracked.get(401) == 40, untracked
print("OK: switching back on restores it immediately, no re-sync needed")

print()
print("ALL CASES PASSED")
