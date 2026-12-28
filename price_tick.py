"""
price_tick.py -- the next price EVE will let you type (2026-12-22).

Order prices have at most four significant figures (CCP, "Broker
Relations", March 2020: "Order prices can only be specified with a maximum
precision of 4 significant figures"). So to undercut 12,340,000 you list at
12,330,000, not at 12,339,999.99, and the game rounds anything else to the
nearest step by itself.

This app used to suggest "best price less 0.01" everywhere, which was how
the market worked before that. Of the 5,232 prices in the maintainer's own order
history not one has a fifth figure.

Exact arithmetic, because the answer has to be the number to type and
0.1 + 0.2 is not 0.3.
"""

from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

SIGNIFICANT_FIGURES = 4
SMALLEST = Decimal("0.01")


def _step(price):
    return max(Decimal(1).scaleb(price.adjusted() - (SIGNIFICANT_FIGURES - 1)), SMALLEST)


def next_below(price):
    """The highest price below this one, or 0.0 if there isn't one."""
    d = Decimal(repr(float(price)))
    if d <= SMALLEST:
        return 0.0
    # The step belongs to the answer, not to the price: below 10,000 comes
    # 9,999, whose steps are ten times finer than 10,000's own.
    for step in (_step(d), _step(d) / 10):
        step = max(step, SMALLEST)
        below = ((d / step).to_integral_value(ROUND_CEILING) - 1) * step
        if below <= 0 or below.adjusted() == d.adjusted():
            return float(max(below, 0))
    return float(below)


def next_above(price):
    """The lowest price above this one."""
    d = Decimal(repr(float(price)))
    if d <= 0:
        return float(SMALLEST)
    step = _step(d)
    return float(((d / step).to_integral_value(ROUND_FLOOR) + 1) * step)
