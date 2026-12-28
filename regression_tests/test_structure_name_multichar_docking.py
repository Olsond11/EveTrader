"""
the maintainer, 2026-09-14: "Is there a way to fix the docking access required to
see name, for player stations that I am docked at and have access to?"

Traced this all the way down and found something much bigger than a
docking-access nuance: market_universe.ensure_station_names_cached used to
call `get_token(allow_interactive=False)` with NO character_id at all.
auth.get_token has required a character_id since the 2026-08-29 multi-
character migration (character_id is its first positional parameter, no
default) -- so that call raised TypeError on literally every invocation,
silently swallowed by a bare `except Exception: token = None`. Structure
names have never resolved since that migration landed, for ANY character,
regardless of real docking access -- this was never actually a docking-
access problem.

Fixed by (1) actually calling get_token with a real character_id, and (2)
since docking access is a property of ONE SPECIFIC character rather than
the account as a whole, trying every active character's token against a
structure (primary first) until one succeeds, via the new
_fetch_structure_info_any_character helper.

This test never lets requests.get make a real network call -- ESI is
mocked directly.
"""
import time
import types

import test_support
test_support.install_stubs()

import db
scratch = test_support.new_scratch_db()

db.register_character(1001, "the maintainer Prime", is_primary=True)
db.register_character(1002, "the maintainer Alt", is_primary=False)

import auth
import market_universe as mu

STRUCTURE_ID = 1_055_290_139_938  # >= STRUCTURE_ID_THRESHOLD
NPC_STATION_ID = 60003760

# Fake tokens keyed by character_id -- content doesn't matter, just needs
# an "access_token" key _fetch_structure_info reads for the auth header.
FAKE_TOKENS = {1001: {"access_token": "token-for-1001"}, 1002: {"access_token": "token-for-1002"}}


def fake_get_token(character_id, allow_interactive=True):
    if character_id not in FAKE_TOKENS:
        raise RuntimeError(f"no token for character_id={character_id}")
    return FAKE_TOKENS[character_id]


auth.get_token = fake_get_token
mu.get_token = fake_get_token


class FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.exceptions.HTTPError(f"{self.status_code} error")

    def json(self):
        return self._payload


print("=" * 70)
print("Scenario 1: only the ALT (1002) has docking access -- primary 403s")
print("=" * 70)


def fake_requests_get_only_alt_has_access(url, headers=None, timeout=None):
    if "/universe/structures/" in url:
        if headers.get("Authorization") == "Bearer token-for-1002":
            return FakeResponse(200, {"name": "Alt's Fortizar", "owner_id": 99, "solar_system_id": 30000142})
        return FakeResponse(403)
    raise AssertionError(f"unexpected URL in this scenario: {url}")


mu.requests.get = fake_requests_get_only_alt_has_access
mu.ensure_station_names_cached([STRUCTURE_ID])

name = mu.get_station_name(STRUCTURE_ID)
assert name == "Alt's Fortizar", f"expected the alt-resolved name, got {name!r}"
print(f"OK: resolved via the alt character's token even though the primary's own token would 403 -- {name!r}")

print("=" * 70)
print("Scenario 2: NEITHER character has docking access -- falls back to the placeholder, no crash")
print("=" * 70)
conn = db.get_connection()
conn.execute("DELETE FROM stations WHERE location_id = ?", (STRUCTURE_ID,))
conn.commit()
conn.close()


def fake_requests_get_nobody_has_access(url, headers=None, timeout=None):
    if "/universe/structures/" in url:
        return FakeResponse(403)
    raise AssertionError(f"unexpected URL in this scenario: {url}")


mu.requests.get = fake_requests_get_nobody_has_access
mu.ensure_station_names_cached([STRUCTURE_ID])
name = mu.get_station_name(STRUCTURE_ID)
assert name == f"Structure #{STRUCTURE_ID}{mu._STRUCTURE_NAME_UNRESOLVED_SUFFIX}", name
print(f"OK: still falls back cleanly to the placeholder when nobody has access -- {name!r}")

print("=" * 70)
print("Scenario 3: NO character has a usable token at all (e.g. never logged in) -- doesn't crash, doesn't stamp the retry backoff")
print("=" * 70)
conn = db.get_connection()
conn.execute("DELETE FROM stations WHERE location_id = ?", (STRUCTURE_ID,))
conn.commit()
conn.close()


def fake_get_token_none_available(character_id, allow_interactive=True):
    raise RuntimeError("no saved token")


auth.get_token = fake_get_token_none_available
mu.get_token = fake_get_token_none_available


def fake_requests_get_should_not_be_called(url, headers=None, timeout=None):
    raise AssertionError("no ESI call should happen when no character has a token")


mu.requests.get = fake_requests_get_should_not_be_called
mu.ensure_station_names_cached([STRUCTURE_ID])
name = mu.get_station_name(STRUCTURE_ID)
assert name == f"Structure #{STRUCTURE_ID}{mu._STRUCTURE_NAME_UNRESOLVED_SUFFIX}", name
conn = db.get_connection()
cur = conn.cursor()
cur.execute("SELECT last_attempted_at FROM stations WHERE location_id = ?", (STRUCTURE_ID,))
row = cur.fetchone()
conn.close()
assert row is not None and row[0] is None, f"expected last_attempted_at to stay NULL (no real attempt made), got {row}"
print("OK: no crash, no ESI call, and the retry backoff isn't falsely stamped")

print("=" * 70)
print("Scenario 4: sanity -- an NPC station (below STRUCTURE_ID_THRESHOLD) never touches auth at all")
print("=" * 70)


def fake_requests_get_npc_station(url, headers=None, timeout=None):
    if "/universe/stations/" in url:
        return FakeResponse(200, {"name": "Jita IV - Moon 4 - Caldari Navy Assembly Plant", "system_id": 30000142})
    raise AssertionError(f"unexpected URL: {url}")


mu.requests.get = fake_requests_get_npc_station
mu.ensure_station_names_cached([NPC_STATION_ID])
name = mu.get_station_name(NPC_STATION_ID)
assert name == "Jita IV - Moon 4 - Caldari Navy Assembly Plant", name
print(f"OK: NPC stations still resolve independent of any of this -- {name!r}")

print("=" * 70)
print("Scenario 5: legacy suffix text -- shortening the placeholder wording orphaned every pre-existing unresolved row from ever being retried again (the maintainer, 2026-09-14: \"I don't see a change\" / \"the refresh timer isn't working, it just stays\")")
print("=" * 70)
auth.get_token = fake_get_token
mu.get_token = fake_get_token

LEGACY_STRUCTURE_ID = 1_055_290_199_999
mu._LEGACY_TEXT_CHECKED.clear()     # looked for once per run of the app
conn = db.get_connection()
conn.execute(
    "INSERT INTO stations (location_id, name, system_id, is_structure, last_attempted_at) VALUES (?, ?, NULL, 1, ?)",
    (LEGACY_STRUCTURE_ID, f"Player Structure #{LEGACY_STRUCTURE_ID} (docking access required to see name)", 0.0),
)
conn.commit()
conn.close()

# Any call that reaches _ensure_stations_table runs the migration --
# last_attempted_at=0.0 above simulates a long-overdue row; the migration
# should rewrite ONLY the text (to whatever ensure_station_names_cached
# itself would generate today) and leave last_attempted_at completely
# alone, so the actual retry TIMING doesn't jump around just because the
# wording changed.
conn = db.get_connection()
mu._ensure_stations_table(conn)
conn.close()

conn = db.get_connection()
cur = conn.cursor()
cur.execute("SELECT name, last_attempted_at FROM stations WHERE location_id = ?", (LEGACY_STRUCTURE_ID,))
row = cur.fetchone()
conn.close()
assert row is not None
assert row[0] == f"Structure #{LEGACY_STRUCTURE_ID}{mu._STRUCTURE_NAME_UNRESOLVED_SUFFIX}", row[0]
assert row[1] == 0.0, f"migration should not touch last_attempted_at, got {row[1]}"
print(f"OK: legacy-format row rewritten to the current placeholder text -- {row[0]!r}, last_attempted_at preserved")

# And now that it matches the CURRENT suffix, it's retry-eligible again
# (its last_attempted_at of 0.0 is ancient) -- confirm a subsequent
# ensure_station_names_cached call actually attempts it instead of
# silently leaving it alone forever.
attempted = []


def fake_requests_get_records_attempt(url, headers=None, timeout=None):
    if "/universe/structures/" in url:
        attempted.append(url)
        return FakeResponse(200, {"name": "Recovered Structure", "owner_id": 1, "solar_system_id": 30000142})
    raise AssertionError(f"unexpected URL: {url}")


mu.requests.get = fake_requests_get_records_attempt
mu.ensure_station_names_cached([LEGACY_STRUCTURE_ID])
name = mu.get_station_name(LEGACY_STRUCTURE_ID)
assert attempted, "migrating the text should have made this row retry-eligible again -- no ESI call was made"
assert name == "Recovered Structure", name
print("OK: once migrated, the row is retry-eligible again and resolves normally")

print()
print("ALL CASES PASSED")
