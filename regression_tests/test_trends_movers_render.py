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
open("/tmp/trends_movers.html", "w").write(html)

m = re.search(r"<script>(.*)</script>", html, re.DOTALL)
assert m, "no script block found"
script = m.group(1)
open("/tmp/trends_script.js", "w").write(script)
print("script length:", len(script))
