"""
the maintainer, 2026-09-15: "add a feature that select a light or dark themed based
on what is selected in Windows" -- every template already routed its
colors through base.html's :root CSS variables (or, for a handful of
translucent/rgba() surfaces, new "comma components" variables added
alongside them -- see base.html's own comment on this), so the whole
feature is a `@media (prefers-color-scheme: light) { :root { ... } }`
override block in base.html: Chrome/Edge set that media feature straight
from Windows Settings -> Personalization -> Colors -> "Choose your mode",
and it re-evaluates live if the user flips that setting while the page is
open. No JS, no manual toggle, no per-page changes needed -- dark stays
the default for any browser/OS that reports no preference at all.

This is a pure CSS/template feature (nothing to click through a Flask
route for), so this test reads the actual template files off disk rather
than driving the app, in two parts:

1. base.html: the light-mode override block must exist and must define
   the exact same SET of variable names as the default (dark) :root block
   -- catches the sneaky regression where a variable gets added to one
   block (e.g. a future feature adds --new-thing to dark) but the other
   block is forgotten, which wouldn't error anywhere, it would just silently
   keep serving the dark value in light mode for that one variable. It also
   spot-checks that the semantic colors --bg/--panel/--text/--accent/--good/
   --bad/--warn/--accent-text actually DIFFER between the two blocks --
   colors tuned to pop against a near-black background read as washed-out,
   low-contrast text on a near-white one and vice versa (see base.html's
   comment), so a light block that's secretly just a copy of dark's values
   would defeat the whole point even though it "exists."

2. Every template (base.html included): none of the specific hardcoded
   dark-surface literals this feature replaced -- rgba(16, 27, 45, ...)
   (.panel background), rgba(11, 18, 32, ...) (table/hub-compare-row
   overlays), rgba(19, 37, 61, ...) (topbar/weekday-panel overlays),
   rgba(255, 255, 255, 0.08) (progress-bar track), #0b1220 or #ffb85c used
   as a bare color -- may reappear anywhere OUTSIDE base.html's own two
   :root blocks (where the raw hex values are expected and correct). Any
   of those creeping back into a page template would look fine in dark
   mode and silently wrong (a dark box floating on a white page, or an
   invisible progress track) in light mode -- exactly the class of bug
   that's otherwise invisible unless someone actually switches Windows to
   light mode and looks.
"""
import os
import re

import test_support
test_support.install_stubs()

# Resolved from test_support.PROJECT_ROOT (which is computed from
# test_support.py's own location) rather than hardcoded. This used to be an
# absolute "/mnt/user-data/uploads/..." sandbox path, which meant the test
# only passed in the one scratch environment it was written in: it broke the
# moment that environment restaged the project under a slightly different
# folder name, and it could never have passed on the maintainer's own machine at all.
TEMPLATES_DIR = os.path.join(test_support.PROJECT_ROOT, "templates")

print("=" * 70)
print("base.html: light-mode override block exists with the same variable set as dark")
print("=" * 70)

base_html = open(os.path.join(TEMPLATES_DIR, "base.html")).read()

root_block_pattern = r":root\s*\{([^}]*)\}"
media_block_match = re.search(
    r"@media\s*\(prefers-color-scheme:\s*light\)\s*\{\s*:root\s*\{([^}]*)\}\s*\}",
    base_html,
)
assert media_block_match is not None, (
    "expected a `@media (prefers-color-scheme: light) { :root { ... } }` block in base.html -- "
    "this IS the feature; without it the app never reacts to the Windows light/dark setting at all"
)

all_root_blocks = re.findall(root_block_pattern, base_html)
assert len(all_root_blocks) >= 2, f"expected at least 2 :root blocks (default + light override), found {len(all_root_blocks)}"
default_root_body = all_root_blocks[0]
light_root_body = media_block_match.group(1)

def parse_vars(css_body):
    return dict(re.findall(r"--([\w-]+):\s*([^;]+);", css_body))

default_vars = parse_vars(default_root_body)
light_vars = parse_vars(light_root_body)

assert default_vars, "failed to parse any --variables out of the default :root block -- test regex may need updating"
assert set(default_vars) == set(light_vars), (
    f"default and light :root blocks must define the exact same set of variables -- "
    f"only in default: {set(default_vars) - set(light_vars)}, only in light: {set(light_vars) - set(default_vars)}"
)
print(f"OK: both :root blocks define the same {len(default_vars)} variables: {sorted(default_vars)}")

must_differ = ["bg", "panel", "text", "accent", "good", "bad", "warn", "accent-text"]
for name in must_differ:
    assert default_vars[name].strip() != light_vars[name].strip(), (
        f"--{name} has the SAME value in both themes ({default_vars[name].strip()!r}) -- "
        "a color tuned to read well on a near-black background will read as washed-out, "
        "low-contrast text on a near-white one, so this one must actually be re-tuned per theme, "
        "not just carried over"
    )
print(f"OK: {', '.join(must_differ)} all have distinct dark vs. light values")

print("=" * 70)
print("No page template reintroduces a hardcoded dark-surface color outside base.html's own :root blocks")
print("=" * 70)

# Same literals this feature actually replaced -- see base.html's comment
# for why these specific ones (not every rgba() in the app) had to become
# theme-aware variables.
banned_patterns = [
    (r"rgba\(16,\s*27,\s*45", "rgba(16, 27, 45, ...) -- the old hardcoded .panel background; use rgba(var(--panel-rgb), ...)"),
    (r"rgba\(11,\s*18,\s*32", "rgba(11, 18, 32, ...) -- the old hardcoded table/overlay background; use rgba(var(--bg-rgb), ...)"),
    (r"rgba\(19,\s*37,\s*61", "rgba(19, 37, 61, ...) -- the old hardcoded topbar/card overlay background; use rgba(var(--card-rgb), ...)"),
    (r"rgba\(255,\s*255,\s*255,\s*0\.08\)", "rgba(255, 255, 255, 0.08) -- the old hardcoded progress-bar track; use rgba(var(--track-rgb), 0.08)"),
    (r"#0b1220", "#0b1220 used as a bare color -- use var(--accent-text) (or var(--bg) if this is genuinely meant to track the dark theme's bg specifically)"),
    (r"#ffb85c", "#ffb85c -- the old hardcoded sec-low badge color; use var(--warn)"),
]

violations = []
for filename in sorted(os.listdir(TEMPLATES_DIR)):
    if not filename.endswith(".html"):
        continue
    path = os.path.join(TEMPLATES_DIR, filename)
    content = open(path).read()
    if filename == "base.html":
        # Strip out the two known-good :root blocks (default + light
        # override) before scanning -- those are where these exact raw
        # values are SUPPOSED to live. Anything left over in base.html
        # after that is just as much a violation as in any other template.
        content = content.replace(default_root_body, "", 1)
        content = content.replace(light_root_body, "", 1)
    for pattern, description in banned_patterns:
        if re.search(pattern, content):
            violations.append(f"{filename}: found {description}")

assert not violations, "hardcoded dark-surface color(s) found outside base.html's theme blocks:\n" + "\n".join(violations)
print("OK: no template outside base.html's own :root blocks hardcodes a dark-only surface color")

print()
print("ALL CASES PASSED")
