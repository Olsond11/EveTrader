"""
industry_calculator.decryptors -- whether a decryptor is worth its price for an
invention, and which (2026-12-24).

One is used up by every attempt. It changes the chance, and the runs, ME and TE
of the copy a success gives. At the prices he pays at Dodixie one helps more
than half of what he can invent, and turns a handful of losses into a profit;
the right one is nearly always a cheap one, for how few attempts it leaves.

JUDGED BY WHAT ONE UNIT EARNS, not one success: a decryptor that gives four
more runs to a copy hasn't sold any more of them.

best_guess is arithmetic on the figures without a decryptor, so that nothing
has to be priced nine times. The caller then prices the one it names in full,
and is_better has the last word.
"""
import db

from .constants import BASE_INVENTED_ME, DECRYPTORS
from .pricing import _sell_orders_at_hub_station

# As much more on every unit, or it isn't worth another thing to buy and haul.
MIN_GAIN = 0.10
USE_KEY = "use_decryptors"          # "1" unless he says no, on Production's Options


def are_used():
    return db.get_setting(USE_KEY, "1") == "1"


def set_used(on):
    db.set_setting(USE_KEY, "1" if on else "0")


def _price(hub_book, hub_name, type_id):
    orders = _sell_orders_at_hub_station((hub_book.get(type_id) or {}).get("sell") or [], hub_name)
    return min((order["price"] for order in orders), default=None)


def best_guess(hub_book, hub_name, chance, runs, attempt_cost, materials, install, revenue):
    """
    The key of the decryptor that looks best, or None when none beats going
    without. Without one: the chance, the runs of a copy, what an attempt costs,
    and for ONE RUN the materials, the install cost and the sale after fees.
    """
    def earns(chance, runs, attempt_cost, me):
        left = (100 - me) / (100 - BASE_INVENTED_ME)
        return revenue - install - materials * left - attempt_cost / chance / runs

    best, most = None, earns(chance, runs, attempt_cost, BASE_INVENTED_ME)
    for key, decryptor in DECRYPTORS.items():
        price = _price(hub_book, hub_name, decryptor["type_id"])
        if price is None or runs + decryptor["run_modifier"] <= 0:
            continue
        with_it = earns(min(1.0, chance * (1 + decryptor["probability_modifier"])),
                        runs + decryptor["run_modifier"], attempt_cost + price,
                        max(0, BASE_INVENTED_ME + decryptor["me_modifier"]))
        if with_it > most:
            best, most = key, with_it
    return best


def is_better(with_it, without):
    """Both are what one unit earns."""
    return with_it - without >= MIN_GAIN * abs(without) and with_it > without


def name_of(key):
    return DECRYPTORS[key]["name"] if key in DECRYPTORS else None
