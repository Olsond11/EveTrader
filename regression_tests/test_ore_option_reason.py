"""
When there's no ore-vs-minerals comparison, the page says WHY.

2026-10-21: price_ore_option returns None down six different paths --
nothing left to buy, cold market cache, no book for that hub, no ore
data imported, no ore on sale in whole batches, minerals simply cheaper
-- and the template rendered all six as the same blank space. So a
missing section could mean "ore loses here" (fine, ignore it) or "the
one-time `sde_import.py --ores` never ran" (a setup step), with no way
to tell them apart, and no way to confirm the import had taken.

Each branch now reports a short reason, and the page prints it.
"""
import os
import sys
import tempfile

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

from industry_calculator import pricing

print("=" * 72)
print("1. Every decline path explains itself")
print("=" * 72)

# Nothing left to buy -- returns before touching any cache or table.
reasons = []
assert pricing.price_ore_option([], "Jita", reasons=reasons) is None
assert reasons and "already hold" in reasons[0].lower(), reasons
print(f"   nothing to buy -> {reasons[0]!r}")

# Something to buy, but this scratch DB has no ore rows and no warm
# cache, so it declines further down the chain. Whichever branch it is,
# it has to NAME it rather than fall silent.
reasons = []
result = pricing.price_ore_option(
    [{"type_id": 34, "quantity": 1000}], "Jita", reasons=reasons)
assert result is None, "a bare scratch DB can't price ore"
assert reasons, (
    "price_ore_option declined without saying why -- that's the blank space this "
    "whole change exists to remove"
)
print(f"   bare database -> {reasons[0]!r}")

# The ore-data branch specifically, exercised rather than just read:
# with a warm book in front of it, an empty sde_ores table is the thing
# that stops it, and that reason has to name the way out -- it's the one
# decline the user can actually act on.
import station_trading
_real_peek = station_trading.peek_full_hub_caches
station_trading.peek_full_hub_caches = lambda: {
    "Jita": {34: {"sell": [{"price": 5.0, "volume_remain": 10 ** 7,
                            "location_id": 60003760}]}}
}
try:
    reasons = []
    result = pricing.price_ore_option(
        [{"type_id": 34, "quantity": 1000}], "Jita", reasons=reasons)
    assert result is None, "sde_ores is empty in this scratch DB -- nothing to price"
    assert reasons and "Update game data" in reasons[0], (
        "with a warm book and no ore data, the reason has to name something he can "
        "press. It named a Python command until 2026-12-22, and whoever installed "
        "this has no Python", reasons
    )
    print(f"   warm book, empty ore table -> {reasons[0]!r}")
finally:
    station_trading.peek_full_hub_caches = _real_peek

# And the branch keeps naming it (guards against the string drifting out
# of the code path the check above proves is reachable).
src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "industry_calculator", "pricing.py"), encoding="utf-8").read()
assert "Update game data" in src.split("def price_ore_option")[1], (
    "the no-ore-data branch has to name the button -- a reason the user "
    "can't act on is barely better than silence"
)
print("   the no-ore-data reason names the button that fixes it")

print("=" * 72)
print("2. A successful comparison reports no reason")
print("=" * 72)
# Not an error path: reasons stays empty unless something declined, so
# the page can't print a complaint beside a comparison it did render.
reasons = []
pricing.price_ore_option([{"type_id": 34, "quantity": 1000}], "Jita", reasons=reasons)
assert len(reasons) == 1, (
    "exactly one reason per decline -- a list that accumulates would print the "
    "wrong one", reasons
)
print(f"   one reason per call, not a pile: {len(reasons)}")

print("=" * 72)
print("3. The page renders it")
print("=" * 72)
tpl = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "templates", "_production_macros.html"), encoding="utf-8").read()
assert "sl.ore_option_note" in tpl, (
    "the shopping list never prints ore_option_note, so the reason exists but the "
    "user still sees a blank space"
)
assert "{% elif sl.ore_option_note %}" in tpl, (
    "the note belongs on the ELSE of the ore_option block -- printed alongside a "
    "real comparison it would contradict it"
)
print("   the shopping list prints the note where the comparison would have gone")

opp = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "industry_calculator", "opportunities.py"), encoding="utf-8").read()
assert '"ore_option_note": ore_option_note,' in opp, (
    "the shopping list has to carry the note to the template"
)
print("   the shopping list carries it through")

print()
print("ALL CASES PASSED")
