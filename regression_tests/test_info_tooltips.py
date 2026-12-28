"""
Section explainers live behind a hover icon, not inline (the maintainer, 2026-10-07:
"Are you able to put all of the info for what each section is doing as
tooltips instead? It is starting to take up a lot of room, having an icon
to hover over for the icon should free up room").

Every page had accumulated a paragraph under each heading explaining what
that section computes -- 48 blocks, roughly 37,000 characters, the largest
4,600 on its own. All of it worth keeping; none of it worth re-reading on
every visit.

THE RISK THIS GUARDS. Moving prose is a text-shuffling edit across seven
templates, and the failure mode is silent: a mangled extraction drops a
sentence and the page still renders perfectly. That happened once while
building this -- the Overview's range caveat lost its opening words and
began mid-sentence, caught only by looking at a screenshot. So the central
assertion here is not "an icon exists" but "the words are still on the
page, inside a panel, and no longer in the body text".

What deliberately STAYS inline: empty states ("None -- everything bought
has been sold"), live status lines ("Priced from Jita's market snapshot"),
and result summaries. Those report current state rather than explaining a
section, and hiding them behind an icon would be hiding the answer.

Covers:
  - the prose moved rather than vanished, on every converted page;
  - panels start hidden, so they cost no vertical space;
  - every icon is a real button with an accessible name;
  - empty states stayed inline;
  - in a browser: click opens, the panel stays inside the viewport even
    for the longest one, and Escape closes it.
"""
import re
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
conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (34, 'Tritanium')")
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (1001, 'Pilot Alpha', 1, 1, ?)", (time.time(),))
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
             "VALUES (1, '2026-10-01T00:00:00Z', 34, 1000, 7.0, 1, ?)", (JITA,))
conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) "
             "VALUES (34, 1, 1000, 7.0, '2026-10-01T00:00:00Z')")
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, "
             "location_type, quantity) VALUES (1, 1001, 34, ?, 'Hangar', 'station', 1000)", (JITA,))
# Enough SDE for /production to render its own page rather than bouncing to
# the import screen.
conn.execute("INSERT INTO items (type_id, name) VALUES (100, 'Widget Blueprint')")
conn.execute("INSERT INTO items (type_id, name) VALUES (300, 'Widget')")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) "
             "VALUES (100, 1, 300, 1, NULL)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) "
             "VALUES (100, 1, 34, 10)")
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, "
             "material_efficiency, time_efficiency, runs) VALUES (8001, 1001, 100, ?, -1, 0, 0, -1)", (JITA,))
conn.commit()
conn.close()

import station_trading as st
st.peek_full_hub_caches = lambda: {}
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0, "ttl_seconds": 300}
import app as flaskapp
flaskapp.app.config["TESTING"] = True
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
import app_routes.character_data
app_routes.character_data.top_up_sales_figures = lambda: None      # asks EVE, in the background
import app_routes.report_and_holdings as rh
rh.known_order_statuses = lambda: []

client = flaskapp.app.test_client()

PANEL = re.compile(r'<span class="info-panel"[^>]*>(.*?)</span>\s*</span>', re.S)


def fetch(path):
    resp = client.get(path)
    assert resp.status_code == 200, f"{path} -> {resp.status_code}"
    return resp.get_data(as_text=True)


def split_panels(html):
    """(everything inside info panels, everything outside them)."""
    inside = "\n".join(PANEL.findall(html))
    return inside, PANEL.sub("", html)


# A phrase from each converted page's explainer prose. These are the words
# that must survive the move -- long enough that a truncated extraction
# can't accidentally still contain them.
MOVED = [
    ("/", "The figures along the top"),
    ("/", "Items used up outside the market"),
    ("/", "Breakeven is the price you'd need to sell above"),
    ("/production?activity=opportunities", "Every blueprint you own, ranked by what one run"),
    ("/settings", "What the app can't find out by itself"),
    ("/trends", "Daily trade history for one item at one hub"),
    ("/station-trading", "Four ways to make ISK at one trade hub"),
    ("/arbitrage", "Prices are the ones at the hubs' own trade stations"),
]

print("=" * 72)
print("The prose moved into a panel -- and left the body")
print("=" * 72)

pages = {}
for path, _ in MOVED:
    if path not in pages:
        pages[path] = fetch(path)

for path, phrase in MOVED:
    inside, outside = split_panels(pages[path])
    assert phrase in inside, (
        f"{path}: '{phrase}' isn't inside any info panel. Either the block wasn't converted, or the "
        f"extraction mangled it -- the Overview's range caveat lost its opening words exactly this way, "
        f"and the page still rendered fine."
    )
    assert phrase not in outside, (
        f"{path}: '{phrase}' is STILL in the body text as well as in a panel. The point was to free the "
        f"vertical space, not to say everything twice."
    )
    print(f"   {path:<38} '{phrase[:34]}...' in a panel, gone from the body")

print("=" * 72)
print("Panels cost nothing until asked for")
print("=" * 72)

for path, html in pages.items():
    panels = re.findall(r'<span class="info-panel"[^>]*>', html)
    assert panels, f"{path} has no panels at all"
    for tag in panels:
        assert "hidden" in tag, (
            f"{path}: a panel renders without `hidden`, so its text occupies the page on load -- which is "
            f"the whole thing this was meant to stop."
        )
    dots = re.findall(r'<button type="button" class="info-dot"[^>]*>', html)
    assert len(dots) == len(panels), f"{path}: {len(dots)} icons for {len(panels)} panels"
    for dot in dots:
        assert 'aria-label="What ' in dot, (
            f"{path}: an icon has no accessible name, so a screen reader announces it as the letter i"
        )
        assert 'aria-expanded="false"' in dot
    print(f"   {path:<38} {len(dots)} icon(s), all hidden and labelled")

print("=" * 72)
print("Empty states and live status lines stayed put")
print("=" * 72)

overview = pages["/"]
_, outside = split_panels(overview)
assert "Nobody has beaten your prices." in outside, (
    "an EMPTY STATE was swept into a tooltip. 'Nothing to report' is the answer to the question the "
    "section asks -- hiding it behind an icon hides the result, not the explanation."
)
print("   Overview's order-health empty state is still visible")

print("=" * 72)
print("No panel reaches for a variable it can't see from the heading")
print("=" * 72)

# The maintainer's shopping list broke exactly this way while this change was being
# built. Three `<p class="note">` blocks sat under one "Shopping list"
# heading, so the converter merged all three into one panel -- but two of
# them lived inside `{% if shopping_list.hub_comparison %}` / `{% set hc =
# ... %}`, further down the page. Hoisted up to the <h2>, `hc` no longer
# existed, and /production returned 500 for every shopping list.
#
# A template renders fine until the branch that holds the panel is taken,
# so this is a static check rather than a rendered one: a panel may only
# use names that are route-level, or bound by an `if`/`for`/`set` that
# actually ENCLOSES it.
import glob
import os

CALL_INFO = re.compile(r"\{%\s*call info\((.*?)\)\s*%\}(.*?)\{%\s*endcall\s*%\}", re.S)
JINJA_TAG = re.compile(r"\{%-?\s*(if|elif|else|endif|for|endfor|set)\b([^%]*?)-?%\}")
JINJA_EXPR = re.compile(r"\{\{(.*?)\}\}|\{%(.*?)%\}", re.S)
STRINGS = re.compile(r"\"[^\"]*\"|'[^']*'")
JINJA_BUILTINS = set("""
    if else elif endif for endfor in not and or is none None True False true false
    format length abs selectattr rejectattr list int float string join trim safe
    default round sum map select tojson lower upper replace loop call endcall info
    with context set caller first last unique sort reverse groupby attr items
""".split())

TEMPLATES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "templates")


def names_used(body):
    """Variable ROOTS referenced in a panel body (x in x.y, not y)."""
    roots = set()
    for a, b in JINJA_EXPR.findall(body):
        expr = STRINGS.sub("", a or b or "")
        for m in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]*)\b", expr):
            if m.group(1) in JINJA_BUILTINS:
                continue
            if m.start() and expr[m.start() - 1] == ".":
                continue            # attribute of something else
            if expr[m.end():m.end() + 1] == "(":
                continue            # a filter/function call, not a variable
            roots.add(m.group(1))
    return roots


def names_bound_in_scope(src, panel_start):
    """Names an `if`/`for`/`set` enclosing this position makes available."""
    bound, stack = set(), []
    for tag in JINJA_TAG.finditer(src[:panel_start]):
        kw, rest = tag.group(1), tag.group(2).strip()
        if kw in ("if", "for"):
            stack.append((kw, rest, tag.start()))
        elif kw in ("endif", "endfor"):
            if stack:
                stack.pop()
        elif kw == "set":
            # A `set` is in scope for everything after it at its own depth,
            # which for these templates means: still inside the same block.
            bound.add(rest.split("=", 1)[0].strip())
    for kw, rest, _ in stack:
        if kw == "for":
            target = rest.split(" in ", 1)[0]
            bound.update(t.strip() for t in target.split(","))
    return bound, [f"{kw} {rest}" for kw, rest, _ in stack]


def route_level_names(src):
    """Names the page uses outside every conditional -- i.e. from the route."""
    top = CALL_INFO.sub("", src)
    return names_used(top)


checked = 0
for path in sorted(glob.glob(os.path.join(TEMPLATES, "*.html"))):
    src = open(path, encoding="utf-8").read()
    if "_macros.html" in path:
        continue
    for m in CALL_INFO.finditer(src):
        bound, enclosing = names_bound_in_scope(src, m.start())
        # Anything `set` ANYWHERE in this template is a local, and a panel
        # may only use it if that `set` encloses the panel.
        locals_in_file = {
            t.group(2).strip().split("=", 1)[0].strip()
            for t in JINJA_TAG.finditer(src) if t.group(1) == "set"
        }
        locals_in_file |= {
            t.group(2).strip().split(" in ", 1)[0].strip()
            for t in JINJA_TAG.finditer(src) if t.group(1) == "for"
        }
        used = names_used(m.group(2))
        escaped = sorted((used & locals_in_file) - bound)
        assert not escaped, (
            f"{os.path.basename(path)} line {src[:m.start()].count(chr(10)) + 1}: the panel labelled "
            f"{m.group(1)} uses {escaped}, which is bound by a {{% set %}}/{{% for %}} it is NOT inside "
            f"(it sits in {enclosing or 'the page body'}). The page will 500 the moment this section "
            f"renders -- that is exactly how the Production shopping list broke."
        )
        checked += 1
print(f"   {checked} panels, every name in scope at its heading")

print("=" * 72)
print("Result summaries were NOT swept into a tooltip")
print("=" * 72)

# The counterpart to the check above: those three Shopping-list blocks
# weren't just out of scope, two of them were the ANSWER -- "Dodixie is
# 4.2M ISK cheaper overall". Explanations hide; results do not.
RESULTS_STAY_INLINE = [
    ("_production_macros.html", "ISK cheaper overall"),
    # Renamed 2026-12-01 when the courier fee was removed: the section
    # still sources each material from its cheapest hub, it just no
    # longer subtracts a third-party haulage estimate. The GUARD is
    # unchanged -- this heading is a result, not an explanation, and must
    # stay inline -- only the text it looks for moved.
    ("_production_macros.html", "Buying each material wherever it is cheapest comes to"),
    # REMOVED 2026-12-01, not weakened: the "est. hauler fees" figure no
    # longer exists anywhere, because the courier fee model was removed
    # at the maintainer's request -- he flies his own goods, so it priced a service
    # he does not buy. This entry guarded that figure against being
    # swept into a tooltip; there is now no figure to sweep. The
    # surviving "Cheapest hub per material" guard above still protects
    # the result that replaced it.
]
for filename, phrase in RESULTS_STAY_INLINE:
    src = open(os.path.join(TEMPLATES, filename), encoding="utf-8").read()
    total = src.count(phrase)
    assert total, f"{filename} no longer contains {phrase!r} at all -- it was dropped, not moved"
    # EVERY occurrence, not just one: this page renders the same summary twice
    # (the manufacturing shopping list and the invention one), so "is it still
    # inline somewhere?" would pass with one of the two swallowed.
    inline = CALL_INFO.sub("", src).count(phrase)
    assert inline == total, (
        f"{filename}: {total - inline} of {total} occurrences of {phrase!r} are now inside an info panel. "
        f"That line reports a live figure the page was asked for, not an explanation of a section -- "
        f"hiding it behind an icon hides the answer."
    )
    print(f"   {filename:<22} {phrase[:44]!r} still inline ({total}x)")

print("=" * 72)
print("In a browser: opens, stays on screen, closes")
print("=" * 72)

from werkzeug.serving import make_server
PORT = 5903
VIEWPORT = {"width": 1400, "height": 900}
httpd = make_server("127.0.0.1", PORT, flaskapp.app, threaded=True)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
time.sleep(0.4)

from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport=VIEWPORT)
    page.goto(f"http://127.0.0.1:{PORT}/")
    page.wait_for_timeout(250)

    assert page.locator(".info-panel:not([hidden])").count() == 0, "a panel was open before anything was clicked"

    # The Current Holdings one is the longest on this page -- the case most
    # likely to overflow the window.
    page.click("[data-pane=holdings]")      # each list is a tab of its own now
    page.eval_on_selector_all(".info-dot", """dots => {
        const d = dots.find(x => (x.getAttribute('aria-label') || '').includes('Current Holdings'));
        if (d) d.click();
    }""")
    page.wait_for_timeout(300)
    opened = page.locator(".info-panel:not([hidden])")
    assert opened.count() == 1, f"{opened.count()} panels open after one click"
    box = opened.first.bounding_box()
    assert box["y"] >= 0 and box["y"] + box["height"] <= VIEWPORT["height"], (
        f"the panel runs off the window: y={box['y']:.0f} height={box['height']:.0f} in a "
        f"{VIEWPORT['height']}px viewport. Focusing the icon scrolls it into view after the position is "
        f"computed, so the placement has to be clamped, not just flipped."
    )
    assert box["x"] >= 0 and box["x"] + box["width"] <= VIEWPORT["width"], box
    print(f"   opened at y={box['y']:.0f}, height {box['height']:.0f}, fully inside a "
          f"{VIEWPORT['height']}px window")

    page.keyboard.press("Escape")
    page.wait_for_timeout(150)
    assert page.locator(".info-panel:not([hidden])").count() == 0, "Escape didn't close the panel"
    print("   Escape closes it")

    browser.close()

httpd.shutdown()
print()
print("ALL CASES PASSED")
