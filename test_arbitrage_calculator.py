import arbitrage_calculator as ac
from pytest import MonkeyPatch


def test_calculate_arbitrage_from_cache_rejects_non_positive_trade(monkeypatch):
    monkeypatch.setattr(ac, "get_item_volume", lambda type_id: 1)

    origin_sell = [
        {"price": 100.0, "volume_remain": 10},
        {"price": 105.0, "volume_remain": 10},
    ]
    dest_buy = [
        {"price": 90.0, "volume_remain": 10},
        {"price": 95.0, "volume_remain": 10},
    ]

    result = ac.calculate_arbitrage_from_cache(
        1234,
        origin_sell,
        dest_buy,
        cargo_m3=10,
        fee_rate=0.01,
    )

    assert result is None


def test_calculate_arbitrage_from_cache_rejects_tiny_positive_trade(monkeypatch):
    monkeypatch.setattr(ac, "get_item_volume", lambda type_id: 1)

    origin_sell = [
        {"price": 100.0, "volume_remain": 10},
        {"price": 105.0, "volume_remain": 10},
    ]
    dest_buy = [
        {"price": 103.0, "volume_remain": 10},
        {"price": 102.0, "volume_remain": 10},
    ]

    result = ac.calculate_arbitrage_from_cache(
        1234,
        origin_sell,
        dest_buy,
        cargo_m3=10,
        fee_rate=0.01,
    )

    assert result is None


def test_calculate_arbitrage_from_cache_rejects_thin_market_depth(monkeypatch):
    monkeypatch.setattr(ac, "get_item_volume", lambda type_id: 1)

    origin_sell = [
        {"price": 100.0, "volume_remain": 10},
        {"price": 105.0, "volume_remain": 10},
    ]
    dest_buy = [
        {"price": 150.0, "volume_remain": 1},
        {"price": 149.0, "volume_remain": 1},
    ]

    # Only 2 units are fillable (capped by dest_buy's thin depth), worth
    # ~200 ISK -- far under MIN_FILL_VALUE_ISK, so this should be rejected
    # as too thin to be a viable arbitrage trade.
    result = ac.calculate_arbitrage_from_cache(
        1234,
        origin_sell,
        dest_buy,
        cargo_m3=20,
        fee_rate=0.01,
    )

    assert result is None


def test_calculate_arbitrage_from_cache_fill_gate_is_isk_value_not_unit_count(monkeypatch):
    # Regression test for the fill-gate redesign: a low-volume/high-value
    # "module-like" item with only a handful of fillable units but a large
    # ISK value should PASS, even though the unit count is tiny -- this is
    # exactly the case the old unit-count-vs-reference-cargo ratio (needing
    # ~33 units of a 30 m3/unit item) used to reject regardless of margin.
    monkeypatch.setattr(ac, "get_item_volume", lambda type_id: 30)  # module-sized, not bulk cargo

    origin_sell = [
        {"price": 5_000_000.0, "volume_remain": 3, "location_id": 60003760},
    ]
    dest_buy = [
        {"price": 6_000_000.0, "volume_remain": 3, "location_id": 60008494},
    ]

    # cargo_m3=5000 -> max_units_by_cargo = 5000 // 30 = 166, but the real
    # order books only have 3 units on each side -- a ~2% fill against
    # that headroom, which the old 20%-of-reference-cargo ratio rejected.
    result = ac.calculate_arbitrage_from_cache(
        1234,
        origin_sell,
        dest_buy,
        cargo_m3=5000,
        fee_rate=0.01,
    )

    assert result is not None, "a thin-unit-count but high-ISK-value trade should now pass the fill gate"
    assert result["max_units"] == 3
    # 3 units * 5,000,000 = 15,000,000 ISK moved -- comfortably over
    # MIN_FILL_VALUE_ISK (250,000), which is the whole point of the fix.
    assert result["total_cost"] == 15_000_000.0


def test_calculate_arbitrage_from_cache_rejects_low_isk_value_even_with_many_units(monkeypatch):
    # The flip side of the above: plenty of UNITS but each one is nearly
    # worthless, so the total ISK value moved is still below the floor.
    # Confirms the new gate isn't just "more units always pass" -- it's
    # genuinely keyed on value, not count.
    monkeypatch.setattr(ac, "get_item_volume", lambda type_id: 0.01)  # tiny/unit, e.g. ammo

    origin_sell = [
        {"price": 1.0, "volume_remain": 1000},
    ]
    dest_buy = [
        {"price": 1.5, "volume_remain": 1000},
    ]

    result = ac.calculate_arbitrage_from_cache(
        1234,
        origin_sell,
        dest_buy,
        cargo_m3=20,  # max_units_by_cargo = 20 // 0.01 = 2000, capped by the 1000 available
        fee_rate=0.01,
    )

    assert result is None, "1000 units at ~1 ISK each is only ~1000 ISK moved -- still below MIN_FILL_VALUE_ISK"


def test_calculate_arbitrage_from_cache_keeps_profitable_route(monkeypatch):
    monkeypatch.setattr(ac, "get_item_volume", lambda type_id: 1)

    # Prices scaled up (vs. the original 100/105/150/145 fixture) so the
    # total ISK value moved clears MIN_FILL_VALUE_ISK -- the old fill gate
    # only cared about unit count, so cheap-unit fixtures used to pass it
    # fine; the ISK-value gate needs a fixture whose total value is
    # actually realistic for a trade worth surfacing.
    origin_sell = [
        {"price": 100_000.0, "volume_remain": 10, "location_id": 60003760},
        {"price": 105_000.0, "volume_remain": 10, "location_id": 60003760},
    ]
    dest_buy = [
        {"price": 150_000.0, "volume_remain": 10, "location_id": 60008494},
        {"price": 145_000.0, "volume_remain": 10, "location_id": 60008494},
    ]

    result = ac.calculate_arbitrage_from_cache(
        1234,
        origin_sell,
        dest_buy,
        cargo_m3=10,
        fee_rate=0.01,
    )

    assert result is not None
    assert result["net_profit"] > ac.MIN_NET_PROFIT
    assert result["net_profit"] / (result["total_cost"] + result["estimated_fees"]) >= ac.MIN_PROFIT_MARGIN


def test_select_route_candidates_prioritizes_best_spreads(monkeypatch):
    # All four items sell for 100 at the origin. Buying at 100 and selling
    # for less than 100 (item 40) is a real loss and must never be a
    # candidate, no matter how generous the limit. Items 10/20/30 are all
    # genuinely profitable (dest buy price > origin sell price) with
    # different spread sizes, so ranking should put the biggest spread
    # (20) first.
    origin_cache = {
        10: {"buy": [], "sell": [{"price": 100.0, "volume_remain": 10}]},
        20: {"buy": [], "sell": [{"price": 100.0, "volume_remain": 10}]},
        30: {"buy": [], "sell": [{"price": 100.0, "volume_remain": 10}]},
        40: {"buy": [], "sell": [{"price": 100.0, "volume_remain": 10}]},
    }
    destination_cache = {
        10: {"buy": [{"price": 110.0, "volume_remain": 10}], "sell": []},  # profitable: +10/unit
        20: {"buy": [{"price": 140.0, "volume_remain": 10}], "sell": []},  # profitable: +40/unit (biggest spread)
        30: {"buy": [{"price": 105.0, "volume_remain": 10}], "sell": []},  # profitable: +5/unit (smallest spread)
        40: {"buy": [{"price": 90.0, "volume_remain": 10}], "sell": []},   # a real loss: buy@100, sell@90
    }

    selected = ac.select_route_candidates(origin_cache, destination_cache, {10, 20, 30, 40}, limit=10)

    assert 40 not in selected, "a route that loses money at the best available prices must never be a candidate"
    assert selected[:2] == [20, 10], "candidates should be ranked best-spread-first"
    assert 30 in selected


def test_scan_hub_against_all_reports_partial_results(monkeypatch):
    def fake_scan_direction(origin_cache, destination_cache, cargo_m3, fee_rate, type_ids, **kwargs):
        if not type_ids:
            return []
        return [{
            "type_id": next(iter(type_ids)),
            "net_profit": 1500.0,
            "max_units": 10,
            "profit_per_m3": 15.0,
        }]

    fake_cache = {
        "Dodixie": {
            10: {"buy": [], "sell": [{"price": 100.0, "volume_remain": 10}], "liquid": True},
            20: {"buy": [], "sell": [{"price": 120.0, "volume_remain": 10}], "liquid": True},
        },
        "Jita": {
            10: {"buy": [{"price": 90.0, "volume_remain": 10}], "sell": [], "liquid": True},
            20: {"buy": [{"price": 80.0, "volume_remain": 10}], "sell": [], "liquid": True},
        },
    }

    monkeypatch.setattr(ac, "TRADE_HUBS", {"Dodixie": 1, "Jita": 2, "Amarr": 3, "Rens": 4, "Hek": 5})
    monkeypatch.setattr(ac, "get_or_build_hub_caches", lambda **kwargs: fake_cache)
    monkeypatch.setattr(ac.market_universe, "liquid_type_ids", lambda cache: {tid for tid in cache if cache[tid].get("liquid")})
    monkeypatch.setattr(ac, "get_effective_fee_rate", lambda: 0.01)
    monkeypatch.setattr(ac, "scan_direction", fake_scan_direction)
    monkeypatch.setattr(ac, "add_names", lambda results: [{**r, "name": f"item-{r['type_id']}"} for r in results])

    captured = []

    def callback(status, percent, step, message=None, total_steps=None, completed_steps=0, hub_total=None, hub_done=None, results_snapshot=None):
        if results_snapshot is not None:
            captured.append(dict(results_snapshot))

    # Scoped to just "Jita" -- fake_cache above only has Dodixie/Jita
    # entries, not Amarr/Rens/Hek (which TRADE_HUBS is monkeypatched to
    # include), so leaving target_hubs unset would hit a real KeyError on
    # hub_caches["Amarr"] rather than exercising the partial-results
    # reporting this test is actually about.
    ac.scan_hub_against_all("Dodixie", 5000, progress_callback=callback, target_hubs=["Jita"])

    assert captured
    assert "Jita" in captured[-1]


def test_get_or_build_hub_caches_reuses_fresh_cache(monkeypatch):
    fresh_cache = {"Jita": {}}
    monkeypatch.setattr(ac, "_HUB_CACHE", {"expires_at": ac.time.time() + 60, "data": fresh_cache})
    monkeypatch.setattr(ac.market_universe, "build_all_hub_caches", lambda **kwargs: (_ for _ in ()).throw(AssertionError("should not rebuild fresh cache")))

    assert ac.get_or_build_hub_caches() is fresh_cache


def test_get_or_build_hub_caches_refreshes_expired_cache(monkeypatch):
    old_cache = {"Jita": {}}
    new_cache = {"Dodixie": {}}
    monkeypatch.setattr(ac, "_HUB_CACHE", {"expires_at": ac.time.time() - 1, "data": old_cache})
    monkeypatch.setattr(ac.market_universe, "build_all_hub_caches", lambda **kwargs: new_cache)
    monkeypatch.setattr(ac.market_universe, "build_allowed_type_ids", lambda: set())

    assert ac.get_or_build_hub_caches() is new_cache


def _run_manual_checks():
    print("Running arbitrage calculator checks...")
    monkeypatch = MonkeyPatch()
    try:
        test_calculate_arbitrage_from_cache_rejects_non_positive_trade(monkeypatch)
        test_calculate_arbitrage_from_cache_rejects_tiny_positive_trade(monkeypatch)
        test_calculate_arbitrage_from_cache_rejects_thin_market_depth(monkeypatch)
        test_calculate_arbitrage_from_cache_keeps_profitable_route(monkeypatch)
        print("All arbitrage calculator checks passed.")
    finally:
        monkeypatch.undo()


if __name__ == "__main__":
    _run_manual_checks()
