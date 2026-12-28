"""
A price that could not be looked up is not "no sell orders" (2026-12-23).

price_materials' live path swallowed every exception and carried on with an
empty order book, so ESI being down, ESI being out of budget and a bug in
this app all read as a fact about the material: "no sell orders". It hid a
NameError once, which took a session to find.

What is held to here: the line says which of the two it is, the page says it
too, ESI trouble is one line in the log, and anything else is logged with
its traceback.
"""
import contextlib
import io

import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import requests

import industry_calculator as ic
from industry_calculator import build_economics
import market_browser

JITA, AMARR = 60003760, 60008494
NEED = [{"type_id": t, "name": n, "quantity": 10, "base_quantity": 10}
        for t, n in ((1, "Listed"), (2, "Nobody sells it"), (3, "Down"), (4, "Down too"))]


def book(type_id, hub_name):
    if type_id >= 3 and hub_name == "Jita":
        raise broken
    station = {"Jita": JITA, "Amarr": AMARR}[hub_name]
    orders = [] if type_id == 2 else [
        {"price": 5.0, "location_id": station, "volume_remain": 1000}]
    return {"sell_orders": orders, "buy_orders": []}


ic.market_browser.get_item_order_book = book


def priced():
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        lines, total = ic.price_materials(NEED, "Jita", ignore_holdings=True)
    return {li["type_id"]: li for li in lines}, total, said.getvalue()


for broken in (requests.exceptions.HTTPError("503 Server Error"),
               market_browser.RateLimited("budget is spent")):
    lines, total, log = priced()
    assert (lines[1]["market_unavailable"], lines[1]["market_lookup_failed"]) == (False, False)
    assert (lines[2]["market_unavailable"], lines[2]["market_lookup_failed"]) == (True, False), (
        "an empty order book was reported as a failed lookup")
    assert (lines[3]["market_unavailable"], lines[3]["market_lookup_failed"]) == (True, True), (
        "a failed lookup was reported as nobody selling it")
    assert total == 50.0
    assert log.count("\n") == 1 and "2 of 4" in log and str(broken) in log, log
    assert "Traceback" not in log
print("OK: ESI trouble is told apart from an empty order book, in one line of the log")

broken = NameError("name 'best_ask' is not defined")
lines, total, log = priced()
assert lines[3]["market_lookup_failed"], "one bad material must still not take the page down"
assert "Traceback" in log and "best_ask" in log and "in book" in log, (
    "a bug in the app has to leave its traceback in the log:\n" + log)
print("OK: a bug in the app leaves its traceback")

broken = requests.exceptions.ConnectionError("no route")
with contextlib.redirect_stdout(io.StringIO()):
    both = {li["type_id"]: li for li in ic.price_materials_at_hubs(NEED, "Jita", "Amarr")["line_items"]}
assert (both[3]["market_lookup_failed_a"], both[3]["market_lookup_failed_b"]) == (True, False)
assert (both[2]["market_lookup_failed_a"], both[2]["market_lookup_failed_b"]) == (False, False)
print("OK: the two-hub comparison says which side failed")

# ---- the Build Plan's own reason ----------------------------------------
build_economics.get_material_requirements = lambda *a, **k: NEED[2:]
import db
conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (900, 'Thing'), (901, 'Thing Blueprint')")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (901, 1, 900, 1, NULL)")
conn.commit()
real_book = book
ic.market_browser.get_item_order_book = lambda t, h: (
    {"sell_orders": [{"price": 9.0, "location_id": JITA, "volume_remain": 5}], "buy_orders": []}
    if t == 900 else real_book(t, h))
with contextlib.redirect_stdout(io.StringIO()):
    out = build_economics.product_build_economics(conn.cursor(), 900, "Jita", allow_live=True)
conn.close()
assert out["priced"] is False and "couldn't look up Down" in out["reason"], out
print("OK: a build that can't be priced says it was the lookup")

# ---- on the page ----------------------------------------------------------
import app
with app.app.test_request_context():
    page = app.app.jinja_env.from_string(
        '{% from "_production_macros.html" import materials_table with context %}'
        "{{ materials_table(lines, 50, 'Jita') }}").render(lines=list(lines.values()))
rows = {name: page.split(f'<td title="{name}">')[1].split("</tr>")[0] for name in ("Down", "Nobody sells it")}
assert "couldn&#39;t look up" in rows["Down"] or "couldn't look up" in rows["Down"], rows["Down"]
assert "no sell orders" not in rows["Down"]
assert "no sell orders" in rows["Nobody sells it"] and "look up" not in rows["Nobody sells it"]
print("OK: the materials table tells the two apart")

print("\nALL CASES PASSED")
