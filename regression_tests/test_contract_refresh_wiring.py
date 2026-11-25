"""
test_contract_refresh_wiring.py -- the contracts half of the character
data refresh (2026-11-06).

The store layer is covered by test_contracts.py. This covers the wiring
around it, where the asymmetry between the two halves lives:

  THE CONTRACTS LIST IS TIME-SENSITIVE. ESI forgets a contract 30 days
  after it ends and cannot be asked for more, so a cycle that fails to
  capture the list loses those contracts permanently.

  THE ITEM LISTS ARE NOT. A contract's contents are fixed when it is
  created and ESI keeps serving them for as long as it serves the
  contract, so reading them can be deferred freely.

Hence: items are rate-limited per refresh and the list never is, and a
failure in the items half must not roll back or skip the list half.
"""
import sys, types, tempfile
from pathlib import Path

import test_support
test_support.install_stubs()

jwt_mod = types.ModuleType("jwt")
jwt_mod.decode = lambda access_token, options=None: {"sub": f"CHARACTER:EVE:{access_token}"}
sys.modules["jwt"] = jwt_mod

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name

tmp_dir = Path(tempfile.mkdtemp())
import auth
auth.TOKENS_DIR = tmp_dir / "tokens"
auth.LEGACY_TOKEN_PATH = tmp_dir / "token.json"

import app as app_module
from app_routes import character_data

db.run_schema_migrations()

TOKEN = {"access_token": "t"}


def contract(cid, char=1001):
    return {
        "contract_id": cid, "issuer_id": char, "issuer_corporation_id": 2001,
        "assignee_id": 0, "acceptor_id": 0, "type": "courier",
        "status": "in_progress", "title": "", "for_corporation": False,
        "availability": "public", "date_issued": f"2026-10-{cid:02d}T00:00:00Z",
        "date_expired": "2026-11-20T00:00:00Z", "price": 0.0,
        "reward": 1_000_000.0, "collateral": 50_000_000.0, "buyout": 0.0,
        "volume": 10_000.0, "days_to_complete": 3,
        "start_location_id": 60003760, "end_location_id": 60011866,
    }


def stored_ids():
    conn = db.get_connection()
    try:
        return [r[0] for r in conn.execute(
            "SELECT contract_id FROM contracts ORDER BY contract_id")]
    finally:
        conn.close()


# ---- 1. a failure in the items half leaves the LIST captured --------
app_module.fetch_character_contracts = lambda cid, tok: [contract(1), contract(2)]
app_module.fetch_item_names = lambda ids: {}
app_module.store_items = lambda *a, **k: None


def boom(char_id, contract_id, token):
    raise app_module.requests.exceptions.HTTPError("500 Server Error")


app_module.fetch_contract_items = boom


# The list has to be COMMITTED BEFORE the items are attempted, not merely
# present at the end. `stored_ids() == [1, 2]` on its own does not test
# that: a version that stores the list after the item loop still ends up
# with both rows whenever the loop happens to fail partway. So the check
# is made from inside the failing call -- what is in the table at the
# moment the items step blows up.
at_failure = {}


def boom_checking(char_id, contract_id, token):
    at_failure["ids"] = stored_ids()
    raise app_module.requests.exceptions.HTTPError("500 Server Error")


app_module.fetch_contract_items = boom_checking
character_data._refresh_contracts(1001, TOKEN)
assert at_failure.get("ids") == [1, 2], (
    "the contracts list was not committed before the items were attempted, "
    "so an items failure can cost it -- and ESI cannot re-serve a contract "
    f"after 30 days. In the table at failure: {at_failure.get('ids')}")
assert stored_ids() == [1, 2], stored_ids()


# ---- 2. items are capped per refresh --------------------------------
app_module.fetch_character_contracts = lambda cid, tok: [
    contract(c) for c in range(1, 26)]
fetched = []


def record(char_id, contract_id, token):
    fetched.append(contract_id)
    return [{"record_id": contract_id * 10, "type_id": 34, "quantity": 3,
             "is_included": True, "is_singleton": False}]


app_module.fetch_contract_items = record
character_data.CONTRACT_ITEMS_PER_REFRESH = 5
character_data._refresh_contracts(1001, TOKEN)
assert len(stored_ids()) == 25, stored_ids()
assert len(fetched) == 5, (
    f"the per-refresh item budget was ignored: {len(fetched)} calls")
assert fetched == sorted(fetched)[:5] and fetched[0] == 1, (
    f"the backlog drained out of order: {fetched}")

# ...and the next refresh picks up where it left off rather than
# re-reading what it already has.
fetched.clear()
character_data._refresh_contracts(1001, TOKEN)
assert fetched == [6, 7, 8, 9, 10], f"backlog did not advance: {fetched}"


# ---- 3. only this character's own contracts are asked for ----------
# The items endpoint is per-character: an alt's token cannot read a
# contract captured by another character. Asking anyway would 403 and
# cost the whole items step.
app_module.fetch_character_contracts = lambda cid, tok: [contract(90, char=1002)]
fetched.clear()
character_data._refresh_contracts(1002, TOKEN)
assert fetched == [90], (
    f"character 1002 was asked for contracts it does not own: {fetched}")


# ---- 4. item names get resolved ------------------------------------
# A contract can carry something this app has never traded or built, so
# its name is not in `items` yet -- without this the contract reads as
# "type_id 12345".
named = []
app_module.fetch_item_names = lambda ids: named.append(set(ids)) or {}
app_module.fetch_character_contracts = lambda cid, tok: [contract(95, char=1003)]
app_module.fetch_contract_items = lambda c, cid, tok: [
    {"record_id": 9501, "type_id": 44992, "quantity": 1,
     "is_included": True, "is_singleton": False}]
character_data._refresh_contracts(1003, TOKEN)
assert named and 44992 in named[-1], (
    f"contract item names were never resolved: {named}")


# ---- 5. a 403 on the list is reported, not raised ------------------
# The scope was added on 2026-11-06; a token saved before that re-login
# 403s here until the character logs in again. That must degrade to a
# skipped step, not break the refresh for every other character.
def forbidden(cid, tok):
    raise app_module.requests.exceptions.HTTPError("403 Client Error: Forbidden")


app_module.fetch_character_contracts = forbidden
before = stored_ids()

# Assert on the LINE, not just on the data: an unhandled 403 still falls
# through to the catch-all `except Exception` and leaves the table alone,
# so "nothing was damaged" passes either way. The difference the maintainer
# actually sees is a one-line "sync skipped" versus a stack trace in the
# refresh log, which is the difference between a known pending re-login
# and something looking broken.
import io
import contextlib

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    character_data._refresh_contracts(1004, TOKEN)
out = buf.getvalue()
assert stored_ids() == before, "a 403 damaged stored contracts"
assert "contracts sync skipped" in out, (
    f"a 403 was not reported as a skipped step: {out!r}")
assert "failed unexpectedly" not in out, (
    f"an expected 403 printed a stack trace: {out!r}")
assert "Traceback" not in out, out

# ---- 6. the sync stamp: set on success, INCLUDING an empty result ---
# A character with no contracts still has to be able to say "I checked,
# and there were none" -- otherwise an empty contracts table is
# indistinguishable from a sync that never ran, and the two call for
# opposite responses. store_contracts returns early on an empty list, so
# this is exactly the path where a stamp folded into it would be missed.
import time as _time

conn = db.get_connection()
for cid, name in ((7001, "Empty"), (7002, "Broken")):
    conn.execute("INSERT OR REPLACE INTO characters "
                 "(character_id, name, is_primary, is_active, added_at) "
                 "VALUES (?, ?, 0, 1, ?)", (cid, name, _time.time()))
conn.commit()
conn.close()


def stamp_of(cid):
    conn = db.get_connection()
    try:
        return conn.execute(
            "SELECT contracts_synced_at FROM characters WHERE character_id = ?",
            (cid,)).fetchone()[0]
    finally:
        conn.close()


app_module.fetch_character_contracts = lambda cid, tok: []
app_module.fetch_contract_items = lambda c, cid, tok: []
assert stamp_of(7001) is None
character_data._refresh_contracts(7001, TOKEN)
assert stamp_of(7001) is not None, (
    "a successful sync that returned zero contracts left no stamp, so an "
    "empty table still cannot be told from a sync that never ran")


# ---- 7. a FAILED sync must not stamp --------------------------------
# The column answers "when did this last definitely work". Stamping on
# attempt would make a character whose token lost the contracts scope
# look permanently healthy -- the precise failure it exists to surface.
app_module.fetch_character_contracts = forbidden
character_data._refresh_contracts(7002, TOKEN)
assert stamp_of(7002) is None, (
    "a 403 stamped the character as synced; a failed sync must leave the "
    "previous value untouched")

print("test_contract_refresh_wiring.py: all assertions passed")
