"""
Typing an install cost on Potential Inventions must update that row
WITHOUT reloading the page.

The maintainer, 2026-11-25: "I was expecting the total to update when I tabbed ...
Why does it require a separate load?" It didn't need to. The overrides
were wired as a plain GET form, so applying them navigated the page --
which discarded the ticked rows and any shopping list built from them.

WHY THE SERVER DOES THE SUM. An install cost does not simply add to a
total: it is amortised over the invention success chance (so it carries
the cost of failed attempts), then composes with the T2 manufacturing
cost, then drives margin and net margin. Recomputing that in JavaScript
would be a second implementation of the same money arithmetic, drifting
from the Python the first time either changed and showing wrong ISK
with nothing to indicate it. The endpoint reuses the same scan the
table was rendered from, and returns PRE-FORMATTED strings so even the
number formatting isn't duplicated.
"""
import re, sys, types, tempfile, json, time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA_STATION = 60003760
JITA_SYSTEM = 30000142

conn = db.get_connection()
for type_id, name in [
    (100, "Widget I Blueprint"), (200, "Widget II Blueprint"),
    (300, "Widget II"), (400, "Widget Parts"), (500, "Datacore - Widgetry"),
]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, ?, 0)",
             (JITA_STATION, "Jita IV - Moon 4 - Caldari Navy Assembly Plant", JITA_SYSTEM))
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (8001, 1001, 100, ?, -1, 10, 20, -1)
""", (JITA_STATION,))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (200, 1, 300, 1, NULL)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (200, 1, 400, 10)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 8, 200, 10, 0.34)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 8, 500, 1)")
now = time.time()
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, 'manufacturing', 0.05, ?)", (JITA_SYSTEM, now))
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, 'invention', 0.02, ?)", (JITA_SYSTEM, now))
conn.commit()
conn.close()

import industry_calculator as ic
tmp_prices = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
tmp_prices.close()
with open(tmp_prices.name, "w", encoding="utf-8") as f:
    json.dump({"built_at": now, "adjusted_price_by_type_id": {"400": 1000.0, "500": 5000.0}}, f)
ic.MARKET_PRICES_CACHE_PATH = tmp_prices.name
test_support.block_market_prices({400: 1000.0, 500: 5000.0})

import station_trading as st
st.peek_full_hub_caches = lambda: {
    "Jita": {
        300: {"liquid": True, "sell": [{"price": 50000.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
        400: {"liquid": True, "sell": [{"price": 1200.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
        500: {"liquid": True, "sell": [{"price": 6000.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
    }
}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}

import app as flaskapp
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()

BPO_TYPE = 100

print("=" * 72)
print("1. The page wires the live update up at all")
print("=" * 72)
page = client.get("/production?activity=potential_inventions&hub=Jita").get_data(as_text=True)
assert f'data-pi-row="{BPO_TYPE}"' in page, (
    "the row carries no id for the script to target -- live updating cannot work")
for field in ("invention_cost", "total_build_cost", "net_margin_pct"):
    assert f'data-pi="{field}"' in page, f"no cell tagged for {field}"
assert "/production/potential_inventions/recost" in page, (
    "the page never calls the recost endpoint, so tabbing out does nothing")
print("   row id, tagged cells and the fetch call are all present")


print("=" * 72)
print("2. The endpoint actually changes the numbers")
print("=" * 72)
base = client.post("/production/potential_inventions/recost",
                   json={"type_id": BPO_TYPE, "install_cost": "", "hub": "Jita"})
assert base.status_code == 200, (base.status_code, base.get_data(as_text=True))
estimate = base.get_json()
assert estimate["override_tag"] == "", estimate

bumped = client.post("/production/potential_inventions/recost",
                     json={"type_id": BPO_TYPE, "install_cost": "9000000", "hub": "Jita"})
assert bumped.status_code == 200, bumped.get_data(as_text=True)
high = bumped.get_json()
assert high["override_tag"] == " (yours)", high
# Everything the endpoint sends has a cell to go in, and every cell a figure:
# the script fills in whatever is tagged, so a name changed on one side only
# leaves an old number on the row.
tagged = set(re.findall(r'data-pi="(\w+)"', page))
sent = {k for k in high if not k.endswith(("_good", "_before_fees"))}
assert tagged == sent, (tagged - sent, sent - tagged)
print(f"   estimated invention cost {estimate['invention_cost']}")
print(f"   with a 9,000,000 override  {high['invention_cost']}")

def isk(text):
    return float(text.replace(",", "").replace("%", ""))

assert isk(high["invention_cost"]) > isk(estimate["invention_cost"]), (
    "a much larger install cost didn't raise the invention cost at all")
assert isk(high["total_build_cost"]) > isk(estimate["total_build_cost"]), (
    "the override never reached the total build cost")
assert isk(high["net_margin"]) < isk(estimate["net_margin"]), (
    "a higher cost must lower the margin")

# The amortisation is the whole reason this isn't done in JavaScript:
# the extra install cost is divided by the success chance, so the
# invention cost rises by MORE than the number typed in. A naive "add it
# to the total" would get this wrong and look plausible.
delta = isk(high["invention_cost"]) - isk(estimate["invention_cost"])
assert delta > 9_000_000, (
    f"invention cost rose by only {delta:,.0f} for a 9,000,000 install cost. "
    "It should rise by MORE, because the cost is amortised over the success "
    "chance -- this is exactly the sum that must not be reimplemented in JS.")
print(f"   cost rose by {delta:,.0f} for a 9,000,000 input (amortised, as it should be)")


print("=" * 72)
print("3. Bad input is refused, not guessed at")
print("=" * 72)
for payload, why in (
    ({"type_id": "nonsense", "hub": "Jita"}, "non-numeric type_id"),
    ({"type_id": BPO_TYPE, "install_cost": "abc", "hub": "Jita"}, "non-numeric cost"),
    ({"type_id": BPO_TYPE, "install_cost": "-5", "hub": "Jita"}, "negative cost"),
):
    r = client.post("/production/potential_inventions/recost", json=payload)
    assert r.status_code == 400, f"{why} was accepted: {r.status_code}"
    assert "error" in r.get_json(), r.get_json()
print("   bad type_id, bad number and negative cost all rejected")

r = client.post("/production/potential_inventions/recost",
                json={"type_id": 999999, "install_cost": "1", "hub": "Jita"})
assert r.status_code == 404, r.status_code
print("   an unknown row reports that it can't be priced")

# A cold cache must say so rather than return zeros that look like real
# figures -- the same absent-is-not-zero rule the rest of the app follows.
st.peek_full_hub_caches = lambda: None
r = client.post("/production/potential_inventions/recost",
                json={"type_id": BPO_TYPE, "install_cost": "1", "hub": "Jita"})
assert r.status_code == 503, (r.status_code, r.get_data(as_text=True))
assert "Prices need loading again" in r.get_json()["error"], r.get_json()
print("   a cold market cache is reported, not rendered as zeros")

print("")
print("ALL LIVE RECOST CASES PASSED")
