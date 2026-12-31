"""
update_check.py -- "there's a newer version" and nothing more.

The maintainer, 2026-12-11, asked how updates get pushed to installs other than his
own. Most of that was already solved and worth stating, because it shapes
what this file has to do:

  * installer.iss carries a fixed AppId, so a newer installer run over an
    older install upgrades in place instead of stacking a second entry;
  * %APPDATA%\\EveTrader is untouched by an uninstall or an upgrade, so
    the database, the saved logins and the market history survive;
  * app.py calls run_schema_migrations() at startup, so a build whose
    schema has moved on migrates an existing database by itself.

That is the hard part. The only missing piece was that nobody running an
old build had any way to KNOW, which is all this does.

WHAT IT DELIBERATELY DOES NOT DO: download anything, run anything, or
update anything. It reads one JSON document, compares two version
numbers, and lets the page show a link. Self-updating was considered and
rejected -- this app ships unsigned, so an installer that fetches and
executes a binary on its own would be training people to let software
they already click through a SmartScreen warning for run new code
unattended, and it is the exact shape antivirus heuristics distrust. The
user clicks the link and runs the installer themselves, deliberately,
the same way they did the first time.

PRIVACY: the request carries no identity -- no character, no account, no
database contents, nothing but the app's own User-Agent. GitHub will see
the requesting IP, as any web request does. It can be turned off
entirely (see CHECK_SETTING_KEY), and it never runs during tests.
"""
import json
import os
import threading
import time

import requests

import app_identity
import db

# Where "latest" is published. The GitHub Releases API returns the newest
# release for a public repository without authentication.
#
# Pointed at the repo publish.py already targets. Change both together if
# the project ever moves -- a stale URL here means every install silently
# believes it is up to date, which is a worse failure than an error.
# CASE MATCHES THE REMOTE EXACTLY (Olsond11/EveTrader), rather than
# relying on GitHub normalising it. If the path were ever wrong the API
# answers 404, and a 404 is deliberately treated below as "no releases
# published yet" -- a normal, silent state. So a casing mistake would not
# show up as an error; it would show up as every install quietly believing
# it was up to date forever, which is the one failure this feature cannot
# afford.
RELEASES_API_URL = "https://api.github.com/repos/Olsond11/EveTrader/releases/latest"
# Where a human is sent to get it. The API URL is for the app; this one
# is for the person, and they are deliberately different.
RELEASES_PAGE_URL = "https://github.com/Olsond11/EveTrader/releases/latest"

# Unauthenticated GitHub API calls are rate limited per IP, and a new
# release appears a few times a year at most, so checking once a day is
# already generous. Cached in app_settings rather than in memory so
# restarting the app doesn't re-check -- someone who opens this app ten
# times a day should cause one request, not ten.
CHECK_INTERVAL_SECONDS = 24 * 60 * 60
# Whether a day has passed is looked at this often while the app is open. It
# was only at the start (2026-12-29): his PC stays on, so an app that is left
# open for a week never heard of a release. After a failed one it is also when
# the next try is.
LOOK_EVERY_SECONDS = 60 * 60
REQUEST_TIMEOUT_SECONDS = 10

LAST_CHECK_SETTING_KEY = "update_last_checked_at"
LATEST_SEEN_SETTING_KEY = "update_latest_version"
CHECK_SETTING_KEY = "update_check_enabled"

# The result the page reads. Module-level because the check runs in a
# background thread at startup and the request that renders a page must
# never wait on it: an un-run check shows nothing, which is the same as a
# check that found nothing newer.
_STATE = {"latest": None, "newer": False, "checked_at": None, "error": None}
_LOCK = threading.Lock()
_LOOKER = None          # the thread that does it by itself


def is_enabled():
    """
    Whether to check at all. On unless explicitly turned off.

    Defaults to on because an install that cannot tell it is out of date
    is the problem this exists to solve -- and because the baked-in
    application ID means a build CAN be made obsolete by something
    outside the user's control (see auth.DEFAULT_CLIENT_ID), at which
    point telling them a fix exists is the whole remedy.
    """
    try:
        return (db.get_setting(CHECK_SETTING_KEY, "1") or "1") != "0"
    except Exception:
        # A database that isn't ready yet is not a reason to fail; it is
        # a reason to skip a cosmetic check this once.
        return False


def set_enabled(enabled):
    db.set_setting(CHECK_SETTING_KEY, "1" if enabled else "0")


def parse_version(text):
    """
    "v1.2.3" / "1.2.3" / "1.2" -> (1, 2, 3) / (1, 2). None if unparseable.

    Tolerates the leading "v" because git tags conventionally carry one
    and APP_VERSION does not, and a comparison that silently fails on
    that difference would report every release as "not newer" -- the
    failure mode nobody notices, because it looks exactly like being up
    to date.

    Anything after the numbers (a "-beta", a build suffix) is ignored
    rather than guessed at: ordering pre-releases properly is a real
    problem and this does not need to solve it.
    """
    if not text:
        return None
    cleaned = str(text).strip().lstrip("vV")
    parts = []
    for chunk in cleaned.split("."):
        digits = ""
        for ch in chunk:
            if not ch.isdigit():
                break
            digits += ch
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts) or None


def is_newer(latest, current):
    """
    True when `latest` is a later version than `current`.

    Shorter tuples are padded, so 1.2 and 1.2.0 compare equal rather than
    1.2 looking older than itself. Returns False whenever either side
    cannot be parsed: an unreadable version is a reason to say nothing,
    never a reason to tell someone their install is out of date.
    """
    a, b = parse_version(latest), parse_version(current)
    if not a or not b:
        return False
    width = max(len(a), len(b))
    a = a + (0,) * (width - len(a))
    b = b + (0,) * (width - len(b))
    return a > b


def state():
    """A copy of the current result, for a template to read."""
    with _LOCK:
        return dict(_STATE)


def _remember(latest):
    db.set_setting(LAST_CHECK_SETTING_KEY, str(time.time()))
    db.set_setting(LATEST_SEEN_SETTING_KEY, latest)


def _load_cached():
    """
    Show what the last check found, without making a new one.

    So the banner appears immediately on a restart instead of only after
    the next successful request -- an update that was found yesterday is
    still an update today.
    """
    try:
        latest = db.get_setting(LATEST_SEEN_SETTING_KEY, "") or ""
        looked = _last_looked()
    except Exception:
        return
    with _LOCK:
        _STATE["checked_at"] = looked or None
        if latest:
            _STATE["latest"] = latest
            _STATE["newer"] = is_newer(latest, app_identity.APP_VERSION)


def _last_looked():
    try:
        return float(db.get_setting(LAST_CHECK_SETTING_KEY, "") or 0)
    except (TypeError, ValueError):
        return 0


def _due():
    try:
        return (time.time() - _last_looked()) >= CHECK_INTERVAL_SECONDS
    except Exception:
        return False


def check_now(force=False):
    """
    Ask GitHub what the newest release is. Returns the state dict.

    Every failure is swallowed into _STATE["error"] and reported as "we
    don't know" rather than raised. An update check is a convenience at
    the very edge of this app's job; a machine that is offline, behind a
    proxy, or rate limited must still run the application perfectly
    normally, and a version check is never worth an error page.
    """
    if not force and not is_enabled():
        return state()

    try:
        resp = requests.get(
            RELEASES_API_URL,
            headers=app_identity.request_headers({"Accept": "application/vnd.github+json"}),
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        if resp.status_code == 404:
            # No releases published yet. A completely normal state for a
            # project that has not cut one, and not an error to show. One
            # seen before has been taken back, so it isn't offered any more.
            with _LOCK:
                _STATE.update({"latest": None, "newer": False, "error": None, "checked_at": time.time()})
            _remember("")
            return state()
        resp.raise_for_status()
        latest = (resp.json() or {}).get("tag_name") or ""
    except (requests.RequestException, ValueError, json.JSONDecodeError) as exc:
        with _LOCK:
            _STATE.update({"error": str(exc), "checked_at": time.time()})
        return state()

    with _LOCK:
        _STATE.update({
            "latest": latest or None,
            "newer": is_newer(latest, app_identity.APP_VERSION),
            "checked_at": time.time(),
            "error": None,
        })
    try:
        _remember(latest)
    except Exception:
        # Failing to CACHE the answer must not discard the answer.
        pass
    return state()


def look_if_due():
    if is_enabled() and _due():
        check_now()


def _keep_looking():
    while True:
        look_if_due()
        time.sleep(LOOK_EVERY_SECONDS)


def start_background_check():
    """
    Show the cached answer now; refresh it in the background if due, and again
    every day for as long as the app is open.

    A daemon thread, like every other background thread in this app, so
    closing the window cannot leave the process alive waiting on a
    network call -- see app.py's note on why that matters for a packaged
    build.
    """
    _load_cached()
    # Set by the test suite. Importing app starts this, a hundred tests
    # import app, and GitHub answers 60 requests an hour from one address:
    # running the tests used to stop the real check for an hour.
    if os.environ.get("EVE_TRADER_NO_UPDATE_CHECK"):
        return None
    global _LOOKER
    if _LOOKER is None or not _LOOKER.is_alive():
        _LOOKER = threading.Thread(target=_keep_looking, daemon=True, name="update-check")
        _LOOKER.start()
    return _LOOKER
