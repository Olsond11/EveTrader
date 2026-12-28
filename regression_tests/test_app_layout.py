"""
The app layout -- 2026-12-22.

The maintainer: "I would like a better layout than what we are currently using."
He picked a menu down the left side, with the Overview and My Orders each
fitting the window instead of running to 40 screens and 5.

What is worth pinning is what a layout can quietly break: a column under
the wrong heading, a button off the edge, a list you cannot reach the end
of, a Refresh that throws you onto another page.
"""
import re
import tempfile
import threading
import time
import types

import test_support
test_support.install_stubs()
test_support.block_location_lookups()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import report
import undercut_check

JITA, CHAR = 60003760, 1001
WHEN = "2026-12-01T00:00:00Z"
LISTED = "2026-11-30T00:00:00Z"
NAMES = {1: "Cheap To List", 2: "Dear To List", 3: "Unchecked", 4: "Wanted"}

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4 - Caldari Navy Assembly Plant', 30000142, 0)", (JITA,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, added_at) "
             "VALUES (?, 'Test Pilot', 1, 0)", (CHAR,))
for type_id, name in NAMES.items():
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
ids = iter(range(1, 1000))


def flip(type_id, gross):
    buy, sell = next(ids), next(ids)
    for n, price, is_buy in ((buy, 100.0, 1), (sell, 100.0 + gross, 0)):
        conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, "
                     "is_buy, location_id) VALUES (?, ?, ?, 1, ?, ?, ?)",
                     (n, WHEN, type_id, price, is_buy, JITA))
    conn.execute("INSERT INTO flips (type_id, buy_transaction_id, sell_transaction_id, quantity, "
                 "gross_profit, fees_total, net_profit, closed_date) VALUES (?, ?, ?, 1, ?, 0, ?, ?)",
                 (type_id, buy, sell, gross, gross, WHEN))


# Dear To List earns more before broker fees and less after them.
flip(1, 5000.0)
flip(2, 6000.0)
conn.execute("INSERT INTO order_change_log (order_id, type_id, detected_at, new_price, new_issued, "
             "is_buy_order) VALUES (1, 2, ?, 1.0, ?, 0)", (LISTED, LISTED))
conn.execute("INSERT INTO journal_entries (journal_id, date, ref_type, amount) "
             "VALUES (1, ?, 'brokers_fee', -4000.0)", (LISTED,))
for order_id, type_id, is_buy, price in ((11, 1, 0, 5000.0), (12, 3, 0, 123456.0), (13, 4, 1, 90.0)):
    conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, location_id, "
                 "region_id, volume_remain, issued, duration) VALUES (?, ?, ?, ?, ?, 10000002, 5, ?, 90)",
                 (order_id, type_id, is_buy, price, JITA, WHEN))
conn.commit()
conn.close()


def fake_book(region_id, type_id):
    if type_id == 3:
        raise RuntimeError("ESI is having a moment")
    return [{"order_id": 999, "type_id": type_id, "price": 4000.0 if type_id == 1 else 80.0,
             "location_id": JITA, "is_buy_order": type_id == 4, "volume_remain": 1}]


undercut_check.get_order_book_for_check = fake_book
# This module's own `time`, not time.sleep itself: that would also stop the
# app's background timers from waiting, and they would spin.
undercut_check.time = types.SimpleNamespace(sleep=lambda s: None, time=time.time)

import station_trading as st
st.peek_full_hub_caches = lambda: None
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0, "ttl_seconds": 300}
import app as flaskapp
import app_routes.character_data as cd
refreshed = []
flaskapp.get_or_refresh_character_data = lambda *a, **k: refreshed.append(k)
cd.top_up_sales_figures = lambda: None      # asks EVE, in the background
cd.get_or_refresh_character_data = flaskapp.get_or_refresh_character_data
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()

print("=" * 72)
print("1. Highest profit first, by the profit that is shown")
print("=" * 72)
order = [row[0] for row in report.get_profit_by_item()]
assert order == ["Cheap To List", "Dear To List"], (
    "sorted before broker fees came off: 6,000 less a 4,000 fee is not more than 5,000", order)
print("   5,000 net sits above 6,000 gross with a 4,000 fee")

print("=" * 72)
print("2. Every order has a cell for every heading")
print("=" * 72)
db.set_order_compare_hubs(["Amarr", "Dodixie"])
html = client.get("/orders").get_data(as_text=True)
table = html[html.index('id="orders-table"'):html.index("</table>", html.index('id="orders-table"'))]
headings = len(re.findall(r"<th[ >]", table))
rows = re.findall(r"<tr data-side.*?</tr>", table, re.S)
assert len(rows) == 3, len(rows)
for row in rows:
    # The strip's facts are in a <template>; nothing in there is a cell.
    cells = len(re.findall(r"<td[ >]", re.sub(r"<template.*?</template>", "", row, flags=re.S)))
    assert cells == headings, (
        "an order whose price check failed used to be short of its hub cells, "
        "which slid every later column under the wrong heading", cells, headings, row[:200])
print(f"   {headings} headings, {headings} cells on all 3, the unchecked one included")

print("=" * 72)
print("3. The menu's undercut count is remembered, never fetched")
print("=" * 72)
assert undercut_check.last_undercut_count()["count"] == 1
calls = []
undercut_check.get_order_book_for_check = lambda *a: calls.append(a) or []
settings = client.get("/settings").get_data(as_text=True)
assert re.search(r'class="nav-count"[^>]*>1<', settings), "the count is missing from another page"
assert not calls, ("drawing the menu asked ESI about orders", calls)
undercut_check._remember_undercut_count([{"status_unknown": True, "is_best": True}])
assert undercut_check.last_undercut_count()["count"] == 1, (
    "a check where every lookup failed is not 'nobody is undercutting you'")
undercut_check.get_order_book_for_check = fake_book
print("   shown on every page, costs nothing, survives an ESI outage")

print("=" * 72)
print("4. Refresh and the hub picker come back to where you were")
print("=" * 72)
for path, sent_from, back_to in (
        ("/refresh", "http://localhost/orders?show=undercut", "/orders?show=undercut"),
        ("/refresh", "http://localhost/orders", "/orders"),
        ("/refresh", "http://localhost/orders?show=//evil.example", "/orders"),
        ("/refresh", "http://localhost/?profit_range=7d", "/?profit_range=7d"),
        ("/settings/order_compare_hubs", "http://localhost/orders?show=buy", "/orders?show=buy")):
    got = client.post(path, headers={"Referer": sent_from}).headers["Location"]
    assert got == back_to, (path, sent_from, got)
print("   to My Orders with its filter, or the Overview with its range")

print("=" * 72)
print("5. Names and prices short enough for one line")
print("=" * 72)
for full, short in (("Dodixie IX - Moon 20 - Federation Navy Assembly Plant", "Dodixie"),
                    ("Intaki V (Intaki Prime) - Federation Navy Anchorage", "Intaki"),
                    ("New Caldari VII - Moon 1 - X", "New Caldari"),
                    ("J5A-IX - The Player of Games", "J5A-IX"),
                    ("Perimeter - Tranquility Trading Tower", "Perimeter"),
                    ("Unknown structure", "Unknown structure"), (None, None)):
    assert undercut_check.short_station_name(full) == short, (
        full, undercut_check.short_station_name(full))
for value, shown in ((2490000.0, "2,490,000"), (999.99, "999.99"), (4.5, "4.50"), (-1500.4, "-1,500")):
    assert flaskapp._format_price(value) == shown, (value, flaskapp._format_price(value))
print("   system name only, cents only below 1,000")

print("=" * 72)
print("6. In a real browser")
print("=" * 72)
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

if sync_playwright is None:
    print("   SKIPPED: Playwright is not installed here")
else:
    from werkzeug.serving import make_server
    db.set_order_compare_hubs(["Dodixie"])
    server = make_server("127.0.0.1", 0, flaskapp.app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    with sync_playwright() as p:
        browser = p.chromium.launch()
        errors = []
        for size in ((1440, 900), (1280, 720)):
            page = browser.new_page(viewport={"width": size[0], "height": size[1]})
            page.on("pageerror", lambda e: errors.append(str(e)))
            for path in ("/", "/orders"):
                page.goto(base + path)
                spill = page.evaluate("[document.documentElement.scrollWidth - innerWidth,"
                                      " document.documentElement.scrollHeight - innerHeight]")
                assert spill == [0, 0], ("the page itself must not scroll", size, path, spill)
                # The fixture is too short to spill, so check the cap itself.
                assert page.locator("main.page").bounding_box()["height"] == size[1], (
                    "a long list would push the page taller than the window", size, path)
            button = page.locator("#orders-table button:visible").first.bounding_box()
            assert button["x"] + button["width"] <= size[0], ("Open in EVE is off the edge", size, button)
            for path in ("/settings", "/production", "/plan", "/characters"):
                page.goto(base + path)
                side = page.locator(".side").bounding_box()
                main = page.locator("main.page").bounding_box()
                assert main["x"] >= side["x"] + side["width"], ("the menu covers the page", path)
        print("   both pages fit at 1440x900 and 1280x720, buttons in reach")

        page.goto(base + "/orders?show=undercut")
        shown = "#orders-table tbody tr:visible .item-name"
        assert page.locator(shown).all_inner_texts() == ["Cheap To List"], page.locator(shown).all_inner_texts()
        page.click("[data-show=buy]")
        assert page.locator(shown).all_inner_texts() == ["Wanted"]
        assert page.url.endswith("?show=buy"), page.url
        page.reload()
        assert page.locator(shown).all_inner_texts() == ["Wanted"], "a reload lost the filter"
        page.click("[data-show=all]")
        page.fill("#find-item", "unch")
        assert page.locator(shown).all_inner_texts() == ["Unchecked"]
        print("   the order filters, their address, and search")

        page.goto(base + "/")
        page.click("[data-pane=return]")
        page.reload()
        assert page.locator("#pane-return").is_visible() and not page.locator("#pane-profit").is_visible(), (
            "acting on a list reloads the page; it has to come back to that list")
        page.click("[data-pane=profit]")
        page.fill("#find-item", "dear")
        assert page.locator("#profit-table tr:visible").count() == 2, "header plus the one match"
        print("   the Overview's tabs, remembered across a reload, and search")
        assert not errors, errors
        browser.close()
    server.shutdown()

print()
print("ALL CASES PASSED")
