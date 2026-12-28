"""
A status class that no stylesheet defines is an invisible flag.

2026-10-21: the orders page marked an underwater sell order with
class="bad" and the Build Plan did the same -- but `.bad` was only ever
defined inside four OTHER templates' extra_style blocks, so on those two
pages the flag rendered as ordinary black body text. The HTML said
"warn him", the screen said nothing. Caught by looking at a screenshot,
which is the only way it CAN be caught -- every assertion about the
markup passed.

The fix was to define .good/.bad in base.html, where every page
inherits them. This test holds that: any class a template applies for
status colour has to resolve somewhere in the CSS that page actually
loads (its own extra_style, or base.html).
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATES = os.path.join(os.path.dirname(HERE), "templates")

# Status classes whose entire job is to colour something. A page using
# one without a definition is showing the user nothing.
STATUS_CLASSES = ("good", "bad")

base = open(os.path.join(TEMPLATES, "base.html"), encoding="utf-8").read()


def defines(css, cls):
    return re.search(r"\.%s\b[^{]*\{" % re.escape(cls), css) is not None


print("=" * 72)
print("1. base.html defines the shared status colours")
print("=" * 72)
for cls in STATUS_CLASSES:
    assert defines(base, cls), (
        f".{cls} is not defined in base.html -- every page that writes "
        f'class="{cls}" will render it as plain text'
    )
    print(f"   .{cls} is defined in base.html, so every page inherits it")

print("=" * 72)
print("2. No template applies a status class it can't resolve")
print("=" * 72)
missing = []
checked = 0
for name in sorted(os.listdir(TEMPLATES)):
    if not name.endswith(".html"):
        continue
    html = open(os.path.join(TEMPLATES, name), encoding="utf-8").read()
    # A partial (_macros.html, _production_*.html) is only ever part of a page
    # that extends base.html.
    extends_base = name.startswith("_") or ("extends" in html and "base.html" in html)
    available = (html + base) if extends_base else html
    for cls in STATUS_CLASSES:
        # class="bad", class="x bad", class="{{ 'bad' if ... }}"
        used = re.search(r"""class="[^"]*\b%s\b""" % re.escape(cls), html) or \
               re.search(r"""['"]%s['"]\s+if\s""" % re.escape(cls), html)
        if not used:
            continue
        checked += 1
        if not defines(available, cls):
            missing.append((name, cls, extends_base))

for name, cls, extends_base in missing:
    where = "base.html or its own extra_style" if extends_base else "its own <style>"
    print(f"   MISSING: {name} uses .{cls} but nothing in {where} defines it")
assert not missing, (
    "templates apply a status class with no definition in the CSS they load: "
    + ", ".join(f"{n} -> .{c}" for n, c, _ in missing)
)
print(f"   {checked} template/class usages all resolve to a definition")

print()
print("ALL CASES PASSED")
