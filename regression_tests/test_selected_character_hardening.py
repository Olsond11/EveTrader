import sys, types, tempfile, time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

now = time.time()
conn = db.get_connection()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (now,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1002, 'the maintainer Alt', 0, 1, ?)", (now,))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (1, 1, 1, 1)")
conn.commit()
conn.close()

import app as flaskapp
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
# 2026-10-02: _refresh_industry_data now also resolves each character's
# corporation_id from the PUBLIC /characters/{id}/ endpoint (corp-hangar
# support). Stubbed here like every other ESI call -- unstubbed it still
# PASSES, because the real call raises a RequestException that the sync
# catches and logs by design, but it pays a pointless network round-trip
# per character on every run of this file.
flaskapp.fetch_character_corporation_id = lambda char_id: None
client = flaskapp.app.test_client()

# --- 1. Selecting the alt, then deactivating it, must fall back to the
# primary character instead of silently staying on the now-invisible,
# deactivated one. ---
flaskapp.set_selected_character_id(1002)
conn = db.get_connection()
conn.execute("UPDATE characters SET is_active = 0 WHERE character_id = 1002")
conn.commit()
conn.close()

characters, selected_id, selected_name = flaskapp._selected_character_context()
assert selected_id == 1001, f"expected fallback to primary (1001), got {selected_id}"
assert selected_name == "the maintainer Prime"
assert all(c["character_id"] != 1002 for c in characters)
print("OK: deactivating the currently-selected character falls back to the primary, not a stale/invisible selection")

# Route-level: Production/Arbitrage must reflect the fallback too, not
# keep silently scoping to the deactivated character.
resp = client.get("/production?activity=manufacturing")
assert resp.status_code == 200
html = resp.get_data(as_text=True)
assert 'value="1001"' in html and "selected" in html.split('value="1001"')[1][:40]
assert "the maintainer Alt" not in html  # not even listed, since it's inactive
print("OK: Production reflects the fallback after the selected character is deactivated")

# --- 2. POSTing a deactivated character_id directly is rejected (defense
# in depth -- the dropdown itself would never offer one, but a stale page
# loaded before the deactivation could still submit one). ---
resp2 = client.post("/settings/character", data={"character_id": "1002"},
                     headers={"Referer": "http://localhost/production"})
assert resp2.status_code in (301, 302)
_, selected_id2, _ = flaskapp._selected_character_context()
assert selected_id2 == 1001, "POSTing a deactivated character_id must not change the selection"
print("OK: POST /settings/character rejects a deactivated character_id")

# Reactivating and re-selecting should work normally again.
conn = db.get_connection()
conn.execute("UPDATE characters SET is_active = 1 WHERE character_id = 1002")
conn.commit()
conn.close()
resp3 = client.post("/settings/character", data={"character_id": "1002"},
                     headers={"Referer": "http://localhost/production"})
assert resp3.status_code in (301, 302)
_, selected_id3, _ = flaskapp._selected_character_context()
assert selected_id3 == 1002
print("OK: reactivating the character makes it selectable again")

# --- 3. Referer validation: an untrusted/off-app Referer must NOT be
# used as the redirect target (open-redirect hardening) -- falls back to
# Overview instead. A same-app Referer still round-trips normally. ---
resp4 = client.post("/settings/character", data={"character_id": "1001"},
                     headers={"Referer": "http://evil.example.com/phish"})
assert resp4.status_code in (301, 302)
assert resp4.headers["Location"] not in ("http://evil.example.com/phish",)
assert "evil.example.com" not in resp4.headers["Location"]
print("OK: an off-app Referer is not used as the redirect target")

resp5 = client.post("/settings/character", data={"character_id": "1001"},
                     headers={"Referer": "http://localhost/arbitrage"})
assert resp5.status_code in (301, 302)
assert resp5.headers["Location"].endswith("/arbitrage")
print("OK: a legitimate same-app Referer (Arbitrage) still round-trips normally")

resp6 = client.post("/settings/character", data={"character_id": "1001"})
assert resp6.status_code in (301, 302)
assert resp6.headers["Location"].endswith("/")
print("OK: a missing Referer falls back to Overview")

print()
print("ALL SELECTED-CHARACTER HARDENING CASES PASSED")
