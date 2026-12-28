"""
The 401s that were nobody's fault but ours (2026-12-12).

The maintainer's first log from the console-less build showed five 401s in every
refresh cycle, roughly every five minutes, all day:

    06:28:11  assets sync skipped (401 ... /assets/?page=3)
    06:28:12  contracts sync skipped (401 ... /contracts/?page=1)
    06:28:32  assets not readable via Pilot Alpha (401 ...)
    06:28:33  blueprints not readable via Pilot Alpha (401 ...)
    06:28:33  jobs not readable via Pilot Alpha (401 ...)
    06:33:40  Token for character_id=2112000001 expired, refreshing...

TWO DEFECTS, ONE SYMPTOM.

1. auth.get_token refreshed only once the stored expiry had actually
   passed -- no margin. A token with seconds left passed the check and
   died mid-request. `page=3` is the proof: pages 1 and 2 went out on the
   same token and were fine.

2. The token was fetched once per cycle and carried through everything.
   The primary's was reused in the corp block minutes later, which is why
   it 401'd there at 06:28:32 while the next candidate character -- whose
   token was fetched right at that moment -- read all three endpoints
   fine, seconds later.

Neither cost any data: the fetch raises before the store runs, so the
affected character went one cycle stale rather than half-written. What it
cost was the ESI error budget, 100 per 60 seconds shared across every
endpoint, spent on 401s that had no reason to be sent.

WHY THE SUITE NEVER CAUGHT IT: both defects are about the gap between
checking a token and using it. A test that fetches a token and uses it
immediately cannot see either, and that is every other test here. These
cases make the gap explicit -- a token that is valid NOW and invalid in
ten seconds, and a cycle whose later steps are checked against when they
run rather than when it started.
"""
import contextlib
import io
import sys
import tempfile
import time
import types
from pathlib import Path

import test_support
test_support.install_stubs()
test_support.block_location_lookups()

jwt_mod = types.ModuleType("jwt")
jwt_mod.decode = lambda access_token, options=None: {
    "sub": f"CHARACTER:EVE:{access_token}"}
sys.modules["jwt"] = jwt_mod

import requests

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

tmp_dir = Path(tempfile.mkdtemp())
import auth
auth.TOKENS_DIR = tmp_dir / "tokens"
auth.LEGACY_TOKEN_PATH = tmp_dir / "token.json"

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"   OK  {label}")
    else:
        print(f"   FAIL {label}")
        if detail:
            print(f"        {detail}")
        failures.append(label)


# ----------------------------------------------------------------------
print("=" * 72)
print("1. A token that is alive NOW but dies mid-sync gets refreshed first")
print("=" * 72)

refreshes = []


def fake_refresh(refresh_token):
    refreshes.append(refresh_token)
    return {"access_token": "fresh", "refresh_token": "r",
            "expires_at": time.time() + 1200}


auth._refresh_access_token = fake_refresh
auth.save_token = lambda character_id, token: None


said = {"text": ""}


def get_with_life_left(seconds):
    """get_token against a stored token expiring in `seconds`."""
    del refreshes[:]
    auth.load_token = lambda character_id: {
        "access_token": "old", "refresh_token": "r",
        "expires_at": time.time() + seconds}
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        token = auth.get_token(1001, allow_interactive=False)
    said["text"] = buffer.getvalue()
    return token, len(refreshes)

# The real case from the log: the check passes, then page 3 goes out
# several seconds later into a token that has since expired.
token, n = get_with_life_left(10)
check("10s of life left -> refreshed before use",
      n == 1 and token["access_token"] == "fresh",
      f"refreshes={n}, got {token['access_token']!r} -- without a margin this "
      "token is handed out and 401s on a later page")

token, n = get_with_life_left(-30)
check("already expired -> still refreshed (unchanged behaviour)",
      n == 1 and token["access_token"] == "fresh", f"refreshes={n}")

# The other half of the claim, and the one that stops the fix from being
# "refresh on every call": a healthy token must be left alone, or every
# step pays an HTTP round trip and the refresh endpoint gets hammered.
token, n = get_with_life_left(1200)
check("20 minutes of life left -> NOT refreshed",
      n == 0 and token["access_token"] == "old",
      f"refreshes={n} -- refreshing a healthy token is its own bug")

print("=" * 72)
print("2. The margin is the actual boundary, not a vague 'bit of slack'")
print("=" * 72)

# The discriminating pair. A test either side of some arbitrary value
# would pass against almost any margin, including a wrong one; these two
# straddle TOKEN_REFRESH_MARGIN_SECONDS itself, so the assertion is about
# the constant rather than about a number that happens to work.
margin = auth.TOKEN_REFRESH_MARGIN_SECONDS
check("the margin is a real, positive number",
      isinstance(margin, (int, float)) and margin > 0, f"{margin!r}")

_, just_inside = get_with_life_left(margin - 5)
_, just_outside = get_with_life_left(margin + 30)
check(f"{margin - 5}s left (inside the {margin}s margin) -> refreshed",
      just_inside == 1, f"refreshes={just_inside}")
check(f"{margin + 30}s left (outside it) -> left alone",
      just_outside == 0, f"refreshes={just_outside}")

print("=" * 72)
print("2b. The log line says which side of the expiry the refresh was on")
print("=" * 72)

# The maintainer, 2026-12-12, on how he intends to verify this: "I'll just wait for
# it to happen naturally." That makes the log line the whole instrument,
# so it has to carry the measurement rather than a verdict -- and the old
# wording ("expired, refreshing") reported an EARLY refresh, which is the
# margin working, as a late one.
get_with_life_left(30)
early = said["text"]
check("refreshing early states the life remaining",
      "30s" in early and "early" in early and "expired" not in early,
      f"got {early.strip()!r} -- a positive number here IS the proof the "
      "margin fired, with no token file to cross-reference")

get_with_life_left(-45)
late = said["text"]
check("refreshing late says so, and how late",
      "45s" in late and "ago" in late and "early" not in late,
      f"got {late.strip()!r} -- this is the 2026-12-12 failure, and it must "
      "not be able to hide inside the same sentence as a success")
check("the two cases are distinguishable in the log",
      early.strip() != late.strip(),
      f"early={early.strip()!r} late={late.strip()!r}")

print("=" * 72)
print("3. Every step of a cycle gets a token fetched when IT runs")
print("=" * 72)

CHAR, CORP = 2112000001, 98000100

conn = db.get_connection()
conn.execute("INSERT INTO corporations (corporation_id, name, fetched_at) "
             "VALUES (?, 'Test Corp', ?)", (CORP, time.time()))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, "
             "added_at, corporation_id) VALUES (?, 'Pilot Alpha', 1, 1, ?, ?)",
             (CHAR, time.time(), CORP))
conn.commit()
conn.close()

import app as flaskapp
import app_routes.character_data as cd

# Serial-numbered tokens: which token an step received says exactly when
# it was fetched. Reusing one captured earlier shows up as a repeated
# serial, which is the bug, not a style complaint.
issued = {"n": 0}
interactive_calls = []


def serial_token(character_id, allow_interactive=True):
    interactive_calls.append(allow_interactive)
    issued["n"] += 1
    return {"access_token": f"t{issued['n']}", "serial": issued["n"],
            "refresh_token": "r", "expires_at": time.time() + 1200}


received = []
flaskapp.get_token = serial_token
flaskapp._refresh_trading_data = lambda cid, tok: received.append(("trading", tok["serial"]))
flaskapp._refresh_industry_data = lambda cid, tok: received.append(("industry", tok["serial"]))
flaskapp._refresh_character_corporation = lambda cid: None
flaskapp.get_default_hub = lambda: "Jita"
flaskapp.run_matching = lambda: None
flaskapp.record_corporation_sync_failure = lambda corporation_id: None


def fake_corp(corporation_id, token, wanted=None, character_label=None):
    received.append(("corp", token["serial"]))
    return set(wanted or cd.CORP_ENDPOINTS)


flaskapp._refresh_corporation_data = fake_corp
cd.is_corp_assets_enabled = lambda: True
cd.report = types.SimpleNamespace(prune_orphaned_corporation_data=lambda: 0)
cd.manufactured_lots = types.SimpleNamespace(
    sync_manufactured_lots=lambda hub: {"created": 0})

with contextlib.redirect_stdout(io.StringIO()):
    cd.get_or_refresh_character_data(force_refresh=True)

by_step = dict(received)
check("every step ran", {"trading", "industry", "corp"} <= set(by_step),
      f"got {received!r}")
check("no two steps shared one token",
      len({s for _, s in received}) == len(received),
      f"got {received!r} -- a repeated serial is a token carried from an "
      "earlier step, which is exactly what 401'd in the log")
check("the corp block's token was fetched AFTER the trading step's",
      by_step.get("corp", 0) > by_step.get("trading", 0),
      f"got {received!r} -- the corp block runs minutes later, so its token "
      "has to be fetched then, not at the top of the cycle")

print("=" * 72)
print("4. ...and no sync step may pop a browser login to get one")
print("=" * 72)

# force_refresh=True above, so this is the manual "Refresh Data" button,
# the one path that IS allowed an interactive login. Exactly one call may
# take it: the gate. If a sync step could, a token expiring mid-cycle
# would open EVE's login page behind a page render -- or, on the
# background watcher, with nobody there at all.
check("exactly one interactive token call in the whole cycle",
      interactive_calls.count(True) == 1,
      f"interactive flags: {interactive_calls!r}")
check("and every other call is explicitly non-interactive",
      interactive_calls and interactive_calls[0] is True
      and all(flag is False for flag in interactive_calls[1:]),
      f"interactive flags: {interactive_calls!r} -- the gate comes first and "
      "is the only one")

print("=" * 72)
print("5. A 401 and a 403 are opposite problems and must not read alike")
print("=" * 72)


def http_error(status):
    """An HTTPError carrying a real response, the way requests raises it."""
    response = requests.Response()
    response.status_code = status
    return requests.exceptions.HTTPError(f"{status} Client Error",
                                         response=response)


rejected = cd._why_unreadable(http_error(401))
forbidden = cd._why_unreadable(http_error(403))

check("401 says the token was rejected",
      "token" in rejected.lower() and "role" in rejected.lower(),
      f"got {rejected!r}")
check("403 says the role or scope is missing",
      "role" in forbidden.lower() and "not fix itself" in forbidden.lower(),
      f"got {forbidden!r}")
check("and the two do not say the same thing",
      rejected != forbidden and rejected and forbidden,
      f"401={rejected!r} 403={forbidden!r} -- the candidate rotation around "
      "this was built for 403; against a 401 it walks the alts for nothing, "
      "and the line sent the maintainer looking at Director roles")

# No response to read: a timeout, a reset connection, a DNS failure.
# Guessing is worse than the raw exception already in the line, and the
# status must come off the response object rather than from parsing text.
check("no response attached -> no claim about the cause",
      cd._why_unreadable(requests.exceptions.ConnectionError("boom")) == "",
      f"got {cd._why_unreadable(requests.exceptions.ConnectionError('boom'))!r}")
check("a 401 in the MESSAGE but not the status is not read as a 401",
      cd._why_unreadable(
          requests.exceptions.HTTPError("401 Client Error: Unauthorized")) == "",
      "the status has to come off the response, not out of the string")

print()
if failures:
    print(f"{len(failures)} CASE(S) FAILED: {failures}")
    sys.exit(1)
print("ALL CASES PASSED")
