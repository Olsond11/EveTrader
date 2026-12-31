"""
The Build Plan page (the maintainer, 2026-10-15: "What would be a good way to keep
track of what I intend to build? ... I usually have to build it in
batches and lose track of what I need to make").

Thin: every decision lives in build_plan.py. This file is the four form
posts and one render.
"""
import traceback

import build_plan
import db
import industry_calculator
import report
import restock
from flask import redirect
from flask import render_template
from flask import request
from flask import url_for

import app as _app


# Retired SDE leftovers. CCP renames a removed item with this prefix
# rather than deleting its recipe, so the manufacturing tables still
# carry ~90 of them ("OLD M-Set HS Materials Reclamation I") and they are
# not buildable by anyone. There is no `published` flag in this app's
# `items` table to filter on properly -- the SDE import only stores
# names -- so the prefix is the available signal.
RETIRED_NAME_PREFIX = "OLD "


def _buildable_products(include_everything=False):
    """
    ({type_id, name, reach} for what he can actually build, every
    manufacturable product) -- the maintainer, 2026-10-16: "where is it pulling the
    item list from? It appears to have a lot of items that are not
    buildable."

    It was pulling every product with a manufacturing recipe in the SDE:
    4,452 items, including Standup structure modules, capital parts,
    pirate-faction gear nobody can manufacture, and ~90 retired "OLD ..."
    entries. Correct as "things that have a recipe", useless as "things I
    might build".

    So the default list is now what he can REACH:
      - a blueprint he or his corp owns (152 items on his data), and
      - a Tech 2 product he could invent from a T1 original he owns (88).

    The full list stays available behind a toggle, because a plan is a
    statement of intent and he may well mean to buy a blueprint he
    doesn't have yet.
    """
    conn = db.get_connection()
    cur = conn.cursor()

    # NO LIMIT. The first version capped this at 4,000 ordered by name,
    # which silently cut 452 items off the end of the alphabet -- Vexor,
    # Vexor Navy Issue, Tristan and Tormentor among them, all things he
    # has actually built. A dropdown that can't offer what you build is
    # worse than a long dropdown.
    cur.execute("""
        SELECT DISTINCT sbp.product_type_id, i.name
        FROM sde_blueprint_products sbp
        JOIN items i ON i.type_id = sbp.product_type_id
        WHERE sbp.activity_id = 1
        ORDER BY i.name
    """)
    everything = [{"type_id": r[0], "name": r[1]}
                  for r in cur.fetchall() if not r[1].startswith(RETIRED_NAME_PREFIX)]

    cur.execute("SELECT DISTINCT type_id FROM character_blueprints")
    owned = {r[0] for r in cur.fetchall()}
    corp_ids = tuple(report._corp_ids_in_scope(cur, None))
    if corp_ids:
        placeholders = ",".join("?" * len(corp_ids))
        cur.execute(f"SELECT DISTINCT type_id FROM corporation_blueprints "
                    f"WHERE corporation_id IN ({placeholders})", corp_ids)
        owned |= {r[0] for r in cur.fetchall()}

    cur.execute("SELECT blueprint_type_id, product_type_id FROM sde_blueprint_products "
                "WHERE activity_id = 1")
    product_of = dict(cur.fetchall())
    cur.execute("SELECT blueprint_type_id, product_type_id FROM sde_blueprint_products "
                "WHERE activity_id = 8")
    invents_into = dict(cur.fetchall())
    conn.close()

    reach = {}
    for blueprint_type_id in owned:
        product = product_of.get(blueprint_type_id)
        if product is not None:
            reach[product] = "own the blueprint"
    for blueprint_type_id in owned:
        # A T1 original he owns reaches the T2 item through invention.
        invented_blueprint = invents_into.get(blueprint_type_id)
        if invented_blueprint is None:
            continue
        product = product_of.get(invented_blueprint)
        if product is not None and product not in reach:
            reach[product] = "can invent"

    buildable = [{**row, "reach": reach[row["type_id"]]}
                 for row in everything if row["type_id"] in reach]
    # The full list is ~4,350 <option> elements, over half a megabyte of
    # page. Rendered only when actually asked for, so the page he opens
    # every day stays small.
    return buildable, (everything if include_everything else []), len(everything)


def _price_hub():
    return build_plan.price_hub()


@_app.app.route("/plan", methods=["GET"])
def build_plan_page():
    show_archived = request.args.get("archived") == "1"
    show_all_products = request.args.get("all") == "1"
    buildable, everything, everything_count = _buildable_products(show_all_products)
    price_hub = _price_hub()
    # The panel is ordered by what each batch is worth at this hub today
    # (build_plan._rank_by_current_value), read from the economics cache
    # -- so the hub picker drives the ORDER as well as the figures.
    try:
        suggestion_scope = build_plan.restock_scope(price_hub=price_hub)
    except Exception:
        # The plan is what he opens the page for. It didn't open at all on
        # 2026-12-26, for one word missing from a stored price.
        traceback.print_exc()
        suggestion_scope = {"failed": True, "suggestions": [], "held_out": []}

    # "Is this still worth building?" -- priced per product at the hub
    # he last checked (BUILD_PROFITABILITY_PLAN.md). Opening this page
    # never spends ESI calls on its own: product_economics
    # refreshes only while the shared market snapshot is warm, and
    # otherwise hands back the last answer with its age. The "Price now"
    # button below is how he pays deliberately. The suggestions come with
    # theirs.
    # Same hub for the materials as for the margin -- see
    # _attach_materials on what the two disagreeing looked like.
    items = build_plan.get_plan(include_archived=show_archived, with_materials=True,
                                hub_name=price_hub)
    economics = build_plan.product_economics(None, price_hub, lines=items)
    return render_template(
        "build_plan.html",
        # with_materials: each step carries its own material list, with
        # held stock shared out once across the whole plan, so the copy
        # buttons can be net of what you already have.
        items=items,
        finished=sum(1 for item in items if item["complete"] and item["archived_at"] is None),
        cleared=max(0, request.args.get("cleared", 0, type=int)),
        economics=economics,
        price_hub=price_hub,
        price_hubs=_app.TRADE_HUBS,
        build_locations=build_plan.list_build_locations(),
        # restock_scope, not restock_suggestions: the panel needs the
        # funnel as well as the rows, so that an empty one can say what
        # it looked at and what it held back instead of disappearing.
        suggestion_scope=suggestion_scope,
        suggestions=suggestion_scope["suggestions"],
        old_prices_seconds=build_plan.OLD_PRICES_SECONDS,
        products=buildable,
        all_products=everything,
        all_products_count=everything_count,
        show_all_products=show_all_products,
        characters=db.list_characters(active_only=True),
        target_cover_days=restock.get_target_cover_days(),
        decryptors=industry_calculator.DECRYPTORS,
        substitute_min_saving=db.get_substitute_min_saving(),
        # What the running-low panel is scoped to, so it can say so --
        # an empty panel means "none of your best lines need starting",
        # which reads very differently from "nothing needs starting".
        top_earners_limit=db.get_top_earners_limit(),
        top_earners_window_days=db.get_top_earners_window_days(),
        show_archived=show_archived,
        active_page="plan",
    )


@_app.app.route("/plan/price", methods=["POST"])
def build_plan_price():
    """
    "Price now" -- the deliberate, paid-for refresh.

    The page itself never goes to ESI (see build_plan.product_economics): it
    shows the last answer and how old it is. This is the button that
    spends the calls, and it is also where the hub choice is saved --
    the maintainer, 2026-10-26: "Can you make the hub price selectable, with it
    defaulting to the last checked?" So picking a hub and pricing are
    one action, and the choice sticks for next time.
    """
    hub = (request.form.get("price_hub") or "").strip()
    if hub in _app.TRADE_HUBS:
        db.set_build_plan_price_hub(hub)
    else:
        hub = _price_hub()

    show_archived = request.form.get("archived") == "1"
    # allow_live: with the shared snapshot cold this fetches the order
    # books it needs rather than coming back empty-handed, which is the
    # whole point of pressing the button.
    build_plan.work_out_prices(hub, include_archived=show_archived, allow_live=True)
    return redirect(url_for("build_plan_page", archived="1" if show_archived else None))


@_app.app.route("/plan/add", methods=["POST"])
def build_plan_add():
    try:
        product_type_id = int(request.form.get("product_type_id", ""))
        quantity = int(request.form.get("target_quantity", "1"))
    except (TypeError, ValueError):
        return redirect(url_for("build_plan_page"))
    sell_hub, decryptor = request.form.get("sell_hub"), request.form.get("decryptor")
    added = build_plan.add_item(product_type_id, quantity, note=(request.form.get("note") or None),
                                sell_hub=sell_hub if sell_hub in _app.TRADE_HUBS else None,
                                decryptor=decryptor if decryptor in industry_calculator.DECRYPTORS else build_plan.BEST)
    build_plan.pick_decryptors()
    return redirect(url_for("build_plan_page", added=added))       # the page opens on it


@_app.app.route("/plan/update", methods=["POST"])
def build_plan_update():
    try:
        item_id = int(request.form.get("item_id", ""))
    except (TypeError, ValueError):
        return redirect(url_for("build_plan_page"))

    def _int(field):
        raw = (request.form.get(field) or "").strip()
        try:
            return int(raw)
        except ValueError:
            return None

    action = request.form.get("action")
    if action == "delete":
        build_plan.delete_item(item_id)
    elif action == "archive":
        build_plan.update_item(item_id, archived=True)
    elif action == "unarchive":
        build_plan.update_item(item_id, archived=False)
    else:
        # build_location is only applied when the form actually carried
        # the field. Passing the sentinel otherwise matters: a form
        # without the dropdown (or a future one that drops it) must not
        # silently unpin a station the user chose.
        kwargs = {}
        if "build_location_id" in request.form:
            raw = (request.form.get("build_location_id") or "").strip()
            kwargs["build_location_id"] = int(raw) if raw.isdigit() else None
        if "decryptor" in request.form:
            key = request.form["decryptor"]
            kwargs["decryptor"] = key if key in industry_calculator.DECRYPTORS or key == build_plan.BEST else None
        if "sell_hub" in request.form:
            hub = request.form["sell_hub"]
            kwargs["sell_hub"] = hub if hub in _app.TRADE_HUBS else None
            kwargs["own_use"] = hub == "own"
        build_plan.update_item(
            item_id,
            target_quantity=_int("target_quantity"),
            quantity_offset=_int("quantity_offset"),
            **kwargs,
        )
        build_plan.pick_decryptors()
    return redirect(url_for("build_plan_page", archived="1" if request.form.get("archived") else None))


@_app.app.route("/plan/archive_finished", methods=["POST"])
def build_plan_archive_finished():
    """The button under the list. What it did is said once, on the page it comes back to."""
    return redirect(url_for("build_plan_page", cleared=build_plan.archive_finished()))


@_app.app.route("/plan/cover_days", methods=["POST"])
def build_plan_cover_days():
    """
    How many days of stock a restock aims to put back. The maintainer, 2026-10-15:
    "let do two weeks instead of 30 days to start. The market might be
    to volatile for 30 days" -- so it's a setting rather than a constant,
    and 14 is only the starting point.
    """
    try:
        days = float(request.form.get("target_cover_days", ""))
    except (TypeError, ValueError):
        days = 0
    if 0 < days <= 365:                     # as the box says
        restock.set_target_cover_days(days)
    return redirect(url_for("build_plan_page"))
