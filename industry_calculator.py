# industry_calculator.py has been superseded by the industry_calculator/
# package (2026-09 structural split -- see PACKAGING_PLAN.md, item 1).
# Every name that used to live in this flat file is now spread across
# industry_calculator/constants.py, pricing.py, blueprints.py, skills.py,
# costing.py, and opportunities.py, re-exported from
# industry_calculator/__init__.py so every existing caller
# (`import industry_calculator`, `import industry_calculator as ic`) and
# every regression test's monkeypatching keeps working identically -- no
# behavior changed, verified against the full regression suite (68/71
# passing, matching the pre-split baseline; the other 3 are pre-existing
# environment-only failures unrelated to this file).
#
# Python import note: this file is harmless where it sits -- a package
# directory (industry_calculator/, with its own __init__.py) always takes
# precedence over a same-named flat module file in the same folder, so
# `import industry_calculator` already resolves to the package, not this
# file, without you having to do anything. That said, this file is dead
# weight and should be deleted the next time you're touching this repo,
# e.g.:
#
#     git rm industry_calculator.py
#
# It's kept here (rather than actually deleted) only because file
# deletion isn't something this assistant's device tools can do -- see
# PACKAGING_PLAN.md for the full writeup of the split.
