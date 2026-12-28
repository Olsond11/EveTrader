"""
Production, redesigned to match the Overview and My Orders (2026-12-23), and
the left menu spread down the window.

The maintainer picked Production as the next page to redesign, and said of the menu: "it
is all at the top of the screen instead of spread out more".

What can go wrong here is quiet: a tab that forgets the hub, a blueprint
picked in the list losing to the one already chosen, a list that comes back
with nothing ticked, an address that is remembered along with "do the
expensive thing". Each of those still renders a perfectly good page.
"""
import json
import re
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
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (now,))
# Forty things to build, so the list is longer than the window; every tenth
# makes a hundred at a time. One can be invented from. Two are copies.
for n in range(40):
    blueprint, product = 1000 + n, 2000 + n
    long = " Auto-Targeting Compact Experimental Hybrid Discharge Elutriation Rig" if n == 39 else ""
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (blueprint, f"Thing {n:02} Blueprint"))
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (product, f"Thing {n:02}{long}"))
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) "
                 "VALUES (?, 1, 34, ?)", (blueprint, 10 + n))
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, "
                 "probability) VALUES (?, 1, ?, ?, NULL)", (blueprint, product, 100 if n % 10 == 0 else 1))
for type_id, name in ((34, "Tritanium"), (3000, "Thing Five II Blueprint"), (3001, "Thing Five II"),
                      (20410, "Datacore - Things"), (3300, "Things"), (3301, "More Things"), (3302, "Encryption")):
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) "
             "VALUES (1005, 8, 20410, 2)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, "
             "probability) VALUES (1005, 8, 3000, 10, 0.34)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) "
             "VALUES (3000, 1, 34, 50)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, "
             "probability) VALUES (3000, 1, 3001, 1, NULL)")
for location, name, system in ((JITA, "Jita IV - Moon 4 - Caldari Navy Assembly Plant", 30000142),
                               (AMARR, "Amarr VIII (Oris) - Emperor Family Academy", 30002187)):
    conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, ?, 0)",
                 (location, name, system))
    for activity in ("manufacturing", "invention", "researching_material_efficiency", "researching_time_efficiency"):
        conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) "
                     "VALUES (?, ?, 0.05, ?)", (system, activity, now))
for n in range(40):
    conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, "
                 "material_efficiency, time_efficiency, runs) VALUES (?, 1001, ?, ?, ?, 0, 0, ?)",
                 (9000 + n, 1000 + n, AMARR if n == 0 else JITA, -2 if n in (1, 2) else -1, 5 if n in (1, 2) else -1))
conn.commit()
conn.close()

import industry_calculator as ic
prices = tempfile.NamedTemporaryFile(suffix=".json", delete=False, mode="w")
json.dump({"built_at": now, "adjusted_price_by_type_id": {"34": 5.0, "20410": 1000.0}}, prices)
prices.close()
ic.MARKET_PRICES_CACHE_PATH = prices.name


def sells(price):
    return {"liquid": True, "buy": [],
            "sell": [{"price": price, "location_id": JITA, "volume_remain": 9999999}]}


import station_trading as st
book = {2000 + n: sells(300.0 + 10 * n) for n in range(40)}
book.update({34: sells(5.0), 20410: sells(1000.0), 3001: sells(99000.0)})


def loaded(minutes_ago, orders=book):
    """As if the market was loaded that long ago; None is never."""
    st._STATION_HUB_CACHE["data"] = None if minutes_ago is None else {"Jita": orders, "Amarr": orders}
    st._STATION_HUB_CACHE["expires_at"] = 0.0 if minutes_ago is None else (
        time.time() - minutes_ago * 60 + st._STATION_CACHE_TTL_SECONDS)


loaded(0)
import market_universe
market_universe.build_all_hub_caches = lambda **k: {"Jita": book, "Amarr": book}

# A single job asks for its item's own orders rather than the whole market's.
import market_browser
market_browser.fetch_region_order_book = lambda region, type_id: [
    dict(order, is_buy_order=False, type_id=type_id, order_id=type_id, min_volume=1) for order in book[type_id]["sell"]]

import app as flaskapp
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
flaskapp.get_order_statuses = lambda *a, **k: []
from app_routes import production_routes

client = flaskapp.app.test_client()
TABS = ("opportunities", "potential_inventions", "buildable", "manufacturing", "me", "te", "invention",
        "material_buying", "lp_store")


def get(address, **kw):
    response = client.get(address, **kw)
    assert response.status_code == 200, (address, response.status_code)
    return response.get_data(as_text=True)


print("=" * 72)
print("1. The menu's link goes back to the page as it was left")
print("=" * 72)

first = client.get("/production")
assert first.status_code == 302 and first.location == "/production?activity=opportunities", first.location
get("/production?activity=manufacturing&hub=Amarr&runs=7&blueprint_item_id=9005")
back = client.get("/production")
for part in ("activity=manufacturing", "hub=Amarr", "runs=7", "blueprint_item_id=9005"):
    assert part in back.location, (part, back.location)
get("/production?activity=lp_store&hub=Jita&rank=1&lp_runs_error=1")
back = client.get("/production").location
assert "activity=lp_store" in back and "rank" not in back and "error" not in back, (
    "ranking a store is work asked for once, and an error is said once", back)
get("/production?activity=opportunities")
print("   the tab, hub, runs and blueprint; not the ranking, not the error")

print("=" * 72)
print("2. Moving between tabs keeps the hub, and the blueprint where it fits")
print("=" * 72)


def link(page, tab):
    at = page.index(f'href="/production?activity={tab}&amp;')
    return page[at:page.index('"', at + 6)]


page = get("/production?activity=manufacturing&hub=Amarr&blueprint_item_id=9005")
for tab in TABS:
    assert "hub=Amarr" in link(page, tab), (tab, link(page, tab))
assert "blueprint_item_id=9005" in link(page, "me") and "blueprint_item_id=9005" in link(page, "te")
assert "blueprint_item_id" not in link(page, "invention"), "nobody knows yet if it can be invented from"
assert "blueprint_item_id" not in link(page, "opportunities")
copy = get("/production?activity=manufacturing&hub=Jita&blueprint_item_id=9001")
assert "blueprint_item_id" not in link(copy, "me"), "only an original can be researched"
print("   an original to both kinds of research, a copy to neither")

print("=" * 72)
print("3. How many rows are shown")
print("=" * 72)
everything = list(range(60))
assert production_routes._first(everything, "all") == (everything, "all")
assert production_routes._first(everything, "25") == (everything[:25], "25")
assert production_routes._first(everything, "0") == (everything[:1], "0")
assert production_routes._first(everything, "lots") == (everything, "all"), "a typed address gets the default"
page = get("/production?activity=opportunities&hub=Jita")
assert page.count('name="item_id"') == 40, page.count('name="item_id"')
page = get("/production?activity=opportunities&hub=Jita&opp_limit=10")
assert page.count('name="item_id"') == 10 and "<small>10 of 40</small>" in page, (
    "a short list has to say there is more")
print("   all of them unless asked, and '10 of 40' when it is cut")

print("=" * 72)
print("4. Buildable now opens on the station with the blueprints")
print("=" * 72)
page = get("/production?activity=buildable")
assert f'<option value="{JITA}" selected>' in page, "Amarr is first by name and has one blueprint"
assert f'<option value="{AMARR}" selected>' in get(f"/production?activity=buildable&buildable_location_id={AMARR}")
print("   not the first one by name; the one asked for when one is")

print("=" * 72)
print("5. No prices yet")
print("=" * 72)
loaded(None)
for tab in ("opportunities", "potential_inventions", "material_buying"):
    page = get(f"/production?activity={tab}&hub=Jita")
    assert "Market prices haven't been loaded yet." in page and page.count('id="warm-cache-btn"') == 1, tab
    assert "warm it" not in page.lower() and "isn't warm" not in page, ("said in the app's own words", tab)
print("   one button to load them")

print("=" * 72)
print("5b. Prices up to an hour old are kept for ranking, and say so")
print("=" * 72)
# The maintainer, 2026-12-23, said yes to this: they used to go after five minutes, in
# the middle of picking blueprints.
old = {**book, 34: sells(7.0), 2005: sells(777.0)}
loaded(20, old)
assert st.peek_full_hub_caches() is None, "the undercut checks and the lists keep the five minutes"
assert st.peek_recent_hub_caches()["Jita"] is old
for tab in ("opportunities", "potential_inventions", "material_buying"):
    page = get(f"/production?activity={tab}&hub=Jita")
    assert "Load market prices" not in page, tab
    age = int(re.search(r'id="prices-age" data-seconds="(\d+)"', page).group(1))
    assert 1200 <= age < 1260, ("twenty minutes, and not stuck at the five they last", tab, age)
page = get("/production?activity=opportunities&hub=Jita")
assert page.count('name="item_id"') == 40 and ">777.00<" in page
# The list is bought from, so it asks for its materials' prices again.
listed = client.post("/production/shopping_list", data={"hub": "Jita", "item_id": "9005", "runs_9005": "1"})
line = json.loads(re.search(r'id="shopping-list-items-main">(.*?)</script>', listed.get_data(as_text=True), re.S).group(1))
assert [m["market_unit_cost"] for m in line] == [5.0], ("priced from what the page had, not from the market", line)
loaded(61, old)
assert st.peek_recent_hub_caches() is None
page = get("/production?activity=opportunities&hub=Jita")
assert "over an hour old" in page and "Load market prices" in page and "haven't been loaded" not in page
loaded(None)
assert st.get_hub_cache_status()["age_seconds"] is None, "nothing there is not the same as just now"
loaded(0)
print("   20 minutes: ranked, with their age; a shopping list still looks its prices up; 61: asked for again")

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
    server = make_server("127.0.0.1", 0, flaskapp.app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    with sync_playwright() as p:
        browser = p.chromium.launch()
        errors = []
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.on("pageerror", lambda e: errors.append(str(e)))

        def spill():
            return page.evaluate("[document.documentElement.scrollWidth - innerWidth,"
                                 " document.documentElement.scrollHeight - innerHeight]")

        for size in ((1440, 900), (1280, 720)):
            page.set_viewport_size({"width": size[0], "height": size[1]})
            for tab in TABS:
                page.goto(f"{base}/production?activity={tab}&hub=Jita")
                assert spill() == [0, 0], ("the page itself must not scroll", size, tab, spill())
                assert page.locator("#production-tabs [aria-current]").count() == 1, tab
            page.goto(f"{base}/production?activity=opportunities&hub=Jita")
            wide = page.locator("#view-table .scroller").evaluate("e => e.scrollWidth - e.clientWidth")
            assert wide == 0, ("the margins are off the side again", size, wide)
            first_row = page.locator("#view-table tbody tr:not(.band)").first.bounding_box()
            assert first_row["y"] < 260, ("results start halfway down the window again", first_row)
        print("   all nine tabs fit at 1440x900 and 1280x720, results near the top")

        page.set_viewport_size({"width": 1440, "height": 900})
        page.goto(f"{base}/production?activity=opportunities&hub=Jita")
        make = page.locator(".actions .primary")
        assert make.is_disabled(), "with nothing ticked there is no list to make"
        page.check("input[name=item_id][value='9010']")
        page.fill("#view-table input[name=runs_9010]", "3")
        page.check("input[name=item_id][value='9004']")
        assert page.inner_text("#picked-count") == "2 ticked"
        cost = page.locator("tr:has(input[value='9010']) .cell-build-cost").inner_text()
        make.click()
        page.wait_for_selector("#view-list")
        assert spill() == [0, 0]
        assert page.locator("#list-materials").is_visible() and not page.locator("#view-table").is_visible(), (
            "the list takes the table's place")
        # 3 runs x 20 and 1 x 14.
        assert page.locator("#list-materials tbody tr").first.locator("td").nth(1).inner_text() == "74"
        page.click("[data-part=list-cheapest]")
        assert page.locator("#list-cheapest").is_visible() and not page.locator("#list-materials").is_visible()
        page.click("#view-list [data-view=view-table]")
        assert page.is_checked("#view-table input[value='9010']") and page.is_checked("#view-table input[value='9004']")
        assert page.input_value("#view-table input[name=runs_9010]") == "3"
        assert page.locator("tr:has(input[value='9010']) .cell-build-cost").inner_text() == cost, (
            "back with 3 runs in the box and the figures of one")
        assert page.locator("#view-table input[name=item_id]:checked").count() == 2
        page.click("#view-table [data-view=view-list]")
        assert page.locator("#view-list").is_visible()
        print("   tick, make the list, look through it, and go back to the same ticks and runs")

        # Getting new prices, or ranking another way, in the middle of picking.
        loaded(20)
        page.goto(f"{base}/production?activity=opportunities&hub=Jita")
        assert page.inner_text("#warm-cache-message") == "Jita prices, 20 min old"
        page.check("#view-table input[value='9010']")
        page.fill("#view-table input[name=runs_9010]", "3")
        page.click("#warm-cache-btn")
        page.wait_for_function("(document.getElementById('warm-cache-message') || {}).textContent === 'Jita prices, just loaded'")
        for step in ("new prices", "another order"):
            assert page.locator("#view-table input[name=item_id]:checked").count() == 1, step
            assert page.is_checked("#view-table input[value='9010']"), step
            assert page.input_value("#view-table input[name=runs_9010]") == "3", step
            assert page.locator("tr:has(input[value='9010']) .cell-build-cost").inner_text() == cost, step
            assert page.inner_text("#picked-count") == "1 ticked" and make.is_enabled(), step
            if step == "new prices":
                with page.expect_navigation():
                    page.select_option("#opp_sort", "net_margin")
        page.goto(f"{base}/production?activity=opportunities&hub=Jita")
        assert page.inner_text("#picked-count") == "Tick the ones to build", (
            "kept for the one step; coming back later must not find ticks nobody made")
        print("   new prices or another order keeps what is ticked, and only that once")

        page.goto(f"{base}/production?activity=opportunities&hub=Jita")
        page.fill("#find-item", "thing 07")
        shown = page.locator("#view-table tbody tr:not(.band):visible")
        assert shown.count() == 1 and "Thing 07" in shown.inner_text()
        page.press("#find-item", "Enter")
        assert page.locator("#view-list").count() == 0 and "shopping_list" not in page.url, "Enter in the search box"
        page.fill("#find-item", "nothing like it")
        assert page.locator("#view-table tbody tr:visible").count() == 0, "headings over nothing"
        page.fill("#find-item", "")
        assert page.locator("#view-table tbody tr:not(.band):visible").count() == 40
        print("   finding one by name, and a group's heading goes with its rows")

        page.click(".options summary")
        assert page.locator("#exclude-abyssal-form").is_visible()
        page.click(".page-head h1")
        assert not page.locator("#exclude-abyssal-form").is_visible(), "clicking elsewhere puts the options away"
        page.click(".options summary")
        page.keyboard.press("Escape")
        assert not page.locator("#exclude-abyssal-form").is_visible(), "and so does Escape"

        page.goto(f"{base}/production?activity=manufacturing&hub=Jita&runs=4")
        page.fill("#find-item", "thing 07")
        page.click("#blueprints button:visible")
        page.wait_for_url("**blueprint_item_id=9007**")
        assert "Thing 07" in page.inner_text(".job h2") and "4 runs" in page.inner_text(".job h2"), (
            page.inner_text(".job h2"))
        page.click("#blueprints button[value='9012']")
        page.wait_for_url("**blueprint_item_id=9012**")
        assert "Thing 12" in page.inner_text(".job h2"), ("the one already chosen won", page.inner_text(".job h2"))
        page.fill("#runs", "6")
        page.press("#runs", "Enter")
        page.wait_for_url("**runs=6**")
        assert "Thing 12" in page.inner_text(".job h2") and "6 runs" in page.inner_text(".job h2"), (
            "Enter must work out the chosen blueprint, not press the first one in the list",
            page.inner_text(".job h2"))
        print("   picking a blueprint from the list, changing it, and Enter in the runs box")

        figures = lambda: page.eval_on_selector_all("#job-result .stat", "all => all.map((one) => one.innerText)")
        estimated = figures()
        page.evaluate("window.stillHere = true; document.getElementById('blueprints').scrollTop = 200")
        page.fill("#actual_install_cost", "777777")
        page.press("#actual_install_cost", "Tab")
        page.wait_for_url("**actual_install_cost=777777**")
        assert any("yours" in one and "777,777" in one for one in figures()) and figures() != estimated, figures()
        assert "6 runs" in page.inner_text("#job-result h2") and page.evaluate("document.querySelector('.job [style]') === null || "
                                                                               "document.getElementById('job-result').style.opacity === ''")
        page.click("#job-result .info-dot")
        assert page.locator("#job-result .info-panel").is_visible(), "and the (i) that came with it opens"
        assert "777,777" in page.locator("#job-result .info-panel").inner_text()
        page.keyboard.press("Escape")
        # One answer overtaken by the next.
        slow = []
        page.route("**actual_install_cost=1111**", lambda route: slow.append(route))
        page.fill("#actual_install_cost", "1111"), page.press("#actual_install_cost", "Tab")
        page.fill("#actual_install_cost", "2222"), page.press("#actual_install_cost", "Enter")
        page.wait_for_url("**actual_install_cost=2222**")
        slow[0].continue_()
        page.wait_for_timeout(700)
        assert any("2,222" in one for one in figures()) and not any("1,111" in one for one in figures()), figures()
        page.fill("#actual_install_cost", ""), page.press("#actual_install_cost", "Tab")
        page.wait_for_url("**actual_install_cost=&**")
        assert figures() == estimated and page.evaluate("window.stillHere && document.getElementById('blueprints').scrollTop") == 200, (
            "all of it on the one page, with the list where he left it", figures(), estimated)
        page.fill("#runs", "-3"), page.press("#runs", "Tab")
        page.wait_for_timeout(300)
        assert figures() == estimated and "runs=-3" not in page.url
        page.fill("#runs", "6")
        page.route("**actual_install_cost=3333**", lambda route: route.fulfill(body="<p>Something went wrong</p>", content_type="text/html"))
        page.fill("#actual_install_cost", "3333"), page.press("#actual_install_cost", "Tab")
        page.wait_for_function("document.body.innerText.includes('Something went wrong')")
        print("   what is typed above works the job out again in place, and when that fails the whole page says why")

        page.goto(f"{base}/production?activity=potential_inventions&hub=Jita")
        row = page.locator("tr[data-pi-row]")
        before = {cell: row.locator(f"[data-pi={cell}]").inner_text()
                  for cell in ("invention_cost", "total_build_cost", "net_margin", "net_margin_pct")}
        gross = row.locator("td:has([data-pi=net_margin])").get_attribute("title")
        row.locator("input[name=source_item_id]").check()
        row.locator("input[name^=install_cost_]").fill("900000")
        with page.expect_response("**/recost"):
            row.locator("input[name^=install_cost_]").press("Tab")
        page.wait_for_function("document.querySelector('[data-pi=override_tag]').textContent.includes('yours')")
        for cell, was in before.items():
            assert row.locator(f"[data-pi={cell}]").inner_text() != was, (cell, was)
        assert row.locator("td:has([data-pi=net_margin])").get_attribute("title") != gross, "before fees, too"
        assert "bad" in row.locator("[data-pi=net_margin]").get_attribute("class"), "900,000 on a 99,000 item"
        assert row.locator("input[name=source_item_id]").is_checked(), "and what was ticked still is"
        print("   an install cost typed on Potential inventions works that row out again in place")
        assert not errors, errors

        print("=" * 72)
        print("7. The menu is spread down the window")
        print("=" * 72)
        for height in (560, 700, 900, 1300):
            page.set_viewport_size({"width": 1440, "height": height})
            page.goto(f"{base}/production?activity=buildable")
            links = [page.locator(".nav a").nth(i).bounding_box() for i in range(page.locator(".nav a").count())]
            foot = page.locator(".side-foot").bounding_box()
            groups = [page.locator(".side-group").nth(i).bounding_box() for i in range(3)]
            assert foot["y"] + foot["height"] <= height, ("cut off at the bottom", height)
            assert foot["y"] - (links[-1]["y"] + links[-1]["height"]) < 30, ("bunched up at the top", height)
            assert min(b["height"] for b in links) >= 31, (height, links)
            if height >= 900:
                assert min(b["height"] for b in links) >= 48 and min(g["height"] for g in groups) > 60, (
                    "bigger links, and more room between the groups", height, links[0], groups[0])
        page.set_viewport_size({"width": 700, "height": 900})
        across = page.locator(".side").bounding_box()
        assert across["height"] < 260, ("across the top of a narrow window it stays small", across)
        settings, characters = (page.locator(".nav a", has_text=t).bounding_box() for t in ("Settings", "Characters"))
        assert settings["height"] < 36 and settings["width"] < characters["width"] < 120, (
            "each as wide as its own name, not stretched", settings, characters)
        print("   top to bottom at any height, and still small across the top of a narrow window")
        assert not errors, errors
        browser.close()
    server.shutdown()

print()
print("ALL CASES PASSED")
