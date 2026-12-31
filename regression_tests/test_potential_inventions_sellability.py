"""
Potential Inventions: sellability bands, the second half of the 2026-12-11
change.

scan_potential_inventions carried the same

    if not product_entry or not product_entry.get("liquid"): continue

that scan_manufacturing_opportunities did -- an order-book test standing
in for a demand test, dropping rows with no count and no reason. The maintainer,
after the Opportunities half shipped: "You can fill that gap."

It arguably mattered more here. Invention is paid for up front on a
chance, so "will the thing I'm inventing actually sell" is the question
the whole tab turns on, and a fat margin on an item nobody buys turns an
invention bill into stock you keep.

The ranking rule is deliberately NOT duplicated: both tabs sort through
_sort_by_band_then, so they cannot come to order rows differently while
each looks correct on its own. Case 4 asserts that shared path.
"""
import datetime
import json
import os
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

JITA = 60003760
SYS = 30000142
JITA_REGION = 10000002
CHAR = 1001
INVENTION_ACTIVITY, MANUFACTURING_ACTIVITY = 8, 1

# Four owned BPOs, each inventing into its own T2 blueprint and product,
# one per history state. Margins are arranged so ranking by margin ALONE
# would invert the answer: the only product that sells is the thinnest.
#
#   BPO   T2 blueprint  product      history state
CASES = [
    (100, 200, 300, "sells"),
    (110, 210, 310, "no recorded sales"),
    (120, 220, 320, "not checked"),
    (130, 230, 330, "sells (thin book)"),
]
MATERIAL, DATACORE = 400, 500

PRICES = {
    300: 20_000.0,     # sells, thinnest margin
    310: 900_000.0,    # nobody buys it, fattest margin
    320: 120_000.0,    # never measured
    330: 100_000.0,    # sells, thin order book
    MATERIAL: 1_200.0,
    DATACORE: 6_000.0,
}

conn = db.get_connection()
names = {100: "Alpha I Blueprint", 200: "Alpha II Blueprint", 300: "Alpha II",
         110: "Beta I Blueprint", 210: "Beta II Blueprint", 310: "Beta II",
         120: "Gamma I Blueprint", 220: "Gamma II Blueprint", 320: "Gamma II",
         130: "Delta I Blueprint", 230: "Delta II Blueprint", 330: "Delta II",
         MATERIAL: "Widget Parts", DATACORE: "Datacore - Widgetry"}
for tid, name in names.items():
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (tid, name))
now = time.time()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (?, 'Inventor', 1, 1, ?)", (CHAR, now))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', ?, 0)", (JITA, SYS))
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, "
             "fetched_at) VALUES (?, 'manufacturing', 0.0, ?)", (SYS, now))
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, "
             "fetched_at) VALUES (?, 'invention', 0.0, ?)", (SYS, now))

for item_offset, (bpo, t2bp, product, _state) in enumerate(CASES):
    # The owned BPO.
    conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, "
                 "quantity, material_efficiency, time_efficiency, runs) "
                 "VALUES (?, ?, ?, ?, -1, 10, 20, -1)", (8001 + item_offset, CHAR, bpo, JITA))
    # Invention: BPO -> T2 blueprint, 10 runs at 34%.
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
                 "product_type_id, quantity, probability) VALUES (?, ?, ?, 10, 0.34)",
                 (bpo, INVENTION_ACTIVITY, t2bp))
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
                 "material_type_id, quantity) VALUES (?, ?, ?, 1)",
                 (bpo, INVENTION_ACTIVITY, DATACORE))
    # Manufacturing: T2 blueprint -> product, 1 unit per run.
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
                 "product_type_id, quantity, probability) VALUES (?, ?, ?, 1, NULL)",
                 (t2bp, MANUFACTURING_ACTIVITY, product))
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
                 "material_type_id, quantity) VALUES (?, ?, ?, 10)",
                 (t2bp, MANUFACTURING_ACTIVITY, MATERIAL))

# THE THREE HISTORY STATES, as the storage itself distinguishes them:
# rows + a sync row / a sync row alone / nothing at all.
for day in range(1, 31):
    # Counted back from today, by EVE's clock: only the last 30 days are looked at.
    date = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=day)).date().isoformat()
    conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, "
                 "highest_price, lowest_price, order_count, volume) "
                 "VALUES (?, 300, ?, 20000.0, 21000.0, 19000.0, 40, 250)", (JITA_REGION, date))
    conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, "
                 "highest_price, lowest_price, order_count, volume) "
                 "VALUES (?, 330, ?, 100000.0, 101000.0, 99000.0, 3, 8)", (JITA_REGION, date))
for tid in (300, 330, 310):     # 310 synced with no rows -> measured, nothing sold
    conn.execute("INSERT INTO market_history_sync (region_id, type_id, fetched_at) "
                 "VALUES (?, ?, ?)", (JITA_REGION, tid, now))
conn.commit()
conn.close()

import industry_calculator as ic
tmp_prices = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
tmp_prices.close()
with open(tmp_prices.name, "w", encoding="utf-8") as f:
    json.dump({"built_at": now,
               "adjusted_price_by_type_id": {str(MATERIAL): 1000.0, str(DATACORE): 5000.0}}, f)
ic.MARKET_PRICES_CACHE_PATH = tmp_prices.name

import station_trading as st
# PRODUCT 330 is the illiquid one: liquid False, but it trades. Before this
# change that combination was invisible -- the row was dropped on the flag
# while the sales history said it sells.
st.peek_full_hub_caches = lambda: {"Jita": {
    tid: {"liquid": tid != 330,
          "sell": [{"price": PRICES[tid], "location_id": JITA, "volume_remain": 99999}],
          "buy": []}
    for tid in PRICES}}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}

import standing_orders

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"   OK  {label}")
    else:
        print(f"   FAIL {label}")
        if detail:
            print(f"        {detail}")
        failures.append(label)


print("=" * 72)
print("1. Every history state bands, on the INVENTED product")
print("=" * 72)
rows = ic.scan_potential_inventions("Jita", character_id=CHAR)
assert rows is not None, "the scan reported a cold cache; the fixture's stub didn't take"
by_product = {r["product_type_id"]: r for r in rows}

check("traded history bands 'sells'",
      by_product.get(300, {}).get("sellability") == standing_orders.SELLABILITY_SELLS,
      f"got {by_product.get(300, {}).get('sellability')!r}")
check("synced but empty bands 'no recorded sales'",
      by_product.get(310, {}).get("sellability") == standing_orders.SELLABILITY_NO_SALES,
      f"got {by_product.get(310, {}).get('sellability')!r}")
check("never synced bands 'not checked'",
      by_product.get(320, {}).get("sellability") == standing_orders.SELLABILITY_UNCHECKED,
      f"got {by_product.get(320, {}).get('sellability')!r}")
check("the band is measured on the PRODUCT, not the source BPO or the T2 blueprint",
      abs((by_product.get(300, {}).get("daily_volume") or 0) - 250.0) < 1e-6,
      "250/day was stored against product 300; a band keyed on the blueprint instead would "
      f"find no history at all. Got {by_product.get(300, {}).get('daily_volume')!r}")
check("volume_checked separates the two unknown states",
      by_product.get(310, {}).get("volume_checked") is True
      and by_product.get(320, {}).get("volume_checked") is False,
      f"dead={by_product.get(310, {}).get('volume_checked')!r} "
      f"unknown={by_product.get(320, {}).get('volume_checked')!r}")

print("=" * 72)
print("2. THE DELETION: an illiquid product no longer removes the candidate")
print("=" * 72)
check("the illiquid product still produces a row",
      330 in by_product,
      "is_liquid was False for this product and the candidate vanished. It has 30 days of "
      "recorded sales, so the flag was contradicting the history -- which is the whole problem "
      "with screening demand on an order-book measure.")
check("it bands as selling, because it sells",
      by_product.get(330, {}).get("sellability") == standing_orders.SELLABILITY_SELLS,
      f"got {by_product.get(330, {}).get('sellability')!r}")
check("and it is flagged thin rather than presented as normal",
      by_product.get(330, {}).get("thin_order_book") is True,
      "an invention attempt is paid for up front, so 'this sell value may be one stale order' "
      f"is worth saying. Got {by_product.get(330, {}).get('thin_order_book')!r}")
check("a liquid product is not flagged",
      by_product.get(300, {}).get("thin_order_book") is False,
      f"got {by_product.get(300, {}).get('thin_order_book')!r}")

print("=" * 72)
print("3. Band beats margin, under both sort options")
print("=" * 72)
dead_margin = by_product[310]["net_margin"]
sells_margin = by_product[300]["net_margin"]
assert dead_margin > sells_margin, (
    "fixture no longer tests anything: the never-selling product must carry the FATTER margin, "
    f"or band-first and margin-first agree by accident (dead={dead_margin}, sells={sells_margin})")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as flaskapp
from app_routes import production_routes

for measure in ("net_margin_pct", "net_margin"):
    ranked, counts, _limit = production_routes._ranked_potential_inventions(
        "Jita", measure, "all", CHAR)
    order = [r["product_type_id"] for r in ranked]
    check(f"sorting by {measure}: the seller outranks the fat-margin never-seller",
          order.index(300) < order.index(310),
          f"row order {order}")
    check(f"sorting by {measure}: 'not checked' sits above 'no recorded sales'",
          order.index(320) < order.index(310),
          f"row order {order}")

print("=" * 72)
print("4. Both tabs rank through ONE shared function")
print("=" * 72)
# Not a style assertion. Two copies of this rule is how one tab comes to
# order rows differently from the other with neither looking wrong.
import inspect
src_opp = inspect.getsource(production_routes._ranked_opportunities)
src_pi = inspect.getsource(production_routes._ranked_potential_inventions)
check("neither ranked helper re-implements the sort",
      "_sort_by_band_then" in src_opp and "_sort_by_band_then" in src_pi
      and "sorted(" not in src_opp and "sorted(" not in src_pi,
      "one of them builds its own sort key again")
shared = production_routes._sort_by_band_then(
    [{"sellability": standing_orders.SELLABILITY_NO_SALES, "m": 999.0},
     {"sellability": standing_orders.SELLABILITY_SELLS, "m": 1.0}], "m")
check("and the shared function puts the band first",
      [r["sellability"] for r in shared] == [standing_orders.SELLABILITY_SELLS,
                                             standing_orders.SELLABILITY_NO_SALES],
      f"got {[r['sellability'] for r in shared]}")

print("=" * 72)
print("5. Counts account for every candidate")
print("=" * 72)
ranked, counts, _limit = production_routes._ranked_potential_inventions(
    "Jita", "net_margin_pct", "all", CHAR)
as_dict = dict(counts)
check("the counts sum to the number of candidates scanned",
      sum(as_dict.values()) == len(ranked),
      f"{sum(as_dict.values())} counted vs {len(ranked)} rows")
check("bands are in display order, not alphabetical",
      [b for b, _c in counts] == [standing_orders.SELLABILITY_SELLS,
                                  standing_orders.SELLABILITY_SELDOM,
                                  standing_orders.SELLABILITY_UNCHECKED,
                                  standing_orders.SELLABILITY_NO_SALES],
      f"got {[b for b, _c in counts]}")

print("=" * 72)
print("6. The tab renders the bands, the Sold/day column and the fetch button")
print("=" * 72)
client = flaskapp.app.test_client()
page = client.get("/production?activity=potential_inventions&hub=Jita&pi_limit=all").get_data(as_text=True)
check("the page renders at all",
      'id="potential-inventions-form"' in page, page[-500:])
check("the Sold/day column is present",
      ">Sold/day</th>" in page,
      "matched on the <th>: the words also appear in prose, which is how the Opportunities "
      "version of this assertion passed with the column deleted")
check("the sells band heading is shown",
      ">Sells " in page or "Sells <span" in page)
check("the not-checked band says it is a gap in our data",
      "nobody has looked up whether these sell" in page)
check("the no-recorded-sales band explains why it ranks last",
      "nothing traded in the last 30 days" in page)
check("the measured volume is printed",
      ">250<" in page,
      "the band is coarse; the figure behind it is what separates a trickle from a torrent")
check("the thin-book flag is shown",
      "thin book" in page)
check("the fetch button is wired to the shared route with tab=potential_inventions",
      'name="tab" value="potential_inventions"' in page
      and "/production/opportunities/fetch_history" in page,
      "without the tab field the shared route would fetch for the OTHER tab's rows")
check("the page states nothing is hidden for selling slowly",
      "Slow items are never hidden" in page)
check("and still admits what IS left out",
      "can't be worked out" in page)
# EACH ROW ONCE, not once per band. The row loop lives inside the per-band
# loop, so iterating the whole list renders every row under every heading.
# The Opportunities tab shipped with exactly that bug on 2026-12-11 --
# headings present, counts correct, table three times too long -- and only
# a revert of this loop exposed it.
for bpo, _t2, _product, _state in CASES:
    occurrences = page.count(f'data-pi-row="{bpo}"')
    check(f"candidate {bpo} is rendered exactly once, not once per band",
          occurrences == 1,
          f"appears {occurrences} times -- a full-list loop inside the band loop renders "
          "each row once per band on screen")

print("=" * 72)
print("7. The shared fetch route serves THIS tab, bounded by the error budget")
print("=" * 72)
import market_history
fetched_for = []


def _fake_get_history(region_id, type_id, days=365, force_refresh=False):
    fetched_for.append((region_id, type_id))
    conn = db.get_connection()
    conn.execute("INSERT OR REPLACE INTO market_history_sync (region_id, type_id, fetched_at) "
                 "VALUES (?, ?, ?)", (region_id, type_id, time.time()))
    conn.commit()
    conn.close()
    return []


production_routes.market_history.get_history = _fake_get_history

resp = client.post("/production/opportunities/fetch_history",
                   data={"tab": "potential_inventions", "hub": "Jita",
                         "pi_sort": "net_margin_pct", "pi_limit": "all"})
body = resp.get_data(as_text=True)
check("the route returns a page rather than a 500",
      resp.status_code == 200, f"status {resp.status_code}")
check("it re-rendered the INVENTIONS tab, not Opportunities",
      'id="potential-inventions-form"' in body,
      "the shared route has to come back to the tab that asked, or the button throws the user "
      "onto a different table")
check("it fetched the not-checked product",
      (JITA_REGION, 320) in fetched_for, f"fetched {fetched_for}")
check("it did not re-fetch products that already have history",
      not any(t in (300, 310, 330) for _r, t in fetched_for),
      f"fetched {fetched_for} -- re-asking about measured items spends an error budget that "
      "blocks every ESI endpoint when it runs out")
check("it reports what it did", "Fetched sales history" in body, body[-400:])

conn = db.get_connection()
conn.execute("DELETE FROM market_history_sync WHERE type_id = 320")
conn.commit()
conn.close()
fetched_for.clear()
import esi_client
production_routes.esi_client.error_budget = lambda: {
    "remain": esi_client.ERROR_BUDGET_FLOOR, "seconds_until_reset": 30, "low": True}
resp = client.post("/production/opportunities/fetch_history",
                   data={"tab": "potential_inventions", "hub": "Jita",
                         "pi_sort": "net_margin_pct", "pi_limit": "all"})
body = resp.get_data(as_text=True)
check("a low error budget stops the loop before it fetches anything",
      fetched_for == [], f"fetched {fetched_for} with the budget at the floor")
check("and the page says so rather than reporting success",
      "error budget" in body, body[-400:])

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
print("All potential-invention sellability checks passed.")
