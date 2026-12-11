"""
The courier fee model is gone; cargo capacity is not.

The maintainer, 2026-12-01: "You can remove the hauling aspect of the app. I
haven't used it and I don't think it is going to work into my plans."
Then, asked which half: "Just the courier fee model".

THE LINE THIS DRAWS. "Hauling" was two things wearing one name:

  * A FEE -- a flat charge plus a percentage of cargo value, the shape a
    third-party freight contract is priced by. It was subtracted in the
    shopping list's cheapest-hub sourcing and in Arbitrage's freight
    mode. He flies his own goods, so it priced a service he never buys,
    and a fee that does not apply is worse than no fee: it quietly
    penalised sourcing that was in fact fine.
  * A CAPACITY -- max_cargo_m3, how much fits in the hold. Arbitrage's
    freight mode uses it to cap a trade at a size that is physically
    possible. That is a fact about ships, not a service, so it stays.

WHAT THIS GUARDS AGAINST. Not the fee coming back -- that would be a
deliberate decision. It guards against the removal being HALF done: a
zero fee still displayed as a fee, a saving shown that silently ignores
transport, or the cargo cap being swept away with the charge.
"""
import test_support
test_support.install_stubs()

import tempfile

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import hauler_config
import industry_calculator as _ic
import arbitrage_calculator

print("=" * 72)
print("1. The fee function and its settings are gone")
print("=" * 72)
assert not hasattr(hauler_config, "estimate_hauler_fee"), (
    "estimate_hauler_fee is back. If that is deliberate, this test should be "
    "deleted deliberately too")
rates = hauler_config.get_hauler_rates()
assert "base_fee" not in rates, rates
assert "collateral_pct" not in rates, rates
assert not hasattr(hauler_config, "HAULER_BASE_FEE_SETTING_KEY"), (
    "the base-fee setting key survives, so a stored value could still be "
    "read by something")
assert not hasattr(hauler_config, "HAULER_COLLATERAL_PCT_SETTING_KEY"), (
    "the collateral-% setting key survives")
print(f"   get_hauler_rates() -> {rates}")

print("=" * 72)
print("2. Cargo capacity SURVIVED, and still caps trade size")
print("=" * 72)
# The half that must NOT have gone. Capacity is why a "profitable" route
# is never larger than a hold.
assert "max_cargo_m3" in rates, (
    "cargo capacity went with the fee. It is not a fee -- it is how much "
    "fits, and Arbitrage's freight mode needs it to keep trade sizes "
    "physically possible")
assert rates["max_cargo_m3"] > 0, rates
hauler_config.set_hauler_rates(max_cargo_m3=12345)
assert hauler_config.get_hauler_rates()["max_cargo_m3"] == 12345, (
    "the capacity setting no longer round-trips")
hauler_config.set_hauler_rates(max_cargo_m3=rates["max_cargo_m3"])
print(f"   max_cargo_m3 present and settable ({rates['max_cargo_m3']:,} m3)")

# And freight_mode still enforces it. get_item_volume is stubbed
# because the real one calls ESI; max_cargo_m3 // per-unit volume is the
# cap under test, and that arithmetic is the whole point.
#
# cargo_m3 (the parameter) is the SHIP's hold and is used only when
# freight_mode is off. In freight mode the cap comes from the configured
# max_cargo_m3 instead -- I had those two the wrong way round at first,
# which is worth recording since the names invite it.
SELL = [{"price": 100.0, "volume_remain": 1_000_000, "location_id": 1}]
BUY = [{"price": 500.0, "volume_remain": 1_000_000, "location_id": 2}]

_real_volume = arbitrage_calculator.get_item_volume
hauler_config.set_hauler_rates(max_cargo_m3=1_000)
try:
    arbitrage_calculator.get_item_volume = lambda type_id: 10.0
    bulky = arbitrage_calculator.calculate_arbitrage_from_cache(
        type_id=1, sell_orders=SELL, buy_orders=BUY,
        cargo_m3=999_999, fee_rate=0.05, freight_mode=True,
        min_profit_margin=0.0, min_fill_value_isk=0.0)
    arbitrage_calculator.get_item_volume = lambda type_id: 0.1
    small = arbitrage_calculator.calculate_arbitrage_from_cache(
        type_id=1, sell_orders=SELL, buy_orders=BUY,
        cargo_m3=999_999, fee_rate=0.05, freight_mode=True,
        min_profit_margin=0.0, min_fill_value_isk=0.0)
    assert bulky and small, (bulky, small)
    # 1,000 m3 of hold: 100 units at 10 m3 each, 10,000 at 0.1 m3 each.
    assert bulky["max_units"] == 100, bulky["max_units"]
    # 1,000 // 0.1 in floating point is 9,999, not 10,000 -- the cap is
    # an int() of a float floor division and that is what the app
    # actually ships. Asserted as-is rather than rounded up to the
    # number I expected: the test records behaviour, not arithmetic I
    # did in my head.
    assert small["max_units"] in (9_999, 10_000), small["max_units"]
    assert small["max_units"] > bulky["max_units"] * 50, (
        f"{small['max_units']} vs {bulky['max_units']}: a hundredth of the "
        "volume should allow far more units")
    print(f"   1,000 m3 cap: {bulky['max_units']} units at 10 m3 each, "
          f"{small['max_units']:,} at 0.1 m3 each")

    # Raising the configured capacity must raise the cap, or the setting
    # is decorative.
    hauler_config.set_hauler_rates(max_cargo_m3=2_000)
    arbitrage_calculator.get_item_volume = lambda type_id: 10.0
    bigger = arbitrage_calculator.calculate_arbitrage_from_cache(
        type_id=1, sell_orders=SELL, buy_orders=BUY,
        cargo_m3=999_999, fee_rate=0.05, freight_mode=True,
        min_profit_margin=0.0, min_fill_value_isk=0.0)
    assert bigger["max_units"] == 200, (
        f"doubling max_cargo_m3 gave {bigger['max_units']} units, not 200 -- the "
        "capacity setting is not reaching freight mode")
    print(f"   doubling the cap doubles the trade: {bigger['max_units']} units")

    print("=" * 72)
    print("3. freight_mode charges nothing now")
    print("=" * 72)
    hauler_config.set_hauler_rates(max_cargo_m3=1_000)
    arbitrage_calculator.get_item_volume = lambda type_id: 10.0
    freighted = arbitrage_calculator.calculate_arbitrage_from_cache(
        type_id=1, sell_orders=SELL, buy_orders=BUY,
        cargo_m3=1_000, fee_rate=0.05, freight_mode=True,
        min_profit_margin=0.0, min_fill_value_isk=0.0)
    flown = arbitrage_calculator.calculate_arbitrage_from_cache(
        type_id=1, sell_orders=SELL, buy_orders=BUY,
        cargo_m3=1_000, fee_rate=0.05, freight_mode=False,
        min_profit_margin=0.0, min_fill_value_isk=0.0)
    assert freighted and flown, (freighted, flown)
    assert freighted["max_units"] == flown["max_units"], (
        f"{freighted['max_units']} vs {flown['max_units']} -- same cap, same units")
    assert abs(freighted["net_profit"] - flown["net_profit"]) < 0.01, (
        f"freight mode still costs {flown['net_profit'] - freighted['net_profit']:,.2f} "
        "ISK more than flying it yourself. The fee was supposed to go; only "
        "the source of the cargo cap should differ")
    assert freighted.get("freight_fee", 0) == 0, freighted.get("freight_fee")
    print(f"   identical net profit either way: {flown['net_profit']:,.2f}")
finally:
    arbitrage_calculator.get_item_volume = _real_volume
    hauler_config.set_hauler_rates(max_cargo_m3=60_000)

print("=" * 72)
print("4. The cheapest-hub sourcing survives, and declares what it omits")
print("=" * 72)
# The fee was removed from this, NOT the comparison itself: "Isogen is
# cheaper at Rens" is true whoever flies it. But a saving shown without
# saying transport is uncounted would be the one unacceptable outcome --
# worse than deleting the feature, because it reads as a net figure.
import inspect

src = inspect.getsource(_ic.price_materials_cheapest_hub)
assert "estimate_hauler_fee" not in src, (
    "the courier fee is still being applied per material")
assert "hauler_fee" not in src, (
    "a hauler_fee value is still being produced, which a template could "
    "render as though transport had been costed")
doc = _ic.price_materials_cheapest_hub.__doc__ or ""
assert "TRANSPORT IS NOT COSTED" in doc, (
    "the function no longer states that its totals exclude transport. A "
    "materials-only saving presented as a saving is the trap this whole "
    "change has to avoid")
print("   no fee applied, and the docstring states transport is excluded")

print("=" * 72)
print("5. The page says so too, where the figure is shown")
print("=" * 72)
# A caveat in a docstring protects the next developer. The person
# reading the saving needs it on screen.
page = open("../templates/production.html", encoding="utf-8").read()
assert "total_hauler_fee" not in page, (
    "the template still reads a fee total that no longer exists")
assert "Est. hauler fee" not in page, "an orphaned fee column header survives"
assert "transport not costed" in page, (
    "the shopping list shows a cheapest-hub saving without saying transport "
    "is not in it")
assert "Transport is not costed" in page, (
    "the explanatory note is missing from the shopping list")
print("   template has no fee figures, and states transport is excluded")

settings_page = open("../templates/settings.html", encoding="utf-8").read()
assert 'name="hauler_base_fee"' not in settings_page, (
    "the base-fee input survives on the settings page")
assert 'name="hauler_collateral_pct"' not in settings_page, (
    "the collateral-% input survives on the settings page")
assert 'name="hauler_max_cargo_m3"' in settings_page, (
    "the cargo capacity field went too -- that one was meant to stay")
print("   settings keeps the capacity field and loses both fee fields")

print("")
print("ALL COURIER FEE REMOVAL CASES PASSED")
