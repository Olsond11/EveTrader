"""
The Settings blueprint-cost form must carry Material Efficiency through
to the database.

WHY THIS TEST EXISTS. material_efficiency was added to the table and to
db.set_blueprint_acquisition_cost before the form had a field for it, so
every copy recorded through the UI was stored at ME 0 regardless of what
was printed on the actual blueprint. ME 0 costs more materials than any
other value, so the error was in the safe direction for build cost -- but
lp_store.py divides profit by LP to rank loyalty-store offers, and an
offer costed at the wrong ME is RANKED wrong. A silently-dropped form
field is the kind of fault that leaves the screen looking entirely
correct, which is why the round trip is asserted rather than eyeballed.

The second case is the one that actually bites: a form field that exists
in the HTML but is never read by the route still renders, still accepts
input, and still stores 0.
"""
import tempfile

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

BP_TYPE = 100
NAME = "Dominix Navy Issue Blueprint"

conn = db.get_connection()
conn.execute("INSERT OR REPLACE INTO items (type_id, name) VALUES (?, ?)",
             (BP_TYPE, NAME))
conn.commit()
conn.close()

import app as flaskapp
client = flaskapp.app.test_client()

print("=" * 72)
print("1. ME typed into the form reaches the database")
print("=" * 72)
resp = client.post("/settings/blueprint_cost", data={
    "blueprint_name": NAME, "lp_cost": "50000", "isk_cost": "30000000",
    "runs_per_copy": "5", "material_efficiency": "4",
    "source": "Federation Navy LP store"})
assert resp.status_code in (200, 302), resp.status_code

record = db.get_blueprint_acquisition_cost(BP_TYPE)
assert record is not None, "the copy cost wasn't saved at all"
print(f"   stored: {record['runs_per_copy']} runs, ME {record['material_efficiency']}")
assert record["material_efficiency"] == 4, (
    f"ME came back as {record['material_efficiency']}, not the 4 that was "
    "submitted -- the form field isn't wired to the route")

print("=" * 72)
print("2. The field is read from the form, not defaulted")
print("=" * 72)
# Re-submitting the same blueprint at a different ME must change the
# stored value. If the route ignored the field, BOTH submissions would
# store the same number and case 1 alone could pass on a hardcoded 4.
resp = client.post("/settings/blueprint_cost", data={
    "blueprint_name": NAME, "lp_cost": "50000", "isk_cost": "30000000",
    "runs_per_copy": "5", "material_efficiency": "10", "source": ""})
assert resp.status_code in (200, 302), resp.status_code
record = db.get_blueprint_acquisition_cost(BP_TYPE)
assert record["material_efficiency"] == 10, (
    f"ME stayed at {record['material_efficiency']} after submitting 10 -- "
    "the route is ignoring the submitted value")
print(f"   resubmitted at ME 10, stored ME {record['material_efficiency']}")

print("=" * 72)
print("3. An omitted field is 0, not a crash")
print("=" * 72)
# Older bookmarks and any form posted before this field existed won't
# include it. ME 0 is the honest reading of "not stated" here, because
# it is what an un-researched bought copy actually is.
resp = client.post("/settings/blueprint_cost", data={
    "blueprint_name": NAME, "lp_cost": "1", "isk_cost": "1",
    "runs_per_copy": "1", "source": ""})
assert resp.status_code in (200, 302), resp.status_code
record = db.get_blueprint_acquisition_cost(BP_TYPE)
assert record["material_efficiency"] == 0, record
print("   absent field stored as ME 0")

print("=" * 72)
print("4. The settings page shows the stored ME")
print("=" * 72)
# Stored but never displayed is the same fault wearing a different hat:
# there would be no way to notice a copy recorded at the wrong ME.
db.set_blueprint_acquisition_cost(BP_TYPE, lp_cost=50_000, isk_cost=30_000_000,
                                  runs_per_copy=5, material_efficiency=7,
                                  source="Federation Navy LP store")
page = client.get("/settings").get_data(as_text=True)
assert ">ME<" in page or "ME</th>" in page, "no ME column on the settings page"
# The ATTRIBUTES, not a bare substring search. A first draft of this
# test asserted only that "material_efficiency" appeared somewhere in
# the page, and that passed with the input renamed, because the
# <label for="material_efficiency"> still matched -- a label pointing
# at an element that no longer exists.
assert 'name="material_efficiency"' in page, "no ME input on the settings form"
assert 'id="material_efficiency"' in page, (
    "the ME label has nothing to point at -- the input lost its id")
assert ">7<" in page, (
    "the stored ME 7 isn't rendered anywhere -- stored but invisible is the "
    "same fault as not stored, since a copy recorded at the wrong ME could "
    "never be spotted")
print("   ME column, input and the stored value 7 all present")

print("")
print("ALL BLUEPRINT COST ME FIELD CASES PASSED")
