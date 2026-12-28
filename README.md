# EVE Trader

A local Flask application for tracking market trading and industry in EVE Online.
It reads your own character data from CCP's ESI API, stores it in a SQLite
database on your machine, and gives you pages for order management, profit
reporting, build planning and material sourcing.

Everything runs locally. Nothing is uploaded anywhere.

---

## Your data stays on your machine

This is worth stating plainly, because the app reads your wallet.

The database, your ESI tokens and all caches are written to a per-user data
directory **outside this repository**:

| Platform | Location |
|---|---|
| Windows | `%APPDATA%\EveTrader\` |
| macOS / Linux | `~/.eve_trader/` |

Nothing in that directory is ever committed — it isn't inside the repo, and
`.gitignore` covers the stray cases anyway. Your tokens live in
`<data dir>/tokens/<character_id>.json` and are refreshed locally against
CCP's SSO. The app has no server component and sends your data to nobody.

If you make a `.env` file (below, most people don't need one), it is
gitignored. **Don't commit it.**

---

## Installing it on Windows

Download `EveTrader-Setup-<version>.exe` from the
[latest release](https://github.com/Olsond11/EveTrader/releases/latest) and
run it. It installs for you alone, so it doesn't ask for an administrator.

The installer isn't signed, so Windows may say it "protected your PC". If you
trust where you got it, choose **More info**, then **Run anyway**.

Then open the Characters page and log in. Your web browser opens on EVE's own
login page; the app never sees your password. When there is a newer version
the app says so, and installing it over the old one keeps your data.

The rest of this page is for running it from source.

---

## Requirements

- Python 3.11 or newer

```bash
pip install -r requirements.txt
```

---

## Using your own ESI application (optional)

The app comes with an ESI client ID that works as it is. If you would rather
it spoke to ESI as an application of your own, register one. It takes about
two minutes.

1. Go to <https://developers.eveonline.com/> and sign in.
2. Create a new application.
3. Set **Connection Type** to *Authentication & API Access*.
4. Set the **Callback URL** to exactly:

   ```
   http://localhost:8080/callback
   ```

   This must match character-for-character or the login will fail.

5. Add these scopes:

   ```
   esi-assets.read_assets.v1
   esi-assets.read_corporation_assets.v1
   esi-characters.read_blueprints.v1
   esi-contracts.read_character_contracts.v1
   esi-corporations.read_blueprints.v1
   esi-industry.read_character_jobs.v1
   esi-industry.read_corporation_jobs.v1
   esi-markets.read_character_orders.v1
   esi-skills.read_skills.v1
   esi-ui.open_window.v1
   esi-ui.write_waypoint.v1
   esi-universe.read_structures.v1
   esi-wallet.read_character_wallet.v1
   ```

6. Copy the **Client ID**. This app uses PKCE, so there is **no client secret
   to configure** — if the registration page offers one, you don't need it.

---

Then paste the Client ID into the app's Settings page, or into a file. Copy
the example and put it in there:

```bash
cp .env.example .env
```

```ini
ESI_CLIENT_ID=your_client_id_here
```

The first of these that is set is used:

1. the one on the Settings page
2. `ESI_CLIENT_ID` in the environment (including whatever `.env` loads)
3. `esi_client_id.txt` next to `auth.py` — useful for a packaged build
4. the built-in default

---

## Running it

```bash
python app.py
```

On Windows it opens in a window of its own (this needs Microsoft's WebView2,
which comes with Windows 11 and most copies of Windows 10). Anywhere else it
opens <http://127.0.0.1:5000> in your browser.

If port 5000 is taken the app picks another one and prints it on startup;
`EVE_TRADER_PORT` overrides the choice. Note that the **login callback** always
uses port 8080 — that's a short-lived local listener used only during the SSO
redirect, which is why the callback URL above differs from the app's own port.

On first run, go to the Characters page and log in. Each character you add
grants the scopes above for that character only. Adding a scope later requires
logging that character in again — ESI cannot add a scope to an existing token
by refreshing it.

### Corporation data

Corporation assets and blueprints need the **Director** role in-game;
corporation industry jobs need **Factory Manager**. A character without the
role simply contributes no corp data, and the app will say so rather than
failing.

---

## Running the tests

```bash
cd regression_tests
python run_all.py
```

That runs every `test_*.py` in its own subprocess and prints a pass/fail
summary. A single test can be run directly:

```bash
python run_all.py test_build_plan.py
```

Two things to know before adding tests:

- **The suite must never touch the network.** Tests stub ESI at the fetch
  layer; `test_support.py` provides shared blockers for the paths that are
  easy to miss. A test that reaches ESI with a fake token is a bug even when
  it passes.
- **Tests are standalone scripts, not pytest functions.** Each monkeypatches
  module-level names and never restores them, which is safe only because
  `run_all.py` gives each its own process. `test_support.py` explains the
  reasoning. Don't consolidate them into one process.

---

## Diagnostics

`diagnose_blueprint.py` answers "why does the app think *that*?" without
starting the web UI. Run it with part of an item name, or with a mode flag:

```bash
python diagnose_blueprint.py "Small Capacitor Control Circuit II"
python diagnose_blueprint.py --sync        # data freshness per source
python diagnose_blueprint.py --scopes      # which scopes each saved token carries
python diagnose_blueprint.py --contracts   # contract capture state
python diagnose_blueprint.py --materials   # material purchase analysis
```

Most modes print counts, ids and item names only, so their output is safe to
paste into a bug report. The exceptions are flagged in the script's own
docstring: `--standing` prints public market prices, and `--contracts` prints
your own contract values. Read before pasting.

---

## Layout

```
app.py                  Flask entry point and shared state
app_routes/             route modules, split by page
industry_calculator/    blueprints, costing, pricing, opportunities
templates/              Jinja templates
Schema.sql              full schema; re-run on startup, CREATE IF NOT EXISTS
db.py                   connection handling and schema migrations
esi_client.py           every ESI fetch and store function
auth.py                 SSO, PKCE, token storage, scopes
regression_tests/       the test suite
*_PLAN.md               design notes kept from the work they describe
```

The `*_PLAN.md` files are working documents written during development, not
polished documentation. They're included because they record *why* several
non-obvious decisions were made, which is usually the hard part to recover.

---

## Notes for testers

- The app creates its database on first run; there's no migration step to
  perform and no fixture data to load.
- The static data export (item names, blueprints) is imported from EVE Ref on
  demand — the first run that needs it will fetch and cache it.
- Test fixtures use invented character names (`Pilot Alpha`, `Pilot Beta`, …)
  and placeholder IDs. They are not real characters.

---

EVE Online and everything in it belong to CCP hf. This is a player-made tool.
It is not affiliated with or endorsed by CCP.
