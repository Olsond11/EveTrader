"""
the maintainer, 2026-09-14: root cause of "Now the copy list button doesn't
function" -- the shopping-list "Copy list" button fix (moving JSON out of
the onclick="..." attribute into a <script type="application/json">
element) was already correctly on disk in templates/production.html, and
the maintainer was told "you don't need to restart the app -- just refresh the
Production page." That guidance was wrong for THIS app's configuration.

Flask/Jinja only auto-checks a template file's mtime and recompiles it on
every request when `app.debug` is True or `TEMPLATES_AUTO_RELOAD` is set
True explicitly. Neither was true here (_DEBUG_MODE is deliberately False
-- see app.py, PACKAGING_PLAN.md item 3 -- and TEMPLATES_AUTO_RELOAD was
never set), so Jinja compiled each template ONCE per process and cached it
in memory for that process's entire lifetime. Every already-shipped
template fix in this app -- not just this one -- has been silently at the
mercy of "did something else happen to force a restart," because a page
refresh alone was never enough once that template had been rendered once
since the last restart. This test guards two things:

1. That the real app.py actually sets TEMPLATES_AUTO_RELOAD (so the real
   running app checks mtimes on every request from now on, and a plain
   page refresh really is enough for template-only changes going
   forward).
2. That the underlying mechanism this relies on -- Jinja's auto_reload --
   actually behaves the way this fix assumes: with it off, a changed
   template file is NOT picked up by an already-warm environment; with it
   on, it is. Without this second case, case 1 alone could pass even if
   auto_reload didn't do what everyone assumes it does.
"""
import os
import sys
import tempfile
import time

import test_support
test_support.install_stubs()

import jinja2

print("=" * 70)
print("Jinja auto_reload mechanism: off doesn't pick up a changed template, on does")
print("=" * 70)

template_dir = tempfile.mkdtemp()
template_path = os.path.join(template_dir, "scratch.html")
with open(template_path, "w") as f:
    f.write("version-one")


def bump_mtime_forward(path):
    # Some filesystems have coarse mtime resolution -- explicitly set the
    # mtime a full 5 seconds ahead rather than relying on real elapsed
    # time between writes, so this test can't flake on a fast disk.
    current = os.stat(path).st_mtime
    new_time = current + 5
    os.utime(path, (new_time, new_time))


# auto_reload=False: once compiled, stays stale even after the file changes.
env_off = jinja2.Environment(loader=jinja2.FileSystemLoader(template_dir), auto_reload=False)
first_render_off = env_off.get_template("scratch.html").render()
assert first_render_off == "version-one", first_render_off

with open(template_path, "w") as f:
    f.write("version-two")
bump_mtime_forward(template_path)

second_render_off = env_off.get_template("scratch.html").render()
assert second_render_off == "version-one", (
    f"expected auto_reload=False to keep serving the stale cached template, got {second_render_off!r} -- "
    "if this fails, Jinja's caching behavior has changed and the whole premise of this fix needs re-checking"
)
print("OK: auto_reload=False reproduces the exact staleness the maintainer hit (confirms the bug's real mechanism)")

# auto_reload=True: a fresh Environment pointed at the same now-changed
# file picks up the current content -- and, critically, so does an
# environment that ALREADY rendered the old version once, proving this
# isn't just "first render always wins."
env_on = jinja2.Environment(loader=jinja2.FileSystemLoader(template_dir), auto_reload=True)
pre_change_render = env_on.get_template("scratch.html").render()
assert pre_change_render == "version-two", pre_change_render  # file on disk is already "version-two" at this point

with open(template_path, "w") as f:
    f.write("version-three")
bump_mtime_forward(template_path)

post_change_render = env_on.get_template("scratch.html").render()
assert post_change_render == "version-three", (
    f"expected auto_reload=True to pick up the changed template on the next render, got {post_change_render!r}"
)
print("OK: auto_reload=True picks up a template change with no process restart, matching the fix's assumption")

print("=" * 70)
print("Real app.py: TEMPLATES_AUTO_RELOAD is actually set")
print("=" * 70)

import db
scratch_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch_db.close()
db.DB_PATH = scratch_db.name
db.run_schema_migrations()
_seed_conn = db.get_connection()
_seed_conn.execute(
    "INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (1, 1, 1, 1)"
)
_seed_conn.commit()
_seed_conn.close()

if "app" in sys.modules:
    del sys.modules["app"]
import app as flaskapp

assert flaskapp.app.config.get("TEMPLATES_AUTO_RELOAD") is True, (
    "expected app.py to set app.config['TEMPLATES_AUTO_RELOAD'] = True -- without it, every template-only "
    "fix in this app requires a full restart to actually take effect, not just a page refresh"
)
assert flaskapp.app.jinja_env.auto_reload is True, (
    f"app.config['TEMPLATES_AUTO_RELOAD'] is set, but app.jinja_env.auto_reload is "
    f"{flaskapp.app.jinja_env.auto_reload!r} -- Flask didn't actually pick up the config as expected"
)
print("OK: the real app.py sets TEMPLATES_AUTO_RELOAD, and Flask's jinja_env reflects it")

print()
print("ALL CASES PASSED")
