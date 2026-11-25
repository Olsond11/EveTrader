import os
import sys, types, tempfile, re

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import app as app_module
client = app_module.app.test_client()

resp = client.get("/trends?view=movers")
print("status:", resp.status_code)
html = resp.get_data(as_text=True)
# Written to the platform's temp directory rather than a hardcoded
# POSIX path. /tmp does not exist on Windows, so this test could only
# ever pass on Linux or macOS -- it failed for the maintainer the first time
# the suite ran on the machine the app is actually developed on, and
# would fail the same way for any tester cloning the repo onto Windows.
#
# encoding='utf-8' is the OTHER half, and it was missed the first
# time: Windows defaults open() to cp1252, and this page contains a
# check mark (U+2713), so the write raised UnicodeEncodeError even
# once the path was right. Two platform assumptions on one line.
_TMP = tempfile.gettempdir()
open(os.path.join(_TMP, "trends_movers.html"), "w", encoding="utf-8").write(html)

m = re.search(r"<script>(.*)</script>", html, re.DOTALL)
assert m, "no script block found"
script = m.group(1)
open(os.path.join(_TMP, "trends_script.js"), "w", encoding="utf-8").write(script)
print("script length:", len(script))
