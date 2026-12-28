"""
Double-checking this session's own Remove-button work on the Characters
page: does it actually survive a character name containing an apostrophe?
EVE Online genuinely allows apostrophes in character names (e.g. "D'Argent"-
style names are common), and the Remove button's confirm() dialog embeds
{{ character.name }} directly inside a single-quoted JS string literal
inside the onsubmit="..." HTML attribute -- unlike every other place in
this codebase that passes a value into inline JS, which uses the `tojson`
filter specifically to avoid this.

This test renders the real Characters page (via Flask's test client, so
it's the actual production template/Jinja autoescaping, not a guess) for a
character named "D'Argent", then loads that real HTML in a headless
browser and checks whether the onsubmit handler is even valid JavaScript.
"""
import sys, types, tempfile, time

import pathlib
import tempfile

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

now = time.time()
conn = db.get_connection()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'Primary Toon', 1, 1, ?)", (now,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (2002, ?, 0, 1, ?)", ("D'Argent", now))
conn.commit()
conn.close()

import app as flaskapp
client = flaskapp.app.test_client()
resp = client.get("/characters")
html = resp.data.decode("utf-8")

# Written to the platform's temp directory rather than a hardcoded
# POSIX path. /tmp does not exist on Windows, so this test could only
# ever pass on Linux or macOS -- it failed for the maintainer the first time
# the suite ran on the machine the app is actually developed on, and
# would fail the same way for any tester cloning the repo onto Windows.
#
# encoding='utf-8' is the OTHER half, and it was missed the first
# time: Windows defaults open() to cp1252, and this page contains a
# check mark (U+2713), so the write raised UnicodeEncodeError even
# once the path was right. Two platform assumptions on one line.
_PAGE = pathlib.Path(tempfile.gettempdir()) / "characters_page_apostrophe.html"
with open(_PAGE, "w", encoding="utf-8") as f:
    f.write(html)

# Show exactly what got rendered for D'Argent's Remove button.
idx = html.index("D&#39;Argent") if "D&#39;Argent" in html else html.index("D'Argent")
print("Rendered snippet around D'Argent's row:")
print(html[idx - 50: idx + 700])
print()

from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page()
    console_errors = []
    page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
    page.on("pageerror", lambda exc: console_errors.append(str(exc)))
    page.goto(_PAGE.as_uri())

    # Find D'Argent's remove form/button specifically.
    row = page.locator("tr", has_text="D'Argent")
    remove_button = row.locator("button", has_text="Remove")
    print("Remove button found for D'Argent's row:", remove_button.count())

    # Check whether the browser successfully compiled the onsubmit handler
    # into a real function at all -- a JS syntax error in an inline event
    # handler attribute makes the browser silently drop it (the DOM
    # property stays null), which would make the form submit with NO
    # confirmation at all instead of throwing a visible error.
    form = row.locator("form", has=page.locator("button", has_text="Remove"))
    onsubmit_is_function = form.evaluate("el => typeof el.onsubmit === 'function'")
    print("form.onsubmit compiled to a real function:", onsubmit_is_function)

    if not onsubmit_is_function:
        print()
        print("BUG CONFIRMED: the onsubmit handler failed to compile (likely a JS syntax")
        print("error from the unescaped apostrophe breaking the JS string literal) --")
        print("this means clicking Remove for D'Argent would submit the form IMMEDIATELY,")
        print("with NO confirmation dialog at all, silently bypassing the safety check.")
    assert onsubmit_is_function

    # And it really asks, with the name in it, and Cancel means no. It is the
    # page's own box since 2026-12-23, not the browser's.
    form.evaluate("el => { window.sent = 0; el.submit = () => { window.sent += 1; }; }")
    remove_button.click()
    assert page.is_visible("#ask") and "Remove D'Argent?" in page.inner_text("#ask h2")
    assert page.evaluate("window.sent") == 0, "it was removed before he answered"
    page.click("#ask button[value=no]")
    page.wait_for_timeout(50)
    assert page.evaluate("window.sent") == 0 and not page.is_visible("#ask"), "Cancel removed it"
    remove_button.click()
    page.click("#ask button[value=yes]")
    page.wait_for_timeout(50)
    assert page.evaluate("window.sent") == 1, "yes has to do it"
    print("OK: it asks first, Cancel means no, and yes does it")

    browser.close()

    if console_errors:
        print()
        print("Console/page errors observed:")
        for e in console_errors:
            print(" -", e)
