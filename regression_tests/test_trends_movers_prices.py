"""
The Movers list ranks prices, not giveaways (2026-12-23).

On the maintainer's own database its top row had moved 60,050,000,000%: a SKIN handed
over for 0.01 ISK was that day's average, and the next ordinary sale was the
"rise". One such day is left out; an item that really tripled is not.
"""
import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import market_history
import market_volatility as mv


def history(*averages):
    return [{"date": f"2026-11-{n + 1:02d}", "average": a, "volume": 1, "order_count": 1}
            for n, a in enumerate(averages)]


gift = history(*[100.0] * 9, 0.01, *[101.0] * 9)
tripled = history(*[100.0] * 9, *[300.0] * 9)
crashed_for_good = history(*[100.0] * 4, *[1.0] * 14)

books = {}
market_history.get_history = lambda region, type_id, days=None, **k: books[type_id]
market_history.peek_history = lambda region, type_id, days=None, **k: books[type_id]
mv.TRADE_HUBS = {"Jita": 10000002}


def score(type_id, rows):
    books[type_id] = rows
    return mv._score_candidate({"type_id": type_id, "name": "x", "matched_events": []}, [])


assert score(1, gift)["max_7d_move_pct"] < 2, score(1, gift)
assert score(1, gift)["recent_volatility_pct"] < 2
assert abs(score(2, tripled)["max_7d_move_pct"] - 200) < 1e-6, "a real move must still count"
assert score(3, crashed_for_good)["latest_average"] == 1.0, "the usual price is the middle one, not the first"
assert score(4, history(None, None, None)) is None and score(5, []) is None
print("OK: a giveaway is not a price, and a real move still is")

print("\nALL CASES PASSED")
