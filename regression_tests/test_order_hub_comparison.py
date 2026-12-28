"""
My Orders: comparing an order against the hub you actually trade in, and
saying so when there's nothing to compare against at all (the maintainer,
2026-10-05: "Can you double check my buy orders section? It doesn't seem
to be updating").

WHAT HE WAS SEEING. All 7 of his buy orders sit in a player structure
(Botane - Cheapest Market) while all 14 sell orders sit at Dodixie
station. The status check only ever compared an order against others at
its OWN location_id, and nobody else bids at Botane -- so `competing` came
back empty, and the code then set `best_price = my_price` and `is_best =
True`. The Best Price column was his own price echoed back, moving only
when he moved it, and the Status said "Best" exactly as it would if the
comparison had worked. Two different situations, one indistinguishable
display.

Both halves are fixed here. A missing competitor is now a missing number
rather than a copy of your own, and the hubs you actually trade in can be
put beside each order -- because where you BUY and where you SELL need not
be the same place: "It is cheaper to buy out of botane, but I do all my
selling out of dodixie. I still undercut dodixie orders and would like to
compare to there vs where I am buying."

Covers:
  - no competitor at your own location -> best_price None, flagged, and
    rendered as a dash rather than your own price;
  - which side beats you: a BUY order loses to a HIGHER bid, a SELL order
    to a LOWER ask;
  - hub comparison is scoped to that hub's own station, not its region;
  - a hub that IS the order's own location produces no duplicate column;
  - the saved selection: never set falls back to the default hub, while
    unticking everything really means none.
"""
import tempfile
import time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

SINQ = 10000032          # Dodixie's region
DODIXIE = 60011866       # Dodixie's main station
BOTANE = 1044961079041   # the player structure his buy orders live in
TRIT = 34

conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (?, 'Tritanium')", (TRIT,))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Dodixie IX - Moon 20', 30002659, 0)", (DODIXIE,))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Botane - Cheapest Market', 30002659, 1)", (BOTANE,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (1001, 'Pilot Alpha', 1, 1, ?)", (time.time(),))
# His shape exactly: the buy order off in the structure, the sell at the hub.
conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, location_id, "
             "region_id, volume_remain, issued) VALUES (9001, ?, 1, 100.0, ?, ?, 10, '2026-10-01T00:00:00Z')",
             (TRIT, BOTANE, SINQ))
conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, location_id, "
             "region_id, volume_remain, issued) VALUES (9002, ?, 0, 500.0, ?, ?, 10, '2026-10-01T00:00:00Z')",
             (TRIT, DODIXIE, SINQ))
conn.commit()
conn.close()

import market_universe
market_universe.ensure_station_names_cached = lambda ids: None
market_universe.ensure_location_security_cached = lambda ids: None
market_universe.get_location_security = lambda loc: (0.9, "high")
market_universe.get_station_name = lambda loc: {DODIXIE: "Dodixie IX - Moon 20",
                                                BOTANE: "Botane - Cheapest Market"}.get(loc, str(loc))

import undercut_check as uc


def order(order_id, price, is_buy, location_id):
    return {"order_id": order_id, "price": price, "is_buy_order": is_buy, "location_id": location_id}


# The region book. Botane holds only HIS buy order -- nobody to compare
# against. Dodixie has a higher bid (beats his buy) and a cheaper ask
# (undercuts his sell).
REGION_BOOK = [
    order(9001, 100.0, True, BOTANE),       # his own, must be excluded
    order(5001, 120.0, True, DODIXIE),      # a better bid, at the hub
    order(5004, 110.0, True, DODIXIE),      # a worse bid -- present so "best bid" can't
                                            # accidentally be the MINIMUM and still look right
    order(5002, 480.0, False, DODIXIE),     # a cheaper ask, at the hub
    order(5005, 520.0, False, DODIXIE),     # a dearer ask, same reason in reverse
    order(9002, 500.0, False, DODIXIE),     # his own
]
uc.get_order_book_for_check = lambda region_id, type_id: list(REGION_BOOK)

print("=" * 72)
print("No competitor at your own location is a missing number, not your own")
print("=" * 72)

buy, sell = None, None
for s in uc.get_order_statuses(compare_hubs=()):
    (buy, sell) = (s, sell) if s["is_buy_order"] else (buy, s)

assert buy["best_price"] is None, (
    f"the buy order reported a best price of {buy['best_price']}. Nobody else has an order at Botane, so "
    f"there is no such number -- substituting his own price is what made this column look alive while "
    f"reporting nothing."
)
assert buy["has_competition"] is False
assert buy["is_best"] is True, "with nobody there, nothing beats him -- the Overview's counts read it that way"
print(f"   buy at Botane: best_price={buy['best_price']}, has_competition={buy['has_competition']}")

assert sell["has_competition"] is True and sell["best_price"] == 480.0, sell
assert sell["is_best"] is False, "a 480 ask at the same station undercuts his 500"
print(f"   sell at Dodixie: best_price={sell['best_price']}, undercut")

print("=" * 72)
print("Which side beats you")
print("=" * 72)

# A buy order is beaten by a HIGHER bid; a sell order by a LOWER ask.
assert uc._best_competing_price(REGION_BOOK, DODIXIE, 0, True) == 120.0, (
    "a buy order competes with the HIGHEST bid -- that buyer gets the stock first. Taking the lowest "
    "would quietly tell you you're winning while someone outbids you."
)
assert uc._best_competing_price(REGION_BOOK, DODIXIE, 0, False) == 480.0, (
    "a sell order competes with the LOWEST ask"
)
assert uc._best_competing_price(REGION_BOOK, BOTANE, 9001, True) is None, (
    "his own order was counted as its own competition"
)
print("   bids take the max, asks take the min, your own order is excluded")

print("=" * 72)
print("Hub comparison: his buy order vs where he actually sells")
print("=" * 72)

with_hub = {}
for s in uc.get_order_statuses(compare_hubs=("Dodixie",)):
    with_hub["buy" if s["is_buy_order"] else "sell"] = s

buy_cmp = with_hub["buy"]["hub_comparisons"]
assert len(buy_cmp) == 1 and buy_cmp[0]["hub"] == "Dodixie", buy_cmp
assert buy_cmp[0]["best_price"] == 120.0, (
    f"expected Dodixie's best BID (120) beside his 100 buy order, got {buy_cmp[0]}. This is the number he "
    f"was missing: he bids at Botane but the sellers he's bidding for are at Dodixie."
)
assert buy_cmp[0]["beats_you"] is True, "120 > his 100, so Dodixie is taking the stock first"
print(f"   buy 100.00 at Botane vs Dodixie bid {buy_cmp[0]['best_price']:,.2f} -> outbid")

sell_cmp = with_hub["sell"]["hub_comparisons"]
assert len(sell_cmp) == 1 and sell_cmp[0]["is_own_location"] is True, (
    f"the sell order's Dodixie entry is {sell_cmp}. It already IS at Dodixie station, so the entry has to "
    f"be a flagged placeholder -- not a repeat of the Best Price beside it."
)
assert sell_cmp[0]["best_price"] is None, "a placeholder must not carry a price to print twice"
print("   sell order already at Dodixie: placeholder, not a duplicate price")

# The invariant that actually broke: headers come from the hub selection,
# cells from this list. A screenshot caught a sell row whose "Open in EVE"
# button had slid under "Building" because one entry was omitted.
for hubs in ((), ("Dodixie",), ("Dodixie", "Jita"), ("Jita", "Dodixie", "Amarr")):
    for s_row in uc.get_order_statuses(compare_hubs=hubs):
        assert len(s_row["hub_comparisons"]) == len(hubs), (
            f"{len(hubs)} hub(s) selected but {len(s_row['hub_comparisons'])} cell(s) returned for "
            f"{'buy' if s_row['is_buy_order'] else 'sell'} order {s_row['name']}. Every later column in "
            f"that row shifts one place left."
        )
        assert [c["hub"] for c in s_row["hub_comparisons"]] == list(hubs), "cells must stay in header order"
print("   one cell per selected hub, in order, for every row")

print("=" * 72)
print("Hub comparison looks at the hub's STATION, not its whole region")
print("=" * 72)

# A better bid elsewhere in the same region must not be reported as
# Dodixie's -- you can't trade against an order you'd have to fly to.
REGION_BOOK.append(order(5003, 999.0, True, BOTANE))
rescanned = [s for s in uc.get_order_statuses(compare_hubs=("Dodixie",)) if s["is_buy_order"]][0]
assert rescanned["hub_comparisons"][0]["best_price"] == 120.0, (
    f"a 999 bid sitting at Botane was reported as Dodixie's best ({rescanned['hub_comparisons'][0]}). The "
    f"column names a station; it has to mean that station."
)
# ...though it IS now competition at his own location.
assert rescanned["best_price"] == 999.0 and rescanned["has_competition"] is True
print("   Dodixie column still 120.00; his own location now reads 999.00")

print("=" * 72)
print("The saved selection")
print("=" * 72)

assert db.get_order_compare_hubs() is None, "nothing saved yet"
db.set_order_compare_hubs(["Dodixie", "Jita"])
assert db.get_order_compare_hubs() == ["Dodixie", "Jita"]
db.set_order_compare_hubs([])
assert db.get_order_compare_hubs() == [], (
    "unticking every box came back as 'never set', which would hand it straight back to the default-hub "
    "fallback -- a checkbox you can't actually turn off."
)
print("   never set -> None, set -> the list, emptied -> [] (not None)")

print("=" * 72)
print("End to end: the page shows a dash, and the hub column")
print("=" * 72)

# Back to his real situation: nobody else bidding at Botane.
REGION_BOOK.pop()

import station_trading as st
st.peek_full_hub_caches = lambda: {}
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0, "ttl_seconds": 300}
import app as flaskapp
flaskapp.app.config["TESTING"] = True
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
import app_routes.character_data
app_routes.character_data.top_up_sales_figures = lambda: None      # asks EVE, in the background
db.set_order_compare_hubs(["Dodixie"])

client = flaskapp.app.test_client()
html = client.get("/orders").get_data(as_text=True)
assert "Only you" in html, (
    "the page still can't say that a comparison found nobody. That wording is the whole fix: 'Best' and "
    "'we found no one' looked identical, which is why this went unnoticed."
)
assert 'name="compare_hubs" value="Dodixie"' in html, "the hub toggle is missing from the page"
assert "120.00" in html, "Dodixie's competing bid never reached the table"
# The buy row's Best Price must NOT be his own 100.00 dressed up as a finding.
buy_row = html.split('data-side="buy"')[1]
assert "&mdash;" in buy_row, "the empty Best Price cell isn't rendering as a dash"
print("   dash shown, hub toggle present, Dodixie's 120.00 in the table")

print()
print("ALL CASES PASSED")
