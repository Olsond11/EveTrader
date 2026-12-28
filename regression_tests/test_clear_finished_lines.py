"""
"I would like a button that clears all finished jobs at once" (the maintainer,
2026-12-25), after clearing nine Build Plan lines by hand.

It turned up that a line said "Done" as soon as there was nothing left to
start, with all of it still in jobs. Done is delivered.
"""
import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import app as flaskapp
import build_plan
import db

ANN, HOME = 1, 60011866
db.register_character(ANN, "Ann", is_primary=True)
conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, 'Dodixie IX', 30002659, 0)", (HOME,))
NAMES = {1: "Delivered", 2: "Part delivered", 3: "All in jobs", 4: "Not begun", 5: "Had them already", 6: "Put away before"}
for n, name in NAMES.items():
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?), (?, ?)", (n, name, 100 + n, name + " Blueprint"))
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity) VALUES (?, 1, ?, 1)", (100 + n, n))
conn.commit()
ids = {name: build_plan.add_item(n, 10) for n, name in NAMES.items()}


def job(number, type_id, runs, status, ends="2099-01-01T00:00:00Z"):
    conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, blueprint_type_id, blueprint_id, product_type_id, runs, status, "
                 "start_date, end_date, facility_id) VALUES (?, ?, 1, ?, ?, ?, ?, ?, '2098-01-01T00:00:00Z', ?, ?)",
                 (number, ANN, 100 + type_id, number, type_id, runs, status, ends, HOME))
    conn.commit()

job(1, 1, 12, "delivered")
job(2, 2, 6, "delivered")
job(3, 2, 4, "active")
job(4, 3, 10, "active")
job(5, 6, 10, "delivered")
build_plan.update_item(ids["Had them already"], quantity_offset=10)
build_plan.update_item(ids["Put away before"], archived=True)
lines = lambda **k: {i["name"]: i for i in build_plan.get_plan(with_suggestions=False, **k)}
assert {n for n, i in lines(include_archived=True).items() if i["complete"]} == {"Delivered", "Had them already", "Put away before"}
assert [lines()[n]["remaining"] for n in ("Part delivered", "All in jobs", "Not begun")] == [0, 0, 10], "nothing to start is not done"

flaskapp.app.config["TESTING"] = True
flaskapp.get_or_refresh_character_data = flaskapp.refresh_in_background = lambda *a, **k: None
client = flaskapp.app.test_client()
flat = lambda url: " ".join(client.get(url).get_data(as_text=True).split())


def said(html, name):
    """What the list has under a line's name."""
    line = html.split(f'data-line="{ids[name]}"')[1]
    return line.split("<small")[1].split(">", 1)[1].split("</small>")[0].strip()

html = flat("/plan")
assert [said(html, n) for n in ("Delivered", "Part delivered", "All in jobs", "Not begun")] == ["Done", "All started", "All started", "10 to start"]
assert html.count("It is done when the jobs are collected.") == 2 and html.count("Archive it to clear it off the list") == 2
assert ">Clear 2 finished</button>" in html and ">Clear 2 finished</button>" in flat("/plan?archived=1"), "not the one put away before"
answer = client.post("/plan/archive_finished")
assert answer.status_code == 302 and answer.headers["Location"].endswith("/plan?cleared=2")
assert set(lines()) == {"Part delivered", "All in jobs", "Not begun"}, "what is still coming stays"
kept = lines(include_archived=True)
assert len(kept) == 6 and kept["Delivered"]["archived_at"] and kept["Delivered"]["done"] == 12, "off the list, not gone"
html = flat("/plan?cleared=2")
assert "Cleared 2 finished lines. They are kept" in html and "finished</button>" not in html, "nothing left to clear, no button"
assert "Cleared" not in flat("/plan") and "Cleared" not in flat("/plan?cleared=x") and "Cleared" not in flat("/plan?cleared=-3")
assert client.post("/plan/archive_finished").headers["Location"].endswith("cleared=0") and "Cleared" not in flat("/plan?cleared=0")
build_plan.update_item(ids["Delivered"], archived=False)
assert ">Clear 1 finished</button>" in flat("/plan") and "Cleared 1 finished line. It is kept" in flat("/plan?cleared=1")
print("   one button for all of them, and only for what has been delivered")

print("\nALL CASES PASSED")
