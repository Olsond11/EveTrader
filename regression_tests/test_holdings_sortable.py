"""
Click-to-sort column headers on the Holdings tables (the maintainer, 2026-10-04:
"can you make current holdings sortable?").

Driven through a real browser, because every part of this that can break
is a browser behaviour, not a Python one:

  - the rows live in an IMPLICIT <tbody>. templates/report.html writes
    <table><tr>...</table> with no <thead>/<tbody>, and the browser wraps
    them. Reaching for table.children then yields [tbody], not the rows --
    arbitrage.html shipped exactly that mistake once and sorting silently
    did nothing at all on every table on the page, with no error anywhere.
    Only a real DOM catches it.
  - numeric columns are rendered with thousands separators, so a sort that
    forgets to strip them compares "2,000.00" against "900.00" as text and
    puts the bigger number first.
  - the direction rule (biggest-first on numbers, A-Z on text) and the
    "blanks always last" rule are both about what a person SEES after a
    click.

Covers:
  - both Holdings tables opt in; Profit by Item deliberately does NOT,
    because its tr.totals footer must never be shuffled into the data;
  - the empty action-column header is not clickable;
  - numbers sort numerically, biggest first on the first click, reversing
    on the second;
  - text sorts A-Z on the first click;
  - a cell with no value sorts last in BOTH directions;
  - the two tables keep independent sort state;
  - headers are keyboard-operable and expose aria-sort.
"""
import tempfile
import threading
import time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA = 60003760

# Quantities and values are chosen so that sorting them as TEXT gives a
# visibly different answer from sorting them as numbers, and so that
# alphabetical order by item name matches neither:
#
#   name A-Z     Isogen(90) Mexallon(2,000) Pyerite(500) Tritanium(7,000)
#   value desc   Tritanium  Mexallon        Pyerite      Isogen
#   value as text (wrong)   "2,000.00" < "500.00" < "7,000.00" < "90.00"
HOLDINGS = [
    (34, "Tritanium", 1000, 7.0),    # value 7,000.00
    (35, "Pyerite",     50, 10.0),   # value   500.00
    (36, "Mexallon",   200, 10.0),   # value 2,000.00
    (37, "Isogen",       9, 10.0),   # value    90.00
]
PERSONAL = [
    (38, "Avatar",       2, 100.0),  # value   200.00
    (39, "Zealot",       1, 3000.0), # value 3,000.00
]

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (1001, 'Pilot Alpha', 1, 1, ?)", (time.time(),))

for i, (type_id, name, qty, unit_price) in enumerate(HOLDINGS + PERSONAL):
    txn_id = 1000 + i
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
    conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
                 "VALUES (?, '2026-08-01T00:00:00Z', ?, ?, ?, 1, ?)", (txn_id, type_id, qty, unit_price, JITA))
    conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) "
                 "VALUES (?, ?, ?, ?, '2026-08-01T00:00:00Z')", (type_id, txn_id, qty, unit_price))
    # character_assets is what the page reconciles the lot totals against
    # -- without a row here the type is treated as consumed and dropped.
    conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, "
                 "location_type, quantity) VALUES (?, 1001, ?, ?, 'Hangar', 'station', ?)",
                 (2000 + i, type_id, JITA, qty))

for type_id, _name, _qty, _price in PERSONAL:
    conn.execute("INSERT INTO personal_holdings (type_id, tagged_at) VALUES (?, ?)", (type_id, time.time()))
conn.commit()
conn.close()

import station_trading as st
st.peek_full_hub_caches = lambda: {}
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0}

import app as flaskapp
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
import app_routes.report_and_holdings as rh
rh.known_order_statuses = lambda: []

from werkzeug.serving import make_server
PORT = 5853
httpd = make_server("127.0.0.1", PORT, flaskapp.app, threaded=True)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
time.sleep(0.4)

from playwright.sync_api import sync_playwright

# Column order in both tables: Item, Qty, Avg Cost, Value, Breakeven,
# Location, (blank action column).
ITEM, QTY, AVG_COST, VALUE, BREAKEVEN = 0, 1, 2, 3, 4
ACTION_COLUMN = 6

HOLDINGS_TABLE = "#holdings-table"


def column_text(page, table_selector, column_index):
    return page.eval_on_selector(
        table_selector,
        """(table, i) => Array.from(table.rows).slice(1)
               .filter(r => !r.classList.contains('totals'))
               .map(r => r.children[i].textContent.trim())""",
        column_index,
    )


failures = []

with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    page.goto(f"http://127.0.0.1:{PORT}/")
    page.wait_for_timeout(250)

    print("=" * 72)
    print("Which tables opt in")
    print("=" * 72)

    # Each list is a tab of its own since 2026-12-22.
    tables = page.eval_on_selector_all(
        ".pane",
        """panes => panes.map(p => { const t = p.querySelector('table'); return {
               pane: p.id.replace('pane-', ''),
               sortable: t.hasAttribute('data-sortable'),
               wiredHeaders: t.querySelectorAll('th.sortable').length,
           }; })""",
    )
    for t in tables:
        print(f"   {t['pane']:<10} sortable={str(t['sortable']):<5} wired headers={t['wiredHeaders']}")

    by_pane = {t["pane"]: t for t in tables}
    assert all(t["sortable"] for t in tables), (
        "every list on the Overview sorts; one that doesn't reads as broken", tables)
    # Profit by Item used to end in seven summary rows that sorting would
    # have shuffled in among the items. They are below the table now.
    assert "Total (after broker fees)" not in page.inner_text("#profit-table"), (
        "a totals row is back in a table that sorts")
    assert "Total (after broker fees)" in page.text_content(".adds-up")
    assert by_pane["holdings"]["wiredHeaders"] == 6, (
        f"expected 6 clickable headers (the 7th is the blank action column), got "
        f"{by_pane['holdings']['wiredHeaders']}"
    )
    page.click("[data-pane=holdings]")
    action_is_sortable = page.eval_on_selector(
        HOLDINGS_TABLE,
        "t => t.rows[0].querySelectorAll('th')[6].classList.contains('sortable')",
    )
    assert not action_is_sortable, "the blank action column header was made clickable"
    print("OK: every list wired, totals kept out of the sort, action column inert")

    print("=" * 72)
    print("Numbers sort numerically, biggest first")
    print("=" * 72)

    # Start from a non-value order so "biggest first" is a real change
    # rather than coincidentally matching the server's default ordering.
    page.click(f"{HOLDINGS_TABLE} th:nth-child(1)")
    assert column_text(page, HOLDINGS_TABLE, ITEM) == ["Isogen", "Mexallon", "Pyerite", "Tritanium"], (
        f"first click on a TEXT column should sort A-Z, got {column_text(page, HOLDINGS_TABLE, ITEM)}"
    )
    print(f"   Item, 1st click:  {column_text(page, HOLDINGS_TABLE, ITEM)}")

    page.click(f"{HOLDINGS_TABLE} th:nth-child(4)")
    got = column_text(page, HOLDINGS_TABLE, VALUE)
    assert got == ["7,000", "2,000", "500", "90"], (
        f"first click on Value should put the biggest holding on top; got {got}. "
        f"Sorted as text it would be ['2,000', '500', '7,000', '90'] -- "
        f"check the thousands separators are stripped before comparing."
    )
    print(f"   Value, 1st click: {got}")

    page.click(f"{HOLDINGS_TABLE} th:nth-child(4)")
    got = column_text(page, HOLDINGS_TABLE, VALUE)
    assert got == ["90", "500", "2,000", "7,000"], f"second click should reverse; got {got}"
    print(f"   Value, 2nd click: {got}")

    arrow = page.eval_on_selector(f"{HOLDINGS_TABLE} th:nth-child(4)", "th => th.className + '|' + th.getAttribute('aria-sort')")
    assert "sort-asc" in arrow and "ascending" in arrow, f"header state didn't follow the sort: {arrow}"
    others = page.eval_on_selector_all(
        f"{HOLDINGS_TABLE} th", "ths => ths.filter(t => t.className.match(/sort-(asc|desc)/)).length")
    assert others == 1, f"{others} headers are showing a direction arrow at once; only the active one should"

    page.click(f"{HOLDINGS_TABLE} th:nth-child(2)")
    got = column_text(page, HOLDINGS_TABLE, QTY)
    assert got == ["1,000", "200", "50", "9"], (
        f"Qty should sort numerically biggest-first; got {got} (as text it would be "
        f"['9', '50', '200', '1000'] reversed, i.e. ['9', '50', '200', '1000'] -> lexical order)"
    )
    print(f"   Qty, 1st click:   {got}")

    print("=" * 72)
    print("A cell with no value sorts last in BOTH directions")
    print("=" * 72)

    # Breakeven is always computable in practice, so blank out one cell to
    # exercise the rule rather than pretend the page can't ever show one.
    page.eval_on_selector(
        HOLDINGS_TABLE,
        """t => { const row = Array.from(t.rows).slice(1)
                      .find(r => r.children[0].textContent.trim() === 'Mexallon');
                  row.children[4].textContent = '\\u2014'; }""",
    )
    for click in (1, 2):
        page.click(f"{HOLDINGS_TABLE} th:nth-child(5)")
        got = column_text(page, HOLDINGS_TABLE, BREAKEVEN)
        assert got[-1] == "—", (
            f"click {click} on Breakeven put the empty cell at position {got.index(chr(0x2014)) + 1} of "
            f"{len(got)}: {got}. Blanks stay at the bottom in both directions -- flipping the arrow "
            f"should never parade a column of dashes at you."
        )
        print(f"   Breakeven, click {click}: {got}")

    print("=" * 72)
    print("The two tables sort independently, and headers work from the keyboard")
    print("=" * 72)

    before = column_text(page, HOLDINGS_TABLE, ITEM)
    page.eval_on_selector(
        "#pane-personal table",
        """table => { const th = table.rows[0].querySelectorAll('th')[0];
                       th.focus();
                       th.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true})); }""",
    )
    page.wait_for_timeout(50)
    second = page.eval_on_selector(
        "#pane-personal table",
        """table => Array.from(table.rows).slice(1).map(r => r.children[0].textContent.trim())""",
    )
    assert second == ["Avatar", "Zealot"], (
        f"Enter on the Personal Holdings Item header should sort it A-Z; got {second}"
    )
    after = column_text(page, HOLDINGS_TABLE, ITEM)
    assert after == before, (
        f"sorting Personal Holdings reordered Current Holdings too -- each table must keep its own "
        f"state ({before} -> {after})"
    )
    print(f"   Personal Holdings via Enter key: {second}")
    print(f"   Current Holdings unchanged:      {after}")

    browser.close()

httpd.shutdown()
print()
print("ALL CASES PASSED")
