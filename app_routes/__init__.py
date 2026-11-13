"""
app_routes -- the route/feature files app.py was split into (2026-09
structural split, see PACKAGING_PLAN.md item 5 -- same effort as
industry_calculator.py's own package split, applied to app.py).

This package deliberately has no re-exports of its own: app.py imports
each submodule's functions directly (`from app_routes.character_data
import ...`, etc.) so they become app.py's own attributes again, exactly
as they were before the split -- see app.py's own comment at its
`from app_routes.X import ...` block for why that matters (test
monkeypatching, the `_app.<name>` qualification every file here uses, and
the two rebound globals ALERTS/SCAN_RESULTS).

Every file in this package reaches back into app.py's own namespace via
`import app as _app` rather than plain cross-imports -- see any
individual file's own module docstring for the full explanation.
"""
