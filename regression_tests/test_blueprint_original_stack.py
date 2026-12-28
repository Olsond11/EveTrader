"""
A stack of un-researched blueprint originals is an ORIGINAL (the maintainer,
2026-10-06: "for some reason one of my blueprints is not showing up,
Prototype cloaking").

ESI's blueprint `quantity` is a three-way flag, not a count:
    -1  an original
    -2  a copy
    >0  CCP's own wording -- "a stack of blueprint originals fresh from
        the market (e.g. no activities performed on them yet)"

Every check in this app tested `quantity == -1` and so read that third
case as a COPY. Measured on the maintainer's live database: 19 blueprints (6
personal, 13 corp) sat at quantity > 0, every one of them with runs = -1,
which independently says original. They were missing from the ME and TE
research tabs and from Potential Inventions -- all three filter to
originals -- and were labelled "BPC" on Manufacture. Prototype Cloaking
Device I Blueprint is one of them, and it has real invention products
(34% to a Covert Ops / Improved Cloaking Device II Blueprint), so
Potential Inventions is exactly where he'd have gone looking for it.

After the fix, on that same database: the research listings went from 49
rows to 62, and Potential Inventions from 47 to 51.

Covers:
  - the three-way reading of `quantity`, including a stack of more than one;
  - a fresh-from-market stack reaches the research listings and Potential
    Inventions, and is labelled a BPO;
  - a real copy still doesn't, and is still a BPC;
  - the invention ACTIVITY listing is unchanged -- that one wants copies
    with runs left, and an original isn't one;
  - the same holds for a corp-owned stack, which is where 13 of his are;
  - a stack resolves as an invention source instead of being skipped.
"""
import tempfile
import time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

CHAR, CORP = 1001, 98000001
JITA = 60003760
STACK, STACK_MANY, ORIGINAL, COPY, CORP_STACK = 13000, 13001, 13002, 13003, 13004

conn = db.get_connection()
names = {
    STACK: "Prototype Cloaking Device I Blueprint",
    STACK_MANY: "Data Analyzer I Blueprint",
    ORIGINAL: "Heat Sink I Blueprint",
    COPY: "Tracking Computer I Blueprint",
    CORP_STACK: "Relic Analyzer I Blueprint",
}
for type_id, name in names.items():
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
for product_id, name in [(900, "Prototype Cloaking Device I"), (901, "Invented Blueprint"), (902, "Widget"), (27, "Office")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (product_id, name))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at, corporation_id) "
             "VALUES (?, 'Pilot Gamma', 1, 1, ?, ?)", (CHAR, time.time(), CORP))
conn.execute("INSERT INTO corporations (corporation_id, name, ticker, fetched_at) "
             "VALUES (?, 'Test Corp', 'CID', ?)", (CORP, time.time()))

for bp in names:
    # A manufacturing recipe, so every one of them is eligible for the
    # manufacturing/research listings (they INNER JOIN sde_blueprint_products).
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) "
                 "VALUES (?, 1, ?, 1, NULL)", (bp, 900 if bp == STACK else 902))
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) "
                 "VALUES (?, 1, 902, 10)", (bp,))
# ...and an INVENTION recipe for the two that matter to Potential Inventions.
for bp in (STACK, ORIGINAL):
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) "
                 "VALUES (?, 8, 901, 10, 0.34)", (bp,))
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) "
                 "VALUES (?, 8, 902, 2)", (bp,))

# quantity is the flag under test. runs = -1 on every original.
for item_id, type_id, quantity, runs in [
    (9000, STACK, 1, -1),        # fresh-from-market stack of one -- the maintainer's case
    (9001, STACK_MANY, 4, -1),   # a stack of four, same thing
    (9002, ORIGINAL, -1, -1),    # a plain original
    (9003, COPY, -2, 7),         # a genuine copy
]:
    conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, "
                 "quantity, material_efficiency, time_efficiency, runs) VALUES (?, ?, ?, ?, ?, 0, 0, ?)",
                 (item_id, CHAR, type_id, JITA, quantity, runs))
# 13 of his stacks are corp-owned, so the corp half of the union has to
# agree with the character half.
conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, location_flag, "
             "location_type, quantity) VALUES (5000, ?, 27, ?, 'OfficeFolder', 'station', 1)", (CORP, JITA))
conn.execute("INSERT INTO corporation_blueprints (item_id, corporation_id, type_id, location_id, location_flag, "
             "quantity, material_efficiency, time_efficiency, runs) VALUES (9004, ?, ?, 5000, 'CorpSAG1', 1, 0, 0, -1)",
             (CORP, CORP_STACK))
conn.commit()
conn.close()

import industry_calculator as ic
from industry_calculator.blueprints import is_blueprint_original

print("=" * 72)
print("What `quantity` actually means")
print("=" * 72)

assert is_blueprint_original(-1) is True, "-1 is an original"
assert is_blueprint_original(1) is True, (
    "quantity 1 is a stack of ONE un-researched original fresh from the market, not a copy. Reading it as "
    "a copy is what hid 19 of the maintainer's blueprints."
)
assert is_blueprint_original(4) is True, "a stack of four originals is still originals"
assert is_blueprint_original(-2) is False, "-2 is a copy"
print("   -1 and any positive stack are originals; -2 is a copy")

print("=" * 72)
print("A fresh stack reaches the research tabs and Potential Inventions")
print("=" * 72)

for label, activity in [("ME", ic.MATERIAL_EFFICIENCY_ACTIVITY_ID), ("TE", ic.TIME_EFFICIENCY_ACTIVITY_ID)]:
    rows = {r["type_id"]: r for r in ic.list_owned_blueprints_for_activity(activity, character_id=CHAR)}
    assert STACK in rows, (
        f"{label} research can't see the fresh-from-market stack. That listing filters to originals, and "
        f"this is one -- it's the tab the maintainer would check for a blueprint he just bought."
    )
    assert STACK_MANY in rows, f"{label} research can't see a stack of four"
    assert ORIGINAL in rows, f"{label} research lost a plain original"
    assert COPY not in rows, f"{label} research is offering a COPY, which can't be researched"
    assert rows[STACK]["is_bpo"] is True, f"{label}: the stack is still labelled a copy"
    print(f"   {label} research: stack present, copy absent, labelled BPO")

bpos = {b["type_id"] for b in ic.list_owned_bpos_with_invention_potential(character_id=CHAR)}
assert STACK in bpos, (
    "Potential Inventions can't see the stack. Prototype Cloaking Device I Blueprint has real invention "
    "products, so this is the single most likely place he went looking for it."
)
assert ORIGINAL in bpos and COPY not in bpos, bpos
print(f"   Potential Inventions: {sorted(bpos)}")

print("=" * 72)
print("...and the invention ACTIVITY listing is deliberately unchanged")
print("=" * 72)

invention = {r["type_id"] for r in ic.list_owned_blueprints_for_activity(
    ic.INVENTION_ACTIVITY_ID, character_id=CHAR)}
assert STACK not in invention, (
    "an ORIGINAL turned up in the list of blueprints ready to run an invention job. Invention consumes a "
    "COPY -- widening that filter too would offer a job the game will refuse."
)
print(f"   invention activity: {sorted(invention) or 'none'} (originals correctly excluded)")

print("=" * 72)
print("Manufacture labels it a BPO, which decides its run cap")
print("=" * 72)

manu = {r["type_id"]: r for r in ic.list_owned_blueprints_for_activity(
    ic.MANUFACTURING_ACTIVITY_ID, character_id=CHAR)}
assert manu[STACK]["is_bpo"] is True, (
    "the stack is labelled a BPC on the Manufacture tab. That isn't only cosmetic: get_buildable_now caps "
    "a BPC at its remaining runs and treats a BPO as unlimited."
)
assert manu[COPY]["is_bpo"] is False, "a real copy must stay a copy"
print(f"   stack -> BPO, copy -> BPC")

print("=" * 72)
print("The same for a corp-owned stack")
print("=" * 72)

corp_rows = {r["type_id"]: r for r in ic.list_owned_blueprints_for_activity(
    ic.MATERIAL_EFFICIENCY_ACTIVITY_ID, character_id=CHAR)}
assert CORP_STACK in corp_rows, (
    "a corp-owned fresh stack is missing from research. 13 of the maintainer's 19 are corp-owned, so fixing only the "
    "character half would have left most of them hidden."
)
assert corp_rows[CORP_STACK]["is_bpo"] is True
print("   corp stack present and labelled BPO")

print("=" * 72)
print("A stack resolves as an invention source instead of being skipped")
print("=" * 72)

import station_trading as st
st.peek_full_hub_caches = lambda: {"Jita": {902: {"liquid": True, "sell": [
    {"price": 10.0, "location_id": JITA, "volume_remain": 99999}], "buy": []}}}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}
ic.esi_client.fetch_industry_cost_indices = lambda: []

# NO LIVE ESI FROM THE TEST SUITE (2026-10-30). The shared hub snapshot
# above covers the pooled path, but the SINGLE-ITEM path
# (market_browser.get_item_order_book) is a separate, live per-item
# fetch, and nothing here was stubbing it -- so running the suite hit
# CCP's API for real. Here that is refused and the test flakes on the
# timing of the refusal; on the maintainer's machine it succeeds, which makes the
# suite slow, non-deterministic and a source of load he gets nothing
# for. An empty book is the same answer the failed fetch produced.
def _no_live_order_book(type_id, hub_name):
    return {"sell_orders": [], "buy_orders": [], "best_sell": None,
            "best_buy": None, "spread": None, "spread_pct": None}


import market_browser as _market_browser
_market_browser.get_item_order_book = _no_live_order_book
ic.market_browser.get_item_order_book = _no_live_order_book

result = ic.get_invention_shopping_list([9000], "Jita", character_id=CHAR)
assert result is not None and result["skipped_item_ids"] == [], (
    f"the stack was skipped when used as an invention source: {result and result['skipped_item_ids']}. That "
    f"query filtered on quantity = -1 too, so it silently dropped the selection -- the same shape of bug as "
    f"the corp shopping list in October."
)
print(f"   invention shopping list resolved it, skipped={result['skipped_item_ids']}")

print()
print("ALL CASES PASSED")
