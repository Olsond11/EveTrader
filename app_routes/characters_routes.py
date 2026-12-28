"""
app_routes.characters_routes -- The /characters page and its add/set_primary/set_active/remove routes.

Pulled out of the original flat app.py during the 2026-09 package
split (see PACKAGING_PLAN.md) -- purely a physical move, no behavior
changed.
`import app as _app` below is NOT a normal cross-module import -- it is
how this file reaches back into app.py's own namespace for: (1) every
name regression tests monkeypatch directly on `app` (e.g.
`flaskapp.get_token = fake_get_token`, `flaskapp._refresh_industry_data =
fake_refresh_industry`) -- patching `app.X` only rewrites app.py's own
copy, not a bare reference living in a different file, so any such call
made from here has to go through `_app.X(...)`; (2) the two genuinely
REBOUND globals, ALERTS and SCAN_RESULTS (reassigned via `global ALERTS`/
`global SCAN_RESULTS` elsewhere in app.py) -- a plain `from app import
ALERTS` would only capture a stale one-time snapshot; and (3), for
simplicity and to avoid needing to prove case-by-case which references
are "safe" to import directly, every other name this file uses that's
defined in app.py itself or in a *different* app_routes file (shared
state, BackgroundJob instances, locks, and helper functions like
get_default_hub/_selected_character_context). This is the same
"self-import so a patch is always observed" discipline
industry_calculator.py's own split uses for its 9 monkeypatched names,
applied here to app.py's larger and more varied monkeypatch/shared-state
surface. Safe regardless of load order or whether app.py is run directly
(`python app.py`) or imported (`import app as flaskapp` in tests) --
app.py registers itself in `sys.modules["app"]` before importing any of
these files (see the comment there), so `import app as _app` here always
resolves to that one real, shared module object.
"""
import auth
import db
from flask import redirect
from flask import render_template
from flask import request
from flask import url_for
import traceback
import app as _app




# ---------------------------------------------------------------------------
# Characters admin page (the maintainer, 2026-08-29 -- multi-character support, Phase
# 1 of MULTI_CHARACTER_PLAN.md): register/deregister characters, and choose
# which one is primary (the sole trading character -- see
# get_or_refresh_character_data/_get_primary_token above for what that
# controls). Industry data (skills/blueprints/jobs/assets) syncs for every
# ACTIVE character regardless of primary status.
# ---------------------------------------------------------------------------

def _render_characters_page(error=None):
    return render_template(
        "characters.html",
        characters=db.list_characters(),
        primary_character_id=db.get_primary_character_id(),
        error=error,
        active_page="characters",
    )


def _done(error):
    """
    Show what went wrong, or go back to /characters.

    Back to, rather than drawing the page here: this address only answers
    a button press, so reloading it would press the button again -- for
    /characters/add, open another EVE login.
    """
    if error:
        return _render_characters_page(error=error)
    # Which characters to sync, or which one trades, has just changed. The
    # next page that shows any of it starts a refresh instead of waiting
    # out the five minutes with the last character's orders on it.
    _app._CHARACTER_DATA_CACHE["expires_at"] = 0.0
    return redirect(url_for("characters"))


@_app.app.route("/characters")
def characters():
    return _render_characters_page()


@_app.app.route("/characters/add", methods=["POST"])
def characters_add():
    """
    Runs one full interactive OAuth round-trip (pops a browser window and
    blocks this request until it's completed -- a direct, explicit user
    action from this page, same as the existing "Refresh Data" button
    already does when a token needs a fresh login) and registers whoever
    ends up logging in. Deliberately does NOT let the person pre-choose
    which character to expect -- EVE's own login page has no such option
    (see auth.login_via_browser's docstring) -- so this always registers
    whichever character the browser login actually completes as.

    The very FIRST character ever registered this way becomes primary
    automatically (a brand-new install has no primary yet, and
    get_or_refresh_character_data can't do anything at all until one
    exists); every character added after that stays non-primary until
    explicitly promoted below.
    """
    error = None
    try:
        character_id, token = auth.login_via_browser()
        name = auth.fetch_character_name(character_id)
        is_first_character = db.get_primary_character_id() is None
        db.register_character(character_id, name, is_primary=is_first_character)
    except Exception as exc:
        print("Character login failed --")
        traceback.print_exc()
        error = f"Login failed: {exc}"
    answer = _done(error)
    if not error:
        # Start on it now, while he is still looking at this page.
        _app.refresh_in_background()
    return answer


@_app.app.route("/characters/<int:character_id>/set_primary", methods=["POST"])
def characters_set_primary(character_id):
    """
    Promotes character_id to be the one trading character (orders/wallet/
    journal sync, plus the in-game remote-action buttons -- see
    _get_primary_token) -- see db.set_primary_character and
    MULTI_CHARACTER_PLAN.md for why trading stays single-character even as
    industry data spans all of them. Refuses (renders an error, no state
    change) if the target is unknown or currently deactivated -- promoting
    a deactivated character to primary would silently stop trading sync
    until it's reactivated, which a single click here shouldn't do quietly.
    """
    character = db.get_character(character_id)
    if character is None:
        error = "Unknown character."
    elif not character["is_active"]:
        error = f"{character['name']} is deactivated -- reactivate it first, then make it primary."
    else:
        db.set_primary_character(character_id)
        error = None
    return _done(error)


@_app.app.route("/characters/<int:character_id>/set_active", methods=["POST"])
def characters_set_active(character_id):
    """
    Activates/deactivates a character -- an inactive character is skipped
    entirely by get_or_refresh_character_data's industry-sync loop
    (db.list_characters(active_only=True)), without losing any of its
    already-pulled historical data. Refuses to deactivate the current
    primary character -- see db.set_character_active's docstring for why
    that guard has to live here rather than in the DB layer -- since
    that would leave trading with no character to sync at all; make
    another character primary first.
    """
    active = request.form.get("active") == "1"
    character = db.get_character(character_id)
    if character is None:
        error = "Unknown character."
    elif not active and character["is_primary"]:
        error = f"{character['name']} is the primary trading character -- make another character primary first."
    else:
        db.set_character_active(character_id, active)
        error = None
    return _done(error)


@_app.app.route("/characters/<int:character_id>/remove", methods=["POST"])
def characters_remove(character_id):
    """
    Permanently removes a character -- deletes its registration and every
    locally-synced skills/blueprints/industry-jobs/assets row (see
    db.remove_character), plus its saved OAuth token file (see
    auth.delete_token). The maintainer, 2026-08-30: wanted an actual removal
    option, not just deactivate/reactivate -- set_active above still
    exists for "temporarily stop syncing but keep the history," this is
    for "actually get rid of it."

    Refuses (same guard shape as set_active above) to remove the current
    primary character -- there'd be no character left for trading to
    sync against, and this route has no way to also pick a replacement
    primary in the same click. Make another character primary first.
    Trading history (transactions/lots/flips) is never affected either
    way -- see db.remove_character's docstring for why.
    """
    character = db.get_character(character_id)
    if character is None:
        error = "Unknown character."
    elif character["is_primary"]:
        error = f"{character['name']} is the primary trading character -- make another character primary first, then remove it."
    else:
        db.remove_character(character_id)
        try:
            auth.delete_token(character_id)
        except OSError:
            # The character is already gone from the app's own DB at this
            # point, which is what actually matters -- a token file that
            # couldn't be deleted (e.g. a transient permissions hiccup) is
            # harmless dead weight, not a reason to report this whole
            # removal as having failed.
            pass
        error = None
    return _done(error)
