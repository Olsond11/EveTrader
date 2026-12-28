"""
"Add this build to my plan", driven the way a browser drives it.

The maintainer, 2026-10-25, asking for every remaining bug to be cleared. I had
this logged as "the button creates no rows". It does create rows -- this
test is partly how I found that out -- but two things around it made a
working button look broken, and one of them quietly under-records the
very figure the button exists to feed.

  1. THE CLICK DESTROYED THE LIST. The route re-rendered the
     Opportunities tab with no shopping list attached, so the materials
     he was about to paste into EVE vanished, the page jumped to the top,
     and all that was left was a one-line notice. Generate the list again,
     click again, and it says "already planned" -- so the evidence that it
     worked reads exactly like evidence that it didn't.

  2. A BLUEPRINT WHOSE PRODUCT THE SDE DOESN'T NAME WAS DROPPED IN
     SILENCE. Its materials are priced into the list, but there is no
     product to open a plan line for, so it was left out of the form with
     no word. The committed-materials figure then runs short by exactly
     that build -- the error the whole committed-materials feature exists
     to prevent.

WHY IT'S DRIVEN THROUGH THE RENDERED HTML

Every field is read back out of the page and posted verbatim, rather
than hand-written here. A test that posts what the route wants proves
the route works; it cannot notice that the template stopped sending it.
Both bugs above live in exactly that gap.
"""
import html
import re
import tempfile
import time

from werkzeug.datastructures import MultiDict

import test_support
test_support.install_stubs()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA, CHAR = 60003760, 1001
BP, PRODUCT, TRIT = 1200, 1201, 34
ORPHAN = 1300

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4 - Caldari Navy Assembly Plant', 30000142, 0)",
             (JITA,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
for type_id, name in [(BP, "Hobgoblin II Blueprint"), (PRODUCT, "Hobgoblin II"),
                      (TRIT, "Tritanium"), (ORPHAN, "Mystery Blueprint")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
             "product_type_id, quantity) VALUES (?, 1, ?, 1)", (BP, PRODUCT))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
             "material_type_id, quantity) VALUES (?, 1, ?, 100)", (BP, TRIT))
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
             "location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (9001, ?, ?, ?, -2, 10, 20, 50)", (CHAR, BP, JITA))
# Materials known, product not -- the case that was dropped in silence.
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
             "material_type_id, quantity) VALUES (?, 1, ?, 250)", (ORPHAN, TRIT))
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
             "location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (9002, ?, ?, ?, -2, 10, 20, 50)", (CHAR, ORPHAN, JITA))
conn.commit()
conn.close()

import station_trading as st
st.peek_full_hub_caches = lambda: {"Jita": {
    TRIT: {"liquid": True, "sell": [{"price": 5.0, "location_id": JITA,
                                     "volume_remain": 10 ** 9}], "buy": []},
    PRODUCT: {"liquid": True, "sell": [{"price": 900.0, "location_id": JITA,
                                        "volume_remain": 10 ** 6}], "buy": []}}}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}

import industry_calculator as ic
ic.market_browser.get_item_order_book = lambda type_id, hub_name: {
    "best_sell": 1000.0, "best_buy": 900.0}
ic.esi_client.fetch_industry_cost_indices = lambda: []
test_support.block_market_prices()

import app as flaskapp              # before app_routes: they import `app`
import app_routes.production_routes  # noqa: F401
import app_routes.build_plan_routes  # noqa: F401
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()


def line_items_of(page):
    """The inert JSON payload the copy buttons read -- the list itself."""
    return re.findall(r'id="shopping-list-items-main">(.*?)</script>', page, re.S)


def notice_of(page):
    found = re.search(r'</div>\s*<div class="note-box">(.*?)</div>',
                      page, re.S)
    return found.group(1).strip() if found else ""


print("=" * 72)
print("1. The list renders, and its plan form carries the whole selection")
print("=" * 72)

page = client.post("/production/shopping_list", data=MultiDict([
    ("item_id", "9001"), ("runs_9001", "10"),
    ("item_id", "9002"), ("runs_9002", "5"),
    ("hub", "Jita")])).get_data(as_text=True)
assert line_items_of(page), "no shopping list on the page at all"

form = re.search(r'<form[^>]*action="/production/shopping_list/plan".*?</form>',
                 page, re.S)
assert form, (
    "the page renders no plan form -- with nothing to click, the button cannot "
    "have added anything")
fields = [(n, html.unescape(v)) for n, v in
          re.findall(r'<input[^>]*name="([^"]+)"[^>]*value="([^"]*)"', form.group(0))]
names = [n for n, _ in fields]
assert ("plan_product", "1201:10:Hobgoblin II") in fields, fields
assert names.count("item_id") == 2, (
    "the form has to carry the SELECTION, not just the products, or the route "
    "cannot rebuild this list and the click destroys it", fields)
assert ("runs_9001", "10") in fields and ("runs_9002", "5") in fields, (
    "and the runs with it -- rebuilding at the wrong run count would put a "
    "different list back on the page", fields)
print(f"   form posts {len(fields)} fields: "
      f"{names.count('item_id')} selections, "
      f"{names.count('plan_product')} product(s)")

print("=" * 72)
print("2. Submitting it verbatim creates the plan row")
print("=" * 72)

response = client.post("/production/shopping_list/plan", data=MultiDict(fields))
body = response.get_data(as_text=True)
assert response.status_code == 200, response.status_code

conn = db.get_connection()
rows = conn.execute("SELECT product_type_id, target_quantity, note "
                    "FROM build_plan_items").fetchall()
conn.close()
assert rows == [(PRODUCT, 10, "From a shopping list")], rows
assert "Added to your build plan" in notice_of(body), notice_of(body)
print(f"   row created: {rows[0]}")

print("=" * 72)
print("3. ...and the list he was about to paste into EVE is still there")
print("=" * 72)

assert line_items_of(body), (
    "the shopping list vanished when he recorded the build. That is the whole "
    "bug: the click takes away the thing he opened the page for, and leaves a "
    "one-line notice where a materials list used to be")
assert line_items_of(body) == line_items_of(page), (
    "it came back, but it isn't the SAME list -- rebuilding it at different runs "
    "or a different hub would quietly hand him a different shopping list than the "
    "one he just recorded")
print("   same list, byte for byte, with the notice above it")

print("=" * 72)
print("4. Clicking again adds nothing, and still keeps the list")
print("=" * 72)

again = client.post("/production/shopping_list/plan",
                    data=MultiDict(fields)).get_data(as_text=True)
conn = db.get_connection()
count = conn.execute("SELECT COUNT(*) FROM build_plan_items").fetchone()[0]
conn.close()
assert count == 1, (
    "a second line for the same product would reserve the same material twice, "
    "which is the failure that makes a reservation system worth ignoring", count)
assert "Already planned" in notice_of(again), notice_of(again)
assert line_items_of(again), "the list has to survive this click too"
print("   still one row, and the page says why nothing was added")

print("=" * 72)
print("5. A blueprint with no product is NAMED, not dropped in silence")
print("=" * 72)

flat = " ".join(page.split())
assert "Mystery Blueprint" in flat, flat[:200]
assert "can't be added to the plan" in flat, (
    "its materials are priced into this list, but no plan line can be opened for "
    "it -- so the committed figure will run short by exactly this build. Saying "
    "nothing is how that goes unnoticed",
    flat[flat.find("Add to my build plan"):][:400])
assert "won't count as committed" in flat, (
    "and the consequence has to be stated, not just the fact")
print("   the page names it and says what it means for the committed figure")

print()
print("ALL CASES PASSED")
