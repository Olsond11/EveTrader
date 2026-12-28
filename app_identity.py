"""
app_identity.py -- who this app says it is when it talks to ESI.

ESI's best-practices page asks every caller to identify itself in a
User-Agent, and says plainly what happens if you don't: "Not abiding to
the information transmitted can lead to your app being banned, for
various time, from accessing the resources."
(developers.eveonline.com/docs/services/esi/best-practices/)

WHY THIS IS ITS OWN MODULE. Two other files already built their own
User-Agent string from the same literal, and a third -- esi_client.py,
which makes the large majority of this app's authenticated calls -- sent
none at all, so all 21 of its request sites went out as plain
`python-requests/x.y`. That is three different answers to one question,
which is the shape of bug this codebase keeps as its first rule: one
implementation of any one thing. This module is the one answer, and it is
a LEAF -- it imports nothing from this project, so anything can import it
without a cycle (esi_client, market_universe and sde_import all do).

WHY THE CONTACT IS NOT HARDCODED. The checked-in default deliberately
carries no email address. This file is published to a public repository,
and an address baked in here is an address scraped off GitHub. More to
the point, a contact is per-distributor: whoever hands out a build should
be the one ESI can reach about its traffic, and that is not necessarily
whoever wrote the code. So the default identifies the software, and the
contact is configuration -- see CONTACT_SETTING_KEY below.

WHAT ESI ACCEPTS. The best-practices page lists several forms, of which
an email and an "App Name with version" are both marked "Strongly
Preferred", with a source-code URL also accepted. The default below
therefore still satisfies the guidance without any personal data in it:
it carries the app name and version. Adding a contact is strictly better
and is the one thing worth doing before handing a build to anyone else.
"""

APP_NAME = "EveTrader"

# Bumped by hand. Deliberately not derived from git: a packaged build has
# no repository to ask, and a version that reads "unknown" in exactly the
# situation it matters most (someone else's machine) is worse than one
# that is occasionally a release behind.
APP_VERSION = "0.6.2"

# Where the source lives, if it is public. Empty by default rather than
# guessed -- a wrong URL in a User-Agent is worse than no URL, since it
# sends anyone trying to identify this traffic somewhere unrelated.
SOURCE_URL = ""

# Settings key for the contact string a distributor fills in. Read through
# db.get_setting at call time, so changing it on the Settings page takes
# effect on the next request rather than needing a restart or a rebuild.
CONTACT_SETTING_KEY = "esi_contact"

# Fallback for a packaged build whose operator would rather bake the
# contact in than type it on every install. Left empty here on purpose;
# see the module docstring.
DEFAULT_CONTACT = ""


def _stored_contact():
    """
    The contact from app settings, or "" if unset or unreadable.

    Swallows every exception on purpose, and this is the one place in this
    codebase where that is the right call rather than the usual mistake:
    this runs on the way out to ESI, so a database that is locked, missing
    or mid-migration must degrade to a slightly less informative
    User-Agent, not fail the request that was trying to do real work. The
    failure mode of the alternative is an app that cannot talk to ESI at
    all because of a cosmetic header.
    """
    try:
        import db
        return (db.get_setting(CONTACT_SETTING_KEY) or "").strip()
    except Exception:
        return ""


def contact():
    """The configured contact string: the stored one, else the baked default."""
    return _stored_contact() or DEFAULT_CONTACT.strip()


# MEMOISED, with an explicit invalidation rather than a TTL.
#
# The header is wanted on every outbound request, and the highest-volume
# callers here are the per-item universe lookups and the aiohttp market
# sessions -- thousands of calls per scan. Reading app_settings on each
# one would put a database round-trip in front of every ESI request to
# decide a cosmetic string, which is a silly thing to pay for.
#
# A frozen module constant was the other option and is what the two older
# copies of this string were. It is what makes a value typed on the
# Settings page not take effect until a restart, and "I changed it and
# nothing happened" is the kind of puzzle this codebase spends real time
# on. So: cached, and the Settings route calls invalidate() when it saves.
_CACHED_USER_AGENT = None


def user_agent():
    """
    The User-Agent this app sends, e.g.

        EveTrader/0.3.0 (contact: someone@example.com)

    The app name and version are always present. The parenthesised part
    appears only when there is something real to put in it -- an empty
    "(contact: )" is noise that makes the header look broken.
    """
    global _CACHED_USER_AGENT
    if _CACHED_USER_AGENT is not None:
        return _CACHED_USER_AGENT

    parts = []
    stated_contact = contact()
    if stated_contact:
        parts.append(f"contact: {stated_contact}")
    if SOURCE_URL.strip():
        parts.append(f"+{SOURCE_URL.strip()}")
    suffix = f" ({'; '.join(parts)})" if parts else ""
    _CACHED_USER_AGENT = f"{APP_NAME}/{APP_VERSION}{suffix}"
    return _CACHED_USER_AGENT


def invalidate():
    """
    Forget the cached User-Agent, so the next request rebuilds it.

    Called by whatever writes CONTACT_SETTING_KEY (the Settings route).
    Harmless to call when nothing has changed.
    """
    global _CACHED_USER_AGENT
    _CACHED_USER_AGENT = None


def request_headers(extra=None):
    """
    {"User-Agent": ...}, plus anything in `extra`.

    `extra` wins on a key collision, so a caller can override the
    User-Agent deliberately, but gets it for free when it doesn't care --
    which is the case that was silently going out unidentified.
    """
    headers = {"User-Agent": user_agent()}
    if extra:
        headers.update(extra)
    return headers
