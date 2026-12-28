import sys, types, tempfile

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import app as flaskapp
import hauler_config
import industry_calculator
import arbitrage_calculator

client = flaskapp.app.test_client()

# --- 1. GET /settings shows the shipped defaults on a fresh install ---
resp = client.get("/settings")
assert resp.status_code == 200, resp.status_code
html = resp.get_data(as_text=True)
# COURIER FEE REMOVED (2026-12-01). hauler_config now carries only
# max_cargo_m3 -- a fact about ships, not a service -- after the maintainer
# dropped the third-party-hauling model he wasn't using. These
# assertions covered base_fee/collateral_pct and have been rewritten
# rather than deleted: what survived still needs testing.
assert 'name="hauler_max_cargo_m3"' in html  # the one hauler setting left
assert 'name="default_hub"' in html
assert "Dodixie" in html
print("OK: GET /settings renders with the shipped defaults on a fresh install")

# --- 2. POST /settings with valid values saves and redirects with saved=1 ---
form = {
    "hauler_max_cargo_m3": "50000",
    "facility_tax_rate_pct": "1.0",
    "scc_surcharge_rate_pct": "5.0",
    "sales_tax_rate_pct": "8.0",
    "broker_fee_rate_pct": "2.5",
    "default_hub": "Jita",
}
resp2 = client.post("/settings", data=form)
assert resp2.status_code in (301, 302), resp2.status_code
assert "saved=1" in resp2.headers["Location"], resp2.headers["Location"]
print("OK: POST /settings with valid values redirects to /settings?saved=1")

# --- 3. The saved values actually flow into the underlying modules ---
rates = hauler_config.get_hauler_rates()
assert rates["max_cargo_m3"] == 50000.0, rates
assert "base_fee" not in rates and "collateral_pct" not in rates, rates
assert industry_calculator.get_facility_tax_rate() == 0.01
assert industry_calculator.get_scc_surcharge_rate() == 0.05
assert arbitrage_calculator.get_default_sales_tax_rate() == 0.08
assert arbitrage_calculator.get_default_broker_fee_rate() == 0.025
assert flaskapp.get_default_hub() == "Jita"
print("OK: saved form values land in app_settings as fractions and are read back by each module's getter")

# --- 4. GET /settings after saving reflects the new values, and shows the saved banner ---
resp3 = client.get("/settings?saved=1")
html3 = resp3.get_data(as_text=True)
assert "Settings saved." in html3
assert 'value="50000"' in html3  # clean whole number, not 50000.0 (see _clean_settings_number)
# (collateral_pct was echoed back here as a percentage; it went with the
# courier fee model. The percentage-not-fraction round trip is still
# covered by the tax and broker fields below.)
assert 'value="8"' in html3 or 'value="8.0"' in html3  # sales tax, as a percentage
assert '<option value="Jita" selected>' in html3
print("OK: GET /settings?saved=1 shows the saved banner and echoes the new values (percentages, not fractions, no float noise)")

# --- 5. A validation error re-renders the form with the error banner and preserves ALL typed values ---
bad_form = dict(form)
# hauler_base_fee until 2026-12-01. That field went with the courier
# fee model, so posting rubbish into it validated nothing and the form
# sailed through with a 302 -- this case was asserting against a field
# the route had stopped looking at.
bad_form["sales_tax_rate_pct"] = "not-a-number"
bad_form["default_hub"] = "Jita"  # keep this one valid to confirm it's still preserved verbatim
resp4 = client.post("/settings", data=bad_form)
assert resp4.status_code == 200, resp4.status_code
html4 = resp4.get_data(as_text=True)
assert "must be a number" in html4
assert 'value="not-a-number"' in html4
assert '<option value="Jita" selected>' in html4
print("OK: an invalid field re-renders the form with an error banner and preserves every typed value, including the valid ones")

# THE ERROR PAGE IS A FULL PAGE, not a stripped-down one. Both renders of
# settings.html go through _settings_context for this reason: the error
# path used to hand-copy a subset of the GET's variables, so every panel
# added to this screen worked until someone typed a bad number and then
# raised UndefinedError -- a 500 on the one page whose job is to say what
# went wrong. Asserting on panels from three different features, so the
# next one that gets added is covered by at least one of them.
for marker, panel in [("EVE application (ESI)", "the ESI identity panel"),
                      ("Check for new versions", "the updates panel"),
                      ("Log file", "the log-file panel")]:
    assert marker in html4, (
        f"{panel} is missing from the validation-error render. Both renders must go "
        "through _settings_context; a hand-copied context is how this page 500s on bad input.")
print("OK: the error re-render carries the same panels as a normal GET")

# Confirm nothing was actually written on the failed submission (still the values from step 2/3)
assert hauler_config.get_hauler_rates()["max_cargo_m3"] == 50000.0
print("OK: a validation failure writes nothing -- previous valid settings are untouched")

# --- 6. Negative / non-positive values are rejected with a specific message ---
bad_form2 = dict(form)
bad_form2["hauler_max_cargo_m3"] = "0"
resp5 = client.post("/settings", data=bad_form2)
html5 = resp5.get_data(as_text=True)
assert "must be greater than zero" in html5
print("OK: hauler_max_cargo_m3 = 0 is rejected (must be > 0, not just >= 0)")

bad_form3 = dict(form)
bad_form3["facility_tax_rate_pct"] = "-1"
resp6 = client.post("/settings", data=bad_form3)
html6 = resp6.get_data(as_text=True)
assert "can&#39;t be negative" in html6  # Jinja autoescapes the apostrophe
print("OK: a negative rate is rejected")

# --- 7. An unknown hub is rejected ---
bad_form4 = dict(form)
bad_form4["default_hub"] = "Not A Real Hub"
resp7 = client.post("/settings", data=bad_form4)
html7 = resp7.get_data(as_text=True)
assert "Default trade hub must be one of the listed hubs." in html7
print("OK: an unknown default_hub is rejected")

# --- 8. "inf"/"nan" bypass -- both parse fine via Python's own float(),
# and neither is caught by a plain < 0 / <= 0 comparison (every nan
# comparison is False, and inf is not negative) -- must be rejected
# explicitly, not sail through as "valid".
for bad_value, field in [("inf", "hauler_max_cargo_m3"), ("-inf", "sales_tax_rate_pct"),
                          ("nan", "facility_tax_rate_pct"), ("Infinity", "scc_surcharge_rate_pct")]:
    bad_form5 = dict(form)
    bad_form5[field] = bad_value
    resp8 = client.post("/settings", data=bad_form5)
    html8 = resp8.get_data(as_text=True)
    assert resp8.status_code == 200, (bad_value, field, resp8.status_code)
    assert "must be a finite number" in html8, (bad_value, field, "inf/nan was NOT rejected")
print("OK: inf/-inf/nan/Infinity are all rejected as non-finite, not silently accepted")

# Confirm nothing from the inf/nan attempts got persisted.
assert hauler_config.get_hauler_rates()["max_cargo_m3"] == 50000.0
assert industry_calculator.get_facility_tax_rate() == 0.01
print("OK: rejected inf/nan submissions wrote nothing -- prior valid settings still stand")

# --- 9. Redisplay doesn't carry binary-float noise or a permanent ".0" ---
# suffix once a setting has been saved and round-tripped through the
# percent conversion.
noisy_form = dict(form)
noisy_form["facility_tax_rate_pct"] = "3.7"
noisy_form["hauler_max_cargo_m3"] = "1500000"
resp9 = client.post("/settings", data=noisy_form)
assert resp9.status_code in (301, 302), resp9.status_code
resp10 = client.get("/settings")
html10 = resp10.get_data(as_text=True)
assert 'value="3.7"' in html10, "expected a clean 3.7, not float noise like 3.7000000000000006"
assert "3.7000000000000" not in html10
assert 'value="1500000"' in html10, "expected a clean whole number, not 1500000.0"
assert "1500000.0" not in html10
print("OK: redisplayed values are clean -- no binary-float noise, no permanent trailing .0")

print()
print("ALL SETTINGS ROUTE CASES PASSED")
