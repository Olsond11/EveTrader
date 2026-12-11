"""
Paths that behave differently in a packaged build than in a checkout.

THE TRAP, in one sentence: in a PyInstaller onefile build
`Path(__file__).parent` is `sys._MEIPASS` -- the temporary directory the
archive unpacks into and deletes on exit -- not the folder holding the
.exe. Every path in this app that was written as "next to the code" means
something different once it is frozen, and the difference is invisible on
the machine the code is written on.

PACKAGING_PLAN.md item 5 already caught this class once, for the database
and the JSON caches, which moved to %APPDATA%. `esi_client_id.txt` was
missed, and was still resolving into the extraction directory on
2026-12-11 -- so a user who dropped that file beside the installed exe,
exactly as require_client_id's own error message told them to, would see
nothing happen and have no way to find out why. An instruction that only
works in a dev checkout is worse than no instruction.

This file fakes a frozen build by setting sys.frozen and sys.executable,
which is how PyInstaller marks one. It does not need a real build, and a
real build is not something the test suite could produce anyway.
"""
import os
import sys
import tempfile
from pathlib import Path

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import auth

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"   OK  {label}")
    else:
        print(f"   FAIL {label}")
        if detail:
            print(f"        {detail}")
        failures.append(label)


class _FakeFrozen:
    """Make auth think it is running from a packaged exe at `exe_dir`."""

    def __init__(self, exe_dir):
        self.exe_dir = Path(exe_dir)

    def __enter__(self):
        self._frozen = getattr(sys, "frozen", None)
        self._executable = sys.executable
        sys.frozen = True
        sys.executable = str(self.exe_dir / "EveTrader.exe")
        return self

    def __exit__(self, *exc):
        if self._frozen is None:
            del sys.frozen
        else:
            sys.frozen = self._frozen
        sys.executable = self._executable
        return False


print("=" * 72)
print("1. In a checkout, only the code directory is consulted")
print("=" * 72)
candidates = auth._client_id_file_candidates()
check("exactly one candidate, next to the source",
      candidates == [auth.CLIENT_ID_FILE],
      f"got {candidates!r} -- sys.executable is the Python interpreter here, and its folder "
      "has nothing to do with this app, so looking there would be wrong")

print("=" * 72)
print("2. Frozen: the folder holding the exe is checked, and checked FIRST")
print("=" * 72)
with tempfile.TemporaryDirectory() as install_dir:
    with _FakeFrozen(install_dir):
        candidates = auth._client_id_file_candidates()
    beside_exe = Path(install_dir) / auth.CLIENT_ID_FILENAME
    check("the install directory is among the candidates",
          beside_exe in candidates,
          f"got {candidates!r}. Without this, a file dropped next to the installed exe is "
          "never read -- which is what the app's own error message tells people to do")
    check("and it comes before the bundled location",
          candidates and candidates[0] == beside_exe,
          f"got {candidates!r}. The exe-adjacent copy is the one a human can edit; a bundled "
          "default sitting in the extraction directory must not shadow it")

print("=" * 72)
print("3. Frozen: a file beside the exe is actually read")
print("=" * 72)
with tempfile.TemporaryDirectory() as install_dir:
    (Path(install_dir) / auth.CLIENT_ID_FILENAME).write_text(
        "  id-from-beside-the-exe  \n", encoding="utf-8")
    with _FakeFrozen(install_dir):
        value = auth._read_client_id_file()
    check("the value is found and stripped",
          value == "id-from-beside-the-exe",
          f"got {value!r}")

print("=" * 72)
print("4. An empty or missing file falls through rather than winning")
print("=" * 72)
# A blank file is the state someone lands in after creating the file and
# not yet pasting anything into it. It must not count as an answer, or it
# shadows the location behind it.
#
# TWO candidates are needed to test this at all. With only a blank file
# present, "fell through" and "returned the blank" both produce "", so
# the assertion cannot tell them apart -- the first version of this case
# passed with the fall-through deleted. Blank in front, real value
# behind, is the arrangement that discriminates.
with tempfile.TemporaryDirectory() as install_dir, \
        tempfile.TemporaryDirectory() as code_dir:
    (Path(install_dir) / auth.CLIENT_ID_FILENAME).write_text("   \n", encoding="utf-8")
    behind = Path(code_dir) / auth.CLIENT_ID_FILENAME
    behind.write_text("id-from-the-second-location", encoding="utf-8")
    saved_file = auth.CLIENT_ID_FILE
    auth.CLIENT_ID_FILE = behind
    try:
        with _FakeFrozen(install_dir):
            value = auth._read_client_id_file()
    finally:
        auth.CLIENT_ID_FILE = saved_file
    check("a blank file falls through to the next location instead of winning",
          value == "id-from-the-second-location",
          f"got {value!r} -- an empty first candidate must not shadow a real one behind it")

with tempfile.TemporaryDirectory() as install_dir:
    with _FakeFrozen(install_dir):
        value = auth._read_client_id_file()
    check("a missing file is simply absent, not an error", value == "", f"got {value!r}")

print("=" * 72)
print("5. The frozen path does not disturb the rest of the chain")
print("=" * 72)
os.environ.pop("ESI_CLIENT_ID", None)
db.delete_setting(auth.CLIENT_ID_SETTING_KEY)
with tempfile.TemporaryDirectory() as install_dir:
    (Path(install_dir) / auth.CLIENT_ID_FILENAME).write_text("from-file", encoding="utf-8")
    with _FakeFrozen(install_dir):
        auth.CLIENT_ID = auth._resolve_client_id()
        value, source = auth.effective_client_id_source()
        check("with only the file set, the file wins and is named as the source",
              value == "from-file" and auth.CLIENT_ID_FILENAME in source,
              f"got {value!r} from {source!r}")

        auth.set_client_id("from-settings")
        value, source = auth.effective_client_id_source()
        check("a stored ID still outranks the file",
              value == "from-settings",
              f"got {value!r} from {source!r}")
        auth.set_client_id("")

        os.environ["ESI_CLIENT_ID"] = "from-environment"
        auth.CLIENT_ID = auth._resolve_client_id()
        value, source = auth.effective_client_id_source()
        check("and the environment still outranks the file",
              value == "from-environment",
              f"got {value!r} from {source!r}")
        os.environ.pop("ESI_CLIENT_ID", None)

print("=" * 72)
print("6. Nothing else resolves a WRITTEN path relative to the code")
print("=" * 72)
# A guard for the whole class. Anything the app WRITES must live under
# db.DATA_DIR; a code-relative write target is either lost on exit (it
# went to the extraction dir) or fails outright (Program Files is not
# user-writable). Read-only resources bundled with the app are fine --
# Schema.sql is the intended case -- so this lists them explicitly
# rather than banning the pattern.
import ast
project = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ALLOWED_CODE_RELATIVE = {
    "Schema.sql",            # read-only, bundled by the spec, never written
    "esi_client_id.txt",     # read-only; the frozen case is handled above
    "eve_trader.db",         # _LEGACY_DB_PATH -- a migration SOURCE, read only
    "token.json",            # LEGACY_TOKEN_PATH -- same, migration source
    "tokens",                # _LEGACY_TOKENS_DIR -- same
}
def _rooted_at_file(node):
    """
    True when this expression is built from __file__.

    Checked properly rather than by matching any `x / "name"`: the first
    version of this flagged db.py's `Path(appdata) / "EveTrader"`, which
    is the CORRECT %APPDATA% construction and the opposite of the bug.
    Only paths rooted at the code's own location are at risk of becoming
    the extraction directory.
    """
    return any(isinstance(n, ast.Name) and n.id == "__file__" for n in ast.walk(node))


found = []
for name in ("db.py", "auth.py", "app_identity.py"):
    tree = ast.parse(open(os.path.join(project, name), encoding="utf-8").read())
    for node in ast.walk(tree):
        if not isinstance(node, ast.BinOp) or not isinstance(node.op, ast.Div):
            continue
        if not isinstance(node.right, ast.Constant) or not isinstance(node.right.value, str):
            continue
        if not _rooted_at_file(node.left):
            continue
        if node.right.value not in ALLOWED_CODE_RELATIVE:
            found.append(f"{name}:{node.lineno} -> {node.right.value}")
check("every code-relative path is a known read-only resource",
      not found,
      "new code-relative paths: " + ", ".join(found) + ". If one of these is WRITTEN to, it "
      "belongs under db.DATA_DIR -- in a onefile build this resolves into the temp "
      "extraction directory, which vanishes when the app closes.")

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
print("All frozen-path checks passed.")
