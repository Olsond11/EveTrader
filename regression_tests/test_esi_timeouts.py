import sys
import types
from unittest.mock import MagicMock

import test_support
test_support.install_stubs()

import esi_client as ec

calls = []

def make_resp(json_data):
    resp = MagicMock()
    resp.raise_for_status = lambda: None
    resp.headers = {}
    resp.json = lambda: json_data
    return resp

def fake_get(url, **kwargs):
    calls.append(("GET", url, kwargs))
    return make_resp([])

def fake_post(url, **kwargs):
    calls.append(("POST", url, kwargs))
    return make_resp([])

ec.requests.get = fake_get
ec.requests.post = fake_post

fake_token = {"access_token": "x"}

# Exercise every character-data / previously-timeout-less call site.
ec.fetch_all_pages("http://x/pages", fake_token)
ec.fetch_wallet_transactions(1, fake_token)
ec.open_market_details(34, fake_token)
ec.set_autopilot_waypoint(60003760, fake_token)
ec.fetch_item_names([34, 35])
ec.fetch_character_skills(1, fake_token)
ec.fetch_character_industry_jobs(1, fake_token)
ec.fetch_industry_cost_indices()

missing_timeout = [(method, url) for method, url, kwargs in calls if "timeout" not in kwargs or kwargs["timeout"] is None]
assert not missing_timeout, f"BUG STILL PRESENT: these calls have no timeout: {missing_timeout}"
print(f"OK: all {len(calls)} requests calls across every exercised function passed a timeout")

for method, url, kwargs in calls:
    assert isinstance(kwargs["timeout"], (int, float)) and kwargs["timeout"] > 0, (
        f"expected a positive numeric timeout for {method} {url}, got {kwargs['timeout']!r}"
    )
print("OK: every timeout value is a positive number")

print("ALL CASES PASSED")
