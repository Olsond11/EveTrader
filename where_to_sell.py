"""
where_to_sell.py -- which hub what he has would sell best at (2026-12-25).

He builds in one place and sells nearly all of it in one other, because it is
near. On the day this was written the next hub over was paying a quarter more
for the middle one of the things he builds, and trading half as many of them.
Whether that is worth the trip is a different answer for every item, and no
page had it: they all price at the one hub he picks.

ONLY WHAT HE HAS. The first version, that same morning, had everything he
builds, with what his last job made for the ones he had none of. The maintainer: "I
think this might work better showing me which listed item or items I have
built but haven't sold yet." So a line is something he could act on today:

  * what he has LISTED, a line for each station it is up at;
  * what he has BUILT that is loose in a hangar, his own or the corp's, less
    what his Build Plan is still going to use of it.

WHAT IT COMPARES, for the units on the line:

  * the price: what building it is judged by everywhere else, pricing.
    sale_price at that hub, less that station's own fees and what repricing
    the order costs. Where it is listed already the broker fee has been paid,
    so staying put doesn't pay it again and moving does;
  * how long they take to go: the region's trade times the part of it that is
    usually his there (market_share), after whatever else of it he has listed
    there already.

A line is held against WHERE IT IS: the hub it is listed at, or for a hangar
his default hub, which is where it would go otherwise.

A HIGH PRICE THAT TAKES A MONTH IS NOT A HIGH PRICE. By the time an order of
his had been up about ten days it was asking 10% less than it started at,
after 22 days 19% less and after 47 days 39% less (80 of his orders). That is
about 1% for every day of waiting, so that is what a day costs here
(WAITING_COSTS). It is what lets a price and a number of days be compared at
all, and it is an average: some items never come down.

WORTH A TRIP. He hauls it himself, so there is no fee to count and no way to
know what an hour of his is worth. Another hub is "better" only when it leaves
him a tenth more and at least a million: the same tenth he wants before
building a part is worth a job. A pile in a hangar that is worth less than
that million everywhere can never be, so it is only counted.

WHAT IT WON'T GUESS. A hub where nobody has looked up the sales, where none
were sold in a month, or where nobody is selling any now, is shown and never
picked. The sales figures come in after a data refresh, a few at a time
(standing_orders.top_up_buildable_history).

ONE TRIP (load, the same evening). Picking the hub is half of it: he then took
nine things to Jita by hand, from two stations. So for one hub: what to pick
up where, as much as fits, the most ISK for each cubic metre first. Since he is
going anyway, what is a tenth better there comes along without the million.
Nothing is picked up that isn't WORTH_THE_BOTHER where it is. And to his default hub goes what is in hangars
elsewhere and would sell best there: that is no gain over anything, it is what
he builds it for.
"""
import math
from datetime import datetime, timedelta, timezone

import build_plan
import db
import industry_calculator
import market_history
import market_share
import market_universe
import report
import standing_orders
import station_trading
import unlisted

# Where he has sold in this time is where he sells.
LATELY_DAYS = 90
WAITING_COSTS = 0.01
WORTH_A_TRIP = 1.10
WORTH_A_TRIP_ISK = 1_000_000
WORTH_THE_BOTHER = 100_000

HUBS_SETTING_KEY = "where_to_sell_hubs"
CARGO_SETTING_KEY = "where_to_sell_m3"
LEAVE_SETTING_KEY = "where_to_sell_leave"


def hubs(home):
    """
    The hubs to compare, `home` first: the ones he ticked, or until he has,
    the ones he has an order up at or has sold at lately.
    """
    saved = db.get_setting(HUBS_SETTING_KEY)
    if saved is not None:
        chosen = set(saved.split(","))
    else:
        since = (datetime.now(timezone.utc) - timedelta(days=LATELY_DAYS)).strftime("%Y-%m-%d")
        conn = db.get_connection()
        places = {place for place, in conn.execute(
            "SELECT location_id FROM character_orders WHERE is_buy_order = 0 UNION "
            "SELECT location_id FROM transactions WHERE is_buy = 0 AND transaction_id > 0 AND date >= ?", (since,))}
        conn.close()
        chosen = {name for name, station in market_universe.HUB_STATIONS.items() if station in places}
    return [home] + [name for name in market_universe.HUBS if name in chosen and name != home]


def set_hubs(names):
    db.set_setting(HUBS_SETTING_KEY, ",".join(names))


def _what_he_has(cur):
    """
    [{"type_id", "station", "units", "places", "kept"}] -- a line each. station
    is where they are listed, or None for what is loose in hangars: places is
    then [(station, units, whose)], the fullest first, and kept is how many
    more there are that the Build Plan is going to use.
    """
    lines = [{"type_id": type_id, "station": station, "units": units, "places": [], "kept": 0}
             for type_id, station, units in cur.execute("""
        SELECT type_id, location_id, SUM(volume_remain) FROM character_orders
        WHERE is_buy_order = 0 AND volume_remain > 0 GROUP BY type_id, location_id""").fetchall()]
    built = {type_id for type_id, in cur.execute(
        "SELECT product_type_id FROM character_industry_jobs WHERE activity_id = 1 "
        "UNION SELECT product_type_id FROM corporation_industry_jobs WHERE activity_id = 1")}
    keeping = report.get_personal_holdings_type_ids() | build_plan.made_for_own_use(cur)
    planned = build_plan.committed_materials() if db.is_subtract_committed_enabled() else {}
    hub_stations = set(market_universe.HUB_STATIONS.values())
    for type_id, here in unlisted._loose_stock(cur).items():
        if type_id not in built or type_id in keeping:
            continue
        claimed = math.ceil(planned[type_id]["quantity"]) if type_id in planned else 0
        kept, places = 0, []
        # The plan's come out of where he builds before where he sells.
        for place, there in sorted(here.items(), key=lambda p: (p[0] in hub_stations, -p[1]["units"])):
            stay = min(there["units"], claimed - kept)
            kept += stay
            if there["units"] > stay:
                places.append((place, there["units"] - stay, sorted(there["owners"])))
        if places:
            places.sort(key=lambda p: -p[1])
            lines.append({"type_id": type_id, "station": None, "units": sum(p[1] for p in places),
                          "places": places, "kept": kept})
    return lines


def listed_at_hubs():
    """{type_id: {hub: units}} -- what he has up for sale at each hub's own station."""
    hub_at = {station: name for name, station in market_universe.HUB_STATIONS.items()}
    conn = db.get_connection()
    out = {}
    for type_id, station, units in conn.execute(
            "SELECT type_id, location_id, SUM(volume_remain) FROM character_orders "
            "WHERE is_buy_order = 0 AND volume_remain > 0 GROUP BY type_id, location_id"):
        if station in hub_at:
            out.setdefault(type_id, {})[hub_at[station]] = units
    conn.close()
    return out


def worth_the_trip(there, here):
    """
    Whether so much ISK at another hub is enough more than so much here. here
    is None when what it would bring here can't be judged.
    """
    if here is None:
        return there >= WORTH_A_TRIP_ISK
    return there - here >= WORTH_A_TRIP_ISK and there >= here * WORTH_A_TRIP


def kept_while_waiting(ahead, days):
    """
    The part of today's price he gets on average for units that sell evenly
    from `ahead` days from now until `days`, with WAITING_COSTS off a day.
    """
    worthless = 1 / WAITING_COSTS

    def so_far(day):
        day = min(day, worthless)
        return day - WAITING_COSTS * day * day / 2
    return (so_far(days) - so_far(ahead)) / (days - ahead)


def at_hub(hub_name, type_id, units, ahead, sell_orders, shares=None, listed=False):
    """
    What `units` of it would do at one hub, with `ahead` more of his up there
    to go before them. listed when these are the ones that are up there.

        price, asking   as pricing.sale_price
        from_sales      True when nobody is selling any there and the price is
                        what people have lately paid in the region
        each            for one, after fees and repricing
        volume          how many trade there a day, None when unknown
        checked         False when nobody has looked that up
        days            until the last one is gone, those before it included
        worth           for all of them, less what waiting costs; None when the
                        hub can't be judged
        share_note      what the days go by
    """
    region_id, station_id = market_universe.HUBS[hub_name], market_universe.HUB_STATIONS[hub_name]
    price, asking = industry_calculator.sale_price(sell_orders, hub_name, type_id)
    from_sales = price is None
    if from_sales:
        price = market_history.usual_price(market_history.peek_history(region_id, type_id, days=30))
    sells = standing_orders.sellability(region_id, type_id)
    out = {"hub": hub_name, "price": price, "asking": asking, "from_sales": from_sales and price is not None,
           "volume": sells["volume"], "checked": sells["checked"], "ahead": ahead, "listed": listed,
           "each": None, "days": None, "worth": None, "share_note": None}
    if price is None:
        return out
    found = market_share.share_for(region_id, type_id, False, shares)
    per_day = (sells["volume"] or 0) * found["share"]
    fee_rate, sales_tax = industry_calculator.get_sell_fee_rate(station_id)[:2]
    if listed:
        fee_rate = sales_tax                # the broker has had his
    out["each"] = price * (1 - fee_rate) - standing_orders.repricing_each(price, units, per_day or None, station_id)
    if per_day:
        out["days"] = market_share.days_to_sell(ahead + units, per_day, 1)
        out["share_note"] = market_share.in_words(found, False)
        if not from_sales:
            out["worth"] = units * out["each"] * kept_while_waiting(ahead / per_day, out["days"])
    return out


def _judged(home):
    """
    (hubs, rows, at) for compare and load. rows as compare has them, and with
    "station", and "small" for a pile that isn't worth a trip to anywhere. at
    is at_hub with the prices filled in. (hubs, None, None) without prices.
    """
    names = hubs(home)
    books = station_trading.peek_recent_hub_caches()
    if not books:
        return names, None, None
    conn = db.get_connection()
    cur = conn.cursor()
    lines = _what_he_has(cur)
    used_for = unlisted._built_with(cur)
    items = {type_id: (name, m3) for type_id, name, m3 in cur.execute("SELECT type_id, name, volume FROM items")}
    stations = dict(cur.execute("SELECT location_id, name FROM stations").fetchall())
    conn.close()
    hub_at = {station: name for name, station in market_universe.HUB_STATIONS.items()}
    listed = {(line["type_id"], line["station"]): line["units"] for line in lines if line["station"]}
    shares = market_share.measure()

    def look(name, type_id, units, more=0, listed_here=False):
        """more of the same are on their way there and go first."""
        ahead = 0 if listed_here else listed.get((type_id, market_universe.HUB_STATIONS[name]), 0)
        return at_hub(name, type_id, units, ahead + more, (books.get(name) or {}).get(type_id, {}).get("sell"),
                      shares, listed=listed_here)

    rows = []
    for line in lines:
        type_id, station, units = line["type_id"], line["station"], line["units"]
        now = hub_at.get(station) if station else home
        at = {name: look(name, type_id, units, listed_here=name == now and station is not None)
              for name in names + [now] * (now is not None and now not in names)}
        judged = [name for name in at if at[name]["worth"] is not None]
        best = max(judged, key=lambda name: at[name]["worth"], default=None)
        gain = None
        if now in judged:
            if not worth_the_trip(at[best]["worth"], at[now]["worth"]):
                best = now
            gain = at[best]["worth"] - at[now]["worth"]
        elif best is not None and not worth_the_trip(at[best]["worth"], None):
            best = None
        name, m3 = items.get(type_id) or (None, None)
        rows.append({
            "type_id": type_id, "name": name or f"type {type_id}", "m3": m3, "units": units, "kept": line["kept"],
            "station": station, "listed_at": (stations.get(station) or "Unnamed structure") if station else None,
            "places": [{"station": place, "name": stations.get(place) or "Unnamed structure", "units": there, "whose": whose}
                       for place, there, whose in line["places"]],
            "used_for": used_for.get(type_id, []), "now": now, "at": at, "best": best, "gain": gain,
            "small": station is None and bool(judged) and all(at[name]["worth"] < WORTH_A_TRIP_ISK for name in judged)})
    return names, rows, look


def compare(home):
    """
    {"hubs", "rows", "has_prices", "unchecked", "small"}

    rows, the most to be gained by a trip first:
        type_id, name, units, m3 (of one, None when not known)
        listed_at       the station they are up at, as a name, or None for what
                        is in a hangar
        places          [{"station", "name", "units", "whose"}] for what is in
                        a hangar
        kept            how many more there are, for the Build Plan
        used_for        names of things he builds with it
        now             the hub it is held against. None when it is listed
                        somewhere that isn't a hub
        at              {hub: at_hub(...)}
        best            the hub to take them to. now when no other is worth a
                        trip; None when now can't be judged and no other is
        gain            what the best one leaves him over now, in ISK. None
                        when now can't be judged
    unchecked is {hub: how many of the rows nobody has looked up the sales of}.
    small counts the piles in a hangar that aren't worth a trip to anywhere.
    has_prices is False when the hubs' orders aren't loaded: no rows then.
    """
    names, rows, _look = _judged(home)
    out = {"hubs": names, "rows": [r for r in rows or [] if not r["small"]], "has_prices": rows is not None}
    out["small"] = len(rows or []) - len(out["rows"])
    out["unchecked"] = {name: sum(1 for r in out["rows"] if not r["at"][name]["checked"]) for name in names}
    out["rows"].sort(key=lambda r: (r["best"] in (r["now"], None), -(r["gain"] or 0), r["name"], r["listed_at"] or ""))
    return out


def load(home, hub, cargo_m3, leave=(), skip=()):
    """
    One trip to one hub: {"stops", "later", "unmeasured", "m3", "worth", "gain",
    "all_m3", "jumps"}, or None without prices.

    stops, the most to be had first: {"station", "name", "leave", "jumps",
        "m3", "value", "lines"}. leave is one of his choice not to go by; its
        lines are there, and nothing of them is on board.
    lines, the same way: {"key", "type_id", "name", "listed", "whose", "have",
        "take", "m3", "worth", "gain", "value", "by_the_way", "skip",
        "used_for", "kept"}. take of have units, for m3 of cargo. worth is what
        they bring there after fees, less what waiting costs, and gain how much
        more that is than where they are now: None when that isn't known, and
        for what goes from a hangar to his default hub. value is whichever of
        the two put it on the list. by_the_way when it wouldn't be worth a trip.
        skip is one he has unticked. key says which, for skip.
    later: the lines there was no room for, or not for all of it, with what is
    left over as take. all_m3 is what everything he hasn't left out would need.
    unmeasured: names of what nobody has looked up the size of yet.
    """
    _names, rows, look = _judged(home)
    if rows is None:
        return None
    there_now = market_universe.HUB_STATIONS[hub]
    lines = []
    for row in rows:
        there = row["at"].get(hub)
        if there is None or there["worth"] is None:
            continue
        before = row["at"][row["now"]]["worth"] if row["now"] else None
        # In a hangar and to be sold at his own hub: it has to get there.
        delivery = row["station"] is None and hub == home
        gain = None if delivery or before is None else there["worth"] - before
        value = there["worth"] if gain is None else gain
        worth_it = row["best"] == hub
        by_the_way = (not worth_it and row["best"] in (row["now"], None)
                      and (gain is None or there["worth"] >= before * WORTH_A_TRIP))
        if not worth_it and not by_the_way:
            continue
        for place in row["places"] or [{"station": row["station"], "name": row["listed_at"], "units": row["units"], "whose": []}]:
            part = place["units"] / row["units"]
            if place["station"] == there_now or value * part < WORTH_THE_BOTHER:
                continue
            lines.append({
                "key": f"{row['type_id']}:{place['station']}:{'listed' if row['station'] else 'hangar'}",
                "type_id": row["type_id"], "name": row["name"], "one_m3": row["m3"], "used_for": row["used_for"], "kept": row["kept"],
                "listed": row["station"] is not None, "whose": place["whose"], "have": place["units"], "by_the_way": by_the_way,
                "station": place["station"], "place": place["name"], "before": None if gain is None else before / row["units"],
                "value": value * part, "take": 0, "m3": 0.0, "worth": 0.0, "gain": None})
    unmeasured = sorted({line["name"] for line in lines if not line["one_m3"]})
    lines = [line for line in lines if line["one_m3"]]
    lines.sort(key=lambda line: (-line["value"] / (line["have"] * line["one_m3"]), line["key"]))

    out = {"later": [], "unmeasured": unmeasured, "m3": 0.0, "worth": 0.0, "gain": 0.0, "all_m3": 0.0}
    on_board = {}
    for line in lines:
        line["skip"], line["leave"] = line["key"] in skip, line["station"] in leave
        if line["skip"] or line["leave"]:
            line["m3"] = line["have"] * line["one_m3"]
            continue
        fits = min(line["have"], int((cargo_m3 - out["m3"]) / line["one_m3"] + 1e-9))
        if fits < line["have"] and line["value"] * fits / line["have"] < WORTH_THE_BOTHER:
            fits = 0
        if fits > 0:
            # Again, for how many really go and behind the ones that go already.
            worth = look(hub, line["type_id"], fits, more=on_board.get(line["type_id"], 0))["worth"]
            gain = None if line["before"] is None else worth - line["before"] * fits
            line["value"] = worth if gain is None else gain
            if line["value"] < WORTH_THE_BOTHER:
                continue                    # with those there already, one too many
            line.update(take=fits, m3=fits * line["one_m3"], worth=worth, gain=gain)
            out["gain"] += gain or 0.0
            on_board[line["type_id"]] = on_board.get(line["type_id"], 0) + fits
            out["m3"] += line["m3"]
            out["worth"] += line["worth"]
        out["all_m3"] += line["have"] * line["one_m3"]
        if fits < line["have"]:
            over = line["have"] - fits
            out["later"].append(dict(line, take=over, m3=over * line["one_m3"]))
    stops = {}
    for line in lines:
        if not line["take"] and not line["skip"] and not line["leave"]:
            continue
        stop = stops.setdefault(line["station"], {"station": line["station"], "name": line["place"], "leave": line["leave"],
                                                  "m3": 0.0, "value": 0.0, "lines": []})
        stop["lines"].append(line)
        if not line["skip"]:
            stop["m3"] += line["m3"]
            stop["value"] += line["value"]
    conn = db.get_connection()
    systems = dict(conn.execute("SELECT location_id, system_id FROM stations").fetchall())
    conn.close()
    goal = market_universe.TRADE_HUB_IDS[hub]["system"]
    for stop in stops.values():
        stop["lines"].sort(key=lambda line: (line["skip"], -line["value"], line["name"]))
        stop["jumps"] = market_universe.get_jump_count(systems.get(stop["station"]), goal)
    out["stops"] = sorted(stops.values(), key=lambda stop: (stop["leave"], -stop["value"], stop["name"]))
    out["jumps"] = market_universe.get_jump_count(market_universe.TRADE_HUB_IDS[home]["system"], goal)
    return out


def cargo_m3():
    """The cargo space he filled in last, or None."""
    return float(db.get_setting(CARGO_SETTING_KEY) or 0) or None


def set_cargo_m3(m3):
    db.set_setting(CARGO_SETTING_KEY, str(m3))


def not_going_by():
    """The stations he has unticked. They stay that way until he ticks them."""
    return {int(station) for station in (db.get_setting(LEAVE_SETTING_KEY) or "").split(",") if station}


def set_not_going_by(stations):
    db.set_setting(LEAVE_SETTING_KEY, ",".join(str(station) for station in sorted(stations)))


def wants_history(home):
    """[(region_id, type_ids, how old)] whose sales it needs, for standing_orders.top_up_buildable_history."""
    conn = db.get_connection()
    has = {line["type_id"] for line in _what_he_has(conn.cursor())}
    conn.close()
    return [(market_universe.HUBS[name], has, standing_orders.BUILDABLE_HISTORY_MAX_AGE_SECONDS) for name in hubs(home)]


def look_up_for_the_trip(home):
    """
    How big what he has is, and how far its places are from each hub. EVE is
    asked once for each: neither changes. Only on the thread nobody waits for.
    """
    conn = db.get_connection()
    lines = _what_he_has(conn.cursor())
    systems = dict(conn.execute("SELECT location_id, system_id FROM stations").fetchall())
    conn.close()
    market_universe.ensure_item_volumes_cached({line["type_id"] for line in lines})
    at = {line["station"] for line in lines} | {place[0] for line in lines for place in line["places"]}
    starts = {systems.get(station) for station in at} | {market_universe.TRADE_HUB_IDS[home]["system"]}
    market_universe.ensure_jump_counts_cached(
        {(start, market_universe.TRADE_HUB_IDS[name]["system"]) for start in starts if start for name in hubs(home)})
