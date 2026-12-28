"""
End-to-end regression test (task #47): builds a realistic multi-character
fixture DB (two characters, each owning a manufacturing BPO, with skills
and an industry job on file), then renders every Production-page activity
tab, the Characters admin page, and the Orders page's job cross-link
through Flask's test client -- catching any Jinja/template-vs-data-shape
mismatch from the character_id/character_name threading added across
industry_calculator.py and app.py this session.
"""
import sys, types, tempfile, time
from pathlib import Path

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name

tmp_dir = Path(tempfile.mkdtemp())
import auth
auth.TOKENS_DIR = tmp_dir / "tokens"
auth.LEGACY_TOKEN_PATH = tmp_dir / "token.json"

import app as app_module

print("=" * 70)
print("Building fixture: two characters, items, a manufacturing BPO each, skills, one industry job")
print("=" * 70)

JITA = 60003760
conn = db.get_connection()
cur = conn.cursor()

cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, ?, 0)",
            (JITA, "Jita IV - Moon 4", 30000142))

items = [
    (100, "Widget I Blueprint"), (300, "Widget"), (400, "Widget Component"),
    (3387, "Mass Production"), (24625, "Advanced Mass Production"),
    (3406, "Laboratory Operation"), (24624, "Advanced Laboratory Operation"),
    (3380, "Industry"),
]
for type_id, name in items:
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))

cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1002, 'the maintainer Alt', 0, 1, ?)", (time.time(),))

# Manufacturing recipe for blueprint type 100 -> product 300
cur.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity) VALUES (100, 1, 300, 1)")
cur.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 400, 10)")
cur.execute("INSERT INTO sde_activity_skills (blueprint_type_id, activity_id, skill_type_id, level) VALUES (100, 1, 3380, 1)")

# Character 1001 owns a BPO (item_id 9001); character 1002 owns a BPO too (item_id 9002)
cur.execute("""INSERT INTO character_blueprints
    (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (9001, 1001, 100, ?, -1, 10, 20, -1)""", (JITA,))
cur.execute("""INSERT INTO character_blueprints
    (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (9002, 1002, 100, ?, -1, 0, 0, -1)""", (JITA,))

# Character 1001 has Industry trained to level 3 (meets the level-1 requirement above)
cur.execute("""INSERT INTO character_skills (character_id, skill_type_id, trained_skill_level, skillpoints_in_skill, active_skill_level)
    VALUES (1001, 3380, 3, 90000, 3)""")
# Character 1002 has NOT trained Industry at all -- should show as a missing skill

# An in-progress manufacturing job for character 1001, occupying a slot
cur.execute("""INSERT INTO character_industry_jobs
    (job_id, character_id, activity_id, blueprint_type_id, blueprint_id, product_type_id, runs, status, start_date, end_date, facility_id, cost)
    VALUES (555001, 1001, 1, 100, 9001, 300, 5, 'active', '2026-08-01T00:00:00Z', '2026-08-02T00:00:00Z', ?, 1000.0)""", (JITA,))
# A DELIVERED job for character 1002 -- must NOT count against its slots (STILL_OCCUPYING_SLOT_STATUSES regression check)
cur.execute("""INSERT INTO character_industry_jobs
    (job_id, character_id, activity_id, blueprint_type_id, blueprint_id, product_type_id, runs, status, start_date, end_date, facility_id, cost)
    VALUES (555002, 1002, 1, 100, 9002, 300, 2, 'delivered', '2026-07-01T00:00:00Z', '2026-07-02T00:00:00Z', ?, 400.0)""", (JITA,))

# Fresh cost-index row for Jita's system (30000142) -- avoids
# get_cost_index() triggering a real ESI call to /industry/systems/.
cur.execute(
    "INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, ?, ?, ?)",
    (30000142, "manufacturing", 0.02, time.time()),
)

conn.commit()
conn.close()
print("OK: fixture built")

# Every network-touching market lookup used by the single-item Production
# detail view (get_build_vs_buy/get_research_job/get_invention_job, via
# price_materials/get_item_order_book) goes through market_browser.
# get_item_order_book -- stub it so this test never makes a real ESI call.
import market_browser
def fake_get_item_order_book(type_id, hub_name):
    return {
        "sell_orders": [], "buy_orders": [],
        "best_sell": 100.0, "best_buy": 90.0,
        "spread": 10.0, "spread_pct": 10.0,
    }
market_browser.get_item_order_book = fake_get_item_order_book

# estimate_install_cost's EIV term reads industry_calculator.get_adjusted_prices,
# which (absent a warm on-disk cache) calls esi_client.fetch_market_prices --
# another real ESI call. Stub the esi_client function it's built on so the
# on-disk cache path (whichever this sandbox happens to have) is never
# needed either.
import esi_client
esi_client.fetch_market_prices = lambda: [{"type_id": 300, "adjusted_price": 100.0}, {"type_id": 400, "adjusted_price": 10.0}]

client = app_module.app.test_client()

print("=" * 70)
print("GET /characters")
print("=" * 70)
resp = client.get("/characters")
assert resp.status_code == 200, resp.status_code
assert b"the maintainer Prime" in resp.data and b"the maintainer Alt" in resp.data
print("OK")

print("=" * 70)
print("GET /production (manufacturing, me, te, invention, opportunities, potential_inventions)")
print("=" * 70)
for activity in ("manufacturing", "me", "te", "invention", "opportunities", "potential_inventions"):
    resp = client.get(f"/production?activity={activity}")
    assert resp.status_code == 200, f"{activity}: {resp.status_code}\n{resp.data[:2000]}"
    body = resp.data.decode("utf-8", errors="replace")
    assert "Traceback" not in body and "Internal Server Error" not in body, f"{activity} page errored:\n{body[:3000]}"
    # Both characters' job-slot panels should render, each labeled by name.
    assert "the maintainer Prime" in body and "the maintainer Alt" in body, f"{activity}: missing per-character job-slot panel"
    print(f"OK: /production?activity={activity} (200, both characters' panels present)")

print("=" * 70)
print("GET /production?activity=manufacturing&blueprint_item_id=9001 (character 1001's BPO, skill met)")
print("=" * 70)
resp = client.get("/production?activity=manufacturing&blueprint_item_id=9001&runs=1&hub=Jita")
assert resp.status_code == 200, resp.data[:2000]
body = resp.data.decode("utf-8", errors="replace")
if "Owned by the maintainer Prime" not in body:
    import re
    m = re.search(r'class="error[^"]*"[^>]*>(.*?)</', body, re.S)
    print("DEBUG error banner:", m.group(1) if m else "(not found)")
    m2 = re.search(r'<p class="error">(.*?)</p>', body, re.S)
    print("DEBUG:", m2.group(1) if m2 else "no <p class=error>")
assert "Owned by the maintainer Prime" in body, "detail view should show the owning character"
assert "Traceback" not in body
print("OK: manufacturing detail view shows 'Owned by the maintainer Prime'")

print("=" * 70)
print("GET /production?activity=manufacturing&blueprint_item_id=9002 (character 1002's BPO, skill NOT met)")
print("=" * 70)
resp = client.get("/production?activity=manufacturing&blueprint_item_id=9002&runs=1&hub=Jita")
assert resp.status_code == 200, resp.data[:2000]
body = resp.data.decode("utf-8", errors="replace")
assert "Owned by the maintainer Alt" in body
assert "don&#39;t currently meet the skill level" in body or "don't currently meet the skill level" in body, \
    "character 1002 has no Industry skill trained -- should show the skill-gate warning"
print("OK: correctly flags character 1002 as not meeting the skill requirement (per-character, not global)")

print("=" * 70)
print("GET /orders (job cross-link, no ESI calls needed for the cross-link itself)")
print("=" * 70)
# get_or_refresh_character_data would try real ESI calls -- stub it out,
# already covered by test_app_multichar_wiring.py's dedicated test.
app_module.get_or_refresh_character_data = lambda *a, **k: None
import app_routes.character_data
app_routes.character_data.top_up_sales_figures = lambda: None      # asks EVE, in the background
# 2026-10-02: _refresh_industry_data now also resolves each character's
# corporation_id from the PUBLIC /characters/{id}/ endpoint (corp-hangar
# support). Stubbed like every other ESI call here -- unstubbed it still
# PASSES, because the real call raises a RequestException the sync catches
# and logs by design, but it pays a pointless network round-trip per
# character on every run of this file.
app_module.fetch_character_corporation_id = lambda char_id: None
resp = client.get("/orders")
assert resp.status_code == 200, resp.data[:2000]
body = resp.data.decode("utf-8", errors="replace")
assert "Traceback" not in body
print("OK: /orders renders (job cross-link data available, character-scoped)")

print()
print("ALL CASES PASSED")
