"""
The LP Store tab's columns sort when their headers are clicked.

The maintainer, 2026-11-29: "Can you make the columns sortable when they are
clicked on".

THE SORTING LOGIC IS NOT NEW, and that is the point of this test. It was
extracted out of templates/report.html into templates/_sortable.html and
is now included by both pages. The alternative was a third copy in
production.html -- this app already carried two, and the bug recorded in
that script's own comment (sorting silently did nothing because the
browser's implicit <tbody> was overlooked) is exactly what a third copy
invites.

So two things need proving. That the shared partial still works where it
came from is covered by test_holdings_sortable.py, which is left
untouched on purpose. What is asserted here is that it works on its new
page -- in a real browser, because "the attribute is in the HTML" says
nothing about whether a click reorders anything.
"""
import tempfile
import threading
import time

import test_support
test_support.install_stubs()
test_support.block_item_names()
test_support.block_market_prices({100: 1_000_000.0, 300: 40_000_000.0, 400: 5.0})

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA = 60003760
SYS = 30000142
CORP = 1000120
# Three buildable blueprints, so a sort has something to reorder. The
# values are chosen so that ISK/LP and LP cost disagree about the
# ordering -- if they agreed, a sort on either column would look correct
# while actually keying on the other.
BP_A, BP_B, BP_C = 100, 110, 120
PROD_A, PROD_B, PROD_C = 300, 310, 320
MATERIAL = 400

conn = db.get_connection()
for tid, name in [(BP_A, "Alpha Blueprint"), (BP_B, "Beta Blueprint"),
                  (BP_C, "Gamma Blueprint"),
                  (PROD_A, "Alpha Ship"), (PROD_B, "Beta Ship"),
                  (PROD_C, "Gamma Ship"), (MATERIAL, "Tritanium")]:
    conn.execute("INSERT OR REPLACE INTO items (type_id, name) VALUES (?, ?)",
                 (tid, name))
for bp, prod in ((BP_A, PROD_A), (BP_B, PROD_B), (BP_C, PROD_C)):
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
                 "product_type_id, quantity, probability) VALUES (?, 1, ?, 1, NULL)",
                 (bp, prod))
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
                 "material_type_id, quantity) VALUES (?, 1, ?, 10)", (bp, MATERIAL))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', ?, 0)", (JITA, SYS))
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, "
             "fetched_at) VALUES (?, 'manufacturing', 0.0, ?)", (SYS, time.time()))
conn.commit()
conn.close()

db.store_lp_corporations([{"corporation_id": CORP, "name": "Federation Navy"}])
db.set_lp_isk_rate(1000.0)
for offer_id, bp in ((1, BP_A), (2, BP_B), (3, BP_C)):
    db.set_lp_offer_runs(CORP, offer_id, bp, runs_per_copy=1, material_efficiency=0)

import station_trading as st
st.peek_full_hub_caches = lambda: {"Jita": {
    MATERIAL: {"liquid": True,
               "sell": [{"price": 5.0, "location_id": JITA,
                         "volume_remain": 9999999}], "buy": []},
    # Priced so that LP cost and ISK/LP are NOT monotonically related:
    # the middle offer by LP has the LOWEST return per point. An earlier
    # version had them perfectly anti-correlated, which meant sorting by
    # LP also left ISK/LP in order, and the "it really keyed on LP"
    # assertion could not tell the two columns apart. The guard below
    # caught that, which is the only reason this fixture is shaped so
    # deliberately.
    #   offer 1: 50,000 LP, 10M product  -> lowest ISK/LP
    #   offer 2: 10,000 LP, 30M product  -> middling
    #   offer 3: 200,000 LP, 2,000M product -> highest
    PROD_A: {"liquid": True, "sell": [{"price": 10_000_000.0, "location_id": JITA,
                                       "volume_remain": 99}], "buy": []},
    PROD_B: {"liquid": True, "sell": [{"price": 30_000_000.0, "location_id": JITA,
                                       "volume_remain": 99}], "buy": []},
    PROD_C: {"liquid": True, "sell": [{"price": 2_000_000_000.0, "location_id": JITA,
                                       "volume_remain": 99}], "buy": []},
}}

import esi_client
# LP costs deliberately NOT in the same order as the resulting ISK/LP,
# so a sort keyed on the wrong column is visible rather than plausible.
esi_client.fetch_loyalty_store_offers = lambda corporation_id: [
    {"offer_id": 1, "type_id": BP_A, "quantity": 1, "lp_cost": 50_000,
     "isk_cost": 0, "required_items": []},
    {"offer_id": 2, "type_id": BP_B, "quantity": 1, "lp_cost": 10_000,
     "isk_cost": 0, "required_items": []},
    {"offer_id": 3, "type_id": BP_C, "quantity": 1, "lp_cost": 200_000,
     "isk_cost": 0, "required_items": []},
    # Offer 4 has no recorded runs, so it lands in the Not-ranked table.
    # It exists so there are TWO sortable tables on the tab: sorting one
    # must leave the other alone, which is the bug a single global
    # handler bound to "every th on the page" would introduce.
    {"offer_id": 4, "type_id": BP_A, "quantity": 1, "lp_cost": 75_000,
     "isk_cost": 0, "required_items": []},
]

import app as flaskapp
flaskapp.get_or_refresh_character_data = lambda *a, **k: None

from werkzeug.serving import make_server
PORT = 5861
httpd = make_server("127.0.0.1", PORT, flaskapp.app, threaded=True)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
time.sleep(0.4)

from playwright.sync_api import sync_playwright

# Column order: Item, ISK/LP, Profit, LP, Runs, Route, Days of volume, Offer
ITEM, ISK_PER_LP, PROFIT, LP, RUNS, ROUTE, DAYS, OFFER = range(8)

RANKED = "table[data-sortable]"


def column(page, index, table=RANKED):
    return page.eval_on_selector(
        table,
        """(t, i) => Array.from(t.rows).slice(1)
               .filter(r => !r.classList.contains('totals'))
               .map(r => r.children[i].textContent.trim())""",
        index,
    )


def as_numbers(values):
    out = []
    for v in values:
        cleaned = v.replace(",", "")
        try:
            out.append(float(cleaned))
        except ValueError:
            out.append(None)
    return out


with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": 1500, "height": 1000})
    page.goto(f"http://127.0.0.1:{PORT}/production"
              f"?activity=lp_store&hub=Jita&lp_corporation_id={CORP}&rank=1")
    page.wait_for_timeout(400)

    print("=" * 72)
    print("1. The ranked table opts in and its headers are wired up")
    print("=" * 72)
    tables = page.eval_on_selector_all(
        "table[data-sortable]", "els => els.length")
    assert tables >= 1, "no table on the LP tab opted into sorting"
    sortable_headers = page.eval_on_selector_all(
        f"{RANKED} th.sortable", "els => els.map(e => e.textContent.trim())")
    # "ISK per unit spent", not "ISK/LP" (2026-12-16): the denominator is
    # per row now -- points in an ordinary store, the turn-in item in one
    # that costs none -- so a header naming LP would be wrong on half the
    # stores this tab can open.
    assert "ISK per unit spent" in sortable_headers, (
        f"the ranking column was never wired up: {sortable_headers}")
    assert "Spends" in sortable_headers, (
        f"the cost column was never wired up: {sortable_headers}")
    assert "ISK/LP" not in sortable_headers, (
        "a header that says ISK/LP would be a lie on a store paid in items: "
        f"{sortable_headers}")
    print(f"   {tables} sortable table(s); headers: {sortable_headers}")

    rows = column(page, ITEM)
    assert len(rows) == 3, f"expected 3 ranked rows, got {rows}"
    print(f"   rows as ranked: {rows}")

    print("=" * 72)
    print("2. Clicking ISK/LP reorders the rows")
    print("=" * 72)
    before = column(page, ITEM)
    page.click(f"{RANKED} th:nth-child({ISK_PER_LP + 1})")
    page.wait_for_timeout(150)
    after = column(page, ITEM)
    values = as_numbers(column(page, ISK_PER_LP))
    assert None not in values, f"ISK/LP column didn't parse as numbers: {values}"
    assert values == sorted(values) or values == sorted(values, reverse=True), (
        f"clicking ISK/LP left the column unsorted: {values}")
    # The table arrives already ranked by ISK/LP, so a first click may
    # legitimately leave the order alone. Sortedness is the assertion;
    # the reversal below is what proves the click did something.
    print(f"   order before: {[n.split()[0] for n in before]}")
    print(f"   order after:  {[n.split()[0] for n in after]}")
    print(f"   ISK/LP now {values}")

    # And the other direction.
    page.click(f"{RANKED} th:nth-child({ISK_PER_LP + 1})")
    page.wait_for_timeout(150)
    flipped = as_numbers(column(page, ISK_PER_LP))
    assert flipped == list(reversed(values)), (
        f"a second click should reverse the order: {values} then {flipped}")
    print(f"   second click reversed it: {flipped}")

    print("=" * 72)
    print("3. Each column sorts on ITS OWN values, not the ranking")
    print("=" * 72)
    # The fixture is built so LP cost and ISK/LP disagree about the
    # order. A sort that silently keyed on the wrong column would look
    # entirely plausible if they happened to agree.
    page.click(f"{RANKED} th:nth-child({LP + 1})")
    page.wait_for_timeout(150)
    lp_values = as_numbers(column(page, LP))
    isk_values = as_numbers(column(page, ISK_PER_LP))
    assert None not in lp_values, lp_values
    assert lp_values == sorted(lp_values) or lp_values == sorted(lp_values, reverse=True), (
        f"clicking LP did not sort the LP column: {lp_values}")
    assert not (isk_values == sorted(isk_values)
                or isk_values == sorted(isk_values, reverse=True)), (
        "sorting by LP also left ISK/LP perfectly ordered, so this fixture "
        "cannot tell the two columns apart -- the assertion above proves "
        f"nothing. LP={lp_values} ISK/LP={isk_values}")
    print(f"   sorted by LP: {lp_values}")
    print(f"   ISK/LP is NOT in order: {isk_values} -- so the sort really "
          "keyed on LP")

    print("=" * 72)
    print("4. A text column sorts as text, not as a stray number")
    print("=" * 72)
    page.click(f"{RANKED} th:nth-child({ITEM + 1})")
    page.wait_for_timeout(150)
    names = column(page, ITEM)
    bare = [n.split()[0] for n in names]
    assert bare == sorted(bare) or bare == sorted(bare, reverse=True), (
        f"the Item column did not sort alphabetically: {names}")
    print(f"   sorted by Item: {bare}")

    print("=" * 72)
    print("5. Sorting is per table, and the Not-ranked table has its own")
    print("=" * 72)
    # The two tables on this tab must not share state: sorting one has
    # to leave the other alone, which is the bug a single global handler
    # would introduce.
    tables = page.query_selector_all("table[data-sortable]")
    assert len(tables) == 2, (
        f"expected the ranked and Not-ranked tables, found {len(tables)}")
    UNRANKED = "#lp-unranked table"
    # The Not-ranked table's columns are Item, LP, Why not, (form).
    unranked_before = column(page, 0, table=UNRANKED)
    ranked_before = column(page, ITEM)
    assert unranked_before, "the Not-ranked table has no rows"

    # Sort the RANKED table and check the other one did not move.
    page.click(f"{RANKED} th:nth-child({PROFIT + 1})")
    page.wait_for_timeout(150)
    assert column(page, 0, table=UNRANKED) == unranked_before, (
        "sorting the ranked table also reordered the Not-ranked one")
    print(f"   sorted the ranked table; Not-ranked unchanged: "
          f"{[n.split()[0] for n in unranked_before]}")

    # And the reverse. One of the two is on show at a time (2026-12-23).
    ranked_now = column(page, ITEM)
    page.click("[data-part=lp-unranked]")
    page.click(f"{UNRANKED} th:nth-child(2)")
    page.wait_for_timeout(150)
    assert column(page, ITEM) == ranked_now, (
        "sorting the Not-ranked table also reordered the ranked one")
    lp_vals = as_numbers(column(page, 1, table=UNRANKED))
    assert None not in lp_vals, lp_vals
    print(f"   sorted Not-ranked by LP ({lp_vals}); ranked table unchanged")

    # The form column must NOT be clickable: it holds inputs, and the
    # shared script skips headers with no text for exactly this reason.
    unranked_headers = page.eval_on_selector_all(
        f"{UNRANKED} th.sortable", "els => els.map(e => e.textContent.trim())")
    assert "" not in unranked_headers, (
        f"the form column was wired up as sortable: {unranked_headers}")
    print(f"   the form column is not sortable: {unranked_headers}")

    browser.close()

httpd.shutdown()
print("")
print("ALL LP STORE SORTABLE CASES PASSED")
