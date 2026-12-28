"""
The LP Store tab: picker, button-then-render, and recording runs.

WHY THIS TAB IS "BUTTON, THEN RENDER". Ranking a store prices every
offer -- around 320 for Federation Navy -- and where the shared hub
snapshot is cold that is a live ESI call each. Doing that on navigation
would fire the whole scan again every time the hub dropdown changed.
So the scan must run ONLY on an explicit ask, and the first case below
is that promise: landing on the tab must not price anything.

THE SECOND THING ASSERTED IS THE BAR. The maintainer, 2026-11-26: "Treat 1LP as
1000isk for conversion." The first live run of the CLI put an offer at
the top on 39 ISK/LP -- positive, best of five, and about 4% of what he
says a point is worth. A ranked table with no bar on it quietly implies
its own first row is worth buying.
"""
import tempfile
import time

import test_support
test_support.install_stubs()
test_support.block_item_names()
# /markets/prices/ feeds the install-cost estimate, caches to disk, and is
# therefore unusually good at hiding: on a machine that has run the app
# for real the cache is warm and no request goes out, so the network scan
# comes back clean while a cold checkout calls ESI. Without this the
# build route fails here and the offer lands in unrankable for a reason
# that has nothing to do with the offer.
test_support.block_market_prices({100: 1_000_000.0, 300: 40_000_000.0,
                                  400: 5.0})

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA = 60003760
SYS = 30000142
CORP = 1000120
BP, PRODUCT, MATERIAL = 100, 300, 400

conn = db.get_connection()
for tid, name in [(BP, "Vexor Navy Issue Blueprint"), (PRODUCT, "Vexor Navy Issue"),
                  (MATERIAL, "Tritanium")]:
    conn.execute("INSERT OR REPLACE INTO items (type_id, name) VALUES (?, ?)", (tid, name))
# Enough SDE rows that the page renders the tab rather than the
# "importing data" banner, which is what /production shows while the
# static export is still loading.
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
             "product_type_id, quantity, probability) VALUES (?, 1, ?, 1, NULL)",
             (BP, PRODUCT))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
             "material_type_id, quantity) VALUES (?, 1, ?, 100)", (BP, MATERIAL))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', ?, 0)", (JITA, SYS))
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, "
             "fetched_at) VALUES (?, 'manufacturing', 0.0, ?)", (SYS, time.time()))
conn.commit()
conn.close()

# hub=Jita is passed EXPLICITLY on every request below. The app's
# default hub on a fresh database is Dodixie, and this fixture's market
# cache only holds Jita -- so without it the route priced at a hub with
# no data and every offer fell into unrankable for a reason that had
# nothing to do with the offer.
db.store_lp_corporations([{"corporation_id": CORP, "name": "Federation Navy"}])
db.set_lp_isk_rate(1000.0)

import standing_orders
# The fixture item has no stored sales history, which now means its row
# is grouped as "not checked" and does NOT earn the "beats your LP rate"
# badge -- an offer nobody has established sells is not a confirmed buy.
# The cases below are about the page's plumbing, so give it a traded
# history; the suppression is asserted on its own at the end.
standing_orders.daily_volume_detail = (
    lambda region_id, type_id, **kw: {"volume": 500.0, "checked": True,
                                      "days": 30})

import station_trading as st
st.peek_full_hub_caches = lambda: {"Jita": {
    MATERIAL: {"liquid": True, "sell": [{"price": 5.0, "location_id": JITA,
                                         "volume_remain": 9999999}], "buy": []},
    PRODUCT: {"liquid": True, "sell": [{"price": 40_000_000.0, "location_id": JITA,
                                        "volume_remain": 99}], "buy": []},
}}

import esi_client
priced_calls = []
OFFERS = [
    {"offer_id": 4337, "type_id": BP, "quantity": 1, "lp_cost": 100_000,
     "isk_cost": 20_000_000, "required_items": []},
]


def _offers(corporation_id):
    priced_calls.append(corporation_id)
    return list(OFFERS)


esi_client.fetch_loyalty_store_offers = _offers

import app as flaskapp
client = flaskapp.app.test_client()

print("=" * 72)
print("1. Landing on the tab prices NOTHING")
print("=" * 72)
page = client.get("/production?activity=lp_store&hub=Jita").get_data(as_text=True)
assert "LP store" in page, "the tab didn't render"
assert "Rank this store" in page, "no button to run the scan"
assert not priced_calls, (
    f"the store was priced on page load ({len(priced_calls)} fetches) -- "
    "navigating to the tab, or changing the hub, would spend seconds of ESI "
    "calls on a store the user may not have meant to select")
print("   tab renders, 0 store fetches on load")

# Selecting a corporation without pressing the button must also be free.
client.get(f"/production?activity=lp_store&hub=Jita&lp_corporation_id={CORP}")
assert not priced_calls, (
    f"picking a corporation priced the store ({len(priced_calls)} fetches)")
print("   picking a corporation: still 0 fetches")

print("=" * 72)
print("2. The button ranks it, and the bar is on the page")
print("=" * 72)
page = client.get(
    f"/production?activity=lp_store&hub=Jita&lp_corporation_id={CORP}&rank=1"
).get_data(as_text=True)
assert priced_calls, "pressing the button didn't price the store"
assert "Federation Navy" in page, page[-600:]
assert "1,000 ISK" in page, (
    "the configured LP value isn't shown -- without it a positive ISK/LP "
    "reads as a win when it can be 4% of what a point is worth")
assert "4337" in page, "the offer id isn't shown, so runs can't be recorded"
print(f"   ranked after {len(priced_calls)} fetch(es), bar shown on the page")

print("=" * 72)
print("3. An offer with no recorded runs is listed, with a form to fix it")
print("=" * 72)
assert "Not ranked" in page, "the unrankable list is missing"
assert "recorded for this offer" in page, page[-900:]
assert 'action="/production/lp_runs"' in page, (
    "no form to record the runs -- the reason text tells the user what is "
    "wrong and gives them no way to put it right")
print("   listed as not ranked, with an inline form to record runs")

print("=" * 72)
print("4. Saving runs records them per OFFER and returns a ranked view")
print("=" * 72)
resp = client.post("/production/lp_runs", data={
    "lp_corporation_id": str(CORP), "hub": "Jita", "offer_id": "4337",
    "runs": "1", "material_efficiency": "0"})
assert resp.status_code in (200, 302), resp.status_code
record = db.get_lp_offer_runs(CORP, 4337)
assert record is not None, "the run count wasn't saved"
assert record["runs_per_copy"] == 1, record
assert record["blueprint_type_id"] == BP, (
    f"the blueprint type was stored as {record['blueprint_type_id']}, not "
    f"{BP} -- it must be resolved from the live store, not taken from the "
    "posted form, where it is a number nothing has checked")
print(f"   stored: offer 4337 -> {record['runs_per_copy']} run, "
      f"blueprint {record['blueprint_type_id']} resolved server-side")
location = resp.headers.get("Location", "")
assert "rank=1" in location, (
    "saving didn't return to a ranked view -- the whole point of recording "
    "the runs is to see the offer ranked")
assert "hub=Jita" in location, (
    f"the hub was dropped from the redirect ({location!r}) -- the user would "
    "land back on the app's default hub, which is a different market, and the "
    "store they were reading would silently re-price somewhere else")
print(f"   redirected back to a ranked view, hub preserved: {location}")

print("=" * 72)
print("5. Now ranked, and judged against the bar")
print("=" * 72)
page = client.get(
    f"/production?activity=lp_store&hub=Jita&lp_corporation_id={CORP}&rank=1"
).get_data(as_text=True)
assert "Nothing here clears" in page, (
    "this offer returns far under 1,000 ISK/LP and the page must say so "
    "rather than presenting its best row as a buy")
print("   the page states plainly that nothing clears the bar")

# Raising the offer's value must flip that verdict, so the message is
# driven by the figures and not pinned on.
db.set_lp_isk_rate(1.0)
page = client.get(
    f"/production?activity=lp_store&hub=Jita&lp_corporation_id={CORP}&rank=1"
).get_data(as_text=True)
assert "Nothing here clears" not in page, (
    "the 'nothing clears' warning is unconditional -- it must follow the "
    "configured bar, or it is decoration")
assert "beats your LP rate" in page, page[-900:]
print("   bar lowered to 1 ISK/LP -> the row is marked as beating it")
db.set_lp_isk_rate(1000.0)

print("=" * 72)
print("6. An item with no sales history gets no 'beats your LP rate' badge")
print("=" * 72)
# The maintainer, 2026-11-29: "A lot of these are ranked high, but they have
# virtually no sales history [...] they don't sell." The badge is the
# page's strongest endorsement, so it must require evidence of demand,
# not just arithmetic.
db.set_lp_isk_rate(1.0)        # the row clears the bar easily
standing_orders.daily_volume_detail = (
    lambda region_id, type_id, **kw: {"volume": None, "checked": False,
                                      "days": 0})
page = client.get(
    f"/production?activity=lp_store&hub=Jita&lp_corporation_id={CORP}&rank=1"
).get_data(as_text=True)
assert "not checked" in page, (
    "the row's group isn't shown, so the reordering is invisible")
assert "beats your LP rate" not in page, (
    "a row whose item has NO sales history was badged as beating the LP "
    "rate -- the badge has to require evidence of demand, not arithmetic")
assert "Nothing with recorded sales clears" in page, (
    "the page should say the bar is cleared only by unverified rows, which "
    "is neither a yes nor a no")
print("   clears the bar, no badge, and the page says why")

# Measured as not selling: the group changes and still no badge.
standing_orders.daily_volume_detail = (
    lambda region_id, type_id, **kw: {"volume": None, "checked": True,
                                      "days": 0})
page = client.get(
    f"/production?activity=lp_store&hub=Jita&lp_corporation_id={CORP}&rank=1"
).get_data(as_text=True)
assert "no recorded sales" in page, page[-700:]
assert "beats your LP rate" not in page, (
    "a row measured as not selling was badged anyway")
print("   measured as not selling: grouped as such, still no badge")

# With recorded sales the badge comes back, so it is the demand evidence
# doing the work rather than the badge simply being broken.
standing_orders.daily_volume_detail = (
    lambda region_id, type_id, **kw: {"volume": 500.0, "checked": True,
                                      "days": 30})
page = client.get(
    f"/production?activity=lp_store&hub=Jita&lp_corporation_id={CORP}&rank=1"
).get_data(as_text=True)
assert "beats your LP rate" in page, (
    "with recorded sales the badge must appear -- otherwise the two "
    "assertions above pass because the badge never renders at all")
print("   with recorded sales the badge returns")
db.set_lp_isk_rate(1000.0)

print("=" * 72)
print("6b. Prices up to an hour old still rank the store, and say how old")
print("=" * 72)
# 2026-12-23. After five minutes every offer was priced by itself instead,
# one call each, until the budget for that ran out -- so saving a run count
# a little later came back with most of the store unranked.
import market_browser


def _no_live_prices(*a, **k):
    raise AssertionError("asked the market for one item while the app still had it")


fresh, st.peek_full_hub_caches = st.peek_full_hub_caches, lambda: None
live, market_browser.get_item_order_book = market_browser.get_item_order_book, _no_live_prices
st._STATION_HUB_CACHE.update(data=fresh(), expires_at=time.time() - 25 * 60 + st._STATION_CACHE_TTL_SECONDS)
page = client.get(
    f"/production?activity=lp_store&hub=Jita&lp_corporation_id={CORP}&rank=1"
).get_data(as_text=True)
assert "beats your LP rate" in page or "Nothing here clears" in page, page[-900:]
age = int(page.split('id="prices-age" data-seconds="')[1].split('"')[0])
assert 1500 <= age < 1560, age
st.peek_full_hub_caches, market_browser.get_item_order_book = fresh, live
print("   ranked from what the app had, 25 minutes old and saying so")

print("=" * 72)
print("7. A store that fails to rank costs its table, not the page")
print("=" * 72)
# Same bargain as the material-buying tab: this is an addition to a page
# whose other tabs are the reason it exists.
def _boom(corporation_id):
    raise RuntimeError("ESI said no")


esi_client.fetch_loyalty_store_offers = _boom
resp = client.get(f"/production?activity=lp_store&hub=Jita&lp_corporation_id={CORP}&rank=1")
assert resp.status_code == 200, (
    f"a failed store scan returned {resp.status_code} -- it must not take the "
    "page down with it")
page = resp.get_data(as_text=True)
assert "Could not rank that store" in page, page[-600:]
assert "ESI said no" in page, "the actual reason isn't shown"
print("   page still renders, with the reason stated")
esi_client.fetch_loyalty_store_offers = _offers

print("")
print("ALL LP STORE ROUTE CASES PASSED")
