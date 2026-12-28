"""
Corp-hangar BLUEPRINTS. The maintainer, 2026-10-02, asked for corp materials and
corp blueprints together ("Materials and blueprints together").

Seven queries in this app listed or looked up owned blueprints and every
one hardcoded `FROM character_blueprints`. Corp-owned blueprints live in
their own table (Schema.sql explains why they can't just be rows in
character_blueprints -- a corp-owned item has no honest character_id, and
faking one would break the per-character scoping everything else relies
on), so all seven had to move onto the union of the two.

Four of them LIST blueprints, three LOOK ONE UP by item_id. Splitting
that work is how the first draft shipped a corp blueprint that appeared
in the dropdown and then rendered "That blueprint couldn't be found" when
picked -- listable but not selectable. Both halves are covered here.

Covers:
  - all three activity branches of list_owned_blueprints_for_activity
    (manufacturing, ME/TE research, invention) plus
    list_owned_bpos_with_invention_potential;
  - ownership fields: a corp blueprint has character_id/character_name
    None, not a corp name smuggled into a character field, and owner_name
    marks it as corp-owned for display;
  - per-character corp scoping (an alt's holding corp stays separate);
  - get_build_vs_buy / get_research_job / get_invention_job resolving a
    corp blueprint, and scoping its materials and SKILLS to the selected
    character rather than silently falling back to pooled-across-everyone;
  - a corp blueprint from a corp the selected character is NOT in staying
    unresolvable even when its item_id is supplied directly;
  - the duplicate-item_id staleness guard;
  - the toggle, which must hide corp blueprints from listings AND make
    them unselectable;
  - an end-to-end /production render showing a corp blueprint.
"""
import sys
import tempfile
import time

import test_support
test_support.install_stubs()
# THE SUITE MUST NOT TOUCH THE NETWORK, and this file did (2026-12-16).
# get_build_vs_buy below reaches estimate_install_cost -> get_adjusted_prices
# -> esi_client.fetch_market_prices, a real call to ESI. It hid for weeks
# exactly as block_market_prices' own docstring warns: that lookup caches
# to disk, so on a machine that has run the app the cache is warm and
# nothing goes out, while a cold checkout -- every new tester, every CI
# box -- calls CCP from a unit test. Found when the run happened to have
# no cache and no egress; before that it failed once, passed five times,
# and could not be named.
test_support.block_market_prices({400: 10.0, 301: 1_000.0, 302: 1_000.0,
                                  300: 1_000.0})

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA = 60003760
MAIN_CORP = 98000001
ALT_CORP = 98000002

conn = db.get_connection()
for type_id, name in [
    (100, "Personal Widget Blueprint"), (300, "Personal Widget"),
    (101, "Corp Widget Blueprint"), (301, "Corp Widget"),
    (102, "Alt Corp Blueprint"), (302, "Alt Corp Widget"),
    (500, "Corp T1 BPC"), (501, "Corp T2 Blueprint"),
    (400, "Widget Parts"),
]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
now = time.time()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at, corporation_id) "
             "VALUES (1001, 'the maintainer Prime', 1, 1, ?, ?)", (now, MAIN_CORP))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at, corporation_id) "
             "VALUES (1002, 'Alt In Holding Corp', 0, 1, ?, ?)", (now, ALT_CORP))
conn.execute("INSERT INTO corporations (corporation_id, name, ticker, fetched_at) "
             "VALUES (?, 'Main Corp', 'MC', ?)", (MAIN_CORP, now))
conn.execute("INSERT INTO corporations (corporation_id, name, ticker, fetched_at) "
             "VALUES (?, 'Holding Corp', 'HC', ?)", (ALT_CORP, now))
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) "
             "VALUES (30000142, 'manufacturing', 0.05, ?)", (now,))

for bp, prod in [(100, 300), (101, 301), (102, 302)]:
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, "
                 "quantity, probability) VALUES (?, 1, ?, 1, NULL)", (bp, prod))
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, "
                 "quantity) VALUES (?, 1, 400, 10)", (bp,))
# An invention recipe, so the corp BPC shows on the Invention tab and the
# corp BPO shows under invention potential.
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, "
             "quantity) VALUES (500, 8, 400, 2)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, "
             "quantity, probability) VALUES (500, 8, 501, 1, 0.3)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, "
             "quantity, probability) VALUES (101, 8, 501, 1, 0.3)")

# Personal BPO on the main character.
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, "
             "material_efficiency, time_efficiency, runs) VALUES (9001, 1001, 100, ?, -1, 10, 20, -1)", (JITA,))
# Corp BPO + corp BPC in the MAIN corp.
conn.execute("INSERT INTO corporation_blueprints (item_id, corporation_id, type_id, location_id, "
             "location_flag, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (9101, ?, 101, ?, 'CorpSAG1', -1, 8, 16, -1)", (MAIN_CORP, JITA))
conn.execute("INSERT INTO corporation_blueprints (item_id, corporation_id, type_id, location_id, "
             "location_flag, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (9102, ?, 500, ?, 'CorpSAG1', -2, 0, 0, 5)", (MAIN_CORP, JITA))
# Corp BPO in the ALT's holding corp.
conn.execute("INSERT INTO corporation_blueprints (item_id, corporation_id, type_id, location_id, "
             "location_flag, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (9201, ?, 102, ?, 'CorpSAG1', -1, 0, 0, -1)", (ALT_CORP, JITA))
# Materials for the cost functions, personal so a build can be priced.
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, "
             "location_type, quantity) VALUES (7001, 1001, 400, ?, 'Hangar', 'station', 50)", (JITA,))
conn.commit()
conn.close()

import station_trading as st
st.peek_full_hub_caches = lambda: {
    "Jita": {
        300: {"liquid": True, "sell": [{"price": 5000.0, "location_id": JITA, "volume_remain": 9999}], "buy": []},
        301: {"liquid": True, "sell": [{"price": 7000.0, "location_id": JITA, "volume_remain": 9999}], "buy": []},
        400: {"liquid": True, "sell": [{"price": 100.0, "location_id": JITA, "volume_remain": 99999}], "buy": []},
        501: {"liquid": True, "sell": [{"price": 9000.0, "location_id": JITA, "volume_remain": 9999}], "buy": []},
    }
}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}

import industry_calculator as ic
# Same two stubs as test_install_cost_unknown.py / test_net_margin_fees.py:
# get_build_vs_buy lazily syncs ESI industry cost indices and fetches the
# PRODUCT's order book live (that one doesn't go through the shared hub
# cache), and there's no network in this environment.
ic.esi_client.fetch_industry_cost_indices = lambda: []
_PRODUCT_SELL = {300: 5000.0, 301: 7000.0, 501: 9000.0, 400: 100.0}
ic.market_browser.get_item_order_book = lambda type_id, hub_name: {
    "best_sell": _PRODUCT_SELL.get(type_id, 1000.0),
    "best_buy": _PRODUCT_SELL.get(type_id, 1000.0) * 0.9,
}


def labelled(rows):
    return sorted((r["blueprint_name"], r["owner_name"]) for r in rows)


print("=" * 70)
print("Corp blueprints appear in every listing (toggle ON)")
print("=" * 70)

manu = ic.list_owned_blueprints_for_activity(ic.MANUFACTURING_ACTIVITY_ID, character_id=1001)
assert labelled(manu) == [("Corp Widget Blueprint", "Main Corp (corp)"),
                          ("Personal Widget Blueprint", "the maintainer Prime")], labelled(manu)
print(f"OK: Manufacture tab: {labelled(manu)}")

corp_row = next(r for r in manu if r["is_corp_owned"])
assert corp_row["character_id"] is None and corp_row["character_name"] is None, (
    "a corp-owned blueprint must not carry a character_id/character_name -- nobody personally owns it, and "
    f"pretending otherwise breaks per-character scoping downstream. Got {corp_row}"
)
assert corp_row["corporation_id"] == MAIN_CORP
assert corp_row["corporation_name"] == "Main Corp"
assert corp_row["owner_name"] == "Main Corp (corp)", (
    f"owner_name should mark corp ownership explicitly -- a bare corp name reads like an oddly-named "
    f"character, and the distinction matters because anyone with the role can consume a corp blueprint. "
    f"Got {corp_row['owner_name']!r}"
)
assert corp_row["material_efficiency"] == 8, "the corp blueprint's own ME must come through, not the personal one's"
print(f"OK: ownership fields are honest: character_name={corp_row['character_name']!r}, "
      f"owner_name={corp_row['owner_name']!r}")

# ME/TE research: BPOs only, so the corp BPC must be excluded but the corp BPO kept.
me = ic.list_owned_blueprints_for_activity(ic.MATERIAL_EFFICIENCY_ACTIVITY_ID, character_id=1001)
assert labelled(me) == [("Corp Widget Blueprint", "Main Corp (corp)"),
                        ("Personal Widget Blueprint", "the maintainer Prime")], labelled(me)
print(f"OK: Research (ME) tab: {labelled(me)}")

# Invention: BPCs with runs remaining only -- just the corp BPC.
inv = ic.list_owned_blueprints_for_activity(ic.INVENTION_ACTIVITY_ID, character_id=1001)
assert labelled(inv) == [("Corp T1 BPC", "Main Corp (corp)")], labelled(inv)
print(f"OK: Invention tab: {labelled(inv)}")

pot = ic.list_owned_bpos_with_invention_potential(character_id=1001)
assert labelled(pot) == [("Corp Widget Blueprint", "Main Corp (corp)")], labelled(pot)
print(f"OK: Potential Inventions: {labelled(pot)}")

alt_manu = ic.list_owned_blueprints_for_activity(ic.MANUFACTURING_ACTIVITY_ID, character_id=1002)
assert labelled(alt_manu) == [("Alt Corp Blueprint", "Holding Corp (corp)")], labelled(alt_manu)
print(f"OK: the alt sees only its own corp's blueprint: {labelled(alt_manu)}")

pooled = ic.list_owned_blueprints_for_activity(ic.MANUFACTURING_ACTIVITY_ID)
assert len(pooled) == 3, labelled(pooled)
print(f"OK: pooled covers both corps plus the personal one: {labelled(pooled)}")

print("=" * 70)
print("A corp blueprint is SELECTABLE, not just listable")
print("=" * 70)

result = ic.get_build_vs_buy(9101, 1, "Jita", for_character_id=1001)
assert result is not None, (
    "get_build_vs_buy couldn't find the corp blueprint it had just listed. This is the half-feature the "
    "Production page showed as 'That blueprint couldn't be found -- it may not be synced anymore': the four "
    "LISTING queries moved onto the corp union but the three by-item_id LOOKUPS in costing.py didn't."
)
assert result["is_corp_owned"] is True
assert result["owner_name"] == "Main Corp (corp)", result["owner_name"]
assert result["material_efficiency"] == 8
print(f"OK: get_build_vs_buy resolves it -- {result['blueprint_name']}, owner {result['owner_name']}, "
      f"build cost {result['build_cost']:,.2f}")

research = ic.get_research_job(9101, 10, ic.MATERIAL_EFFICIENCY_ACTIVITY_ID, "Jita", for_character_id=1001)
assert research is not None, "get_research_job couldn't resolve the corp BPO"
assert research["is_corp_owned"] is True
print(f"OK: get_research_job resolves it -- owner {research['owner_name']}")

invention = ic.get_invention_job(9102, 1, "Jita", for_character_id=1001)
assert invention is not None, "get_invention_job couldn't resolve the corp BPC"
assert invention["is_corp_owned"] is True
print(f"OK: get_invention_job resolves it -- owner {invention['owner_name']}")

# Materials and skills must follow the SELECTED character, since a corp
# blueprint has no owner of its own. 50 units of type 400 sit on character
# 1001; a 1-run build needs 10, so it should come entirely from stock.
mat_line = next(m for m in result["material_line_items"] if m["type_id"] == 400)
assert mat_line["qty_from_market"] == 0, (
    f"a corp blueprint's materials weren't scoped to the selected character: expected the 10 needed to come "
    f"from character 1001's 50 units on hand, but it wants to buy {mat_line['qty_from_market']}"
)
assert result["skill_gate"] is not None, (
    "skill_gate came back None for a corp blueprint -- with no owning character, the skill check has to fall "
    "back to the selected character, not to nobody"
)
print(f"OK: materials and skills scoped to the selected character "
      f"(0 to buy of {mat_line['quantity']} needed)")

print("=" * 70)
print("Another corp's blueprint stays unresolvable")
print("=" * 70)

leaked = ic.get_build_vs_buy(9201, 1, "Jita", for_character_id=1001)
assert leaked is None, (
    "a blueprint belonging to a corp the selected character is NOT in resolved anyway. item_id arrives from a "
    "query parameter, so a hand-edited or stale ?blueprint_item_id= must not cost out a build that character "
    "couldn't start."
)
print("OK: item_id 9201 (the alt's corp) doesn't resolve for character 1001")

own = ic.get_build_vs_buy(9201, 1, "Jita", for_character_id=1002)
assert own is not None and own["is_corp_owned"], "the alt should still resolve its OWN corp's blueprint"
print("OK: and it does resolve for the alt who is in that corp")

print("=" * 70)
print("Staleness: a blueprint in both tables is listed once")
print("=" * 70)

conn = db.get_connection()
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, "
             "material_efficiency, time_efficiency, runs) VALUES (9102, 1001, 500, ?, -2, 0, 0, 5)", (JITA,))
conn.commit()
conn.close()
inv = ic.list_owned_blueprints_for_activity(ic.INVENTION_ACTIVITY_ID, character_id=1001)
assert len(inv) == 1, (
    f"the same blueprint (item_id 9102) appeared twice because it's mid-move between the personal and corp "
    f"hangars and only one of the two syncs has caught up: {labelled(inv)}"
)
assert inv[0]["owner_name"] == "the maintainer Prime", (
    f"the personal row should win the tie, got {inv[0]['owner_name']!r}"
)
print("OK: listed once, personal row winning")
conn = db.get_connection()
conn.execute("DELETE FROM character_blueprints WHERE item_id = 9102")
conn.commit()
conn.close()

print("=" * 70)
print("The toggle hides them from listings AND makes them unselectable")
print("=" * 70)

db.set_corp_assets_enabled(False)

manu = ic.list_owned_blueprints_for_activity(ic.MANUFACTURING_ACTIVITY_ID, character_id=1001)
assert labelled(manu) == [("Personal Widget Blueprint", "the maintainer Prime")], labelled(manu)
assert ic.list_owned_blueprints_for_activity(ic.INVENTION_ACTIVITY_ID, character_id=1001) == []
assert ic.list_owned_bpos_with_invention_potential(character_id=1001) == []
assert ic.list_owned_blueprints_for_activity(ic.MANUFACTURING_ACTIVITY_ID, character_id=1002) == []
print("OK: all four listings drop corp blueprints")

assert ic.get_build_vs_buy(9101, 1, "Jita", for_character_id=1001) is None, (
    "with the toggle off a corp blueprint must also stop RESOLVING -- otherwise an old bookmarked URL would "
    "still cost out a blueprint the page no longer offers"
)
assert ic.get_research_job(9101, 10, ic.MATERIAL_EFFICIENCY_ACTIVITY_ID, "Jita", for_character_id=1001) is None
assert ic.get_invention_job(9102, 1, "Jita", for_character_id=1001) is None
print("OK: and all three lookups refuse to resolve them")

# The personal blueprint must be entirely unaffected either way.
assert ic.get_build_vs_buy(9001, 1, "Jita", for_character_id=1001) is not None
print("OK: personal blueprints unaffected by the toggle")
db.set_corp_assets_enabled(True)

print("=" * 70)
print("End-to-end: /production renders a corp blueprint")
print("=" * 70)

import app as flaskapp
flaskapp.app.config["TESTING"] = True
db.set_setting(flaskapp.SELECTED_CHARACTER_SETTING_KEY, "1001")
client = flaskapp.app.test_client()

resp = client.get("/production?activity=manufacturing&hub=Jita")
assert resp.status_code == 200, resp.status_code
body = resp.get_data(as_text=True)
assert "Corp Widget Blueprint" in body, "the corp blueprint is missing from the Manufacture dropdown"
assert "Include corp hangar" in body, "the corp toggle checkbox isn't rendered on the Production page"
assert 'name="include_corp_assets"' in body and "checked" in body
print("OK: dropdown lists it and the toggle checkbox renders, ticked")

resp = client.get("/production?activity=manufacturing&hub=Jita&blueprint_item_id=9101")
assert resp.status_code == 200, resp.status_code
body = resp.get_data(as_text=True)
assert "couldn't be found" not in body, (
    "picking the corp blueprint produced the 'couldn't be found' error banner -- listable but not selectable"
)
assert "Owned by Main Corp (corp)" in body, (
    "the detail view should attribute the blueprint to the corp. The template reads result.owner_name, since "
    "result.character_name is correctly None for a corp-owned blueprint."
)
print("OK: detail view renders and attributes it to 'Main Corp (corp)'")

resp = client.post("/settings/include_corp_assets", data={}, follow_redirects=False)
assert resp.status_code in (301, 302), resp.status_code
assert not db.is_corp_assets_enabled(), "POSTing the form with the box unticked should switch the toggle off"
resp = client.get("/production?activity=manufacturing&hub=Jita")
body = resp.get_data(as_text=True)
assert "Corp Widget Blueprint" not in body, "the corp blueprint survived the toggle being switched off"
print("OK: the POST route persists it and the page reflects it immediately")

resp = client.post("/settings/include_corp_assets", data={"include_corp_assets": "on"})
assert db.is_corp_assets_enabled()
print("OK: and ticking it again switches it back on")

print()
print("ALL CASES PASSED")
