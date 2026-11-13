"""
A recovered failure must not read like a broken feature.

The maintainer, 2026-11-02. His refresh log showed exactly one line about the
corp:

    Corporation data refresh (98000100): jobs sync skipped
    (401 Client Error: Unauthorized ...)

and nothing else. We spent a diagnostic and two rounds of questions on
it before the obvious reading surfaced: the corp sync tries EVERY
character until one can read each endpoint, failures print, and
successes print nothing. Two of his six characters were missing the
corp-jobs scope. If one of those was tried first, that 401 is the sound
of the loop working -- a later character read the jobs fine and said
nothing about it.

So the log was not wrong, it was one-sided, and one-sided is worse than
wrong because it looks authoritative. This pins both halves:

  * a failed ATTEMPT names the character and says another may follow
  * the corp always gets a closing verdict, including when it all worked

Same principle as the running-low panel's held-back list and the
standing screen's rejection tally: whatever was suppressed or recovered
from has to be visible, or silence gets read as the wrong thing.
"""
import contextlib
import io
import tempfile
import time

import test_support
test_support.install_stubs()
test_support.block_location_lookups()

import requests

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

CORP = 98000100
NO_SCOPE, SCOPED = 2112000001, 2112000002

conn = db.get_connection()
conn.execute("INSERT INTO corporations (corporation_id, name, fetched_at) "
             "VALUES (?, 'Test Corp', ?)", (CORP, time.time()))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, "
             "added_at, corporation_id) VALUES (?, 'Pilot Beta', 1, 1, ?, ?)",
             (NO_SCOPE, time.time(), CORP))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, "
             "added_at, corporation_id) VALUES (?, 'Pilot Delta', 0, 1, ?, ?)",
             (SCOPED, time.time(), CORP))
conn.commit()
conn.close()

import app as flaskapp
import app_routes.character_data as cd

flaskapp.store_corporation = lambda *a, **k: None
flaskapp.fetch_corporation_info = lambda corporation_id: {"name": "Test Corp"}


def run_refresh(jobs_readable_by):
    """
    Drive _refresh_corporation_data for each character the way the real
    loop does, and capture what it printed.
    """
    attempts = []

    def fake_assets(corporation_id, token):
        return []

    def fake_blueprints(corporation_id, token):
        return []

    def fake_jobs(corporation_id, token, include_completed=False):
        attempts.append(token["who"])
        if token["who"] not in jobs_readable_by:
            raise requests.exceptions.HTTPError(
                "401 Client Error: Unauthorized for url: "
                f"https://esi.evetech.net/latest/corporations/{corporation_id}"
                "/industry/jobs/?page=1&include_completed=true")
        return []

    flaskapp.fetch_corporation_assets = fake_assets
    flaskapp.fetch_corporation_blueprints = fake_blueprints
    flaskapp.fetch_corporation_industry_jobs = fake_jobs
    flaskapp.store_corporation_assets = lambda *a, **k: None
    flaskapp.store_corporation_blueprints = lambda *a, **k: None
    flaskapp.store_corporation_industry_jobs = lambda *a, **k: None
    flaskapp.fetch_item_names = lambda ids: {}
    flaskapp.store_items = lambda data: None

    outstanding = set(cd.CORP_ENDPOINTS)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        for who, label in (("Pilot Beta", "Pilot Beta"), ("Pilot Delta", "Pilot Delta")):
            if not outstanding:
                break
            outstanding -= cd._refresh_corporation_data(
                CORP, {"who": who, "access_token": "t"}, wanted=outstanding,
                character_label=label)
    return buffer.getvalue(), outstanding, attempts


print("=" * 72)
print("1. A failed attempt names the character and says it isn't the verdict")
print("=" * 72)

output, outstanding, attempts = run_refresh(jobs_readable_by={"Pilot Delta"})
assert "not readable via Pilot Beta" in output, (
    "on a corp with six alts, '401' alone cannot be acted on -- the line has "
    "to say whose token it was", output)
assert "trying any other character" in output, (
    "and that another character may still cover it, or a routine attempt "
    "reads as a dead end", output)
print("   " + [l for l in output.splitlines() if "not readable" in l][0].strip())

print("=" * 72)
print("2. ...and the one that worked is never silent about it")
print("=" * 72)

assert attempts == ["Pilot Beta", "Pilot Delta"], (
    "the loop has to go on to the next character", attempts)
assert not outstanding, (
    "Pilot Delta can read the jobs, so nothing should be left outstanding",
    outstanding)
print(f"   tried {attempts}, nothing left outstanding")

print("=" * 72)
print("3. A corp where everything worked still gets a closing verdict")
print("=" * 72)

# The REAL function the loop prints, not a copy of its f-string. A
# test that rebuilds the string it is checking agrees with the code
# exactly once, on the day it is written.
verdict = cd.corp_verdict_line(CORP, outstanding)
assert verdict, "a corp that synced everything still needs a closing line"
assert "covered by another character" in verdict, verdict
assert "'jobs'" in verdict, ("and it has to name what was read", verdict)
print("   " + verdict)
print("   (without this line the loudest thing in the log is a 401 that")
print("    had already been recovered from -- which is how this started)")

print("=" * 72)
print("4. When nobody can read it, that still says so")
print("=" * 72)

output, outstanding, attempts = run_refresh(jobs_readable_by=set())
assert outstanding == {"jobs"}, outstanding
assert attempts == ["Pilot Beta", "Pilot Delta"], attempts
assert output.count("not readable") == 2, (
    "every character that was tried and failed has to be named, so the "
    "count of attempts is visible", output)
print(f"   both characters tried and named; jobs still outstanding")

assert cd.corp_verdict_line(CORP, {"jobs"}), (
    "a partial read needs a verdict too, naming what went unread")
assert "no character could read" in cd.corp_verdict_line(CORP, {"jobs"})
assert cd.corp_verdict_line(CORP, set(cd.CORP_ENDPOINTS)) is None, (
    "when NOTHING was read the caller has its own line -- two would be "
    "worse than one")
print("   partial and total failure each get the right line, and no double")

print()
print("ALL CASES PASSED")
