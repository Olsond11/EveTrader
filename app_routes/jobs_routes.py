"""
app_routes.jobs_routes -- the Jobs page (2026-12-24): see my_jobs.py.

`import app as _app` is this package's own pattern; app_routes/sde_import_routes
says why.
"""
from flask import redirect, render_template, request

import app as _app
import app_window
import build_plan
import my_jobs
import report
import turned_out
from app_routes.build_plan_routes import _price_hub


@_app.app.route("/jobs")
def jobs_page():
    _app.refresh_in_background()
    return render_template(
        "jobs.html",
        **my_jobs.by_character(_price_hub()),
        places={place["location_id"]: place["name"] for place in build_plan.list_build_locations()},
        active_page="jobs")


@_app.app.route("/jobs/results")
def jobs_results_page():
    """How the batches he sold turned out, over one of the Overview's ranges."""
    _app.refresh_in_background()
    ranges = {key: label for key, label, _days in report.REPORT_RANGES}
    over = request.args.get("range")
    over = over if over in ranges else "30d"
    items, total = turned_out.by_item(report.range_cutoff(over))
    return render_template(
        "jobs_results.html", items=items, total=total, over=over, ranges=ranges, active_page="jobs")


@_app.app.route("/settings/tell_when_jobs_finish", methods=["POST"])
def settings_tell_when_jobs_finish():
    """On or off, and "Show me one", which saves nothing and has to say so."""
    if "try" in request.form:
        shown = app_window.notify("A job has finished", "This is what it looks like. Click it to open Jobs.", page="/jobs")
        return redirect("/settings?shown=1" if shown else
                        "/settings?error=The+message+couldn%27t+be+shown.+It+only+works+in+the+app%27s+own+window.")
    my_jobs.set_telling(bool(request.form.get("on")))
    return redirect("/settings?saved=1")
