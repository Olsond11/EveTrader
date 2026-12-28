"""
Marking the row you just opened in game.

The maintainer, 2026-12-17: "When using the open in eve link. I want it to
highlight that row so it is easier to keep track of where I left off."

Working down a long My Orders table -- open an order in game, switch to
EVE, come back -- the thing you lose is your place. The page gives no
clue which row you had reached.

DELIBERATELY NOT REMEMBERED. Offered a version stored in the browser that
survives reloads, he said no: "I want it to act like I just clicked that
row to highlight it. It doesn't need to stay there past clicking the next
row or a refresh." So this is a selection and nothing more -- one row at
a time, cleared by the next click, gone on reload. No storage, nothing to
expire, nothing to clear, and no settings for it.

DRIVEN IN A REAL BROWSER, because every claim here is about JavaScript
running and CSS applying. The rendered HTML is identical whether the
handler fires or is dead on arrival, and a class name that no stylesheet
matches looks exactly like a working one from the DOM's point of view --
which is why case 4 reads the computed colour rather than the class.

These tables are NOT sortable -- they never opted into _sortable.html,
unlike most tables on the app -- so there is no "does the mark survive a
sort" case here. An earlier draft had one and it asserted nothing: with
no sort to perform, it compared a list to itself and passed.

The ESI call behind the button always fails here (no server, no token).
That is left alone rather than stubbed out: the mark is applied BEFORE
the request, and "did it survive the failure" is worth asserting, since
ESI being down is exactly when remembering your place matters.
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

SINQ = 10000032
DODIXIE = 60011866
BOTANE = 1044961079041
TRIT, PYER, MEX = 34, 35, 36

conn = db.get_connection()
for type_id, name in ((TRIT, "Tritanium"), (PYER, "Pyerite"), (MEX, "Mexallon")):
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Dodixie IX - Moon 20', 30002659, 0)", (DODIXIE,))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Botane - Cheapest Market', 30002659, 1)", (BOTANE,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (1001, 'Pilot Alpha', 1, 1, ?)", (time.time(),))
# Two sells and one buy: enough to prove the mark moves WITHIN a table and
# BETWEEN the two, which are different code paths in the DOM query.
conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, location_id, "
             "region_id, volume_remain, issued, duration) "
             "VALUES (9001, ?, 0, 500.0, ?, ?, 10, '2026-12-01T00:00:00Z', 90)",
             (TRIT, DODIXIE, SINQ))
conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, location_id, "
             "region_id, volume_remain, issued, duration) "
             "VALUES (9002, ?, 0, 700.0, ?, ?, 10, '2026-12-01T00:00:00Z', 90)",
             (PYER, DODIXIE, SINQ))
conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, location_id, "
             "region_id, volume_remain, issued, duration) "
             "VALUES (9003, ?, 1, 100.0, ?, ?, 10, '2026-12-01T00:00:00Z', 90)",
             (MEX, BOTANE, SINQ))
conn.commit()
conn.close()

import market_universe
market_universe.ensure_station_names_cached = lambda ids: None
market_universe.ensure_location_security_cached = lambda ids: None
market_universe.get_location_security = lambda loc: (0.9, "high")
market_universe.get_station_name = lambda loc: {
    DODIXIE: "Dodixie IX - Moon 20", BOTANE: "Botane - Cheapest Market"}.get(loc, str(loc))

import undercut_check as uc
uc.get_order_book_for_check = lambda region_id, type_id: []

import station_trading as st
st.peek_full_hub_caches = lambda: None
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0,
                                   "ttl_seconds": 300}

import app as flaskapp                  # before app_routes: they import `app`
import app_routes.settings_and_orders   # noqa: F401
import app_routes.character_data as cd
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
cd.top_up_sales_figures = lambda: None      # asks EVE, in the background
cd.get_or_refresh_character_data = lambda *a, **k: None
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()

html = client.get("/orders").get_data(as_text=True)
out_dir = tempfile.mkdtemp()
page_path = f"{out_dir}/orders.html"
with open(page_path, "w", encoding="utf-8") as handle:
    handle.write(html)

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"   OK  {label}")
    else:
        print(f"   FAIL {label}")
        if detail:
            print(f"        {detail}")
        failures.append(label)


assert "Open in EVE" in html, "the fixture rendered no Open in EVE buttons"
assert "wireRowStrip(" in html, "the page carries no row-marking code at all"

from playwright.sync_api import sync_playwright

MARKED = "tr.just-opened"


def marked_items(page):
    """The first cell of every marked row -- the item name."""
    return page.eval_on_selector_all(
        MARKED, "els => els.map(e => e.querySelector('.item-name').textContent.trim())")


def row_items(page, table_index):
    """
    The item column of one table, by document order.

    Indexed in JS rather than with :nth-of-type, which counts among
    SIBLINGS -- the two tables sit in separate wrappers, so
    `table:nth-of-type(1)` matched the first table in each of them and
    returned all three orders as though they were one table. That made
    case 6's "did the sort reorder anything" check compare a list to
    itself.
    """
    return page.evaluate(
        """(index) => Array.from(
               document.querySelectorAll('table')[index]
                       .querySelectorAll('tbody tr .item-name')
           ).map(e => e.textContent.trim())""",
        table_index)


with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": 1500, "height": 1200})
    # The call always fails here: there is no server behind file://. It is
    # said on the page since 2026-12-23. A dialog box stops everything until
    # it is answered, so one appearing again is a failure.
    dialogs = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    page.goto(f"file://{page_path}")
    page.wait_for_timeout(200)

    buttons = page.query_selector_all("button:text('Open in EVE')")
    print(f"   {len(buttons)} Open in EVE buttons, {len(marked_items(page))} marked to start")

    def open_button_for(item):
        """
        The Open in EVE button on the row for one item, BY CONTENT.

        Not by index. The first version of this clicked buttons[1] and
        asserted the second row got marked, which failed inside the full
        suite and passed alone -- get_order_statuses was collecting its
        lookups in COMPLETION order, so the two sell rows came back in
        either sequence. That is fixed now (undercut_check collects in
        submission order and the query has an explicit ORDER BY), but a
        test of row marking should not be the thing that depends on row
        ORDER, or it will fail again for a reason that has nothing to do
        with what it checks.
        """
        for button in page.query_selector_all("button:text('Open in EVE')"):
            row = button.evaluate_handle("el => el.closest('tr')")
            first_cell = row.as_element().query_selector(".item-name")
            if first_cell and first_cell.inner_text().strip() == item:
                return button
        raise AssertionError(f"no Open in EVE button on a row for {item!r}")

    print("=" * 72)
    print("1. Nothing is marked until you click")
    print("=" * 72)
    check("the page opens with no row marked", marked_items(page) == [],
          f"got {marked_items(page)}")
    check("there is a button on every order", len(buttons) == 3,
          f"got {len(buttons)} for 3 orders")

    print("=" * 72)
    print("2. Clicking marks that row, and only that row")
    print("=" * 72)
    open_button_for("Pyerite").click()
    page.wait_for_timeout(150)
    check("exactly one row is marked", len(marked_items(page)) == 1,
          f"got {marked_items(page)}")
    check("and it is the row whose button was clicked",
          marked_items(page) == ["Pyerite"], f"got {marked_items(page)}")

    print("=" * 72)
    print("3. The next click MOVES the mark -- within a table and across both")
    print("=" * 72)
    open_button_for("Tritanium").click()
    page.wait_for_timeout(150)
    check("clicking another row in the same table moves it",
          marked_items(page) == ["Tritanium"], f"got {marked_items(page)}")

    # A buy order. Two marks would not mean "where I left off" any more.
    open_button_for("Mexallon").click()
    page.wait_for_timeout(150)
    check("opening a BUY order clears the mark on the sell order",
          marked_items(page) == ["Mexallon"], f"got {marked_items(page)}")

    print("=" * 72)
    print("4. It is visible to a PERSON, in both themes")
    print("=" * 72)
    # THE FIRST VERSION OF THIS CASE ASKED THE WRONG QUESTION. It compared
    # the two background colours for inequality, which a one-bit
    # difference satisfies -- and it ran in light mode only. The maintainer, on the
    # shipped result: "I don't see the highlight feature for my orders."
    # The tint was --panel-alt, which against this page's panel is a
    # luminance difference of 0.008 in the dark theme and 0.115 in the
    # light one. Distinguishable to a computer; invisible to him.
    #
    # So: composite the (semi-transparent) highlight over the row
    # underneath it and compare LUMINANCE, with a stated threshold, in
    # BOTH colour schemes.
    def luminance_delta(scheme):
        page.emulate_media(color_scheme=scheme)
        page.wait_for_timeout(80)
        return page.evaluate(
            """() => {
                const parse = (s) => {
                    const n = s.match(/[\d.]+/g);
                    if (!n) { return null; }
                    // Chrome reports a color-mix() result as
                    // "color(srgb 0.33 0.82 1 / 0.2)" -- channels 0-1, not
                    // 0-255. Reading those as 0-255 makes every mixed
                    // colour near-black, which is how this helper first
                    // reported a bright cyan tint as a 0.003 delta. The
                    // number came from my arithmetic, not the page.
                    const scale = s.startsWith('color(') ? 255 : 1;
                    return [+n[0] * scale, +n[1] * scale, +n[2] * scale,
                            n.length > 3 ? +n[3] : 1];
                };
                const lum = ([r, g, b]) => {
                    const f = (c) => {
                        c /= 255;
                        return c <= 0.03928 ? c / 12.92
                                            : Math.pow((c + 0.055) / 1.055, 2.4);
                    };
                    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
                };
                const over = (fg, bg) => [0, 1, 2].map(
                    (i) => fg[3] * fg[i] + (1 - fg[3]) * bg[i]);
                // The panel the rows sit on: what a semi-transparent
                // highlight actually composites against.
                const panel = parse(getComputedStyle(
                    document.querySelector('.box')).backgroundColor);
                const marked = parse(getComputedStyle(
                    document.querySelector('tr.just-opened td')).backgroundColor);
                const plain = parse(getComputedStyle(document.querySelector(
                    'tbody tr:not(.just-opened) td')).backgroundColor);
                return {
                    delta: Math.abs(lum(over(marked, panel)) - lum(over(plain, panel))),
                    marked: getComputedStyle(
                        document.querySelector('tr.just-opened td')).backgroundColor,
                };
            }""")

    # 0.02 is the floor, chosen from the measurement that caused this: the
    # old tint was 0.008 in dark and read as nothing at all.
    MIN_DELTA = 0.02
    for scheme in ("light", "dark"):
        result = luminance_delta(scheme)
        check(f"the marked row stands out in {scheme} mode",
              result["delta"] >= MIN_DELTA,
              f"luminance delta {result['delta']:.4f} (floor {MIN_DELTA}) with "
              f"background {result['marked']} -- 'a different colour' is not the "
              "same as 'a person can see it'")
        print(f"      {scheme}: delta {result['delta']:.4f}  ({result['marked']})")
    page.emulate_media(color_scheme="light")

    bar = page.eval_on_selector(
        f"{MARKED} td:first-child", "el => getComputedStyle(el).boxShadow")
    check("and it carries the accent bar",
          bar and bar != "none", f"got {bar!r}")

    print("=" * 72)
    print("5. It survives the ESI call failing, because that is when it matters")
    print("=" * 72)
    page.wait_for_timeout(1800)      # past postRemoteAction's 1.5s reset
    check("the mark is still there after the request failed",
          marked_items(page) == ["Mexallon"],
          f"got {marked_items(page)} -- it is applied before the request on "
          "purpose: a failed open is still where you got to")
    check("and the failure really did happen, so this case means something",
          page.is_visible("#said") and "didn't answer" in page.inner_text("#said"),
          "without a failure this asserts nothing")
    check("and it is said without stopping him", dialogs == [], f"dialogs: {dialogs!r}")

    print("=" * 72)
    print("6. A reload clears it, because that is what was asked for")
    print("=" * 72)
    # The requirement, in his words: "It doesn't need to stay there past
    # clicking the next row or a refresh." So this pins the ABSENCE of
    # storage. If someone later reaches for localStorage unasked, this
    # case fails and makes them say why -- which is the point, since
    # remembered marks need an expiry and a way to clear them, and none of
    # that was wanted.
    page.reload()
    page.wait_for_timeout(200)
    check("nothing is marked after a reload",
          marked_items(page) == [],
          f"got {marked_items(page)} -- a mark that survives a reload is a "
          "different feature, with an expiry and a clear button to design")

    print("=" * 72)
    print("7. Clicking a row marks it too, and shows the rest of that order")
    print("=" * 72)
    # One mark, whichever way it got there (2026-12-22): the strip under
    # the list describes the marked row, so the two cannot disagree.
    page.click("#orders-table .item-name:text('Pyerite')")
    check("clicking the row marks it", marked_items(page) == ["Pyerite"],
          f"got {marked_items(page)}")
    check("and the strip describes that order",
          "Pyerite" in page.inner_text("#order-detail"), page.inner_text("#order-detail"))
    open_button_for("Tritanium").click()
    page.wait_for_timeout(150)
    station = page.query_selector("#order-detail button.station-link")
    if station is None:
        check("a station link is present to click", False, "none rendered")
    else:
        station.click()
        page.wait_for_timeout(150)
        check("setting a waypoint leaves the mark where it was",
              marked_items(page) == ["Tritanium"],
              f"got {marked_items(page)}")

    print("=" * 72)
    print("8. Every column can be seen without scrolling sideways")
    print("=" * 72)
    # 2026-12-23: with one hub compared, that hub's prices sat behind the
    # Open in EVE button. The widest figures from a real list of 50 orders.
    page.evaluate("""() => {
        const table = document.getElementById('orders-table');
        const wide = ['', 'Dodixie', '10,000', '132,200,000', '132,000,000', '', '2,736,896',
                      '70,702.39%', '365d', '10,240,000'];
        for (const row of [table.tHead.rows[0], ...table.tBodies[0].rows]) {
            const hub = document.createElement(row.parentElement.tagName === 'THEAD' ? 'th' : 'td');
            hub.textContent = 'Dodixie';
            row.insertBefore(hub, row.lastElementChild);
            if (hub.tagName === 'TD') {
                row.querySelector('.item-name').textContent = 'Astro-Inertial Compact Missile Guidance Computer';
                wide.forEach((text, i) => { if (text) { row.cells[i].lastChild.textContent = text; } });
            }
        }
    }""")
    for width in (1100, 1280, 1366, 1440, 1536, 1920):
        page.set_viewport_size({"width": width, "height": 800})
        over = page.evaluate("""() => { const box = document.querySelector('#orders-table').closest('.scroller');
                                        return box.scrollWidth - box.clientWidth; }""")
        check(f"it fits a window {width} wide", over <= 0, f"{over}px too wide")

    browser.close()

print()
if failures:
    print(f"{len(failures)} CASE(S) FAILED: {failures}")
    sys.exit(1)
print("ALL CASES PASSED")
