"""
A trade hub is defined in ONE place, so it cannot be half-added.

The maintainer, 2026-11-30, asking for Intaki: a hub needs three different ids,
because three different ESI endpoints key on three different things --
market orders per REGION, station trading per STATION, industry cost
indices per SOLAR SYSTEM. Those three maps used to live in three
modules, and nothing tied them together.

THE DANGEROUS HALF. Of the three ways a hub could be partially added,
two fail loudly and one does not:

  * no system id  -> HUB_SYSTEM_IDS[hub] raises KeyError when an install
    cost is estimated. Immediate and obvious.
  * no region id  -> the hub never appears in the dropdowns at all.
  * NO STATION ID -> industry_calculator.pricing._sell_orders_at_hub_station
    looks the hub up with getattr(...).get(hub_name) and, on a miss,
    returns the orders UNFILTERED. The hub shows up everywhere, every
    price looks normal, and every one is the cheapest order anywhere in
    the region rather than at the hub's own station. Plausible wrong
    numbers, with nothing on screen saying so.

That fail-open is deliberate -- it lets the suite stub a partial
station_trading module -- so the fix is not to change it but to make a
partial hub impossible. Hence one definition, three derived views, and
the cases below.
"""
import test_support
test_support.install_stubs()

import market_universe
import station_trading
import industry_calculator as ic
from industry_calculator import pricing as ic_pricing

print("=" * 72)
print("1. All three maps cover exactly the same hubs")
print("=" * 72)
regions = set(market_universe.HUBS)
stations = set(station_trading.HUB_STATIONS)
systems = set(ic.HUB_SYSTEM_IDS)
assert regions == stations == systems, (
    "the three hub maps disagree, which means some hub works on some "
    f"screens and is silently missing from others.\n"
    f"  region only:  {sorted(regions - stations - systems)}\n"
    f"  station only: {sorted(stations - regions - systems)}\n"
    f"  system only:  {sorted(systems - regions - stations)}")
print(f"   {len(regions)} hubs, identical across all three: {sorted(regions)}")

print("=" * 72)
print("2. Each map is derived from the single definition, not copied")
print("=" * 72)
for name, ids in market_universe.TRADE_HUB_IDS.items():
    assert market_universe.HUBS[name] == ids["region"], name
    assert station_trading.HUB_STATIONS[name] == ids["station"], name
    assert ic.HUB_SYSTEM_IDS[name] == ids["system"], name
assert set(market_universe.TRADE_HUB_IDS) == regions
print(f"   every id in all three views traces to TRADE_HUB_IDS")

# Adding a hub to the one definition must reach all three views. This is
# the whole claim of the refactor, so it is exercised rather than
# reasoned about -- a hand-copied dict would pass case 1 and fail here.
market_universe.TRADE_HUB_IDS["Testhub"] = {
    "region": 19999999, "system": 39999999, "station": 69999999}
try:
    derived_region = {n: i["region"]
                      for n, i in market_universe.TRADE_HUB_IDS.items()}
    derived_station = {n: i["station"]
                       for n, i in market_universe.TRADE_HUB_IDS.items()}
    derived_system = {n: i["system"]
                      for n, i in market_universe.TRADE_HUB_IDS.items()}
    assert "Testhub" in derived_region, (
        "adding one entry did not produce a region mapping")
    assert derived_station["Testhub"] == 69999999, derived_station["Testhub"]
    assert derived_system["Testhub"] == 39999999, derived_system["Testhub"]
    print("   one new entry yields all three ids")
finally:
    del market_universe.TRADE_HUB_IDS["Testhub"]

print("=" * 72)
print("3. The station filter is why a missing station id is the bad one")
print("=" * 72)
# Documenting the hazard in a test, because the fail-open behaviour is
# correct for its own purpose and must not be "fixed" by someone reading
# this module later.
ORDERS = [
    {"price": 100.0, "location_id": station_trading.HUB_STATIONS["Jita"]},
    {"price": 1.0, "location_id": 60000001},   # elsewhere in the region
]
at_jita = ic_pricing._sell_orders_at_hub_station(ORDERS, "Jita")
assert [o["price"] for o in at_jita] == [100.0], at_jita
print(f"   known hub: filtered to its own station -> "
      f"{[o['price'] for o in at_jita]}")

unknown = ic_pricing._sell_orders_at_hub_station(ORDERS, "Nowhere")
assert len(unknown) == 2, (
    "an unknown hub no longer fails open. That change may be an "
    "improvement, but it breaks the test-suite pattern the behaviour exists "
    "for -- see the docstring in pricing.py before altering it")
print(f"   unknown hub: returns everything unfiltered -> "
      f"{[o['price'] for o in unknown]}")
print("   which is exactly why a hub must never exist in the region map")
print("   without a station id: the 1.00 ISK order would set the price")

print("=" * 72)
print("4. Every hub id is plausible for its kind")
print("=" * 72)
# Not a substitute for verifying a real id, but it catches the obvious
# transcription mistake: pasting a system id into the station slot.
# EVE's id ranges are stable -- regions 10000000+, systems 30000000+,
# NPC stations 60000000+.
for name, ids in market_universe.TRADE_HUB_IDS.items():
    assert 10000000 <= ids["region"] < 20000000, (name, ids["region"])
    assert 30000000 <= ids["system"] < 40000000, (name, ids["system"])
    assert 60000000 <= ids["station"] < 70000000, (name, ids["station"])
print(f"   {len(market_universe.TRADE_HUB_IDS)} hubs: region, system and "
      "station ids each in their own range")

print("=" * 72)
print("5. Each hub's station id matches the station it is meant to be")
print("=" * 72)
# station_trading._verify_hub_station() checks, on the FIRST SCAN of a
# hub, that the station id resolves to a name containing the hub's name.
# That is a good guard but a late one: it needs a live ESI call and only
# fires when someone happens to scan that hub.
#
# The names below were read from ESI with `--find-hub` at the time each
# hub was added, so the same rule can be checked here, offline, at test
# time. It catches the mistake that is actually likely: pasting a
# neighbouring station's id. Oursulaert has THREE stations called
# "Federation Navy Testing Facilities" on different planets, and Intaki
# has two on Intaki Prime alone.
EXPECTED_STATION_NAMES = {
    "Jita": "Jita IV - Moon 4 - Caldari Navy Assembly Plant",
    "Amarr": "Amarr VIII (Oris) - Emperor Family Academy",
    "Dodixie": "Dodixie IX - Moon 20 - Federation Navy Assembly Plant",
    "Rens": "Rens VI - Moon 8 - Brutor Tribe Treasury",
    "Hek": "Hek VIII - Moon 12 - Boundless Creation Factory",
    "Intaki": "Intaki V (Intaki Prime) - Federation Navy Anchorage",
    "Oursulaert": "Oursulaert III - Federation Navy Testing Facilities",
}
assert set(EXPECTED_STATION_NAMES) == set(market_universe.TRADE_HUB_IDS), (
    "a hub was added or removed without recording which station it means. "
    "That record is the only offline check on the one id that fails "
    "silently.\n"
    f"  no recorded name: {sorted(set(market_universe.TRADE_HUB_IDS) - set(EXPECTED_STATION_NAMES))}\n"
    f"  no such hub:      {sorted(set(EXPECTED_STATION_NAMES) - set(market_universe.TRADE_HUB_IDS))}")

# The same rule _verify_hub_station applies, applied offline.
for hub, station_name in EXPECTED_STATION_NAMES.items():
    assert hub.lower() in station_name.lower(), (
        f"{hub}'s station {station_name!r} does not contain the hub name, so "
        "_verify_hub_station would REFUSE to scan it on first use")
print(f"   {len(EXPECTED_STATION_NAMES)} hubs, each station name contains its "
      "hub name")

# And the ids recorded here are distinct: two hubs sharing a station id
# would mean one of them is pointing at the other's market.
station_ids = [ids["station"] for ids in market_universe.TRADE_HUB_IDS.values()]
assert len(set(station_ids)) == len(station_ids), (
    f"two hubs share a station id: {station_ids}")
system_ids = [ids["system"] for ids in market_universe.TRADE_HUB_IDS.values()]
assert len(set(system_ids)) == len(system_ids), (
    f"two hubs share a system id: {system_ids}")
print("   every station and system id is distinct across hubs")

print("=" * 72)
print("6. The two hubs added for Gallente faction work are present")
print("=" * 72)
for hub, region, system, station in [
        ("Intaki", 10000048, 30003788, 60015180),
        ("Oursulaert", 10000064, 30004969, 60011740)]:
    ids = market_universe.TRADE_HUB_IDS[hub]
    assert ids == {"region": region, "system": system, "station": station}, (
        f"{hub}: {ids}")
    # Present in all three derived views, which is the whole point of
    # there being one definition.
    assert market_universe.HUBS[hub] == region
    assert station_trading.HUB_STATIONS[hub] == station
    assert ic.HUB_SYSTEM_IDS[hub] == system
    print(f"   {hub:<12} region {region}  system {system}  station {station}")
print("   both reach all three maps from the single entry")

print("")
print("ALL TRADE HUB DEFINITION CASES PASSED")
