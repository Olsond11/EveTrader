"""
Buildable Now: corp blueprints land at a real station, and the tab only
lists what can actually be built (the maintainer, 2026-10-04: "I only want it to
show what I have all of the items for to build right now, without needing
additional materials. This should also be looking at corp holdings as
well").

THE BUG BEHIND HALF OF THIS. Corp hangar support landed on 2026-10-02 and
Buildable Now did read corp MATERIALS from then on -- but corp BLUEPRINTS
never reached the station they were at. ESI reports a corp blueprint's
location_id as its owning OFFICE's item_id, which matches no row in
`stations` and no asset's resolved root, so:

  - the station picker grew a phantom entry rendered as
    "Structure #1055882378119 (no access)";
  - every corp blueprint sat under it;
  - and _get_character_holdings_at_location, which resolves assets UP to
    their root station, found NOTHING at an Office item_id -- so all of
    them showed "Max runs 0".

Measured on the maintainer's own database before the fix: 406 of his 416
manufacturing blueprints under that phantom entry, zero buildable, while
the 268 material types they needed sat at Aufay V - Moon 1, which is
exactly where that Office is. After: no phantom entry, and 67 blueprints
buildable right now.

Covers:
  - a corp blueprint is placed at the station its Office is in, under
    that station's real name;
  - corp materials in that Office are counted toward its runs;
  - the tab lists ONLY max_runs >= 1 and reports how many it held back,
    rather than dropping them silently;
  - a station where nothing is buildable says so, instead of claiming no
    blueprints are there;
  - a corp blueprint sealed in an Asset Safety Wrap is never called
    buildable, however much material is on hand;
  - no "Still needed for 1 more run" column: every row is buildable as
    listed, so a shopping column on it only reads as a contradiction;
  - turning the corp toggle off removes corp blueprints again.
"""
import tempfile
import time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA = 60003760
CORP = 98000001
CHAR = 1001

OFFICE_ITEM = 5000       # corp Office, sitting AT the station
WRAP_ITEM = 5002         # Asset Safety Wrap, also at the station

conn = db.get_connection()
for type_id, name in [
    (27, "Office"), (60, "Asset Safety Wrap"),
    (100, "Widget Blueprint"), (101, "Gadget Blueprint"), (102, "Sealed Blueprint"),
    (300, "Widget"), (301, "Gadget"), (302, "Sealed Thing"),
    (400, "Widget Parts"), (401, "Gadget Parts"), (402, "Sealed Parts"),
]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))

conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4 - Caldari Navy Assembly Plant', 30000142, 0)", (JITA,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at, corporation_id) "
             "VALUES (?, 'Pilot Alpha', 1, 1, ?, ?)", (CHAR, time.time(), CORP))
conn.execute("INSERT INTO corporations (corporation_id, name, ticker, fetched_at) "
             "VALUES (?, 'CidCo', 'CID', ?)", (CORP, time.time()))

# Three recipes, one material each, so "enough / not enough" is unambiguous.
for bp_type, product_type, material_type, per_run in [
    (100, 300, 400, 100), (101, 301, 401, 10), (102, 302, 402, 5),
]:
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) "
                 "VALUES (?, 1, ?, 1, NULL)", (bp_type, product_type))
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) "
                 "VALUES (?, 1, ?, ?)", (bp_type, material_type, per_run))

# The Office is itself an asset, sitting directly at the station -- that's
# what makes the containment walk terminate at a real place.
conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, location_flag, "
             "location_type, quantity) VALUES (?, ?, 27, ?, 'OfficeFolder', 'station', 1)",
             (OFFICE_ITEM, CORP, JITA))
conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, location_flag, "
             "location_type, quantity) VALUES (?, ?, 60, ?, 'CorpSAG1', 'station', 1)",
             (WRAP_ITEM, CORP, JITA))
# 250 Widget Parts in the Office -> 2 full runs of the Widget Blueprint.
conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, location_flag, "
             "location_type, quantity) VALUES (5001, ?, 400, ?, 'CorpSAG1', 'item', 250)", (CORP, OFFICE_ITEM))
# Plenty of Sealed Parts, so the only reason the sealed blueprint can't be
# built is the wrap it's in.
conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, location_flag, "
             "location_type, quantity) VALUES (5003, ?, 402, ?, 'CorpSAG1', 'item', 9999)", (CORP, OFFICE_ITEM))
# Nothing at all for the Gadget Blueprint.

# All three blueprints are CORP-owned, so ESI reports their location as a
# container's item_id, never a station.
conn.execute("INSERT INTO corporation_blueprints (item_id, corporation_id, type_id, location_id, location_flag, "
             "quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (9100, ?, 100, ?, 'CorpSAG1', -1, 0, 0, -1)", (CORP, OFFICE_ITEM))
conn.execute("INSERT INTO corporation_blueprints (item_id, corporation_id, type_id, location_id, location_flag, "
             "quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (9101, ?, 101, ?, 'CorpSAG1', -1, 0, 0, -1)", (CORP, OFFICE_ITEM))
conn.execute("INSERT INTO corporation_blueprints (item_id, corporation_id, type_id, location_id, location_flag, "
             "quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (9102, ?, 102, ?, 'CorpSAG1', -1, 0, 0, -1)", (CORP, WRAP_ITEM))
conn.commit()
conn.close()

import station_trading as st
st.peek_full_hub_caches = lambda: {}
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0}

import industry_calculator as ic
import app as flaskapp
flaskapp.get_or_refresh_character_data = lambda *a, **k: None

print("=" * 72)
print("A corp blueprint is placed at the station its Office is in")
print("=" * 72)

owned = ic.list_owned_blueprints_for_activity(ic.MANUFACTURING_ACTIVITY_ID, character_id=CHAR)
by_item = {bp["item_id"]: bp for bp in owned}
assert set(by_item) == {9100, 9101, 9102}, sorted(by_item)

widget = by_item[9100]
assert widget["location_id"] == JITA, (
    f"the corp blueprint is still reported at location_id {widget['location_id']} -- that's its Office's "
    f"own item_id, not a station. Nothing else in the app compares against an Office id, so the station "
    f"picker shows a phantom entry and the materials check finds nothing at it."
)
assert "Jita IV - Moon 4" in widget["location_name"], (
    f"location_name is {widget['location_name']!r}; resolving the Office should bring the real station "
    f"name with it, not leave a 'Structure #... (no access)' placeholder."
)
print(f"   9100 -> {widget['location_id']}  {widget['location_name']}")

sealed = by_item[9102]
assert sealed["in_asset_safety"] is True, (
    "a blueprint sitting directly inside an Asset Safety Wrap wasn't flagged. Its location_id IS the "
    "wrap, so asking the asset map about it returns the WRAP's own resolution and the walk starts "
    "above the wrap -- the flag has to come from the container set as well."
)
assert by_item[9100]["in_asset_safety"] is False
print(f"   9102 -> in_asset_safety={sealed['in_asset_safety']} (sealed in a wrap)")

print("=" * 72)
print("Corp materials in that Office count toward its runs")
print("=" * 72)

results = ic.get_buildable_now(CHAR, JITA)
by_type = {r["type_id"]: r for r in results}
assert 100 in by_type, (
    f"the corp blueprint didn't reach the station's results at all: {sorted(by_type)}"
)
assert by_type[100]["max_runs"] == 2, (
    f"expected 2 runs from 250 Widget Parts at 100/run, got {by_type[100]['max_runs']}. Corp stock in "
    f"the Office has to resolve to the same station the blueprint now does, or the blueprint is placed "
    f"correctly and still reads as having no materials."
)
print(f"   Widget Blueprint: max_runs={by_type[100]['max_runs']} (limited by {by_type[100]['limited_by']})")

assert 101 in by_type and by_type[101]["max_runs"] == 0, (
    f"the materials-short blueprint should still be RETURNED by get_buildable_now with max_runs 0 -- "
    f"the data layer keeps the full picture and the route decides what to show: {by_type.get(101)}"
)
assert 102 not in by_type, (
    "the blueprint sealed in an Asset Safety Wrap was offered as buildable. It's owned and its materials "
    "are on hand, but it can't be run until the wrap is delivered and paid for, so this table -- whose "
    "whole claim is 'you can build this right now' -- must leave it out."
)
print(f"   Gadget Blueprint: max_runs=0 (kept by the data layer)")
print(f"   Sealed Blueprint: excluded entirely")

print("=" * 72)
print("The tab lists only what's buildable, and says how many it held back")
print("=" * 72)

client = flaskapp.app.test_client()
resp = client.get(f"/production?activity=buildable&buildable_location_id={JITA}")
assert resp.status_code == 200, resp.status_code
html = resp.get_data(as_text=True)

assert "Widget Blueprint" in html, "the buildable blueprint is missing from the page"
assert "Gadget Blueprint" not in html, (
    "a blueprint that's short a material is still being listed. The maintainer asked for only what he has every "
    "material for, so a row he'd have to go shopping for shouldn't be on this table at all."
)
assert "Sealed Blueprint" not in html
assert "1 other blueprint" in html and "short at least one material" in html, (
    "the page didn't say how many blueprints it filtered out. A blueprint you own silently vanishing "
    "from a list is indistinguishable from a sync failure, which is why the count is shown."
)
assert "Still needed for 1 more run" not in html, (
    "the 'Still needed for 1 more run' column is still on the table. Every row here is fully buildable "
    "now, so a column of materials to go and buy contradicts the one promise this tab makes -- the maintainer read "
    "it as the filter not having worked."
)
assert "Structure #" not in html.split("Buildable Now")[-1][:4000], (
    "a raw Office/structure id is still being rendered as a station in the Buildable Now tab"
)
print("   page lists Widget Blueprint, hides 1, and says so")

print("=" * 72)
print("A station with nothing buildable explains itself")
print("=" * 72)

conn = db.get_connection()
conn.execute("DELETE FROM corporation_assets WHERE item_id = 5001")  # remove the Widget Parts
conn.commit()
conn.close()

resp = client.get(f"/production?activity=buildable&buildable_location_id={JITA}")
html = resp.get_data(as_text=True)
assert "Nothing at this station can be built without buying something first" in html, (
    "with every blueprint short of materials the page fell back to 'owns no blueprints ... at this "
    "station', which is false -- it owns two and can't build either."
)
assert "owns no blueprints with an imported manufacturing recipe" not in html
print("   says nothing is buildable, not that nothing is owned")

print("=" * 72)
print("Turning the corp toggle off removes corp blueprints again")
print("=" * 72)

db.set_corp_assets_enabled(False)
try:
    owned_off = ic.list_owned_blueprints_for_activity(ic.MANUFACTURING_ACTIVITY_ID, character_id=CHAR)
    assert owned_off == [], (
        f"corp blueprints survived the toggle being switched off: {[b['item_id'] for b in owned_off]}"
    )
    assert ic.get_buildable_now(CHAR, JITA) == []
    print("   corp blueprints gone while the toggle is off")
finally:
    db.set_corp_assets_enabled(True)

print()
print("ALL CASES PASSED")
