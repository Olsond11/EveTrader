import sys
import types
import tempfile
import os
import json
from pathlib import Path

import test_support
test_support.install_stubs()

# auth.py now imports db at module level (the maintainer, 2026-08-29 -- multi-
# character support; see auth.ensure_legacy_character_migrated) -- point it
# at a scratch DB before import so this test never touches the real
# project database, even though nothing here exercises the DB directly.
import db
scratch_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch_db.close()
db.DB_PATH = scratch_db.name

import auth

# Point TOKENS_DIR at a scratch directory for this test -- per-character
# token files now live under TOKENS_DIR/{character_id}.json instead of a
# single TOKEN_PATH (the maintainer, 2026-08-29 -- multi-character support).
scratch_dir = tempfile.mkdtemp()
auth.TOKENS_DIR = Path(scratch_dir) / "tokens"
CHARACTER_ID = 1001

# --- Normal round-trip still works. ---
token1 = {"access_token": "abc123", "refresh_token": "xyz789", "expires_at": 111}
auth.save_token(CHARACTER_ID, token1)
loaded = auth.load_token(CHARACTER_ID)
assert loaded == token1, f"expected round-trip to preserve the token, got {loaded}"
print("OK: normal save/load round-trip preserves the token exactly")

# --- No leftover .tmp file after a successful save. ---
token_path = auth._token_path(CHARACTER_ID)
tmp_path = token_path.with_suffix(token_path.suffix + ".tmp")
assert not tmp_path.exists(), f"expected no leftover tmp file after a successful save, found {tmp_path}"
print("OK: no leftover .tmp file after a successful save")

# --- A second save (simulating a token refresh) correctly overwrites. ---
token2 = {"access_token": "refreshed456", "refresh_token": "xyz789", "expires_at": 222}
auth.save_token(CHARACTER_ID, token2)
assert auth.load_token(CHARACTER_ID) == token2
print("OK: a second save (token refresh) correctly overwrites the file")

# --- Crash simulation: json.dump() itself raises partway through writing
# the TEMP file (simulates a kill/crash/disk-full mid-write). The REAL
# per-character token file (from token2 above) must be completely
# untouched -- still valid, still the last successfully saved token --
# since os.replace() should never have been reached.
real_json_dump = json.dump
call_count = {"n": 0}
def crashing_json_dump(obj, fp, *a, **k):
    call_count["n"] += 1
    fp.write('{"access_token": "PARTIAL_GARBAGE_FROM_A_CRASHED_WRITE')
    raise RuntimeError("simulated crash mid-write")

auth.json.dump = crashing_json_dump
try:
    auth.save_token(CHARACTER_ID, {"access_token": "this_should_never_land", "refresh_token": "x", "expires_at": 333})
    raised = False
except RuntimeError:
    raised = True
finally:
    auth.json.dump = real_json_dump

assert raised, "expected the simulated crash to propagate as an exception"
# The tmp file may exist half-written (that's fine -- it's not the real
# path), but the real per-character token file must still hold the LAST
# GOOD token.
still_good = auth.load_token(CHARACTER_ID)
assert still_good == token2, (
    f"BUG STILL PRESENT: the token file was corrupted/lost after a crash mid-write -- "
    f"expected the last good token {token2}, got {still_good}"
)
print("OK: a crash mid-write leaves the real token file completely untouched (still the last good token)")

# Cleanup the leftover tmp file from the simulated crash before re-testing.
if tmp_path.exists():
    tmp_path.unlink()

# --- One more real save after the simulated crash must still work
# normally (the crash didn't leave the module or file state broken). ---
token3 = {"access_token": "recovered789", "refresh_token": "xyz789", "expires_at": 444}
auth.save_token(CHARACTER_ID, token3)
assert auth.load_token(CHARACTER_ID) == token3
print("OK: a normal save after a simulated crash works correctly again")

# --- Multiple characters' token files are independent of each other
# (the whole point of the per-character layout). ---
OTHER_CHARACTER_ID = 1002
auth.save_token(OTHER_CHARACTER_ID, {"access_token": "other-character", "refresh_token": "y", "expires_at": 555})
assert auth.load_token(CHARACTER_ID) == token3, "saving a DIFFERENT character's token must not touch this one's"
assert auth.load_token(OTHER_CHARACTER_ID)["access_token"] == "other-character"
print("OK: two characters' token files are independent")

print("ALL CASES PASSED")
