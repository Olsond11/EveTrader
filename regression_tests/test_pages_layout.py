"""
The rest of the app laid out like the Overview, My Orders and Production
(2026-12-23). The maintainer: "You can continue with all those changes".

What each page shows is tested where it is worked out. This is about the
pages: that they fit the window, that what is picked stays picked, and that a
scan running behind one is followed to its end, or to its error.
"""
import datetime
import tempfile
import threading
import time

import test_support
test_support.install_stubs()
test_support.block_location_lookups()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA, AMARR = 60003760, 60008494
now = time.time()
conn = db.get_connection()
for character_id, name, primary in ((1001, "the maintainer Prime", 1), (1002, "D'Argent", 0)):
    conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (?, ?, ?, 1, ?)",
                 (character_id, name, primary, now))
for type_id, name in ((34, "Tritanium"), (2000, "Widget"), (2001, "Gadget"), (1000, "Widget Blueprint"),
                      (1001, "Gadget Blueprint")):
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
for location, name, system in ((JITA, "Jita IV - Moon 4 - Caldari Navy Assembly Plant", 30000142),
                               (AMARR, "Amarr VIII (Oris) - Emperor Family Academy", 30002187)):
    conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, ?, 0)",
                 (location, name, system))
for blueprint, product in ((1000, 2000), (1001, 2001)):
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) "
                 "VALUES (?, 1, 34, 10)", (blueprint,))
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, "
                 "probability) VALUES (?, 1, ?, 1, NULL)", (blueprint, product))
    conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, "
                 "material_efficiency, time_efficiency, runs) VALUES (?, 1001, ?, ?, -1, 10, 20, -1)",
                 (blueprint + 8000, blueprint, JITA))
# A price that traded on two days a week apart, then every day.
today = datetime.date.today()
for ago in (60, 53, *range(10, 0, -1)):
    conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, "
                 "order_count, volume) VALUES (10000002, 34, ?, 5, 6, 4, 3, 100)",
                 ((today - datetime.timedelta(days=ago)).isoformat(),))
conn.execute("INSERT INTO market_history_sync (region_id, type_id, fetched_at) VALUES (10000002, 34, ?)", (now,))
conn.commit()
conn.close()

import station_trading as st
import app as flaskapp
import app_routes.arbitrage_routes as arbitrage_routes
import app_routes.scans as scans
import build_plan

flaskapp.app.config["TESTING"] = True
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
import app_routes.character_data
app_routes.character_data.top_up_sales_figures = lambda: None      # asks EVE, in the background
db.set_setting(flaskapp.DEFAULT_HUB_SETTING_KEY, "Amarr")
client = flaskapp.app.test_client()
get = lambda path: client.get(path, follow_redirects=True).get_data(as_text=True)

PAGES = ["/", "/orders", "/station-trading", "/arbitrage", "/trends", "/trends?view=movers", "/trends?view=weekday",
         "/trends?type_id=34&hub=Jita", "/production", "/plan", "/contracts", "/characters", "/settings"]


# ---- what the two scans will answer ------------------------------------------
def trade(n, **extra):
    return dict({"type_id": 2000 + n % 2, "name": f"Trade {n:02}", "my_buy_price": 1234567.0, "my_sell_price": 2345678.0,
                 "margin_pct": 0.5, "net_profit_per_unit": 1000000.0, "max_units": 40, "total_capital_required": 49e6,
                 "total_net_profit": 40e6, "buy_order_count": 3, "sell_order_count": 9, "avg_daily_orders": 12.0}, **extra)


gate = threading.Event()
station_calls = []


def station_scan(hub, **asked):
    station_calls.append((hub, asked))
    asked["progress"]("Half way through")
    assert gate.wait(30)
    if hub == "Rens":
        raise RuntimeError("the market is on fire")
    haul = {"type_id": 34, "name": "Tritanium", "direction": "buy_nearby_sell_hub", "nearby_station_name": "<b>Perimeter</b> - Tranquility",
            "nearby_location_id": 77, "jumps": 1, "avg_buy_price": 4.0, "avg_sell_price": 5.0, "units": 9, "total_capital_required": 36.0,
            "net_profit": 9.0, "profit_pct": 0.25}
    return {"prices_at": time.time() - 600,
            "margin": {"results": [trade(n) for n in range(50)], "total_found": 60, "fee_rate_source": "skills", "not_checked": 0},
            "standing": {"results": [trade(n, return_per_day=0.01, cycle_days=5.0, avg_daily_volume=50.0, volatility_pct=3.0,
                                           reprice_drag=None, share_note="a guess") for n in range(3)], "total_found": 3,
                         "pool_checked": 5, "rejected": {"too_thin": 2, "too_slow": 0}},
            "flips": {"results": [], "total_found": 0}, "haul": {"results": [haul], "total_found": 1}}


scans.station_trading.scan_station_trading = station_scan


def route(n, **extra):
    return dict({"type_id": 34, "name": f"Route {n:02}", "max_units": 4800, "capital_required": 48_200_000.0, "net_profit": 1e6 * (n + 1),
                 "profit_margin": 0.247, "days_to_sell": 2.0, "profit_per_m3": 1000.0 - n, "jumps": 10, "profit_per_jump": 1e5,
                 "volume_per_unit": 0.01, "total_m3": 48.0, "buy_station": "Amarr VIII (Oris) - Emperor Family Academy",
                 "sell_station": "Jita IV - Moon 4 - Caldari Navy Assembly Plant", "buy_security": 1.0, "buy_security_label": "high",
                 "sell_security": 0.9, "sell_security_label": "high", "buy_location_id": AMARR, "sell_location_id": JITA}, **extra)


arbitrage_gate = threading.Event()


def arbitrage_scan(origin, cargo, progress_callback=None, **asked):
    jita = {"outbound": [route(n) for n in range(30)], "inbound": [route(40, name="Home again")], "outbound_total": 90, "inbound_total": 1,
            "not_checked": 0}
    progress_callback("running", 50, "scanning", "Scanning...", hub_total=2, hub_done=1, results_snapshot={"Jita": jita})
    assert arbitrage_gate.wait(30)
    if origin == "Hek":
        raise RuntimeError("no such luck")
    return {"Jita": jita, "Dodixie": {"outbound": [route(50, days_to_sell=None, profit_per_m3=9e9)], "inbound": [], "outbound_total": 1,
                                      "inbound_total": 0, "not_checked": 1}}


scans.scan_hub_against_all = arbitrage_scan

print("=" * 72)
print("1. Before anything has been scanned")
print("=" * 72)
for path in ("/station-trading", "/arbitrage"):
    assert '<option value="Amarr" selected>' in get(path), ("his own hub, not Jita, until there has been a scan", path)
for path in PAGES:
    assert '<main class="page fill">' in get(path), path
print("   every page is a one-screen page, and both scanners start at his default hub")

print("=" * 72)
print("2. In a real browser")
print("=" * 72)
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

if sync_playwright is None:
    print("   SKIPPED: Playwright is not installed here")
else:
    from werkzeug.serving import make_server
    server = make_server("127.0.0.1", 0, flaskapp.app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    with sync_playwright() as p:
        browser = p.chromium.launch()
        errors = []
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda d: (errors.append("a dialog box: " + d.message), d.dismiss()))
        shown = lambda selector: page.locator(selector).locator("visible=true").count()

        def fits(paths):
            for size in ((1440, 900), (1280, 720), (1000, 640)):
                page.set_viewport_size({"width": size[0], "height": size[1]})
                for path in paths:
                    page.goto(base + path)
                    spill = page.evaluate("[document.documentElement.scrollWidth - innerWidth,"
                                          " document.documentElement.scrollHeight - innerHeight]")
                    assert spill == [0, 0], ("the page itself must not scroll", size, path, spill)
                    wide = page.evaluate("Array.from(document.querySelectorAll('.scroller')).map(e => e.scrollWidth - e.clientWidth)")
                    assert size[0] < 1280 or max(wide or [0]) == 0, ("a table runs off the side", size, path, wide)
            page.set_viewport_size({"width": 1440, "height": 900})

        fits(PAGES)
        print("   all of them fit at 1440x900, 1280x720 and 1000x640 with nothing in them")

        # ---- Station Trading ---------------------------------------------------
        page.goto(base + "/station-trading")
        assert page.inner_text("#budget-words") == "50 million"
        page.fill("#isk_budget", "1500000000")
        assert page.inner_text("#budget-words") == "1.5 billion"
        page.click("summary:has-text('Limits')")
        page.fill("#max_jumps", "4")
        page.keyboard.press("Escape")
        page.click("#scan-btn")
        page.wait_for_function("document.getElementById('scan-progress').textContent === 'Half way through'")
        assert page.is_disabled("#scan-btn")
        page.goto(base + "/orders")
        page.goto(base + "/station-trading")        # back while it runs
        page.wait_for_function("document.getElementById('scan-progress').textContent === 'Half way through'")
        assert shown("text=The lists open here when it is done.") == 1
        gate.set()
        page.wait_for_selector("#pane-margin tbody tr")
        hub, asked = station_calls[-1]
        assert (hub, asked["isk_budget"], asked["max_jumps"], asked["include_standing"]) == ("Amarr", 1.5e9, 4, True), (hub, asked)
        assert page.input_value("#isk_budget") == "1500000000"
        assert "prices 10 min" in page.inner_text(".page-head"), page.inner_text(".page-head")
        assert page.inner_text("[data-pane=margin]") == "Margin trades 50 of 60"
        assert "2 that hardly trade" in page.text_content("#pane-standing .foot") and "too long" not in page.text_content("#pane-standing .foot")
        page.click("[data-pane=haul]")
        assert shown(".pane") == 1 and page.locator("#pane-haul b").count() == 0, "a player wrote that station's name"
        assert "Perimeter" in page.inner_text("#pane-haul tbody tr td:nth-child(2)") and page.inner_text("#pane-haul tbody tr td:nth-child(3)") == "Amarr"
        page.reload()
        assert page.locator("#pane-haul").is_visible(), "a new scan opens the page again, on the tab he was using"
        page.click("[data-pane=margin]")
        page.fill("#find-item", "trade 07")
        assert shown("#pane-margin tbody tr") == 1
        fits(["/station-trading"])
        page.goto(base + "/station-trading")
        page.select_option("#hub_name", "Rens")
        page.click("#scan-btn")
        page.wait_for_selector("#scan-progress.error")
        assert "the market is on fire" in page.inner_text("#scan-progress") and page.is_enabled("#scan-btn")
        print("   Station Trading: a scan is followed, left, come back to, and its failure said")

        # ---- Arbitrage -----------------------------------------------------------
        page.goto(base + "/arbitrage")
        assert page.input_value("#origin_hub") == "Amarr"
        picked = lambda: page.inner_text("#hubs-picked")[:-2]       # without its little arrow
        assert picked() == "every hub" and not page.is_checked("[name=both_ways]")
        page.click("#hubs-picked")
        assert page.locator(".hubs label:visible").count() == 6 and not page.is_visible("[name=target_hubs][value=Amarr]"), (
            "the hub he is at isn't one to go to")
        page.uncheck("[name=target_hubs][value=Rens]")
        assert picked() == "5 hubs"
        page.click("[data-tick-all='']")
        assert picked() == "every hub", "none picked is all of them, and says so"
        page.check("[name=target_hubs][value=Dodixie]")
        assert picked() == "Dodixie"
        page.select_option("#origin_hub", "Dodixie")
        assert picked() == "Amarr", "Amarr to Dodixie, turned round"
        page.select_option("#origin_hub", "Hek")
        assert picked() == "Amarr", "and that leaves nothing else ticked"
        page.select_option("#origin_hub", "Amarr")
        assert picked() == "Hek", "it changes places with the one before, whichever that was"
        page.select_option("#origin_hub", "Hek")
        page.check("[name=target_hubs][value=Jita]")
        assert picked() == "Jita and Amarr"
        page.click("[data-tick-all='1']")
        page.keyboard.press("Escape")
        page.select_option("#origin_hub", "Amarr")
        assert picked() == "every hub"
        page.check("[name=both_ways]")
        page.click("#scan-btn")
        page.wait_for_selector("#show-so-far:visible")
        assert "1 of 2 hubs done" in page.inner_text("#scan-progress")
        page.click("#show-so-far")
        page.wait_for_selector("#routes-table tbody tr")
        assert shown("#routes-table tbody tr") == 31 and page.is_disabled("#scan-btn")
        arbitrage_gate.set()
        page.wait_for_function("document.querySelectorAll('#routes-table tbody tr').length === 32")
        names = page.locator("#routes-table tbody tr td:first-child").all_inner_texts()
        assert names[0] == "Route 00" and names[-1] == "Route 50", ("best first, unknown sales last", names)
        assert page.inner_text("#routes-table tbody tr:first-child td:nth-child(8)") == "10", "two days for everyone is ten for his fifth"
        assert page.evaluate("Array.from(document.querySelectorAll('#routes-table .at button')).every(b => b.scrollWidth <= b.clientWidth + 1)"), (
            "Jita fits, so it isn't cut to J...")
        page.click("#route-way [data-way=back]")
        assert shown("#routes-table tbody tr") == 1 and "Home again" in page.inner_text("#routes-table tbody")
        page.click("#route-hub [data-hub=Dodixie]")
        assert shown("#routes-table tbody tr") == 0
        page.click("#route-way [data-way='']")
        assert shown("#routes-table tbody tr") == 1
        page.click("#route-hub [data-hub='']")
        page.click("#routes-table tbody tr:nth-child(2) td:first-child")
        strip = page.inner_text("#route-detail")
        assert "Route 01" in strip and "Jita IV - Moon 4 - Caldari Navy Assembly Plant" in strip and "999.00 ISK for each m" in strip, strip
        arbitrage_routes.market_browser.get_item_order_book_all_hubs = lambda t: {"hub_summary": [
            {"hub": "Jita", "best_sell": 5.01, "best_buy": 4.5}, {"hub": "Hek", "unavailable": True}]}
        page.click("#route-detail button:has-text('every hub')")
        page.wait_for_selector(".hub-prices")
        assert "Jita sells for 5.01, buys for 4.5" in page.inner_text(".hub-prices") and "Hek didn't answer" in page.inner_text(".hub-prices")
        fits(["/arbitrage"])
        page.goto(base + "/arbitrage")
        page.click("summary:has-text('Limits')")
        page.select_option("#liquidity_preset", "custom")
        assert page.is_visible("#min_order_count")
        page.keyboard.press("Escape")
        page.uncheck("[name=both_ways]")
        page.click("#scan-btn")
        page.wait_for_function("document.querySelector('#routes-table') && !document.querySelector('#route-way')")
        page.select_option("#origin_hub", "Hek")
        page.click("#scan-btn")
        page.wait_for_selector("#scan-progress.error")
        assert "no such luck" in page.inner_text("#scan-progress")
        page.reload()
        assert page.locator("#scan-progress.error").count() == 0, "said once, not on every visit"
        assert picked() == "every hub" and not page.is_checked("[name=both_ways]"), "as he left it"
        print("   Arbitrage: one list, best first; narrowed by hub and way; the rest of a row in the strip")

        # ---- Build Plan ----------------------------------------------------------
        first, second = build_plan.add_item(2000, 10), build_plan.add_item(2001, 20)
        page.goto(base + "/plan")
        page.click(f"#plan-lines [data-line='{second}']")
        assert shown(".line-detail") == 1 and page.is_visible(f"#line-{second}")
        page.fill(f"#line-{second} input[name=target_quantity]", "25")
        with page.expect_navigation():
            page.click(f"#line-{second} button:has-text('Save')")
        assert page.is_visible(f"#line-{second}") and page.input_value(f"#line-{second} input[name=target_quantity]") == "25"
        fits(["/plan"])
        page.goto(base + "/plan")
        page.fill("#product_display", "Widget")
        page.fill("#target_quantity", "7")
        with page.expect_navigation():
            page.click("#add-form .primary")
        assert page.locator("#plan-lines button.active").inner_text().startswith("Widget"), "it opens on what was just added"
        assert "0 of 7" in page.inner_text("#plan-lines button.active")
        delete = page.locator(".line-detail:visible button[value=delete]")
        delete.click()
        assert delete.inner_text() == "Really delete it?" and page.locator("#plan-lines button").count() == 3, "one click is not enough"
        with page.expect_navigation():
            delete.click()
        assert page.locator("#plan-lines button").count() == 2
        assert [i["target_quantity"] for i in build_plan.get_plan()] == [10, 25]
        print("   Build Plan: what is open stays open through Save, a new line opens itself, Delete asks")

        # ---- Settings and Characters -----------------------------------------------
        page.goto(base + "/settings")
        page.click("#sections [data-section=blueprints]")
        page.fill("#lp_isk_rate", "850")
        with page.expect_navigation():
            page.click("form[action='/settings/lp_rate'] button")
        assert page.is_visible("#section-blueprints") and shown(".section") == 1 and page.input_value("#lp_isk_rate") == "850"
        page.goto(base + "/characters")
        page.click("tr:has-text(\"D'Argent\") button:has-text('Remove')")
        assert page.inner_text("#ask h2") == "Remove D'Argent?"
        page.keyboard.press("Escape")
        assert not page.is_visible("#ask") and db.get_character(1002) is not None, "Escape is a no"
        page.click("tr:has-text(\"D'Argent\") button:has-text('Remove')")
        with page.expect_navigation():
            page.click("#ask .yes")
        assert db.get_character(1002) is None
        print("   Settings opens on the section you saved, and Remove asks first")

        # ---- The chart ----------------------------------------------------------------
        page.goto(base + "/trends?type_id=34&hub=Jita")
        points = page.evaluate("document.querySelectorAll('#price-chart path')[1].getAttribute('d').slice(1).split('L').map(p => +p.split(',')[0])")
        assert len(points) == 12
        week, day = points[1] - points[0], points[3] - points[2]
        assert abs(week / day - 7) < 0.05, ("a week with no trades has to look like a week", week, day)
        box = page.locator("#price-chart").bounding_box()
        page.mouse.move(box["x"] + points[1] + 1, box["y"] + 40)
        assert "100 sold in 3 orders" in page.inner_text("#chart-tip"), page.inner_text("#chart-tip")
        before = page.locator("#price-chart svg").get_attribute("viewBox")
        page.set_viewport_size({"width": 1100, "height": 700})
        page.wait_for_function(f"document.querySelector('#price-chart svg').getAttribute('viewBox') !== '{before}'")
        print("   Trends: drawn on dates, at the size there is, and again when that changes")

        assert not errors, errors
        browser.close()
    server.shutdown()

print("\nALL CASES PASSED")
