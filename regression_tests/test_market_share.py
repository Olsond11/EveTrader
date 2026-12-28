"""
How much of what trades is really his (market_share.py, 2026-12-23, and by
whole orders since 2026-12-25).

Every fill time in the app divides by this. These are the ways of measuring it
wrong: counting an order that went in an hour as a day, missing what was sold
while nobody was looking, letting one order that sat for a month outweigh ten
that didn't, and believing two sales.
"""
import datetime
import math

import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import db
import market_share
import standing_orders

UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 12, 20, 15, 0, tzinfo=UTC)
JITA, FORGE = 60003760, 10000002
AMARR, DOMAIN = 60008494, 10000043
conn = db.get_connection()
next_id = iter(range(1, 100000))


def at(days_ago, hours=0.0):
    """That many days before NOW, and hours later."""
    return NOW - datetime.timedelta(days=days_ago) + datetime.timedelta(hours=hours)


def eve(when):
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def trades(type_id, a_day, region=FORGE, since=200, until=1):
    conn.execute("INSERT OR IGNORE INTO items (type_id, name) VALUES (?, ?)", (type_id, f"Item {type_id}"))
    for n in range(until, since + 1):
        conn.execute("INSERT OR REPLACE INTO market_history (region_id, type_id, date, average_price, volume) "
                     "VALUES (?, ?, ?, 100, ?)", (region, type_id, at(n).date().isoformat(), a_day))


def order(type_id, units, *seen, up=None, is_buy=0, price=100.0, open_in=None):
    """
    An order for that many, as the log has it: seen is [(when, units left)].
    up is when he put it up, for one the log saw from the start; without it,
    it was there before the log was.
    """
    order_id, before = next(next_id), None if up else units
    was = None if up else eve(seen[0][0])
    for when, left in seen:
        conn.execute(
            "INSERT INTO order_change_log (order_id, type_id, detected_at, old_price, new_price, old_volume_remain, "
            "new_volume_remain, old_issued, new_issued, is_buy_order) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (order_id, type_id, when.isoformat(), None if was is None else price, price, before, left,
             was, eve(up or seen[0][0]), is_buy))
        before, was = left, eve(up or seen[0][0])
    if open_in:
        conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, volume_remain, issued, "
                     "location_id, region_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (order_id, type_id, is_buy, price, seen[-1][1], eve(up or seen[0][0]), *open_in))


def trade(type_id, when, units, is_buy=0, price=100.0, where=JITA):
    conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?)", (next(next_id), eve(when), type_id, units, price, is_buy, where))


def shares(type_id, region=FORGE, side=0):
    conn.commit()
    return [round(s, 6) for s in market_share._work_out(NOW)["items"].get((region, type_id, side), [])]


# 1: thirty units in half a day, of an item that trades a hundred a day. The
# log saw 25 of them left after an hour and ten after six; the wallet has the
# rest, among it what went before the log first looked.
trades(1, 100)
order(1, None, (at(20, 1), 25), (at(20, 6), 10), up=at(20))
trade(1, at(20, 0.5), 5)
trade(1, at(20, 3), 15)
trade(1, at(20, 9), 4)
trade(1, at(20, 12), 6)
assert shares(1) == [0.6], ("30 units in half a day of 100 a day", shares(1))
print("OK: an order that went in half a day counts as half a day, with what the log missed")

# 2: the same, and he also sold some straight into a buy order, bought some,
# and sold more at the old price after it had gone.
trades(2, 100)
order(2, None, (at(20, 1), 30), up=at(20))
trade(2, at(20, 0.5), 400, price=90.0)
trade(2, at(20, 5), 400, price=90.0)
trade(2, at(20, 5), 400, is_buy=1)
trade(2, at(20, 12), 30)
trade(2, at(15), 500)
assert shares(2) == [0.6] and not shares(2, side=1), (shares(2), shares(2, side=1))
print("OK: what he sold or bought outright is not an order filling, nor what came after it")

# 3: up for forty days and nobody bought one. 4: put up this morning.
trades(3, 100)
order(3, None, (at(40, 1), 8), up=at(40), open_in=(JITA, FORGE))
assert shares(3) == [round(1 / 4000, 6)], ("under one unit, not a share of zero", shares(3))
trades(4, 60)
order(4, None, (at(0, -5), 8), up=at(0, -6), open_in=(JITA, FORGE))
assert shares(4) == [], "six hours and still there says nothing yet, when fifteen of them trade in that time"
trades(15, 1000)
order(15, None, (at(0, -5), 8), up=at(0, -6), open_in=(JITA, FORGE))
assert shares(15) == [round(1 / 250, 6)], ("when 250 do, it does", shares(15))
conn.execute("DELETE FROM order_change_log WHERE type_id = 15")
conn.execute("DELETE FROM character_orders WHERE type_id = 15")
print("OK: one that sits for a month counts as less than one unit, and one from this morning hardly ever")

# 5: taken down after ten days with half of it left.
trades(5, 100)
order(5, None, (at(30, 1), 40), (at(25), 30), (at(20), 20), up=at(30))
trade(5, at(26), 10)
trade(5, at(21), 10)
assert shares(5) == [round(20 / 1000, 6)], ("twenty in ten days", shares(5))
# 6: up before the log began, so counted from there and with what was left then.
trades(6, 100)
order(6, 50, (at(30), 40), (at(20), 30), up=None, open_in=(JITA, FORGE))
assert shares(6) == [round(20 / 3000, 6)], shares(6)
print("OK: taken down half sold, and up before the log began")

# 7: a hundred a day until he put it up and nothing since: what counts is what
# there was to go by then.
trades(7, 100, until=21)
trades(7, 0, since=20)
order(7, None, (at(20, 1), 50), up=at(20))
trade(7, at(19), 50)
assert shares(7) == [0.5], ("fifty in a day, of the hundred it had been doing", shares(7))
trades(8, 0)
order(8, None, (at(20, 1), 5), up=at(20))
trade(8, at(19), 5)
assert shares(8) == [], "nothing traded in the month before: there is no share of nothing"
print("OK: the region's trade is that of the month before the order went up")

# 9: two orders at the same price. What the first one had left goes before
# anything of the second one does.
trades(9, 100)
order(9, None, (at(20, 1), 10), up=at(20))
order(9, None, (at(18, 1), 10), up=at(18))
trade(9, at(17), 10)
trade(9, at(16), 10)
assert shares(9) == [round(0.1 / 3, 6), 0.05], shares(9)
print("OK: a sale belongs to one order")

# 10: sold in two regions. Each order is where its own sales were; one with
# none could have been in either, unless it is open.
trades(10, 100)
trades(10, 200, region=DOMAIN)
order(10, None, (at(20, 1), 10), up=at(20))
trade(10, at(19), 10)
order(10, None, (at(12, 1), 10), up=at(12), price=101.0)
trade(10, at(11), 10, where=AMARR, price=101.0)
order(10, None, (at(9), 10), (at(5), 10), up=at(9, -1), price=102.0)
order(10, None, (at(4), 10), up=at(4), price=103.0, open_in=(AMARR, DOMAIN))
assert shares(10) == [0.1] and shares(10, DOMAIN) == [0.05, round(1 / 800, 6)], (shares(10), shares(10, DOMAIN))
print("OK: an order that can't be placed is left out, not put in the wrong region")

# 16: tried at Jita for ten days, taken down, and sold at Amarr since. What
# the log wrote down when it went says where it had been and until when.
trades(16, 100)
trades(16, 100, region=DOMAIN)
order(16, None, (at(30, 1), 10), (at(25), 10), up=at(30), price=200.0)
trade(16, at(5), 10, price=210.0, where=AMARR)
assert shares(16) == [round(1 / 500, 6)] and shares(16, DOMAIN) == [], (
    "never sold by then: where he does most of his trading, not where he took it after", shares(16), shares(16, DOMAIN))
conn.execute("UPDATE order_change_log SET region_id = ?, gone_at = ? WHERE type_id = 16", (FORGE, at(20).isoformat()))
conn.execute("UPDATE transactions SET unit_price = 200.0 WHERE type_id = 16")       # nor is that one its own
assert shares(16) == [round(1 / 1000, 6)], ("up for ten days, whenever it last changed", shares(16))
conn.execute("UPDATE order_change_log SET region_id = ? WHERE type_id = 16", (DOMAIN,))
assert shares(16) == [] and shares(16, DOMAIN) == [round(1 / 1000, 6)], "and where it says"
conn.execute("DELETE FROM order_change_log WHERE type_id = 16")
conn.commit()
import undercut_check
conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, volume_remain, issued, location_id, region_id) "
             "VALUES (77, 16, 0, 5.0, 9, ?, ?, ?)", (eve(at(3)), AMARR, DOMAIN))
conn.execute("INSERT INTO order_change_log (order_id, type_id, detected_at, new_price, new_volume_remain, new_issued, is_buy_order) "
             "VALUES (77, 16, ?, 5.0, 9, ?, 0)", (at(3).isoformat(), eve(at(3))))
conn.commit()
keep = [dict(zip(("order_id", "type_id", "is_buy_order", "price", "volume_remain", "issued", "location_id", "region_id"), row)) for row in conn.execute(
    "SELECT order_id, type_id, is_buy_order, price, volume_remain, issued, location_id, region_id FROM character_orders")]
gone = lambda: conn.execute("SELECT region_id, gone_at IS NOT NULL FROM order_change_log WHERE order_id = 77").fetchall()
undercut_check.store_character_orders(keep)
assert gone() == [(None, 0)], "it is still up"
undercut_check.store_character_orders([o for o in keep if o["order_id"] != 77])
assert gone() == [(DOMAIN, 1)] and conn.execute("SELECT COUNT(*) FROM order_change_log WHERE gone_at IS NOT NULL").fetchone()[0] == 1, gone()
conn.execute("DELETE FROM order_change_log WHERE type_id = 16")
conn.execute("DELETE FROM transactions WHERE type_id = 16")
conn.commit()
print("OK: where it was and when it went, written down as it goes")

# 11: from before the window. It counts only while it is still up.
trades(11, 100)
order(11, None, (at(120, 1), 10), up=at(120))
trade(11, at(119), 10)
assert shares(11) == []
order(11, None, (at(110, 1), 10), up=at(110), price=105.0, open_in=(JITA, FORGE))
assert shares(11) == [round(1 / 11000, 6)], shares(11)
# 12: bids, which are not sell orders.
trades(12, 200)
order(12, None, (at(20, 1), 40), up=at(20), is_buy=1)
trade(12, at(18), 40, is_buy=1)
assert shares(12) == [] and shares(12, side=1) == [0.1], (shares(12), shares(12, side=1))
print("OK: three months of them, and each side on its own")

# 13: gone in three minutes, which is counted as an hour. 14: more in a day
# than the region had been trading.
trades(13, 960)
order(13, None, (at(20, 0.02), 10), up=at(20))
trade(13, at(20, 0.05), 10)
trades(14, 10)
order(14, None, (at(20, 1), 50), up=at(20))
trade(14, at(19), 50)
assert (shares(13), shares(14)) == ([0.25], [1.0]), (shares(13), shares(14))
print("OK: an hour at the least, and never more than all of it")

# ---- which figure is used ---------------------------------------------------
got = market_share._work_out(NOW)
sells = sorted(s for (_r, _t, side), each in got["items"].items() if side == 0 for s in each)
assert len(sells) == 14 and abs(got["typical"][0][0] - (sells[6] + sells[7]) / 2) < 1e-12 and got["typical"][0][1] == 14, (
    "the middle one of his ORDERS, not of his items", got["typical"], sells)
assert 1 not in got["typical"], "one bid is not what is usual for his bids"
assert got["typical"][(FORGE, 0)][1] == 12
careful = got["typical"][0][0] * market_share.NEW_PLACE
assert market_share.NEW_PLACE == 0.4 and got["typical"][(DOMAIN, 0)] == (careful, 2), (
    "two orders in a place, and eight careful ones to fill it up", got["typical"][(DOMAIN, 0)], careful)
assert (FORGE, 1) not in got["typical"], "nothing to be careful with"
got = {"items": {(FORGE, 1, 0): [0.8], (FORGE, 2, 0): [0.02] * 6, (FORGE, 5, 1): [0.8]}, "typical": {0: (0.2, 40), (FORGE, 0): (0.2, 40)}}
never = market_share.share_for(FORGE, 999, False, got)
assert never == {"share": 0.2, "source": "typical", "orders": 40, "new_place": False}, never
there = dict(got, typical={0: (0.2, 40), (DOMAIN, 0): (0.05, 12)}, items={(DOMAIN, 1, 0): [0.05]})
assert market_share.share_for(DOMAIN, 999, False, there) == {"share": 0.05, "source": "typical", "orders": 12, "new_place": False}
nowhere = market_share.share_for(FORGE, 999, False, there)
assert abs(nowhere["share"] - 0.08) < 1e-12 and nowhere["new_place"] and nowhere["orders"] == 0, ("where he has never sold, less than half of what is usual", nowhere)
assert abs(market_share.share_for(DOMAIN, 1, False, there)["share"] - 0.05) < 1e-12, "and an item starts from what is usual there"
one = market_share.share_for(FORGE, 1, False, got)
assert one["source"] == "item" and one["orders"] == 1 and abs(one["share"] - 0.2 * 4 ** (1 / 7)) < 1e-12, (
    "one good order moves it a seventh of the way", one)
six = market_share.share_for(FORGE, 2, False, got)
assert abs(six["share"] - math.sqrt(0.2 * 0.02)) < 1e-12, ("six slow ones, half of it", six)
bid = market_share.share_for(FORGE, 999, True, got)
assert (bid["source"], bid["share"], bid["orders"]) == ("guess", 0.20, 0), bid
assert abs(market_share.share_for(FORGE, 5, True, got)["share"] - 0.2 * 4 ** (1 / 7)) < 1e-12, "and the guess is moved the same way"
print("OK: what is usual for him, moved by the item's own orders as far as there are any")

say = market_share.in_words
assert say(six, False) == "6.3% of what trades, going by your 6 sell orders for it and what is usual for you", say(six, False)
assert "going by your one sell order for it" in say(one, False)
assert say(never, False) == "20% of what trades is usual for your sell orders"
assert "guess" in say(bid, True) and "your own buy orders" in say(bid, True)
assert say(nowhere, False) == "8% of what trades is a careful guess, because you have sold little there"
assert say(dict(six, new_place=True), False).endswith("your 6 sell orders for it and a careful guess, because you have sold little there")
assert "under 0.1%" in say({"share": 0.0004, "source": "item", "orders": 9, "new_place": False}, False)
print("OK: it says what it goes by")

# ---- and how long that takes ------------------------------------------------
days = market_share.days_to_sell
assert abs(days(30, 100, 0.03) - 10.25) < 1e-9 and abs(days(1, 10000, 1) - 0.25) < 0.001, (
    "ten days, and a few hours before the first one comes by")
assert days(30, None, 0.2) is None and days(30, 0, 0.2) is None and days(0, 100, 0.2) is None and days(3, 100, 0) is None
market_share._work_out = lambda now=None: got
standing_orders.daily_volume = lambda region, type_id, **k: 100.0
status = {"type_id": 999, "region_id": FORGE, "location_id": JITA, "is_buy_order": False,
          "my_price": 100.0, "volume_remain": 40}
economics = standing_orders.order_economics(status, {999: 50.0})
assert abs(economics["fill_days"] - 2.25) < 1e-6 and "20% of what trades" in economics["share_note"], economics
got["typical"][1] = got["typical"][(FORGE, 1)] = (0.05, 12)
buying = standing_orders.order_economics(dict(status, is_buy_order=True), {})
assert abs(buying["fill_days"] - 8.25) < 1e-6, ("40 units at 5% of 100 a day", buying["fill_days"])
assert abs(standing_orders._round_trip_days(30, 100, share=0.03, buy_share=0.006) - 60.5) < 1e-6
assert abs(standing_orders._round_trip_days(30, 100, share=0.03) - 20.5) < 1e-6
print("OK: My Orders and the round trip use each side's own share")

print("\nALL CASES PASSED")
