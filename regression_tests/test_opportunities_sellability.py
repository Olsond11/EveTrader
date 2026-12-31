"""
Opportunities: does the product actually SELL, and does that outrank margin?

The maintainer, 2026-12-11: "There are high margin % items that rarely sell and
some items may not sell for a lot but they sell a large quantity. Can you
think of a way to factor that into what we have built?"

Margin is ISK per build with no time in it, so on its own the tab ranked
a 300% margin that moves twice a month above a 4% one that moves daily.
Rows are now grouped by whether the product is recorded as having sold at
all, and the chosen measure orders rows inside a group.

THE OTHER HALF OF THIS CHANGE IS A DELETION. The scan used to start with

    if not product_entry or not product_entry.get("liquid"): continue

and is_liquid counts ORDERS and sums ISK depth -- the order book, what
people are asking for, not what anyone bought. So it answered a different
question from the one it was gating on, and answered it silently: no
count, no reason, nothing on screen. Case 2 below is that drop staying
gone, which matters more than the ordering: a row you cannot see cannot
be ranked, and this is the one table whose job is "what's worth building".

WHAT IS DELIBERATELY NOT ASSERTED. That any particular item is a good
buy. The bands say which rows are comparable, not which are worth doing.
"""
import datetime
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

# Four blueprints, one per case. The margins are chosen so that ranking by
# margin ALONE would invert the answer: the only seller is the thinnest
# margin on the board.
BP_SELLS, PROD_SELLS = 100, 300          # traded history            -> sells
BP_DEAD, PROD_DEAD = 110, 310            # synced, nothing traded    -> no recorded sales
BP_UNKNOWN, PROD_UNKNOWN = 120, 320      # never synced              -> not checked
BP_THIN, PROD_THIN = 130, 330            # traded, but a thin book   -> sells + flag
MATERIAL = 400

# Product sell prices. build cost is ~100 ISK of material per run (1 unit
# per run) plus a zero install cost, so these set the margins directly.
PRICES = {
    PROD_SELLS: 110.0,       # thinnest margin, and the only one that sells
    PROD_DEAD: 5_000.0,      # fattest margin, and nobody buys it
    PROD_UNKNOWN: 1_000.0,
    PROD_THIN: 900.0,
    MATERIAL: 100.0,
}

conn = db.get_connection()
for tid, name in [(BP_SELLS, "Sells Blueprint"), (PROD_SELLS, "Sells Widget"),
                  (BP_DEAD, "Dead Blueprint"), (PROD_DEAD, "Dead Widget"),
                  (BP_UNKNOWN, "Unknown Blueprint"), (PROD_UNKNOWN, "Unknown Widget"),
                  (BP_THIN, "Thin Blueprint"), (PROD_THIN, "Thin Widget"),
                  (MATERIAL, "Tritanium")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (tid, name))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', ?, 0)", (JITA, SYS))
now = time.time()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (?, 'Builder', 1, 1, ?)", (CHAR, now))
# Cost index 0.0 pins the install cost, so margins are the material spread
# and nothing else -- see test_opportunities_per_run_revenue for why this
# matters (otherwise the rows are ranked against today's live market).
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, "
             "fetched_at) VALUES (?, 'manufacturing', 0.0, ?)", (SYS, now))
for bp, prod in [(BP_SELLS, PROD_SELLS), (BP_DEAD, PROD_DEAD),
                 (BP_UNKNOWN, PROD_UNKNOWN), (BP_THIN, PROD_THIN)]:
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
                 "product_type_id, quantity, probability) VALUES (?, 1, ?, 1, NULL)", (bp, prod))
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
                 "material_type_id, quantity) VALUES (?, 1, ?, 1)", (bp, MATERIAL))
    conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, "
                 "quantity, material_efficiency, time_efficiency, runs) "
                 "VALUES (?, ?, ?, ?, -1, 0, 0, -1)", (9000 + bp, CHAR, bp, JITA))

# THE THREE HISTORY STATES, built as the real storage distinguishes them
# (market_history.peek_history: rows vs no rows vs never synced).
#
#   PROD_SELLS   rows, volume > 0            -> "sells"
#   PROD_THIN    rows, volume > 0            -> "sells"
#   PROD_DEAD    a sync row, NO history rows -> "no recorded sales"
#   PROD_UNKNOWN nothing at all              -> "not checked"
for day in range(1, 31):
    # Counted back from today, by EVE's clock: only the last 30 days are looked at.
    date = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=day)).date().isoformat()
    conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, "
                 "highest_price, lowest_price, order_count, volume) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                 (JITA_REGION, PROD_SELLS, date, 110.0, 120.0, 100.0, 40, 500))
    conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, "
                 "highest_price, lowest_price, order_count, volume) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                 (JITA_REGION, PROD_THIN, date, 900.0, 950.0, 880.0, 3, 20))
for tid in (PROD_SELLS, PROD_THIN, PROD_DEAD):
    conn.execute("INSERT INTO market_history_sync (region_id, type_id, fetched_at) "
                 "VALUES (?, ?, ?)", (JITA_REGION, tid, now))
conn.commit()
conn.close()

import station_trading as st
st.peek_full_hub_caches = lambda: {"Jita": {
    tid: {"liquid": tid != PROD_THIN,
          "sell": [{"price": PRICES[tid], "location_id": JITA, "volume_remain": 999999}],
          "buy": []}
    for tid in (PROD_SELLS, PROD_DEAD, PROD_UNKNOWN, PROD_THIN, MATERIAL)}}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}

test_support.block_market_prices({tid: PRICES[tid] for tid in PRICES})

import industry_calculator as ic
ic.market_browser.get_item_order_book = lambda t, h: {
    "best_sell": PRICES.get(t, 1000.0), "best_buy": PRICES.get(t, 1000.0) * 0.9,
    "sell_orders": [{"price": PRICES.get(t, 1000.0), "location_id": JITA,
                     "volume_remain": 999999}]}
ic.esi_client.fetch_industry_cost_indices = lambda: []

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
print("1. Each history state lands in its own band")
print("=" * 72)
opps = ic.scan_manufacturing_opportunities("Jita", character_id=CHAR)
assert opps is not None, "the scan reported a cold cache; the fixture's stub didn't take"
by_product = {o["product_type_id"]: o for o in opps}

check("a product with traded history bands 'sells'",
      by_product.get(PROD_SELLS, {}).get("sellability") == standing_orders.SELLABILITY_SELLS,
      f"got {by_product.get(PROD_SELLS, {}).get('sellability')!r}")
check("history synced but empty bands 'no recorded sales'",
      by_product.get(PROD_DEAD, {}).get("sellability") == standing_orders.SELLABILITY_NO_SALES,
      f"got {by_product.get(PROD_DEAD, {}).get('sellability')!r}")
check("never synced bands 'not checked', NOT 'no recorded sales'",
      by_product.get(PROD_UNKNOWN, {}).get("sellability") == standing_orders.SELLABILITY_UNCHECKED,
      "an item the app has never looked at must not be reported as measured and dead -- "
      f"got {by_product.get(PROD_UNKNOWN, {}).get('sellability')!r}")
check("the measured volume is carried, not just the band",
      abs((by_product.get(PROD_SELLS, {}).get("daily_volume") or 0) - 500.0) < 1e-6,
      f"got {by_product.get(PROD_SELLS, {}).get('daily_volume')!r}; a three-way band can't "
      "tell 2 units a week from 2,000 a day, so the figure has to survive")
check("volume_checked separates the two unknown states",
      by_product.get(PROD_DEAD, {}).get("volume_checked") is True
      and by_product.get(PROD_UNKNOWN, {}).get("volume_checked") is False,
      f"dead={by_product.get(PROD_DEAD, {}).get('volume_checked')!r} "
      f"unknown={by_product.get(PROD_UNKNOWN, {}).get('volume_checked')!r}")

print("=" * 72)
print("2. THE DELETION: a thin order book no longer removes the row")
print("=" * 72)
check("the illiquid product still produces a row",
      PROD_THIN in by_product,
      "is_liquid was False for this product and the row vanished. That silent skip is the "
      "behaviour this change removed -- it hid candidates on a basis the user could not see, "
      "using a signal that measures standing orders rather than sales.")
check("and it is flagged as thin rather than presented as normal",
      by_product.get(PROD_THIN, {}).get("thin_order_book") is True,
      f"got {by_product.get(PROD_THIN, {}).get('thin_order_book')!r} -- the sell price may be a "
      "single stale order, which is worth saying even though it is no longer disqualifying")
check("a liquid product is not flagged",
      by_product.get(PROD_SELLS, {}).get("thin_order_book") is False,
      f"got {by_product.get(PROD_SELLS, {}).get('thin_order_book')!r}")

print("=" * 72)
print("3. Band beats margin, under BOTH sort options")
print("=" * 72)
# The fixture is built so margin alone inverts the answer: PROD_DEAD has
# ~50x the margin of PROD_SELLS and sells nothing.
dead_margin = by_product[PROD_DEAD]["net_margin"]
sells_margin = by_product[PROD_SELLS]["net_margin"]
assert dead_margin > sells_margin, (
    "fixture no longer tests anything: the never-selling item must have the FATTER margin, "
    f"else band-first and margin-first agree by accident (dead={dead_margin}, sells={sells_margin})")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as flaskapp
from app_routes import production_routes

for measure in ("net_margin_pct", "net_margin"):
    rows, band_counts, _limit = production_routes._ranked_opportunities(
        "Jita", measure, "all", CHAR)
    order = [r["product_type_id"] for r in rows]
    check(f"sorting by {measure}: the seller outranks the fat-margin never-seller",
          order.index(PROD_SELLS) < order.index(PROD_DEAD),
          f"row order {order} -- ranking by {measure} alone would put {PROD_DEAD} first, which is "
          "the complaint that prompted this")
    check(f"sorting by {measure}: 'not checked' sits above 'no recorded sales'",
          order.index(PROD_UNKNOWN) < order.index(PROD_DEAD),
          "a measured zero is a fact about the item, an unmeasured one is a fact about us -- "
          f"row order {order}")

print("=" * 72)
print("4. Within a band, the chosen measure still decides the order")
print("=" * 72)
# Two sellers, so the measure has something to order. PROD_THIN has the
# wider margin of the two; it must come first inside the sells band.
rows, _counts, _limit = production_routes._ranked_opportunities("Jita", "net_margin", "all", CHAR)
sells_band = [r["product_type_id"] for r in rows
              if r["sellability"] == standing_orders.SELLABILITY_SELLS]
check("the band is not a flat list -- margin orders rows inside it",
      sells_band == [PROD_THIN, PROD_SELLS],
      f"got {sells_band}; PROD_THIN has the wider margin of the two sellers, so the measure "
      "must still rank it first. If this list were in fixture order the sort would be doing nothing")

print("=" * 72)
print("5. The counts account for every scanned row")
print("=" * 72)
rows, band_counts, _limit = production_routes._ranked_opportunities("Jita", "net_margin_pct", "all", CHAR)
counts = dict(band_counts)
check("every band appears, including empty ones",
      set(counts) >= set(standing_orders.SELLABILITY_ORDER),
      f"got {sorted(counts)} -- an absent band and an empty one read identically on screen, "
      "and only one of them is a statement about the data")
check("the counts sum to the number of rows scanned",
      sum(counts.values()) == len(rows),
      f"{sum(counts.values())} counted vs {len(rows)} rows -- the page says 'nothing is hidden' "
      "on the strength of this")
check("bands are listed in display order, not alphabetically",
      [b for b, _c in band_counts] == [standing_orders.SELLABILITY_SELLS,
                                       standing_orders.SELLABILITY_SELDOM,
                                       standing_orders.SELLABILITY_UNCHECKED,
                                       standing_orders.SELLABILITY_NO_SALES],
      f"got {[b for b, _c in band_counts]} -- alphabetical order would lead with "
      "'no recorded sales', which is the one thing that must not head this table")
# A band this module has never heard of must still be counted, or the
# "nothing hidden" line silently under-reports.
spiked = production_routes._band_counts(
    [{"sellability": standing_orders.SELLABILITY_SELLS}, {"sellability": "something new"}])
check("an unrecognised band is counted too, after the known ones",
      sum(c for _b, c in spiked) == 2 and [b for b, _c in spiked][-1] == "something new",
      f"got {spiked}")

print("=" * 72)
print("6. The page renders the bands and the Sold/day figure")
print("=" * 72)
client = flaskapp.app.test_client()
page = client.get("/production?activity=opportunities&hub=Jita&opp_limit=all").get_data(as_text=True)
check("the sells band heading is on the page",
      "Sells <span" in page or ">Sells " in page,
      "the grouping has to be visible, or the user cannot tell why the order changed")
check("the not-checked band is labelled as a gap in our data, not a verdict",
      "nobody has looked up whether these sell" in page,
      "'not checked' is only honest if the page says what it means")
check("the no-recorded-sales band explains why it is last",
      "nothing traded in the last 30 days" in page)
check("the Sold/day column is present",
      ">Sold/day</th>" in page,
      "matched on the <th> rather than the bare words: 'Sold/day' also appears in the "
      "explanatory note under the table, so a looser check passed with the column deleted "
      "(found by revert-testing this very assertion)")
check("the measured volume is printed",
      ">500<" in page,
      "the band is coarse; the figure behind it is what separates a trickle from a torrent")
check("the thin-book flag is shown",
      "thin book" in page)
check("the page states that nothing is hidden for selling slowly",
      "Slow items are never hidden" in page)
check("and still admits what IS left out",
      "left out only when it can't be priced" in page,
      "rows with no priceable material or install cost are still omitted; claiming "
      "'nothing hidden' without that caveat overstates it")
# EACH ROW ONCE, not once per band. The row loop sits inside the per-band
# loop, so iterating the whole list instead of the band's own rows renders
# every row under every heading. That shipped on 2026-12-11 and no
# assertion here caught it -- the headings were present, the counts were
# right, and the table was three times too long. Found by revert-testing
# the Potential Inventions copy of the same loop.
for tid in (PROD_SELLS, PROD_DEAD, PROD_UNKNOWN, PROD_THIN):
    item_id = 9000 + {PROD_SELLS: BP_SELLS, PROD_DEAD: BP_DEAD,
                      PROD_UNKNOWN: BP_UNKNOWN, PROD_THIN: BP_THIN}[tid]
    occurrences = page.count(f'name="runs_{item_id}"')
    check(f"product {tid} is rendered exactly once, not once per band",
          occurrences == 1,
          f"appears {occurrences} times -- with 3 bands on screen a full-list loop inside "
          "the band loop renders it 3 times")

print("=" * 72)
print("7. The fetch-history route runs, and only for not-checked rows")
print("=" * 72)
# EXECUTED, not just imported. A route that references a module nobody
# imported fails only when it is actually called -- exactly how
# --find-hub shipped broken, where a broad except then reported the
# NameError as "Couldn't resolve 'Intaki'".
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
                   data={"hub": "Jita", "opp_sort": "net_margin_pct", "opp_limit": "all"})
body = resp.get_data(as_text=True)
check("the route returns a page rather than a 500",
      resp.status_code == 200,
      f"status {resp.status_code}")
check("it fetched the not-checked product",
      (JITA_REGION, PROD_UNKNOWN) in fetched_for,
      f"fetched {fetched_for}")
check("it did NOT re-fetch products that already have history",
      not any(t in (PROD_SELLS, PROD_THIN, PROD_DEAD) for _r, t in fetched_for),
      f"fetched {fetched_for} -- re-asking about items already measured spends ESI's error "
      "budget for nothing, and that budget blocks every endpoint when it runs out")
check("it reports what it did",
      "Fetched sales history" in body,
      body[-400:])

# THE BUDGET STOP. ESI answers 420 on every endpoint once an app overruns
# 100 errors in 60s, so a bulk loop that spends the budget takes the rest
# of the app down with it.
conn = db.get_connection()
conn.execute("DELETE FROM market_history_sync WHERE type_id = ?", (PROD_UNKNOWN,))
conn.commit()
conn.close()
fetched_for.clear()
import esi_client
production_routes.esi_client.error_budget = lambda: {
    "remain": esi_client.ERROR_BUDGET_FLOOR, "seconds_until_reset": 30, "low": True}
resp = client.post("/production/opportunities/fetch_history",
                   data={"hub": "Jita", "opp_sort": "net_margin_pct", "opp_limit": "all"})
body = resp.get_data(as_text=True)
check("a low error budget stops the loop before it fetches anything",
      fetched_for == [],
      f"fetched {fetched_for} with the budget at the floor")
check("and the page says so rather than reporting success",
      "error budget" in body,
      body[-400:])

print("=" * 72)
print("A blueprint that is in a job says so (2026-12-22)")
print("=" * 72)
# combine_opportunities_by_blueprint has handled this since 2026-10-26, and
# its test passed, on rows the test made up. The real rows never said it.
conn = db.get_connection()
conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, blueprint_type_id, "
             "blueprint_id, runs, status, start_date, end_date) VALUES "
             "(1, ?, 4, ?, ?, 1, 'active', '2026-12-20T00:00:00Z', '2027-01-20T09:30:00Z')",
             (CHAR, BP_SELLS, 9000 + BP_SELLS))
conn.commit()
conn.close()
rows = {o["blueprint_type_id"]: o for o in ic.combine_opportunities_by_blueprint(
    ic.scan_manufacturing_opportunities("Jita", character_id=CHAR))}
check("the busy one is marked, with when it comes back",
      rows[BP_SELLS]["all_copies_in_use"] and rows[BP_SELLS]["in_use_until"] == "2027-01-20T09:30:00Z",
      rows[BP_SELLS])
check("the others are not", not any(o["in_use_copies"] for t, o in rows.items() if t != BP_SELLS))
body = client.get("/production?activity=opportunities&hub=Jita&opp_limit=all").get_data(as_text=True)
check("and the page can't be asked to start it",
      "first free 2027-01-20 09:30" in body and body.count("installed in a job right now") == 1)

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
print("All sellability checks passed.")
