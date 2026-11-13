import sys, types, tempfile, json, time, threading

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

conn = db.get_connection()
for type_id, name in [(100, "Photon Microprocessor Blueprint"), (400, "Widget Parts"), (300, "Photon Microprocessor")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 400, 10)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 1, 300, 1, NULL)")
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (60003760, 'Jita IV - Moon 4', 30000142, 0)")
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))
now = time.time()
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (30000142, 'manufacturing', 0.05, ?)", (now,))
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (9002, 1001, 100, 60003760, -1, 0, 0, -1)
""")
conn.commit()
conn.close()

import industry_calculator as ic
tmp_prices = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
tmp_prices.close()
with open(tmp_prices.name, "w") as f:
    json.dump({"built_at": now, "adjusted_price_by_type_id": {"400": 90.0}}, f)
ic.MARKET_PRICES_CACHE_PATH = tmp_prices.name

import station_trading as st
st.peek_full_hub_caches = lambda: {
    "Jita": {300: {"liquid": True, "sell": [{"price": 5000.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
             400: {"liquid": True, "sell": [{"price": 100.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []}}
}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}

import app as flaskapp

# Sanity-check expected numbers against the actual scanner before even
# touching the browser, so the assertions below are against real
# server-computed figures, not hand-guessed ones.
opportunities = ic.scan_manufacturing_opportunities("Jita")
assert len(opportunities) == 1, opportunities
row = opportunities[0]
build_cost_per_run = row["build_cost"]
sell_price = row["sell_price"]
print(f"Server-computed 1-run build_cost={build_cost_per_run}, sell_price={sell_price}")

from werkzeug.serving import make_server

PORT = 5849
httpd = make_server("127.0.0.1", PORT, flaskapp.app, threaded=True)
server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
server_thread.start()
time.sleep(0.5)

from playwright.sync_api import sync_playwright

BASE = f"http://127.0.0.1:{PORT}"

with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": 1000, "height": 500})
    page.goto(f"{BASE}/production?activity=opportunities&hub=Jita")

    # ---- Task 1: live Build cost / Margin / Margin % recalculation ----
    build_cost_cell = page.locator("tr[data-build-cost-per-run] .cell-build-cost .value").first
    # .value, not the cell itself: from 2026-09-27 each of these cells holds
    # two lines -- inner_text() on the <td> would return both joined by a
    # newline. .value is the headline figure and carries the good/bad class;
    # .gross is the muted footnote.
    #
    # Note which is which: .value holds the NET margin (the maintainer: "I am more
    # interested in what my net margin is over just what the margin is. I
    # will need to pay the fees regardless"), and .gross holds the
    # before-fees number. These were the other way round for about a day.
    margin_cell = page.locator("tr[data-build-cost-per-run] .cell-margin .value").first
    margin_pct_cell = page.locator("tr[data-build-cost-per-run] .cell-margin-pct .value").first
    margin_gross_cell = page.locator("tr[data-build-cost-per-run] .cell-margin .gross").first
    # Located by class, like the three cells above it. This was previously
    # `td).nth(8)` -- a positional index, which had ALREADY drifted once
    # (2026-08-29, when multi-character support inserted a Character column)
    # and had drifted again by 2026-09-24: nth(8) had become the MARGIN cell,
    # not Sell price. So this test sat in the "3 known environment failures"
    # bucket for weeks, failing on the assertion below because margin's
    # perfectly correct 10x scaling looked like a Sell price that wasn't
    # holding still. The app was right the whole time; the locator wasn't.
    # That row has 11 cells and five conditional blocks in it, so any index
    # here is one template edit away from being wrong again -- hence the
    # cell-sell-price class added in production.html alongside the
    # cell-build-cost/cell-margin/cell-margin-pct ones already there.
    sell_price_cell = page.locator("tr[data-build-cost-per-run] .cell-sell-price").first
    shop_for_input = page.locator('tr[data-build-cost-per-run] input[type="number"][name^="runs_"]').first

    initial_build_cost_text = build_cost_cell.inner_text()
    initial_margin_text = margin_cell.inner_text()
    initial_sell_price_text = sell_price_cell.inner_text()
    print("Initial (qty=1):", initial_build_cost_text, initial_margin_text, initial_sell_price_text)

    expected_initial_build_cost = f"{build_cost_per_run:,.2f}"
    assert initial_build_cost_text == expected_initial_build_cost, (initial_build_cost_text, expected_initial_build_cost)

    # Change Shop for to 10 and confirm the cells update live (no navigation).
    shop_for_input.fill("10")
    shop_for_input.dispatch_event("input")
    page.wait_for_timeout(100)

    new_build_cost_text = build_cost_cell.inner_text()
    new_margin_text = margin_cell.inner_text()
    new_margin_pct_text = margin_pct_cell.inner_text()
    new_sell_price_text = sell_price_cell.inner_text()
    print("After qty=10:", new_build_cost_text, new_margin_text, new_margin_pct_text, new_sell_price_text)

    expected_build_cost_10 = build_cost_per_run * 10
    expected_margin_10 = (sell_price * 10) - expected_build_cost_10
    expected_margin_pct_10 = expected_margin_10 / expected_build_cost_10 * 100

    assert new_build_cost_text == f"{expected_build_cost_10:,.2f}", (new_build_cost_text, expected_build_cost_10)
    fee_rate = float(page.locator("table[data-sell-fee-rate]").first.get_attribute("data-sell-fee-rate"))
    assert fee_rate > 0, "expected a non-zero sell fee rate stamped on the opportunities table"
    expected_net_10 = (sell_price * 10 * (1 - fee_rate)) - expected_build_cost_10
    expected_net_pct_10 = expected_net_10 / expected_build_cost_10 * 100
    # The headline cells show NET and must rescale with "Shop for".
    assert new_margin_text == f"{expected_net_10:,.2f}", (new_margin_text, expected_net_10)
    assert new_margin_pct_text == f"{expected_net_pct_10:+.1f}%", (new_margin_pct_text, expected_net_pct_10)
    # The muted gross footnote rescales alongside it.
    assert margin_gross_cell.inner_text() == f"gross {expected_margin_10:,.2f}", (
        margin_gross_cell.inner_text(), expected_margin_10)
    assert expected_net_10 < expected_margin_10, "net must be below gross once fees are taken off"
    # Sell price must NOT change.
    assert new_sell_price_text == initial_sell_price_text == f"{sell_price:,.2f}", (new_sell_price_text, initial_sell_price_text)
    print("OK: Build cost/Margin/Margin % recalculated live; Sell price unchanged")

    print(f"OK: both lines rescaled at a {fee_rate * 100:.2f}% fee rate "
          f"(net {expected_net_10:,.2f}, gross {expected_margin_10:,.2f})")

    # good/bad class should reflect the new margin's sign.
    # The colour follows the NET figure now, so a row that only looks
    # profitable before fees reads as a loss.
    margin_class = margin_cell.get_attribute("class")
    assert ("good" in margin_class) == (expected_net_10 >= 0), (margin_class, expected_net_10)
    print("OK: margin cell's good/bad class matches the new sign")

    # Changing it back to 1 should restore the original figures exactly.
    shop_for_input.fill("1")
    shop_for_input.dispatch_event("input")
    page.wait_for_timeout(100)
    restored_build_cost_text = build_cost_cell.inner_text()
    assert restored_build_cost_text == expected_initial_build_cost, (restored_build_cost_text, expected_initial_build_cost)
    print("OK: setting Shop for back to 1 restores the original 1-run figures")

    # ---- Task 2: sticky scrollbar ----
    # Shrink the viewport further so the opportunities table is guaranteed
    # to overflow horizontally, then confirm a .sticky-scrollbar sibling was
    # created for the .column, is actually visible, uses position: sticky,
    # and stays synced both ways with the real scroll container.
    page.set_viewport_size({"width": 480, "height": 400})
    page.wait_for_timeout(300)  # let the resize listener re-run initStickyScrollbars

    column = page.locator(".column").first
    sticky_bar = page.locator(".sticky-scrollbar").first

    assert sticky_bar.count() == 1, "expected exactly one sticky-scrollbar to be created for the first .column"
    display = sticky_bar.evaluate("el => getComputedStyle(el).display")
    position = sticky_bar.evaluate("el => getComputedStyle(el).position")
    assert display != "none", "sticky scrollbar should be visible once the table overflows"
    assert position == "sticky", f"expected position: sticky, got {position}"
    print("OK: sticky scrollbar exists, is visible, and uses position: sticky")

    # Native scrollbar on .column itself should be suppressed (we only want
    # the one synced bar visible to the user).
    column_scrollbar_width = column.evaluate("""el => {
        return el.offsetHeight - el.clientHeight;
    }""")
    # (Not a strict cross-platform guarantee for scrollbar-width, but
    # scrollbar-width: none / ::-webkit-scrollbar height:0 should keep this
    # at 0 in Chromium.)
    print("column offsetHeight - clientHeight (native horizontal scrollbar space):", column_scrollbar_width)

    # Scroll the real column and confirm the sticky bar follows.
    column.evaluate("el => { el.scrollLeft = 50; el.dispatchEvent(new Event('scroll')); }")
    page.wait_for_timeout(100)
    bar_scroll_left = sticky_bar.evaluate("el => el.scrollLeft")
    assert bar_scroll_left == 50, f"expected sticky bar to follow column.scrollLeft, got {bar_scroll_left}"
    print("OK: sticky bar's scrollLeft follows the real column's scroll")

    # And the reverse: scrolling the sticky bar should move the real column.
    sticky_bar.evaluate("el => { el.scrollLeft = 20; el.dispatchEvent(new Event('scroll')); }")
    page.wait_for_timeout(100)
    column_scroll_left = column.evaluate("el => el.scrollLeft")
    assert column_scroll_left == 20, f"expected column to follow sticky bar's scroll, got {column_scroll_left}"
    print("OK: real column's scrollLeft follows the sticky bar's scroll")

    browser.close()

httpd.shutdown()
print()
print("ALL CASES PASSED")
