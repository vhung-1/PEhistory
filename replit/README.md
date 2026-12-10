# Replit host: password-protected dashboard, data API and downloads

This folder holds a small Python app (FastAPI) for Replit that:

- serves the Relative P/E dashboard behind one shared password,
- answers a JSON / CSV / Excel **data API** (`/data-api/...`, API keys),
- offers **downloads** of the data (CSV, Excel, JSON),
- receives each refresh from this repo's pipeline through **`POST /admin/upload`** (an upload key).

Nothing is edited in Replit. Every refresh runs in Claude Code as before; after the merge it runs
`python replit/upload.py`, which sends the built page and data files to the app. The app keeps each upload
as a version in Replit Object Storage and switches to it only after validating it.

| File | Role |
|---|---|
| `app/main.py` | routes: login, dashboard, downloads, `/data-api/*`, `/admin/upload`, `/admin/status`, `/healthz` |
| `app/pe_core.py` | the dashboard's maths (pair premium, sub-sector legs, windows, percentile, z, 1Y/3Y/5Y high/avg/low) |
| `app/store.py` | versioned storage on Replit Object Storage (local folder in tests) |
| `app/auth.py` | password session cookie, API keys, upload key, login rate limit |
| `app/exports.py` | CSV / Excel builders |
| `app/tests/test_app.py` | end-to-end tests on this repo's real data (skipped where the data files are absent) |
| `upload.py` | the refresh step that uploads to the app (standard library only) |

The API's numbers match the dashboard exactly: checked on 2026-12-10 in Chromium against the page's own
functions (TW/MKTX 3Y pair, CME vs Exchanges median 1Y, and the Name P/E stats for CME, WLTH and NAVN; zero
differences).

## One-time setup in Replit

The Replit project is the one described in `REPLIT_HANDOFF.md` (Python 3.13, FastAPI, `uv`; service in
`artifacts/dashboard-environment/`; `/api` belongs to another artifact, so this app uses `/data-api`).

### 1. Bring the code in (paste this to Replit Agent)

```text
Replace the hello-world Python service in artifacts/dashboard-environment/ with the code from GitHub.
Do not change any artifact configuration (.replit, artifact.toml, routes, ports, run commands).

1. Download these files from GitHub and save them into artifacts/dashboard-environment/, overwriting main.py:
   https://raw.githubusercontent.com/vhung-1/PEhistory/main/replit/app/main.py
   https://raw.githubusercontent.com/vhung-1/PEhistory/main/replit/app/pe_core.py
   https://raw.githubusercontent.com/vhung-1/PEhistory/main/replit/app/store.py
   https://raw.githubusercontent.com/vhung-1/PEhistory/main/replit/app/auth.py
   https://raw.githubusercontent.com/vhung-1/PEhistory/main/replit/app/exports.py
   and into artifacts/dashboard-environment/tests/:
   https://raw.githubusercontent.com/vhung-1/PEhistory/main/replit/app/tests/test_app.py
   This removes the temporary /__setup diagnostic endpoints; that is intended.
2. Add the dependency: uv add openpyxl   (and as dev dependencies: uv add --dev pytest httpx)
3. Restart the "artifacts/dashboard-environment: web" workflow and confirm:
   GET /healthz returns {"status":"ok"}; GET / redirects to /login; GET /data-api/meta returns 401.
4. Do not create or print any secret values. Do not publish. Report what you changed.
```

### 2. Set the secrets (Replit → Secrets)

| Secret | Value |
|---|---|
| `DASHBOARD_PASSWORD` | the password people type to see the dashboard |
| `API_KEYS` | one or more keys, comma-separated, each at least 16 characters; remove one to revoke it |
| `UPLOAD_KEY` | at least 32 characters; used only by the refresh pipeline |
| `SESSION_SECRET` | already exists; leave it (changing it logs everyone out) |

Make strong values in the Replit Shell with `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
Keep the three different. Check in the Publishing settings that the published app sees the same secrets.

### 3. Publish

Publish → **Autoscale**. Set the app's visibility to **public**: the app does its own login, and a
Replit-private deployment would also block the pipeline's uploads (REPLIT_HANDOFF.md §11). Note the
`https://<name>.replit.app` URL.

### 4. Connect the pipeline (in Claude Code)

Give Claude the app URL. Claude asks for the upload key through a secure form (never in chat); it is stored
on this cloud environment and attached by the network proxy to requests to that host only. Claude then runs
the first upload and checks the page, API and downloads.

After a code change here, Replit needs the files pulled again (step 1) and a **Republish**. Data updates
never need Replit: the app reloads within a minute of each upload.

## Using the API

Send a key in `X-API-Key` (or `Authorization: Bearer <key>`). A logged-in browser can call the API too.

| Endpoint | Returns |
|---|---|
| `/data-api/meta` | as-of dates, date span, sub-sectors and their names |
| `/data-api/latest?sector=` | every name's latest FY+1 P/E with 1Y/3Y/5Y average, high, low, full-history percentile and z, share price |
| `/data-api/pe?ticker=CME US&window=5y` | one name's daily P/E and window stats; `basis=cal` for the calendarized series |
| `/data-api/calendarized?ticker=V US` | the calendarized series |
| `/data-api/pair?a=LPLA US&b=RJF US&window=3y` | premium of A over B with mean, sd, percentile, z (Pairs tab); `a_basis=cal` / `b_basis=cal` |
| `/data-api/sector?name=Exchanges&stat=median&exclude=CME US` | sub-sector average or median series |
| `/data-api/prices?ticker=CME US` | adjusted total-return price index (for returns) and the latest share price |
| `/data-api/consistency` / `?a=LPLA US&b=SCHW US` | Consistency table / one pair's full record |
| `/data-api/backtest` | backtest results |

- **Legs:** a ticker (`CME US`; a bare US root like `CME` also works) or a sub-sector aggregate
  `avg:Exchanges` / `med:Exchanges`, which leaves the other leg's ticker out, as the dashboard does.
- **Windows:** `window=1y|3y|5y|max|<n>m` (calendar months back from the last date, as the dashboard), or
  `start=YYYY-MM-DD&end=YYYY-MM-DD`. Pairs default to 3y, everything else to max.
- **Files:** add `format=csv` or `format=xlsx` to any table or series endpoint.

```bash
curl -H "X-API-Key: $KEY" "https://<app>.replit.app/data-api/pair?a=LPLA%20US&b=RJF%20US&window=3y"
curl -H "X-API-Key: $KEY" -o latest.csv "https://<app>.replit.app/data-api/latest?format=csv"
```

```python
import requests
r = requests.get("https://<app>.replit.app/data-api/latest", headers={"X-API-Key": KEY}).json()
```

Excel: Data → Get Data → From Web → Advanced, URL `https://<app>.replit.app/data-api/latest?format=csv`,
header `X-API-Key` = your key.

## Downloads (`/downloads`, after logging in)

`workbook.xlsx` (everything), `latest.csv/.xlsx`, `pe_panel.csv/.xlsx` (every day × every name),
`names.csv`, `calendarized.csv`, `prices.csv`, `spot.csv`, `consistency.csv`, `consistency_quarters.csv`,
`backtest.json`, `data.json`. File names carry the as-of date. The same files work with an API key:
`/downloads/<file>`.

## Upload contract (`POST /admin/upload`)

Multipart fields `html`, `data`, `daily_px`, `xs_data`, `q_pairs`, `bt_results` (gzip accepted; about
1.4 MB compressed), header `X-Upload-Key`. The app rejects a version unless `data.json` is complete and
aligned, `daily_px.json` is on the same dates, and the HTML embeds the same `asof`. It writes the version,
then moves the pointer (`pehistory/current.json`), and keeps the last 10 versions. `GET /admin/status`
shows the live version and which secrets are set (never their values).

## Tests

```bash
PEHISTORY_REPO=. python -m pytest replit/app/tests -q     # needs fastapi, uvicorn, python-multipart, openpyxl, httpx, pytest
```
