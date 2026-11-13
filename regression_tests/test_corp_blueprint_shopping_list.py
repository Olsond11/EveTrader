"""
the maintainer, 2026-10-03: "When selecting items to build for a shopping list. It
only takes the last 3 selected"

A REGRESSION I shipped the day before. Corp-owned blueprints started
appearing in the Opportunities and Potential Inventions tables on
2026-10-02, but `get_shopping_list` and `get_invention_shopping_list` were
missed in that change and still resolved checked rows against
character_blueprints alone. Every corp-owned selection fell through their
`if row is None: continue` branch and was dropped -- silently, because
that skip was built for a genuinely stale selection and said nothing.

So the symptom was not an error. It was a shopping list that looked
perfectly normal and was simply missing the materials for most of what had
been checked: the maintainer checked eight rows, three were personally owned, and
those three were the ones that survived -- "the last 3". If he'd gone
shopping off that list he'd have come back short on five builds.

Two things are tested here, and the second matters as much as the first:
  1. every checked blueprint resolves, corp-owned or not, in BOTH shopping
     lists;
  2. anything that genuinely can't be resolved is REPORTED
     (skipped_item_ids) and shown on the page, rather than vanishing. An
     unreported skip is what let a broken feature look like a working one,
     and that's a property worth locking down independently of the
     specific bug that revealed it.

Also covers manufactured_lots._resolve_material_efficiency, which had the
same blind spot with a different consequence: a job run from a corp
blueprint fell back to ME=0 and overstated that job's material cost on a
real synthetic cost-basis transaction. That one is deliberately NOT gated
on the corp toggle -- see its comment.
"""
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
CORP = 98000001

# Eight manufacturing blueprints at the same station, same ME. The first
# five are CORP-owned, the last three personal -- the maintainer's exact shape.
CORP_ITEM_IDS = [9000, 9001, 9002, 9003, 9004]
PERSONAL_ITEM_IDS = [9005, 9006, 9007]
ALL_ITEM_IDS = CORP_ITEM_IDS + PERSONAL_ITEM_IDS

conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (400, 'Widget Parts')")
conn.execute("INSERT INTO items (type_id, name) VALUES (401, 'Datacore - Widget Physics')")
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
now = time.time()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at, corporation_id) "
             "VALUES (1001, 'the maintainer Prime', 1, 1, ?, ?)", (now, CORP))
conn.execute("INSERT INTO corporations (corporation_id, name, ticker, fetched_at) "
             "VALUES (?, 'Main Corp', 'MC', ?)", (CORP, now))
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) "
             "VALUES (30000142, 'manufacturing', 0.05, ?)", (now,))

MATERIAL_PER_RUN = 10
MATERIAL_EFFICIENCY = 10   # 10 units at 10% ME -> 9 per run
EXPECTED_PER_RUN_AFTER_ME = 9

for index, item_id in enumerate(ALL_ITEM_IDS):
    bp_type_id = 1000 + index
    product_type_id = 2000 + index
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (bp_type_id, f"BP{index} Blueprint"))
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (product_type_id, f"Product{index}"))
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, "
                 "quantity, probability) VALUES (?, 1, ?, 1, NULL)", (bp_type_id, product_type_id))
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, "
                 "quantity) VALUES (?, 1, 400, ?)", (bp_type_id, MATERIAL_PER_RUN))
    # An invention recipe on each, so the Potential Inventions list has
    # all eight to work with too.
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, "
                 "quantity) VALUES (?, 8, 401, 2)", (bp_type_id,))
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, "
                 "quantity, probability) VALUES (?, 8, ?, 1, 0.3)", (bp_type_id, product_type_id))
    if item_id in CORP_ITEM_IDS:
        conn.execute("INSERT INTO corporation_blueprints (item_id, corporation_id, type_id, location_id, "
                     "location_flag, quantity, material_efficiency, time_efficiency, runs) "
                     "VALUES (?, ?, ?, ?, 'CorpSAG1', -1, ?, 20, -1)",
                     (item_id, CORP, bp_type_id, JITA, MATERIAL_EFFICIENCY))
    else:
        conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, "
                     "quantity, material_efficiency, time_efficiency, runs) "
                     "VALUES (?, 1001, ?, ?, -1, ?, 20, -1)",
                     (item_id, bp_type_id, JITA, MATERIAL_EFFICIENCY))
conn.commit()
conn.close()

import station_trading as st
st.peek_full_hub_caches = lambda: {
    "Jita": {
        400: {"liquid": True, "sell": [{"price": 100.0, "location_id": JITA, "volume_remain": 999999}], "buy": []},
        401: {"liquid": True, "sell": [{"price": 500.0, "location_id": JITA, "volume_remain": 999999}], "buy": []},
    }
}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}

import industry_calculator as ic
ic.market_browser.get_item_order_book = lambda type_id, hub_name: {"best_sell": 1000.0, "best_buy": 900.0}
ic.esi_client.fetch_industry_cost_indices = lambda: []

print("=" * 70)
print("Every checked row reaches the manufacturing shopping list")
print("=" * 70)

shopping_list = ic.get_shopping_list(ALL_ITEM_IDS, "Jita", character_id=1001)
assert shopping_list is not None, "the whole shopping list came back None"

names = [bp["name"] for bp in shopping_list["blueprints"]]
assert len(names) == 8, (
    f"checked 8 blueprints, got {len(names)} back: {names}.\n"
    "This is the maintainer's bug verbatim: the corp-owned selections were dropped by the `row is None` skip because "
    "this query only read character_blueprints, leaving exactly the personally-owned ones -- 'the last 3'."
)
assert shopping_list["skipped_item_ids"] == [], shopping_list["skipped_item_ids"]
print(f"OK: all 8 resolved -- {names}")

# The material total is the part that actually costs money if it's wrong.
material_line = next(li for li in shopping_list["line_items"] if li["type_id"] == 400)
expected_qty = 8 * EXPECTED_PER_RUN_AFTER_ME
assert material_line["quantity"] == expected_qty, (
    f"expected {expected_qty} units of material for 8 one-run builds at ME {MATERIAL_EFFICIENCY}, got "
    f"{material_line['quantity']}. A short quantity here is the real harm: you go shopping, buy that much, "
    f"and come back unable to finish the builds you asked for."
)
print(f"OK: combined material quantity is {material_line['quantity']}, not a short count")

# Per-row run counts must apply to corp blueprints too, not just personal ones.
runs = {item_id: 4 for item_id in CORP_ITEM_IDS}
scaled = ic.get_shopping_list(ALL_ITEM_IDS, "Jita", runs_by_item_id=runs, character_id=1001)
scaled_line = next(li for li in scaled["line_items"] if li["type_id"] == 400)
expected_scaled = (5 * 4 + 3 * 1) * EXPECTED_PER_RUN_AFTER_ME
assert scaled_line["quantity"] == expected_scaled, (
    f"'Shop for' didn't scale the corp blueprints: expected {expected_scaled}, got {scaled_line['quantity']}"
)
assert all(bp["runs"] == 4 for bp in scaled["blueprints"] if bp["item_id"] in CORP_ITEM_IDS)
print(f"OK: 'Shop for' = 4 on the five corp rows scales them -> {scaled_line['quantity']} units")

print("=" * 70)
print("...and the invention shopping list, which had the same bug")
print("=" * 70)

pi_list = ic.get_invention_shopping_list(ALL_ITEM_IDS, "Jita", character_id=1001)
assert pi_list is not None, "the invention shopping list came back None"
pi_names = [bp["name"] for bp in pi_list["blueprints"]]
assert len(pi_names) == 8, (
    f"checked 8, got {len(pi_names)}: {pi_names}. Potential Inventions lists corp-owned BPOs too, so it had "
    "the identical silent-drop waiting on it."
)
assert pi_list["skipped_item_ids"] == []
datacore_line = next(li for li in pi_list["line_items"] if li["type_id"] == 401)
assert datacore_line["quantity"] == 16, f"expected 8 x 2 datacores, got {datacore_line['quantity']}"
print(f"OK: all 8 resolved, {datacore_line['quantity']} datacores")

print("=" * 70)
print("A genuinely unresolvable selection is REPORTED, not swallowed")
print("=" * 70)

# This is the property that was missing. The skip itself is correct -- a
# blueprint sold since the table rendered shouldn't take the list down --
# but saying nothing about it is what let the bug above pass for working.
with_phantom = ic.get_shopping_list(ALL_ITEM_IDS + [999999], "Jita", character_id=1001)
assert len(with_phantom["blueprints"]) == 8
assert with_phantom["skipped_item_ids"] == [999999], (
    f"a selection that resolved to nothing was dropped without being recorded: "
    f"{with_phantom['skipped_item_ids']}. An unreported skip is exactly how a wrong shopping list passes for "
    f"a correct one."
)
print(f"OK: reported skipped_item_ids={with_phantom['skipped_item_ids']} while still building the rest")

pi_phantom = ic.get_invention_shopping_list(ALL_ITEM_IDS + [999999], "Jita", character_id=1001)
assert pi_phantom["skipped_item_ids"] == [999999], pi_phantom["skipped_item_ids"]
print("OK: the invention list reports it too")

print("=" * 70)
print("With the corp toggle OFF, corp rows aren't offered OR silently dropped")
print("=" * 70)

db.set_corp_assets_enabled(False)
off = ic.get_shopping_list(ALL_ITEM_IDS, "Jita", character_id=1001)
assert len(off["blueprints"]) == 3, (
    f"expected only the 3 personal blueprints with corp inclusion off, got {len(off['blueprints'])}"
)
assert sorted(off["skipped_item_ids"]) == sorted(CORP_ITEM_IDS), (
    f"with the toggle off the corp rows are correctly excluded, but they must still be REPORTED as dropped "
    f"rather than vanishing: {off['skipped_item_ids']}"
)
print(f"OK: 3 built, 5 reported as skipped -- the page can say so instead of quietly short-counting")
db.set_corp_assets_enabled(True)

print("=" * 70)
print("manufactured_lots: a corp blueprint's ME, ungated by the toggle")
print("=" * 70)

import manufactured_lots
conn = db.get_connection()
cur = conn.cursor()

me, resolved = manufactured_lots._resolve_material_efficiency(cur, PERSONAL_ITEM_IDS[0])
assert (me, resolved) == (MATERIAL_EFFICIENCY, True), (me, resolved)
print(f"OK: personal blueprint -> ME {me}")

me, resolved = manufactured_lots._resolve_material_efficiency(cur, CORP_ITEM_IDS[0])
assert (me, resolved) == (MATERIAL_EFFICIENCY, True), (
    f"a job run from a CORP blueprint fell back to ME=0 ({me}, {resolved}). That overstates the job's "
    "material cost on a real synthetic cost-basis transaction, which then flows into profit figures."
)
print(f"OK: corp blueprint -> ME {me}")

# Must NOT follow the display toggle: this is a historical fact about a job
# that already ran, and flipping a checkbox must not rewrite past cost basis.
db.set_corp_assets_enabled(False)
me_toggle_off, resolved_toggle_off = manufactured_lots._resolve_material_efficiency(cur, CORP_ITEM_IDS[0])
assert (me_toggle_off, resolved_toggle_off) == (MATERIAL_EFFICIENCY, True), (
    f"switching the corp DISPLAY toggle off changed a completed job's ME to {me_toggle_off}. That would "
    "silently rewrite the cost basis of past builds on the next lots rebuild, moving profit figures for "
    "trades that already happened. A display preference must never do that."
)
print(f"OK: still ME {me_toggle_off} with the toggle off -- past cost basis is immune to a display setting")
db.set_corp_assets_enabled(True)

me, resolved = manufactured_lots._resolve_material_efficiency(cur, 999999)
assert (me, resolved) == (0, False), (me, resolved)
print("OK: a genuinely unknown blueprint still falls back to the conservative ME=0")
conn.close()

print("=" * 70)
print("End-to-end: the POST route builds a list from 8 checked corp rows")
print("=" * 70)

import app as flaskapp
flaskapp.app.config["TESTING"] = True
db.set_setting(flaskapp.SELECTED_CHARACTER_SETTING_KEY, "1001")
client = flaskapp.app.test_client()

resp = client.post("/production/shopping_list", data={
    "hub": "Jita",
    "item_id": [str(i) for i in ALL_ITEM_IDS],
    **{f"runs_{i}": "1" for i in ALL_ITEM_IDS},
})
assert resp.status_code == 200, resp.status_code
body = resp.get_data(as_text=True)
for index in range(8):
    assert f"BP{index} Blueprint" in body, (
        f"BP{index} Blueprint is missing from the rendered shopping list heading -- the route dropped a "
        f"checked row"
    )
assert "left out of this list" not in body, (
    "the page warned about dropped rows when nothing should have been dropped"
)
print("OK: all 8 appear in the rendered shopping list, no drop warning")

resp = client.post("/production/shopping_list", data={
    "hub": "Jita",
    "item_id": [str(i) for i in ALL_ITEM_IDS] + ["999999"],
    **{f"runs_{i}": "1" for i in ALL_ITEM_IDS},
})
body = resp.get_data(as_text=True)
assert "left out of this list" in body, (
    "a dropped selection produced no visible warning on the page. The whole reason this bug reached the maintainer as a "
    "wrong answer rather than an error is that a drop was invisible."
)
print("OK: a dropped selection now shows a warning box on the page")

print()
print("ALL CASES PASSED")
