"""
The "Shop for" box must not be capped at a BPC's remaining runs
(the maintainer, 2026-10-05: "While creating a shopping list I get an error saying
'Value must be less than or equal to 100'. I will be doing builds in the
thousands").

WHAT WAS WRONG. The input carried max="{{ o.runs_available }}" -- the runs
left on the copy -- so the BROWSER refused the form before it was ever
submitted, with its own generic validation message. That directly
contradicted the backend: scan_shopping_list's docstring says a BPC's
requested runs is deliberately NOT capped against what's left on the copy,
precisely so the list can be priced in full and the page can WARN rather
than silently truncate. The browser gate meant that warning could never
fire. 29 of the maintainer's corp BPCs have exactly 100 runs left, which is where
his number came from.

A shopping list answers "what do I buy", and that isn't bounded by what
you can run today -- you buy the materials, then invent or buy the copies.

Covers:
  - no max attribute on the runs input, so the browser can't block it;
  - min="1" survives, because zero runs is a mistake rather than a request;
  - asking for far more runs than the copy holds prices the FULL amount;
  - and says so, instead of quietly rounding the request down.
"""
import re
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
SYS = 30000142
CHAR = 1001
BP_ITEM = 9001
RUNS_LEFT = 100          # exactly the number the maintainer hit
REQUESTED = 5000         # "builds in the thousands"
MATERIAL_PER_RUN = 10

conn = db.get_connection()
for type_id, name in [(100, "Sensor Booster I Blueprint"), (300, "Sensor Booster I"), (400, "Tritanium")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', ?, 0)", (JITA, SYS))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) "
             "VALUES (100, 1, 300, 1, NULL)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) "
             "VALUES (100, 1, 400, ?)", (MATERIAL_PER_RUN,))
# A BPC with a real, finite number of runs left. quantity MUST be -2:
# that is ESI's flag for a copy. A positive quantity means a stack of
# un-researched ORIGINALS fresh from the market (fixed 2026-10-06 -- see
# test_blueprint_original_stack), which have unlimited runs and so can't
# exceed anything.
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, "
             "quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (?, ?, 100, ?, -2, 0, 0, ?)", (BP_ITEM, CHAR, JITA, RUNS_LEFT))
# Install cost has to be computable or scan_manufacturing_opportunities
# skips the row outright (it refuses to rank a blueprint whose cost it
# can't price). Same fixture shape as test_sticky_scroll_behavior.
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) "
             "VALUES (?, 'manufacturing', 0.05, ?)", (SYS, time.time()))
conn.commit()
conn.close()

import json
tmp_prices = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
tmp_prices.close()
with open(tmp_prices.name, "w") as f:
    json.dump({"built_at": time.time(), "adjusted_price_by_type_id": {"400": 5.0}}, f)

import station_trading as st
st.peek_full_hub_caches = lambda: {
    "Jita": {
        300: {"liquid": True, "sell": [{"price": 9000.0, "location_id": JITA, "volume_remain": 999999}], "buy": []},
        400: {"liquid": True, "sell": [{"price": 5.0, "location_id": JITA, "volume_remain": 99999999}], "buy": []},
    }
}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}

import industry_calculator as ic
ic.MARKET_PRICES_CACHE_PATH = tmp_prices.name
ic.market_browser.get_item_order_book = lambda type_id, hub_name: {"best_sell": 9000.0, "best_buy": 8000.0}
ic.esi_client.fetch_industry_cost_indices = lambda: []

import app as flaskapp
flaskapp.app.config["TESTING"] = True
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
db.set_setting(flaskapp.SELECTED_CHARACTER_SETTING_KEY, str(CHAR))
client = flaskapp.app.test_client()

print("=" * 72)
print("The browser is no longer allowed to refuse a big batch")
print("=" * 72)

resp = client.get("/production?activity=opportunities&hub=Jita")
assert resp.status_code == 200, resp.status_code
html = resp.get_data(as_text=True)
assert f'name="runs_{BP_ITEM}"' in html, (
    "the opportunities row didn't render at all, so this test isn't checking what it claims to"
)

tag = re.search(rf'<input[^>]*name="runs_{BP_ITEM}"[^>]*>', html).group(0)
print(f"   {tag.strip()}")
assert "max=" not in tag, (
    f"the runs input still carries a max attribute: {tag}\n"
    f"The browser enforces that before the form is ever submitted, so scan_shopping_list's "
    f"runs_exceed_available warning can never fire and a request for more runs than the copy holds is "
    f"refused outright -- which is exactly the 'Value must be less than or equal to 100' the maintainer hit."
)
assert 'min="1"' in tag, (
    "min=\"1\" was dropped along with the cap. Zero or negative runs isn't a bigger request, it's a typo, "
    "and the server silently clamps it to 1 -- better to catch it in the box."
)

print("=" * 72)
print("Asking for 5,000 runs off a 100-run copy prices all 5,000")
print("=" * 72)

shopping_list = ic.get_shopping_list([BP_ITEM], "Jita", runs_by_item_id={BP_ITEM: str(REQUESTED)},
                                     character_id=CHAR)
assert shopping_list is not None, "the shopping list came back None"
bp = shopping_list["blueprints"][0]
assert bp["runs"] == REQUESTED, f"requested {REQUESTED} runs, the list recorded {bp['runs']}"
assert bp["runs_available"] == RUNS_LEFT, bp["runs_available"]
assert bp["runs_exceed_available"] is True, (
    "the over-run wasn't flagged, so the page has nothing to warn with"
)

material = next(m for m in shopping_list["line_items"] if m["type_id"] == 400)
expected = REQUESTED * MATERIAL_PER_RUN
assert material["quantity"] == expected, (
    f"priced {material['quantity']:,} Tritanium for {REQUESTED:,} runs, expected {expected:,}. The point "
    f"of lifting the cap is that the FULL request gets priced -- silently truncating to the copy's "
    f"{RUNS_LEFT} runs would send the maintainer shopping for {RUNS_LEFT * MATERIAL_PER_RUN:,} and leave the batch "
    f"{expected - RUNS_LEFT * MATERIAL_PER_RUN:,} short."
)
print(f"   {REQUESTED:,} runs -> {material['quantity']:,} Tritanium (flagged as exceeding the copy)")

print("=" * 72)
print("...and the page says so rather than quietly going along with it")
print("=" * 72)

resp = client.post("/production/shopping_list", data={
    "hub": "Jita",
    "item_id": [str(BP_ITEM)],
    f"runs_{BP_ITEM}": str(REQUESTED),
})
assert resp.status_code == 200, resp.status_code
body = resp.get_data(as_text=True)
# Wording changed 2026-10-25 from "left on the copy" to "copies for":
# runs now pool across every free copy of the same blueprint at the same
# ME, so the ceiling is no longer one copy's property. The guard itself
# is unchanged -- lifting the browser cap is only safe while the page
# says what you are asking for.
assert "more runs than you have copies for" in body, (
    "no warning for a request well past the runs available. Lifting the browser cap is only safe "
    "because the page tells you what you're asking for."
)
assert f"{REQUESTED} requested" in body and f"only {RUNS_LEFT} available" in body, (
    "the warning didn't name the actual numbers"
)
assert f"{expected:,}" in body, (
    f"the rendered list doesn't show the full {expected:,} units -- it priced something smaller than asked"
)
print(f"   warning shown: {REQUESTED} requested, only {RUNS_LEFT} left")

print()
print("ALL CASES PASSED")
