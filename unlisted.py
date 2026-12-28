"""
unlisted.py -- what he could put up for sale and hasn't (2026-12-24).

On the day this was written about 600 million ISK of things the maintainer had built
was sitting in hangars with no order up for it: 19 Gas Cloud Scoop II at the
very station he sells at, two months after the jobs were delivered, and three
Enyos after one. My Orders shows what is on the market and Holdings shows
what he owns, and neither says "you made this and never listed it".

WHAT COUNTS. Something he has built, or has sold in the last SOLD_DAYS days;
loose in a hangar, his own or the corp's; with no sell order up anywhere.

AND WHAT DOESN'T. What he builds WITH: minerals and parts he buys, however
often he sold a few. Anything he has marked "Not for sale" on the Overview
(report.get_personal_holdings_type_ids), which is what Keep does here too:
one list, not two. Whatever is inside a ship or a container, or in asset
safety, because nobody can list it from there.

THE PRICE is what building it is judged by everywhere else, pricing.
sale_price at the hub he picked, wherever the stock itself is. With no fresh
market prices it is what people have lately paid (market_history), and the
row says so.
"""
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

SOLD_DAYS = 90
# "Soon", for how much of it all would really turn into ISK.
SOON_DAYS = 30
# A pile worth less than this is not worth a line. They are counted.
TOO_LITTLE = 1_000_000


def _loose_stock(cur):
    """{type_id: {station: {"units", "owners"}}}: what could be listed from where it is."""
    stock = {}

    def add(type_id, place, units, owner):
        here = stock.setdefault(type_id, {}).setdefault(place, {"units": 0, "owners": set()})
        here["units"] += units
        here["owners"].add(owner)

    where = report.resolve_character_asset_locations(cur)
    for item_id, type_id, units, name in cur.execute("""
            SELECT a.item_id, a.type_id, a.quantity, c.name FROM character_assets a
            JOIN characters c ON c.character_id = a.character_id
            WHERE a.location_flag IN ('Hangar', 'Deliveries')""").fetchall():
        place, nested = where.get(item_id, (None, True))
        if not nested:
            add(type_id, place, units, name)

    corp_ids = report._corp_ids_in_scope(cur, None)
    where = report.resolve_corp_asset_locations(cur, corp_ids)
    offices = {item_id for item_id, in cur.execute(
        "SELECT a.item_id FROM corporation_assets a JOIN items i ON i.type_id = a.type_id WHERE i.name = 'Office'")}
    for item_id, type_id, units, holder, name in cur.execute("""
            SELECT a.item_id, a.type_id, a.quantity, a.location_id, c.name FROM corporation_assets a
            JOIN corporations c ON c.corporation_id = a.corporation_id
            WHERE a.location_flag LIKE 'CorpSAG%' OR a.location_flag = 'CorpDeliveries'""").fetchall():
        place, in_safety = where.get(item_id, (None, True))
        if in_safety or (holder != place and holder not in offices):
            continue                        # in asset safety, or in a container in the hangar
        add(type_id, place, units, name)
    return stock


def _his_to_sell(cur):
    """The type_ids he has built, or sold lately and doesn't build with."""
    built = {t for t, in cur.execute(
        "SELECT product_type_id FROM character_industry_jobs WHERE activity_id = 1 "
        "UNION SELECT product_type_id FROM corporation_industry_jobs WHERE activity_id = 1")}
    since = (datetime.now(timezone.utc) - timedelta(days=SOLD_DAYS)).strftime("%Y-%m-%d")
    sold = {t for t, in cur.execute(
        "SELECT DISTINCT type_id FROM transactions WHERE is_buy = 0 AND date >= ?", (since,))}
    return built | (sold - set(_built_with(cur)))


def _built_with(cur):
    """{material: [what he has a blueprint for that uses it]}"""
    uses = {}
    for material, product in cur.execute("""
            SELECT DISTINCT m.material_type_id, i.name
            FROM sde_blueprint_materials m
            JOIN sde_blueprint_products p ON p.blueprint_type_id = m.blueprint_type_id AND p.activity_id = m.activity_id
            JOIN items i ON i.type_id = p.product_type_id
            WHERE m.activity_id = 1 AND m.blueprint_type_id IN (
                SELECT type_id FROM character_blueprints UNION SELECT type_id FROM corporation_blueprints)
            ORDER BY i.name""").fetchall():
        uses.setdefault(material, []).append(product)
    return uses


def find(hub_name):
    """
    {"rows", "places", "keeping", "own_use", "worth", "soon", "at_hub", "small", "has_prices"}

    rows, one per item per station, the most to be had soonest first:
        type_id, name, units, place, owners (names), units_everywhere
        price, asking   as pricing.sale_price; price is None when nobody is
                        selling any and nobody has bought any in a month
        from_sales      True when price is only what people have lately paid
        worth           for the units here, after sales tax and broker fee
        breakeven       what one has to sell for to get back what it cost,
                        None when that isn't known
        below           True when it sells for less than that
        sells_in        days for everything he has of it, None when unknown
        used_for        names of things he builds with it
    places is [(station, name, worth)], the fullest first. keeping is
    [(type_id, name, units)] marked "Not for sale". own_use is the names of what
    he builds for his own builds (build_plan.made_for_own_use). soon is the part of worth
    that would sell within SOON_DAYS, at_hub the part that is where it would
    be sold. small counts the piles under TOO_LITTLE. has_prices is False when
    the hub's orders aren't loaded and every price is from past sales.
    """
    conn = db.get_connection()
    cur = conn.cursor()
    stock = _loose_stock(cur)
    listed = report.get_listed_qty_by_type()
    keeping = report.get_personal_holdings_type_ids()
    used_for = _built_with(cur)
    his = _his_to_sell(cur)
    for_himself = build_plan.made_for_own_use(cur)
    ours = [t for t in stock if t in his and not listed.get(t) and t not in for_himself]
    names = dict(cur.execute("SELECT type_id, name FROM items").fetchall())
    stations = dict(cur.execute("SELECT location_id, name FROM stations").fetchall())
    conn.close()

    region_id = market_universe.HUBS.get(hub_name)
    station_id = market_universe.HUB_STATIONS.get(hub_name)
    fee_rate = industry_calculator.get_sell_fee_rate(station_id)[0]
    book = (station_trading.peek_recent_hub_caches() or {}).get(hub_name) or {}
    breakevens = report.get_breakeven_by_type()
    shares = market_share.measure()

    out = {"rows": [], "keeping": [], "worth": 0.0, "soon": 0.0, "small": 0, "has_prices": bool(book),
           "own_use": sorted(names.get(t) or f"type {t}" for t in stock if t in his and t in for_himself and not listed.get(t))}
    places = {}
    for type_id in ours:
        everywhere = sum(here["units"] for here in stock[type_id].values())
        name = names.get(type_id) or f"type {type_id}"
        if type_id in keeping:
            out["keeping"].append((type_id, name, everywhere))
            continue
        price, asking = industry_calculator.sale_price(
            (book.get(type_id) or {}).get("sell"), hub_name, type_id)
        from_sales = price is None
        if from_sales:
            price = market_history.usual_price(market_history.peek_history(region_id, type_id, days=30))
        each = price * (1 - fee_rate) if price is not None else 0.0
        volume = standing_orders.sellability(region_id, type_id)["volume"]
        per_day = standing_orders.earning_rate(region_id, type_id, each, volume, shares)["yours_per_day"]
        soon = min(everywhere, per_day * SOON_DAYS) / everywhere if per_day else 0.0
        for place, here in stock[type_id].items():
            worth = here["units"] * each
            if price is not None and worth < TOO_LITTLE:
                out["small"] += 1
                continue
            out["worth"] += worth
            out["soon"] += worth * soon
            places[place] = places.get(place, 0.0) + worth
            out["rows"].append({
                "type_id": type_id, "name": name, "units": here["units"], "units_everywhere": everywhere,
                "place": place, "place_name": stations.get(place) or "Unnamed structure",
                "owners": sorted(here["owners"]), "price": price, "asking": asking,
                "from_sales": from_sales and price is not None, "worth": worth, "soon": worth * soon,
                "breakeven": breakevens.get(type_id),
                "below": price is not None and price < (breakevens.get(type_id) or 0),
                "sells_in": market_share.days_to_sell(everywhere, per_day, 1),
                "used_for": used_for.get(type_id, [])})
    out["rows"].sort(key=lambda r: (-r["soon"], -r["worth"], r["name"]))
    out["keeping"].sort(key=lambda k: k[1])
    out["at_hub"] = places.get(station_id, 0.0)
    out["places"] = [(place, stations.get(place) or "Unnamed structure", worth)
                     for place, worth in sorted(places.items(), key=lambda p: -p[1])]
    return out
