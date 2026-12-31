"""
market_share.py -- how much of what trades is really his (2026-12-23, and
worked out anew from whole orders on 2026-12-25).

Every "fills in about N days" in this app divides by a share of the item's
daily volume. That share was a guess first: 20%, for everything, buying or
selling. The maintainer: "Use your own sales instead of a guess." Then it was measured,
a day at a time: the units he sold over the units the region traded, on the
days he had an order up. That made it 8% for the middle one of his items, and
it was wrong by a factor of two.

WHAT WAS WRONG WITH COUNTING DAYS. Forty-five Hobgoblin II went in an hour.
Counted by the day, that is 45 out of the 900 the region trades: 5%. For the
hour it took, it is all of them. Most of what he sells is gone within a day or
two, so most of it was counted like that. And it was a sum over an item's
whole record, so one order that sat for a month outweighed ten that went in an
afternoon. Held against his 439 sell orders since October, each time with only
what was known the day it went up, half of them were gone in 0.43 of the time
the app gave. Worked out as below it is 0.83 (1.14 since late October, when
things began to sell more slowly).

SO IT GOES BY ORDERS. For each of his orders of the last WINDOW_DAYS days:

    units it sold  /  (units a day the region traded  x  days it was up)

That is the share that would have made the app right about that one. The middle
one of them all is what is usual for him; half of his orders went faster and
half slower. An order that hasn't sold out counts with what it sold so far, or
with one unit if it sold nothing: one that sits for a month is the very thing
the estimate is for. One put up lately says nothing yet: it counts from
ENOUGH_TRADE units gone by at the least, or a day.

  * UNITS A DAY is market_history over the USUAL_DAYS days BEFORE the order
    went up, because that is what there is to go by when the app is asked.
  * THE UNITS it sold and how long it took come out of order_change_log, which
    has a row for every change it saw since August and outlives the order. It
    sees nothing between two refreshes, so what was sold before the first row
    and after the last is looked up in the wallet, at the price of the order.
    One that vanished with units left over was taken down.
  * WHERE it was and when it went are written on its rows when it goes
    (region_id and gone_at, since 2026-12-25, undercut_check.
    store_character_orders). Before that an order is where its own sales were,
    and it is counted up to when it last changed, which flatters it a little.

ONE ITEM'S OWN RECORD SAYS LITTLE. The next order of the same item is hardly
more like the last one than like any other (a correlation of 0.12, over 183
of them), so an item starts at what is usual for him and is moved by its own
orders as if there were USUAL_COUNTS_FOR others that went the usual way. That
weight came nearest on his orders, though anything from 3 to 10 does as well.
Going by the item alone, as this did, or never by it, both did worse.

WHERE IT IS MATTERS MORE. Thirteen orders of his at Intaki got 12% in the
middle, 423 at Dodixie 29%. So what is usual is what is usual THERE, once he
has had MIN_ORDERS in that region. While he has had fewer, the missing ones
are filled in with a careful guess: NEW_PLACE of what is usual for him
anywhere. For one day it was all of what is usual anywhere, and that day he
took nine things to Jita. The app gave 164 Warp Scramblers under a day there,
and after four hours not one had gone.
How many others were selling the item on the day this was written says nothing
about it (a correlation of 0.01), except that with more than twenty of them he
gets about half.

AND NOTHING SELLS AT ONCE. However few there are, it takes a while before
somebody comes by: FIRST_BUYER_DAYS, on top of the rest (days_to_sell).

IT STAYS A ROUGH ESTIMATE. It is right in the middle, and even so only half
of his orders take somewhere between a third of it and a bit over twice it.

WHEN THERE ARE TOO FEW ORDERS to say what is usual, the old figure is
(standing_orders.get_market_share). `source` says which it was, because "10%,
measured" and "10%, a guess" are different claims, and so does `new_place`.

Reads only what is stored. Never asks EVE for anything.
"""
import math
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

import db
import market_universe

WINDOW_DAYS = 90
# How many days' trade say what the region trades a day. The same as
# standing_orders.VOLUME_WINDOW_DAYS, which is what the share is applied to.
USUAL_DAYS = 30

# An order that is still up says nothing before either of these: a day, or so
# many units traded in the region since it went up.
TOO_SOON_DAYS = 1
ENOUGH_TRADE = 20
# Gone within the hour is gone in an hour. The wallet has seconds, the
# region's volume is by the day.
SHORTEST_DAYS = 1 / 24
# What is usual for him is the middle one of at least so many.
MIN_ORDERS = 10
# And it weighs as much as this many orders of the item itself.
USUAL_COUNTS_FOR = 6
# In a region where he has had fewer than MIN_ORDERS. Intaki turned out at 0.43
# of what he gets at Dodixie, and his first hours at Jita looked worse.
NEW_PLACE = 0.4

FIRST_BUYER_DAYS = 0.25

SOURCE_ITEM = "item"
SOURCE_TYPICAL = "typical"
SOURCE_GUESS = "guess"


def _regions_by_location(conn):
    """{location_id: region_id} for everywhere the app can place."""
    out = {location: region for location, region in conn.execute("""
        SELECT s.location_id, c.region_id
        FROM stations s
        JOIN system_constellations sc ON sc.system_id = s.system_id
        JOIN constellations c ON c.constellation_id = sc.constellation_id
        WHERE c.region_id IS NOT NULL""")}
    out.update(conn.execute("SELECT DISTINCT location_id, region_id FROM character_orders"))
    out.update((hub["station"], hub["region"]) for hub in market_universe.TRADE_HUB_IDS.values())
    return out


def _when(text):
    """EVE's "...Z" and the log's "+00:00", as the same kind of thing."""
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _his_orders(conn, now):
    """
    Every order the log knows of, oldest first: {"type_id", "is_buy", "began",
    "ended", "sold", "sold_out", "region"}. region is None when there is no
    telling where a closed one was.
    """
    rows, went = defaultdict(list), {}
    for order_id, region_id, gone_at, *row in conn.execute("""
            SELECT order_id, region_id, gone_at, type_id, is_buy_order, detected_at, new_price, old_volume_remain,
                   new_volume_remain, old_issued, new_issued
            FROM order_change_log
            WHERE is_buy_order IS NOT NULL AND new_volume_remain IS NOT NULL ORDER BY detected_at, id"""):
        rows[order_id].append(row)
        if gone_at:
            went[order_id] = (region_id, _when(gone_at))
    still_open = {order_id: (region_id, units) for order_id, region_id, units in conn.execute(
        "SELECT order_id, region_id, volume_remain FROM character_orders")}
    region_of = _regions_by_location(conn)
    trades = defaultdict(list)      # (type, side) -> [[when, units, price, region], ...], oldest first
    for type_id, is_buy, when, units, price, location in conn.execute(
            "SELECT type_id, is_buy, date, quantity, unit_price, location_id FROM transactions "
            "WHERE transaction_id > 0 ORDER BY date"):
        trades[(type_id, is_buy)].append([_when(when), units, round(price, 2), region_of.get(location)])

    orders = []
    for order_id, seen in rows.items():
        type_id, is_buy, first_seen, first_price, before, units, was_issued, issued = seen[0]
        first_seen, last_seen = _when(first_seen), _when(seen[-1][2])
        if was_issued is None:
            began = min(_when(issued), first_seen) if issued else first_seen
        else:                           # it was up already when the log began
            began, units = first_seen, before if before is not None else units
        orders.append({"order_id": order_id, "type_id": type_id, "is_buy": int(is_buy), "began": began,
                       "first_seen": first_seen, "last_seen": last_seen, "first_price": round(first_price, 2),
                       "last_price": round(seen[-1][3], 2), "units": units, "left": seen[-1][5]})
    orders.sort(key=lambda o: (o["began"], o["order_id"]))

    usually = {}
    for is_buy in (0, 1):
        places = Counter(trade[3] for (_type, side), each in trades.items() if side == is_buy for trade in each if trade[3])
        usually[is_buy] = places.most_common(1)[0][0] if places else None

    # The oldest order takes its sales out of the wallet first. Each sale is
    # one order's: a price is often used again by the next one.
    for order in orders:
        side = trades[(order["type_id"], order["is_buy"])]
        order["ended"], order["sold_out"] = order["last_seen"], order["left"] == 0
        order["sold"] = order["units"] - order["left"]
        regions = set()
        is_open = order["order_id"] in still_open
        known_region, gone_at = (None, None) if is_open else went.get(order["order_id"], (None, None))
        if is_open:
            region, order["left"] = still_open[order["order_id"]]
            order["sold"], order["ended"] = order["units"] - order["left"], now
            regions.add(region)
        gone = 0
        for trade in side:
            when, units, price, region = trade
            if when < order["began"] or not units:
                continue
            if when < order["first_seen"]:
                if price == order["first_price"]:
                    order["sold"] += units
                    trade[1] = 0
                    regions.add(region)
            elif when <= order["last_seen"]:
                if price in (order["first_price"], order["last_price"]):
                    regions.add(region)         # in the log's own count already
                    trade[1] = 0
            elif is_open or gone >= order["left"] or (gone_at and when > gone_at):
                break
            elif price == order["last_price"]:
                gone += units
                trade[1] = 0
                order["ended"] = when
                regions.add(region)
        if not is_open:
            order["sold"] += min(gone, order["left"])
            order["sold_out"] = order["sold_out"] or gone >= order["left"]
            if gone_at and not order["sold_out"]:
                order["ended"] = max(order["ended"], gone_at)
        regions.discard(None)
        if known_region is not None:
            regions = {known_region}
        elif not regions:
            # Nothing of it sold, and it went before the log knew places. If he
            # had only ever traded it in one place by then, there; if he hadn't
            # traded it, where he does most of that. Not where he took it after.
            regions = ({trade[3] for trade in side if trade[0] <= order["last_seen"]} - {None}
                       or {usually[order["is_buy"]]})
        order["region"] = regions.pop() if len(regions) == 1 else None
    return orders


def when_for_sale(conn, now=None):
    """
    ({type_id: [(from, until)]}, since when) -- when he had a sell order up for
    each thing, anywhere. Of what was before the second nothing is known, and
    without a single order on record that is now.
    """
    now = now or datetime.now(timezone.utc)
    found = defaultdict(list)
    for order in _his_orders(conn, now):
        if not order["is_buy"]:
            found[order["type_id"]].append((order["began"], order["ended"]))
    since = conn.execute("SELECT MIN(detected_at) FROM order_change_log").fetchone()[0]
    return dict(found), _when(since) if since else now


def _work_out(now=None):
    """
    {"items": {(region_id, type_id, is_buy): [each order's share, oldest first]},
     "typical": {is_buy, or (region_id, is_buy): (share, how many orders)}}

    A region is in "typical" from his first order there, filled up to
    MIN_ORDERS with the careful guess.
    """
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=WINDOW_DAYS)
    conn = db.get_connection()
    try:
        # One from before the window counts only while it is still up.
        orders = [o for o in _his_orders(conn, now) if o["region"] and (o["began"] >= since or o["ended"] == now)]
        traded = {(o["region"], o["type_id"]): {} for o in orders}
        earliest = min((o["began"] for o in orders), default=now).date() - timedelta(days=USUAL_DAYS)
        for region, type_id in traded:
            traded[(region, type_id)] = dict(conn.execute(
                "SELECT date, volume FROM market_history WHERE region_id = ? AND type_id = ? AND date >= ?",
                (region, type_id, earliest.isoformat())))
    finally:
        conn.close()

    items, everything, there = defaultdict(list), defaultdict(list), defaultdict(list)
    for order in orders:
        days = max(SHORTEST_DAYS, (order["ended"] - order["began"]).total_seconds() / 86400)
        up = order["began"].date()
        first, last = (up - timedelta(days=USUAL_DAYS)).isoformat(), up.isoformat()
        a_day = sum(units or 0 for day, units in traded[(order["region"], order["type_id"])].items()
                    if first <= day < last) / USUAL_DAYS
        if not a_day or not (order["sold_out"] or days >= TOO_SOON_DAYS or a_day * days >= ENOUGH_TRADE):
            continue
        # Nothing sold yet is "less than one", not "never": a share of zero has
        # no fill time at all. And no more than everything can be his.
        share = min(1.0, max(order["sold"], 1) / (a_day * days))
        items[(order["region"], order["type_id"], order["is_buy"])].append(share)
        everything[order["is_buy"]].append(share)
        there[(order["region"], order["is_buy"])].append(share)
    typical = {side: (statistics.median(shares), len(shares))
               for side, shares in everything.items() if len(shares) >= MIN_ORDERS}
    for (region, side), shares in there.items():
        if side in typical:
            careful = [typical[side][0] * NEW_PLACE] * (MIN_ORDERS - len(shares))
            typical[(region, side)] = (statistics.median(shares + careful), len(shares))
    return {"items": dict(items), "typical": typical}


def measure():
    """
    Everything share_for needs. Worked out once per page (db.remembered);
    outside of a page, ask once and pass it in.
    """
    return db.remembered(("market_share",), _work_out)


def share_for(region_id, type_id, is_buy, measured=None):
    """
    {"share", "source", "orders", "new_place"} -- the share of an item's daily
    volume one of his orders can expect, and what that rests on: `orders` of
    this item, or all he has had in that region when it is only what is usual.
    new_place when that is fewer than MIN_ORDERS, so that it is partly a guess.
    """
    import standing_orders

    measured = measure() if measured is None else measured
    side = int(bool(is_buy))
    anywhere = measured["typical"].get(side)
    if anywhere:
        usual, orders = measured["typical"].get((region_id, side)) or (anywhere[0] * NEW_PLACE, 0)
    else:
        usual, orders = standing_orders.get_market_share(), 0
    new_place = bool(anywhere) and orders < MIN_ORDERS
    own = measured["items"].get((region_id, type_id, side))
    if not own:
        return {"share": usual, "source": SOURCE_TYPICAL if anywhere else SOURCE_GUESS, "orders": orders,
                "new_place": new_place}
    # The middle of a thing that runs from a hundredth to all of it is taken
    # on the logarithm: ten times too much and ten times too little cancel out.
    share = math.exp((sum(math.log(s) for s in own) + USUAL_COUNTS_FOR * math.log(usual))
                     / (len(own) + USUAL_COUNTS_FOR))
    return {"share": share, "source": SOURCE_ITEM, "orders": len(own), "new_place": new_place}


def days_to_sell(units, a_day, share):
    """
    How long until this many have gone, when the region trades `a_day` of them
    and `share` of that is his. None without a volume to divide by.
    """
    if not units or not a_day or a_day <= 0 or share <= 0:
        return None
    return FIRST_BUYER_DAYS + units / (a_day * share)


def in_words(found, is_buy):
    """The same, as the end of a sentence about how long an order will take."""
    percent = f"{found['share'] * 100:.1f}".rstrip("0").rstrip(".")
    if found["share"] < 0.001:
        percent = "under 0.1"
    side = "buy" if is_buy else "sell"
    if found["source"] == SOURCE_ITEM:
        orders = f"{found['orders']} {side} orders" if found["orders"] != 1 else f"one {side} order"
        rest = "a careful guess, because you have sold little there" if found["new_place"] else "what is usual for you"
        return f"{percent}% of what trades, going by your {orders} for it and {rest}"
    if found["new_place"]:
        return f"{percent}% of what trades is a careful guess, because you have {'bought' if is_buy else 'sold'} little there"
    if found["source"] == SOURCE_TYPICAL:
        return f"{percent}% of what trades is usual for your {side} orders"
    return f"{percent}% of what trades is a guess, until your own {side} orders show better"
