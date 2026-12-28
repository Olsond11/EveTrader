"""
Arbitrage scans what was picked, and nothing else (2026-12-26).

The maintainer: "If I am only comparing against 1 hub, it still seems to scan all of the
hubs", and "I select from Jita to Dodixie. But it is giving me results for
both ways". Both were so. Every hub was loaded, worked out and asked about
whatever was ticked, and the others thrown away at the end: three minutes for
one hub. And From meant "one end of it".

Then, "yes please" to two more: Dodixie is the trade station and not all of
its region, and Station Trading loads the station's hub and not all seven.
"""
import contextlib
import io
import time

import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import arbitrage_calculator as ac
import esi_client
import market_history
import market_universe as mu
import station_trading as st

HUBS = list(mu.HUBS)
HUB_OF = {region: hub for hub, region in mu.HUBS.items()}
ITEMS = list(range(5000, 5150))
NEARBY = 60099999       # some other station, in any of the regions: cheaper to buy at, and dearer to sell to

print("=" * 72)
print("1. Loading some of the hubs asks EVE about those, and forgets nothing")
print("=" * 72)
loaded, saved, logged = [], [], io.StringIO()


async def one_hub(session, region_id, etag_cache, semaphore, *settings):
    loaded.append(HUB_OF[region_id])
    settings[-1].add(f"page of {HUB_OF[region_id]}")
    # Dear at Dodixie, cheap at Hek, and in between everywhere else.
    price = {"Dodixie": 200.0, "Hek": 100.0}.get(HUB_OF[region_id], 150.0)
    here, near = mu.HUB_STATIONS[HUB_OF[region_id]], NEARBY + (HUB_OF[region_id] == "Oursulaert")
    return {t: {"sell": [order(t, price, here)] * 3 + [order(t, price * 0.6, near)] * 3,
                "buy": [order(t, price * 0.7, here, True)] * 3 + [order(t, price * 0.9, near, True)] * 3}
            for t in ITEMS}


def order(type_id, price, station, wanted=False):
    return {"price": price, "volume_remain": 10_000, "location_id": station, "is_buy_order": wanted, "type_id": type_id,
            "min_volume": 1, "order_id": 1}


async def one_page(session, url, params, *rest):
    probed.append(HUB_OF[int(url.split("/markets/")[1].split("/")[0])])
    return [], {}


class Session:
    """Nothing goes out: what it is handed to is stood in for."""
    def __init__(self, **settings):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *problem):
        return False

probed = []
mu.aiohttp.ClientSession = Session
mu.build_hub_cache_async = one_hub
mu._fetch_json_with_etag = one_page
mu._load_etag_cache = lambda: {f"page of {hub}": 1 for hub in HUBS} | {"a page that is gone": 1}
mu._save_etag_cache = lambda cache: saved.append(set(cache))
with contextlib.redirect_stdout(logged):
    got = mu.build_all_hub_caches(hubs=["Hek", "Dodixie"])
assert sorted(got) == sorted(loaded) == ["Dodixie", "Hek"], (list(got), loaded)
assert set(probed) <= {"Dodixie", "Hek"} and probed, ("the page that finds out what is left of the budget is one it needs", probed)
assert "a page that is gone" in saved[-1] and "page of Jita" in saved[-1], "the other hubs' pages are not this scan's to throw away"
assert "Market scan of Dodixie, Hek finished: 2 distinct" in logged.getvalue(), logged.getvalue()
del loaded[:]
with contextlib.redirect_stdout(logged):
    mu.build_all_hub_caches()
assert sorted(loaded) == sorted(HUBS) and saved[-1] == {f"page of {hub}" for hub in HUBS}, "all of them still clears out what is gone"
assert logged.getvalue().splitlines()[-1].startswith("Market scan finished: 7 distinct"), logged.getvalue()
print("   two hubs, two regions; the rest of what is remembered stays")

print("=" * 72)
print("2. What is loaded that way is kept, and is never mistaken for all of it")
print("=" * 72)


def fresh_start():
    st._STATION_HUB_CACHE.update(data=None, expires_at=0.0)
    st._SOME_HUBS.clear()
    ac._HUB_CACHE.update(data=None, expires_at=0.0)
    ac._ROUTE_RESULTS_CACHE.clear()
    del loaded[:]


def quietly(work, *args, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()):
        return work(*args, **kwargs)

fresh_start()
before = time.time()
got, stale_at = quietly(st.get_or_build_hubs, ["Jita", "Dodixie"])
assert sorted(got) == ["Dodixie", "Jita"] == sorted(loaded) and before + 299 < stale_at < time.time() + 301, (stale_at - before)
assert st.peek_full_hub_caches() is None and st.peek_recent_hub_caches() is None, (
    "every other page takes that to be all the hubs: What to start would find nothing at Hek")
st._SOME_HUBS["Dodixie"]["expires_at"] -= 100
del loaded[:]
got, stale_at = quietly(st.get_or_build_hubs, ["Dodixie", "Hek"])
assert loaded == ["Hek"] and sorted(got) == ["Dodixie", "Hek"], ("Dodixie was there already", loaded, list(got))
assert stale_at < time.time() + 201, "as old as the oldest of them"
st._SOME_HUBS["Dodixie"]["expires_at"] = st._SOME_HUBS["Jita"]["expires_at"] = time.time() - 1
del loaded[:]
quietly(st.get_or_build_hubs, ["Dodixie", "Hek"])
assert loaded == ["Dodixie"] and "Jita" not in st._SOME_HUBS, ("five minutes are up, and an old Forge is a lot of memory", loaded)
del loaded[:]
got, stale_at = quietly(st.get_or_build_hubs, HUBS)
assert sorted(loaded) == sorted(HUBS) and got is st.peek_full_hub_caches(), "every hub is the load that all the pages share"
assert stale_at == st._STATION_HUB_CACHE["expires_at"] and not st._SOME_HUBS
del loaded[:]
got, stale_at = quietly(st.get_or_build_hubs, ["Hek"])
assert not loaded and got is st.peek_full_hub_caches() and stale_at == st._STATION_HUB_CACHE["expires_at"], (
    "with all of it here there is nothing to load")
print("   five minutes each, one more hub costs one more, and the shared prices are left as they were")

print("=" * 72)
print("3. A scan")
print("=" * 72)
mu.build_allowed_type_ids = lambda **k: set(ITEMS[1:])         # the first is nothing you'd haul
mu.ensure_item_volumes_cached = lambda allowed: None
ac.get_item_volume = lambda type_id: 1.0
ac.add_names = ac.add_stations = lambda rows: rows
ac.get_effective_fee_rate = lambda: 0.05
ac.get_effective_fee_components = lambda location_id=None: (0.05, 0.01, "stub")
asked = []


def history(region_id, type_id, days=30, max_age=None):
    asked.append((HUB_OF[region_id], type_id))
    return [{"date": "2026-12-20", "average_price": 150.0, "highest_price": 210.0, "lowest_price": 90.0, "volume": 900,
             "order_count": 5}]

market_history.get_history = history
market_history.peek_history = lambda *a, **k: None
market_history.is_fresh = lambda *a, **k: False
said = []


def scan(origin, *targets, both_ways=False, **more):
    del loaded[:], asked[:], said[:]
    ac._DAILY_VOLUME_MEMO.clear()
    return quietly(ac.scan_hub_against_all, origin, 1000, target_hubs=list(targets) or None, both_ways=both_ways,
                   min_order_count=1, min_isk_depth=0, min_fill_value_isk=0,
                   progress_callback=lambda *a, **k: said.append((a, k)), **more)

fresh_start()
got = scan("Hek", "Dodixie")
assert sorted(loaded) == ["Dodixie", "Hek"], ("only the two ends of it", loaded)
assert list(got) == ["Dodixie"] and got["Dodixie"]["outbound"], got.keys()
assert got["Dodixie"]["inbound"] == [] and got["Dodixie"]["inbound_total"] == 0, "from Hek to Dodixie is one way"
assert {hub for hub, _ in asked} == {"Dodixie"}, "how it sells where he sells it is all there is to ask"
assert len(asked) == esi_client.HISTORY_REQUESTS_PER_MINUTE, ("one hub gets a minute's worth, with no waiting", len(asked))
assert got["Dodixie"]["not_checked"] == len(ITEMS) - 1 - len(asked)
messages = [a[3] for a, k in said]
assert messages[0] == "Loading the prices at Hek and Dodixie...", messages
assert [(k["hub_done"], k["hub_total"]) for a, k in said if a[2] == "scanning"] == [(0, 1), (1, 1)], "done once it is done"
print("   one hub, one way: two hubs loaded, one scanned, and a minute's worth of questions about it")

route = got["Dodixie"]["outbound"][0]
assert (route["buy_location_id"], route["sell_location_id"]) == (mu.HUB_STATIONS["Hek"], mu.HUB_STATIONS["Dodixie"]), (
    "Hek and Dodixie are their trade stations, not what is six jumps from them", route)
assert route["avg_buy_price"] == 100.0 and 199 < route["sell_unit_price"] < 200, route
at_once = scan("Hek", "Dodixie", exit_mode=ac.EXIT_INSTANT)["Dodixie"]["outbound"][0]
assert at_once["sell_location_id"] == mu.HUB_STATIONS["Dodixie"] and at_once["avg_sell_price"] == 140.0, at_once
import market_browser
market_browser.fetch_region_order_book = lambda region_id, type_id: [
    order(type_id, 5.0, mu.HUB_STATIONS[HUB_OF[region_id]]), order(type_id, 3.0, NEARBY),
    order(type_id, 2.0, mu.HUB_STATIONS[HUB_OF[region_id]], True), order(type_id, 4.0, NEARBY, True)] if region_id != mu.HUBS["Hek"] else [
    order(type_id, 3.0, NEARBY)]
mu.ensure_station_names_cached = lambda ids: None
prices = {h["hub"]: h for h in market_browser.get_item_order_book_all_hubs(5000)["hub_summary"]}
assert (prices["Jita"]["best_sell"], prices["Jita"]["best_buy"], prices["Jita"]["spread_pct"]) == (5.0, 2.0, 60.0), prices["Jita"]
assert prices["Hek"]["best_sell"] is None and prices["Hek"]["best_buy"] is None and not prices["Hek"]["unavailable"], (
    "nothing for sale at the station is not Hek failing to answer", prices["Hek"])
print("   bought and sold at the trade stations themselves, and so are the prices along the bottom")

got = scan("Hek", "Dodixie")
assert not loaded and not asked and got["Dodixie"]["outbound"], "the same again is there already"
got = scan("Hek", "Dodixie", "Jita")
assert loaded == ["Jita"], ("one more hub", loaded)
assert list(got) == ["Jita", "Dodixie"], "in the order of the hubs"
assert [a[3] for a, k in said][0] == "Loading the prices at Hek, Jita and Dodixie..."
got = scan("Hek", "Jita")
assert not loaded and not asked and list(got) == ["Jita"], ("already compared: only what was asked for comes back", list(got))
for held in (ac._HUB_CACHE, *st._SOME_HUBS.values()):
    held["expires_at"] = time.time() - 1
scan("Hek", "Jita")
assert sorted(loaded) == ["Hek", "Jita"] and asked, ("five minutes later it is worked out from new prices", loaded)
scan("Hek", "Dodixie", "Jita")
got = scan("Dodixie", "Hek", both_ways=True)
assert not got["Hek"]["outbound"] and got["Hek"]["inbound"], "it is dearer at Dodixie, so the trade is the way back"
assert not loaded and len(asked) == esi_client.HISTORY_REQUESTS_PER_MINUTE // 2, ("both ways share the minute", len(asked))
assert scan("Dodixie", "Hek")["Hek"]["inbound"] == [], "one way is not served what both ways found"
print("   what is loaded and compared is kept, and handed out as it was asked for")

fresh_start()
got = scan("Hek")
assert sorted(loaded) == sorted(HUBS) and list(got) == [hub for hub in HUBS if hub != "Hek"], list(got)
assert said[0][0][3] == "Loading the prices at every hub..."
assert [k["hub_done"] for a, k in said if a[2] == "scanning"][::2] == [0, 1, 2, 3, 4, 5], "counted as they are finished"
each = {hub: len([1 for at, _ in asked if at == hub]) for hub, _ in asked}
assert set(each.values()) == {ac.HISTORY_LOOKUPS_EACH_WAY}, ("many hubs, a few questions each", each)
snapshots = [list(k["results_snapshot"]) for a, k in said if k.get("results_snapshot")]
assert [len(s) for s in snapshots] == [1, 2, 3, 4, 5, 6], "each hub shows as it comes in"
assert list(scan("Hek", "Hek")) == list(got), "ticking only the hub he is at is no choice, so it is every hub"
assert list(scan("Hek", "Dodixie", "Nowhere")) == ["Dodixie"]
fresh_start()
scan("Hek", "Jita", "Amarr", "Rens")
assert said[0][0][3] == "Loading the prices at 4 hubs..." and len(loaded) == 4, said[0]
print("   nothing picked is every hub")

status = ac.get_hub_cache_status()
assert 0 <= status["age_seconds"] < 5, status
ac._HUB_CACHE["expires_at"] -= 120
assert 119 < ac.get_hub_cache_status()["age_seconds"] < 125
fresh_start()
assert ac.get_hub_cache_status()["age_seconds"] is None
print("   and the page knows how old the prices are")

print("=" * 72)
print("4. Station Trading")
print("=" * 72)
import standing_orders
others = []
st._verify_hub_station = lambda hub: None
st.get_effective_fee_components = lambda location_id=None: (0.05, 0.01, "stub")
st._add_item_names = lambda rows: rows
st._get_liquidity_stats = lambda region_id, type_id: (50.0, 5000.0)
standing_orders.find_standing_candidates = lambda hub, **k: {"results": [], "at": sorted(st.orders_at(hub))[:1]}
mu.get_location_system_id = lambda station: 1
mu.get_systems_within_jumps = lambda system, jumps: {1: 0, 2: 2, 3: 3, 4: 3}
mu.get_stations_in_systems = lambda systems: [NEARBY, NEARBY + 1, NEARBY + 2]
mu.ensure_system_regions_cached = lambda systems: None
mu.get_system_region = {2: mu.HUBS["Dodixie"], 3: mu.HUBS["Oursulaert"], 4: 10000068}.get
mu.build_region_caches = lambda regions, **k: others.append(set(regions)) or {10000068: {
    ITEMS[0]: {"sell": [order(ITEMS[0], 50.0, NEARBY + 2)] * 3, "buy": []}}}
conn = st.get_connection()
for station, system in ((NEARBY, 2), (NEARBY + 1, 3), (NEARBY + 2, 4)):
    conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, ?, 0)", (station, f"Near {system}", system))
conn.commit()
conn.close()
fresh_start()
before = time.time()
got = quietly(st.scan_station_trading, "Dodixie")
assert sorted(loaded) == ["Dodixie", "Oursulaert"] and others == [{10000068}], (
    "the station's hub, and what Quick haul can reach from it", loaded, others)
assert got["standing"]["at"] == ITEMS[:1] and got["margin"]["results"] and not got["margin"].get("error")
assert got["haul"]["results"][0]["nearby_location_id"] == NEARBY + 2 and got["haul"]["total_found"] == 2 * len(ITEMS) + 1, (
    "every one of the three regions is looked at", got["haul"]["total_found"], got["haul"]["results"][0])
assert before - 1 <= got["prices_at"] <= time.time() + 1, got["prices_at"]
del loaded[:]
quietly(st.scan_station_trading, "Dodixie")
assert not loaded, "again within five minutes: nothing to load"
assert st.peek_recent_hub_caches() is None
print("   one station, one hub; and the one next door when it is close enough to haul from")

print("=" * 72)
print("5. The form")
print("=" * 72)
import app as flaskapp
import app_routes.scans as scans
asked_for = []
done = []


def stand_in(origin, cargo, target_hubs=None, both_ways=None, **more):
    asked_for.append((origin, target_hubs, both_ways))
    return {hub: {"outbound": [], "inbound": [], "outbound_total": 0, "inbound_total": 0, "not_checked": 0}
            for hub in target_hubs if hub != origin}

scans.scan_hub_against_all = stand_in
client = flaskapp.app.test_client()


def send(**form):
    client.post("/arbitrage/scan", data=form)
    for _ in range(200):
        if client.get("/arbitrage/status").get_json()["status"] != "running":
            break
        time.sleep(0.02)
    return client.get("/arbitrage").get_data(as_text=True)


def ticked(page):
    return [hub for hub in HUBS if f'name="target_hubs" value="{hub}" checked' in page]

page = client.get("/arbitrage").get_data(as_text=True)
assert ticked(page) == HUBS and 'name="both_ways">' in page, "every hub, one way, to begin with"
page = send(origin_hub="Jita", target_hubs=["Dodixie"])
assert asked_for[-1] == ("Jita", ["Dodixie"], False), asked_for
assert ticked(page) == ["Dodixie"] and 'name="both_ways">' in page and 'id="route-way"' not in page
assert "Nothing is worth hauling from Jita to Dodixie right now." in page
page = send(origin_hub="Jita", target_hubs=["Dodixie", "Jita"], both_ways="on")
assert asked_for[-1] == ("Jita", ["Jita", "Dodixie"], True), asked_for
assert ticked(page) == ["Jita", "Dodixie"] and 'name="both_ways" checked>' in page, (
    "the hub he is at keeps its tick: he may start from another one next")
assert "Nothing is worth hauling from Jita to Dodixie, or back, right now." in page
page = send(origin_hub="Jita")
assert asked_for[-1] == ("Jita", HUBS, False) and ticked(page) == HUBS and "from Jita to those hubs right now." in page
print("   says where from and where to, and comes back as he left it")

print("ALL CASES PASSED")
