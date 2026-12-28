"""
the maintainer, 2026-09-14: "What showing a shopping list. I would like an option
to copy the name and quantity" -- added a "Copy list (name + qty)" button
above both shopping-list tables (manufacturing's /production/shopping_list
and Potential Inventions' /production/potential_inventions/shopping_list)
in production.html. It copies one line per material as "Name<TAB>Quantity"
via copyShoppingList()/copyTextToClipboard() -- deliberately tab-separated
because that's also exactly the format EVE's own in-game Multibuy window
accepts pasted straight in, not just a plain-text copy.

The FIRST version of this shipped a real bug (same day, next report:
"the shopping list is showing like a screenshot... not being recognized
by eve to import from clipboard"): it put `{{ line_items | tojson }}`
directly inside the button's onclick="..." attribute. tojson's escaping
makes JSON safe to embed inside a <script> block, NOT inside a double-
quoted HTML attribute -- every double-quote the JSON itself requires
(every key, every string value) closed that attribute early and spilled
the rest of the payload out as garbage HTML mixed into the button tag.
A plain `"Copy list (name + qty)" in html` substring check -- which is
literally what this test originally did -- did NOT catch that, because
the button's visible TEXT was still fine; only its onclick attribute was
corrupted. Fixed by moving the JSON into its own inert
<script type="application/json" id="..."> element and having the button
reference it by id instead.

The maintainer, 2026-09-15: "add another copy shopping list, that just copies what
I need to buy and not the entire build. I would like the option for
both, so keep the one you currently have" -- added a SECOND button next
to the original ("Copy to-buy list (name + qty)") that copies only each
material's qty_from_market (industry_calculator/pricing.py's own name for
"the amount NOT already covered by cost-basis holdings or untracked
assets" -- see test_untracked_assets.py) instead of its full quantity,
and skips a material entirely once qty_from_market hits 0 (nothing left
to buy for it). Both buttons share the same underlying <script type=
"application/json"> payload -- the filtering happens client-side in
copyShoppingList(dataElementId, btn, mode) based on a third 'buy' arg on
the second button's onclick, not by rendering two different JSON blobs.

This test seeds some of each test material as untracked character_assets
(no lots behind them -- see test_untracked_assets.py for the mechanism)
so qty_from_market differs from quantity on at least one line per list,
and one material (20415) is FULLY covered so it must disappear from the
buy-only list entirely -- without that, a bug that copied the full
quantity regardless of mode, or that included a zero-qty_from_market line,
would slip through unnoticed.

This test guards against the onclick-corruption regression above (it
requires each onclick attribute to be the clean, simple
`copyShoppingList('some-id', this)` / `copyShoppingList('some-id', this,
'buy')` form -- a raw JSON payload back in there would fail to match),
then separately parses the JSON out of the matching <script type=
"application/json"> element and checks it against the real line items.
For the 'buy' button, since there's no headless DOM here to actually run
copyShoppingList()'s client-side filtering (see
test_browser_opportunities_ui.py's own note on why this suite doesn't
drive a real browser), this test replicates that exact filter/map logic
in Python (simulate_buy_only_lines below) against the same shared JSON
payload the button would read at click time, rather than trusting the
button's mere presence.
"""
import re
import json
import tempfile
import time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

conn = db.get_connection()
for type_id, name in [(100, "Widget I Blueprint"), (400, "Widget Parts"), (300, "Widget"),
                       (8001, "Improved Sensor Booster Blueprint"), (8002, "Improved Sensor Booster"),
                       (20415, "Datacore - Mechanical Engineering"), (20416, "Datacore - Electronic Engineering")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 400, 10)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 1, 300, 1, NULL)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (8001, 8, 20415, 2)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (8001, 8, 20416, 4)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (8001, 8, 8002, 1, 0.34)")
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (60003760, 'Jita IV - Moon 4', 30000142, 0)")
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (9001, 1001, 100, 60003760, -1, 0, 0, -1)
""")
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (9002, 1001, 8001, 60003760, -1, 0, 0, -1)
""")
# Untracked character_assets (no lots behind them -- pure loot/gifts/etc,
# see test_untracked_assets.py) for the 'buy-only' filtering below:
#   - Widget Parts (400): need 10, have 4 untracked -> qty_from_market=6
#   - Datacore Mechanical (20415): need 6, have 6 untracked -> qty_from_market=0 (fully covered, must drop off the buy-only list)
#   - Datacore Electronic (20416): need 12, have 5 untracked -> qty_from_market=7
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity) VALUES (90001, 1001, 400, 60003760, 'Hangar', 'station', 4)")
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity) VALUES (90002, 1001, 20415, 60003760, 'Hangar', 'station', 6)")
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity) VALUES (90003, 1001, 20416, 60003760, 'Hangar', 'station', 5)")
conn.commit()
conn.close()

import industry_calculator as ic

def fake_get_item_order_book(type_id, hub_name):
    prices = {400: 100.0, 20415: 5000.0, 20416: 7500.0}
    return {"best_sell": prices.get(type_id) if hub_name == "Jita" else None}
ic.market_browser.get_item_order_book = fake_get_item_order_book

# The Manufacture tab case at the bottom goes through get_build_vs_buy(),
# which estimates an install cost and so lazily syncs industry cost indices
# from ESI when that table is empty. No network in this sandbox, so stub the
# fetch to return nothing -- same approach as test_install_cost_unknown.py.
# The cost index stays unresolved, which is fine here: install cost isn't
# what's under test, only the materials payload the copy buttons carry.
ic.esi_client.fetch_industry_cost_indices = lambda: []
test_support.block_market_prices()

import station_trading as st
st.peek_full_hub_caches = lambda: None
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0}

import app as flaskapp
client = flaskapp.app.test_client()


def extract_copy_buttons(html):
    """
    Finds every "Copy ... list" button's onclick, requires it to be the
    clean `copyShoppingList('some-id', this)` (mode 'all') or
    `copyShoppingList('some-id', this, 'buy')` (mode 'buy') form -- a
    corrupted onclick (e.g. raw JSON spilled back into the attribute)
    will NOT match either pattern and the test will fail loudly instead
    of silently passing -- then resolves each id against its
    <script type="application/json"> sibling and parses the JSON out of
    THAT element. Returns a list of {mode, items} dicts, in document
    order ('all' before 'buy' for a given shopping list, since that's the
    order the buttons are rendered in).
    """
    matches = re.findall(r"onclick=\"copyShoppingList\('([\w-]+)', this(?:, '(\w+)')?\)\"", html)
    buttons = []
    for element_id, mode in matches:
        script_match = re.search(
            r'<script type="application/json" id="' + re.escape(element_id) + r'">(.*?)</script>',
            html, re.DOTALL,
        )
        assert script_match is not None, f"no <script type=\"application/json\"> found for id {element_id!r}"
        buttons.append({"mode": mode or "all", "items": json.loads(script_match.group(1))})
    return buttons


def simulate_buy_only_lines(items):
    """
    Replicates copyShoppingList(..., 'buy')'s client-side filter/map
    exactly (production.html): drop any material whose qty_from_market
    is 0 (nothing left to buy), otherwise use qty_from_market -- not
    quantity -- as the copied amount. Returns {name: qty_from_market}.
    There's no headless DOM here to actually click the button and read
    the clipboard (see test_browser_opportunities_ui.py's own note on
    why), so this test proves the underlying JSON has what that logic
    needs rather than trusting the button's mere presence.
    """
    return {m["name"]: m["qty_from_market"] for m in items if m["qty_from_market"] > 0}


print("=" * 70)
print("Manufacturing shopping list: Copy list button renders with the real line items")
print("=" * 70)
resp = client.post("/production/shopping_list", data={
    "hub": "Jita",
    "opp_sort": "margin_pct",
    "opp_limit": "10",
    "item_id": ["9001"],
    "runs_9001": "1",
})
assert resp.status_code == 200, resp.status_code
html = resp.get_data(as_text=True)
assert ">Copy list</button>" in html, "expected the Copy list button on the manufacturing shopping list"
assert ">Copy what to buy</button>" in html, "expected the new Copy to-buy list button on the manufacturing shopping list"

buttons = extract_copy_buttons(html)
assert len(buttons) == 2, f"expected exactly the 'all' and 'buy' copy buttons on this page, found {len(buttons)}"
by_mode = {b["mode"]: b["items"] for b in buttons}
assert set(by_mode) == {"all", "buy"}, f"expected one 'all' and one 'buy' button, got modes {set(by_mode)}"

all_items = by_mode["all"]
by_name = {item["name"]: item["quantity"] for item in all_items}
assert by_name == {"Widget Parts": 10}, f"expected the 'all' button's payload to match the real line items, got {by_name}"
print("OK: manufacturing shopping list's Copy list button carries the real name+quantity data")

# Widget Parts: need 10, 4 covered by untracked assets -> only 6 left to buy.
buy_only = simulate_buy_only_lines(by_mode["buy"])
assert buy_only == {"Widget Parts": 6}, f"expected the buy-only list to show just the 6 still needing purchase, got {buy_only}"
print("OK: manufacturing shopping list's Copy to-buy list button's data reduces to just the still-needed 6 units")

print("=" * 70)
print("Potential Inventions shopping list: Copy list button renders with the real line items")
print("=" * 70)
resp2 = client.post("/production/potential_inventions/shopping_list", data={
    "hub": "Jita",
    "source_item_id": ["9002"],
    "runs_9002": "3",
})
assert resp2.status_code == 200, resp2.status_code
html2 = resp2.get_data(as_text=True)
assert ">Copy list</button>" in html2, "expected the Copy list button on the Potential Inventions shopping list"
assert ">Copy what to buy</button>" in html2, "expected the new Copy to-buy list button on the Potential Inventions shopping list"

buttons2 = extract_copy_buttons(html2)
assert len(buttons2) == 2, f"expected exactly the 'all' and 'buy' copy buttons on this page, found {len(buttons2)}"
by_mode2 = {b["mode"]: b["items"] for b in buttons2}
assert set(by_mode2) == {"all", "buy"}, f"expected one 'all' and one 'buy' button, got modes {set(by_mode2)}"

all_items2 = by_mode2["all"]
by_name2 = {item["name"]: item["quantity"] for item in all_items2}
assert by_name2 == {"Datacore - Mechanical Engineering": 6, "Datacore - Electronic Engineering": 12}, \
    f"expected 3 attempts worth of both datacores (2x3, 4x3), got {by_name2}"
print("OK: Potential Inventions shopping list's Copy list button carries the real name+quantity data")

# Mechanical (6 needed, 6 untracked) is FULLY covered -> must be absent
# entirely from the buy-only list, not present at quantity 0. Electronic
# (12 needed, 5 untracked) still needs 7.
buy_only2 = simulate_buy_only_lines(by_mode2["buy"])
assert buy_only2 == {"Datacore - Electronic Engineering": 7}, \
    f"expected the fully-covered Mechanical datacore to drop off the list and Electronic to show 7 still needed, got {buy_only2}"
print("OK: Potential Inventions shopping list's Copy to-buy list button drops the fully-covered material and reduces the other to 7")

print("=" * 70)
print("Manufacture tab: the same two buttons on its own Materials table")
print("=" * 70)

# The maintainer, 2026-09-24: "add the same shopping list export to the manufacture
# section". Unlike the two shopping lists above (POST, multi-blueprint), the
# Manufacture tab is a plain GET for ONE blueprint at a run count, and its
# table renders result.material_line_items rather than a combined shopping
# list -- but that comes out of the same price_materials(), so the same
# copyShoppingList() and the same JSON-in-an-inert-<script> pattern work
# unchanged. Deliberately requested at 2 runs, not 1, so the payload has to
# track the actual run count rather than coincidentally matching the
# single-run numbers the cases above already assert.
resp3 = client.get("/production?activity=manufacturing&blueprint_item_id=9001&runs=2")
assert resp3.status_code == 200, resp3.status_code
html3 = resp3.get_data(as_text=True)
assert ">Copy list</button>" in html3, "expected the Copy list button on the Manufacture tab's Materials table"
assert ">Copy what to buy</button>" in html3, "expected the Copy to-buy list button on the Manufacture tab's Materials table"

buttons3 = extract_copy_buttons(html3)
assert len(buttons3) == 2, f"expected exactly the 'all' and 'buy' copy buttons on this page, found {len(buttons3)}"
by_mode3 = {b["mode"]: b["items"] for b in buttons3}
assert set(by_mode3) == {"all", "buy"}, f"expected one 'all' and one 'buy' button, got modes {set(by_mode3)}"

# 2 runs x 10 per run = 20 needed; 4 are covered by untracked assets, so 16
# still need buying.
by_name3 = {item["name"]: item["quantity"] for item in by_mode3["all"]}
assert by_name3 == {"Widget Parts": 20}, \
    f"expected the Manufacture tab's payload to be 2 runs' worth of materials, got {by_name3}"
print("OK: Manufacture tab's Copy list button carries the real name+quantity data, scaled to the run count")

buy_only3 = simulate_buy_only_lines(by_mode3["buy"])
assert buy_only3 == {"Widget Parts": 16}, \
    f"expected 20 needed minus the 4 already held to leave 16 to buy, got {buy_only3}"
print("OK: Manufacture tab's Copy to-buy list button reduces to just the 16 still needing purchase")

print("=" * 70)
print("Invention tab: the same two buttons on its own Materials table")
print("=" * 70)

# The maintainer, 2026-09-24 (follow-up to the Manufacture request): the Invention
# tab's Materials table has the identical shape, fed by get_invention_job()
# -> the same price_materials(). Note this tab counts ATTEMPTS, via its own
# `attempts` query param, not `runs` -- 4 attempts of blueprint 9002 at
# 2 + 4 datacores per attempt.
resp4 = client.get("/production?activity=invention&blueprint_item_id=9002&attempts=4")
assert resp4.status_code == 200, resp4.status_code
html4 = resp4.get_data(as_text=True)
assert ">Copy list</button>" in html4, "expected the Copy list button on the Invention tab's Materials table"
assert ">Copy what to buy</button>" in html4, "expected the Copy to-buy list button on the Invention tab's Materials table"

buttons4 = extract_copy_buttons(html4)
assert len(buttons4) == 2, f"expected exactly the 'all' and 'buy' copy buttons on this page, found {len(buttons4)}"
by_mode4 = {b["mode"]: b["items"] for b in buttons4}
assert set(by_mode4) == {"all", "buy"}, f"expected one 'all' and one 'buy' button, got modes {set(by_mode4)}"

by_name4 = {item["name"]: item["quantity"] for item in by_mode4["all"]}
assert by_name4 == {"Datacore - Mechanical Engineering": 8, "Datacore - Electronic Engineering": 16}, \
    f"expected 4 attempts worth of both datacores (2x4, 4x4), got {by_name4}"
print("OK: Invention tab's Copy list button carries the real name+quantity data, scaled to the attempt count")

# 6 Mechanical and 5 Electronic are already held as untracked assets, so
# 8-6=2 and 16-5=11 are left to buy. Unlike the Potential Inventions case
# above (3 attempts, where Mechanical was fully covered and dropped off the
# list entirely), at 4 attempts it's only partly covered and must reappear
# -- which is the point of using a different attempt count here.
buy_only4 = simulate_buy_only_lines(by_mode4["buy"])
assert buy_only4 == {"Datacore - Mechanical Engineering": 2, "Datacore - Electronic Engineering": 11}, \
    f"expected the partly-covered datacores to show only what's still short, got {buy_only4}"
print("OK: Invention tab's Copy to-buy list button subtracts what's already held (2 and 11 left to buy)")

print()
print("ALL CASES PASSED")
