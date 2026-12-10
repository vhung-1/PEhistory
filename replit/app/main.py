"""Relative P/E dashboard host for Replit: password-protected dashboard, data API, downloads, upload.

Routes (nothing under /api: on this Replit project /api belongs to another artifact):
  GET  /healthz                    health check (no auth, no storage access)
  GET  /login, POST /login, /logout
  GET  /                           the dashboard (password session)
  GET  /downloads                  downloads page (password session)
  GET  /downloads/<file>           CSV / Excel / JSON files (session or API key)
  GET  /data-api/...               JSON API, ?format=csv|xlsx on tables (API key or session)
  POST /admin/upload               new version from the refresh pipeline (X-Upload-Key)
  GET  /admin/status               current version and config check (X-Upload-Key)

Content never lives on the local filesystem: every upload goes to Object Storage (store.py) and
each instance reloads when the stored pointer changes (checked at most every POINTER_TTL seconds).
"""
from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import html as _html
import json
import os
import threading
import time
from urllib.parse import quote

from fastapi import FastAPI, Form, Request, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

import auth
import exports
from pe_core import LegError, Panel
from store import Store

POINTER_TTL = float(os.environ.get("PEHISTORY_POINTER_TTL", "60"))
MAX_FILE = 40 * 1024 * 1024            # per file, after decompression
FILES = {                               # upload field -> required
    "html": True, "data": True, "daily_px": True, "xs_data": True, "q_pairs": True, "bt_results": True,
}

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(GZipMiddleware, minimum_size=1000)
LIMITER = auth.LoginLimiter()


# ------------------------------------------------------------------ current version cache
class Current:
    def __init__(self):
        self.lock = threading.Lock()
        self.store: Store | None = None
        self.version: str | None = None
        self.pointer: dict | None = None
        self.panel: Panel | None = None
        self.html: bytes | None = None
        self.raw: dict[str, bytes] = {}
        self.checked = 0.0
        self.error: str | None = None

    def _store(self) -> Store:
        if self.store is None:
            self.store = Store()
        return self.store

    def load_version(self, ptr: dict, files: dict[str, bytes] | None = None) -> None:
        """files: name -> raw (uncompressed) bytes when the caller already has them (upload)."""
        st = self._store()
        raw = {}
        for name in FILES:
            if files and name in files:
                raw[name] = files[name]
            else:
                gz = st.read(ptr["version"], name)
                if gz is None:
                    raise RuntimeError(f"version {ptr['version']} is missing {name}")
                raw[name] = gzip.decompress(gz)
        panel = build_panel(raw)
        self.raw, self.panel, self.html = raw, panel, raw["html"]
        self.version, self.pointer = ptr["version"], ptr

    def get(self, force: bool = False) -> "Current":
        now = time.time()
        if not force and now - self.checked < POINTER_TTL:
            return self
        with self.lock:
            if not force and time.time() - self.checked < POINTER_TTL:
                return self
            try:
                ptr = self._store().pointer()
                if ptr and ptr.get("version") != self.version:
                    self.load_version(ptr)
                self.error = None
            except Exception as e:  # keep serving the last good version
                self.error = f"{type(e).__name__}: {e}"
            self.checked = time.time()
        return self


CUR = Current()


def build_panel(raw: dict[str, bytes]) -> Panel:
    return Panel(json.loads(raw["data"]), xs=json.loads(raw["xs_data"]), px=json.loads(raw["daily_px"]),
                 q_pairs=json.loads(raw["q_pairs"]), bt=json.loads(raw["bt_results"]))


# ------------------------------------------------------------------ auth helpers
NOSTORE = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"}


def has_session(request: Request) -> bool:
    return auth.session_ok(request.cookies.get(auth.COOKIE))


def has_key(request: Request) -> bool:
    key = request.headers.get("x-api-key")
    if not key:
        a = request.headers.get("authorization", "")
        if a.lower().startswith("bearer "):
            key = a[7:].strip()
    return auth.api_key_ok(key)


def login_redirect(request: Request) -> RedirectResponse:
    nxt = request.url.path + (("?" + request.url.query) if request.url.query else "")
    return RedirectResponse("/login?next=" + quote(nxt, safe="/"), status_code=303)


def deny_api() -> JSONResponse:
    return JSONResponse({"error": "unauthorized: send X-API-Key, or log in at /login"}, status_code=401,
                        headers=NOSTORE)


def no_data() -> JSONResponse:
    return JSONResponse({"error": "no data uploaded yet"}, status_code=503, headers=NOSTORE)


def safe_next(nxt: str | None) -> str:
    return nxt if nxt and nxt.startswith("/") and not nxt.startswith("//") else "/"


# ------------------------------------------------------------------ pages
PAGE_CSS = """
:root{--bg:#f6f7f8;--panel:#fff;--ink:#1c2328;--muted:#5d6b75;--line:#d9dee2;--accent:#15697A}
@media (prefers-color-scheme:dark){:root{--bg:#12171a;--panel:#1b2226;--ink:#e6eaed;--muted:#9aa7b0;--line:#2c363c;--accent:#4fb3c4}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}
.wrap{max-width:860px;margin:0 auto;padding:32px 16px}.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:20px 22px;margin:0 0 16px}
h1{font-size:20px;margin:0 0 4px}h2{font-size:15px;margin:0 0 10px}.muted{color:var(--muted);font-size:13px}
a{color:var(--accent)}table{border-collapse:collapse;width:100%;font-size:14px}td,th{text-align:left;padding:6px 8px;border-top:1px solid var(--line);vertical-align:top}
th{font-weight:600;color:var(--muted);border-top:0}code{font-size:12.5px;background:color-mix(in srgb,var(--line) 45%,transparent);padding:1px 4px;border-radius:4px}
input[type=password]{width:100%;padding:10px 12px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font-size:15px}
button{margin-top:12px;padding:9px 18px;border:0;border-radius:8px;background:var(--accent);color:#fff;font-size:15px;cursor:pointer}
.err{color:#C0392B;font-size:14px;margin-top:8px}
"""


def page(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(f"<!doctype html><html lang=en><head><meta charset=utf-8>"
                        f"<meta name=viewport content='width=device-width,initial-scale=1'>"
                        f"<meta name=robots content='noindex,nofollow'><title>{title}</title>"
                        f"<style>{PAGE_CSS}</style></head><body><div class=wrap>{body}</div></body></html>",
                        status_code=status, headers=NOSTORE)


BAR = ('<div id="pe-host-bar" style="position:fixed;right:10px;bottom:10px;z-index:2147483647;'
       'font:12px/1 system-ui,sans-serif;background:rgba(127,127,127,.18);backdrop-filter:blur(6px);'
       'border:1px solid rgba(127,127,127,.35);border-radius:999px;padding:7px 12px">'
       '<a href="/downloads" style="color:inherit">Downloads</a> &middot; '
       '<a href="/logout" style="color:inherit">Log out</a></div>')


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/robots.txt")
def robots():
    return Response("User-agent: *\nDisallow: /\n", media_type="text/plain")


@app.get("/login")
def login_form(next: str = "/", e: str = ""):
    msg = {"1": "Wrong password.", "2": "Too many attempts. Try again in 15 minutes.",
           "3": "The site password is not set up yet."}.get(e, "")
    return page("Log in", f"""<div class=card style="max-width:380px;margin:12vh auto 0">
<h1>Relative P/E Dashboard</h1><p class=muted>Private. Enter the password to continue.</p>
<form method=post action=/login><input type=hidden name=next value="{_html.escape(safe_next(next), quote=True)}">
<input type=password name=password autofocus autocomplete=current-password aria-label=Password>
<button type=submit>Log in</button>{f'<div class=err>{msg}</div>' if msg else ''}</form></div>""")


@app.post("/login")
def login(request: Request, password: str = Form(""), next: str = Form("/")):
    ip = auth.client_ip(request)
    nxt = safe_next(next)
    q = "&next=" + quote(nxt, safe="/")
    if not auth.configured()["DASHBOARD_PASSWORD"] or not auth.configured()["SESSION_SECRET"]:
        return RedirectResponse("/login?e=3" + q, status_code=303)
    if LIMITER.blocked(ip):
        return RedirectResponse("/login?e=2" + q, status_code=303)
    if not auth.check_password(password):
        LIMITER.fail(ip)
        time.sleep(0.5)
        return RedirectResponse("/login?e=1" + q, status_code=303)
    LIMITER.clear(ip)
    r = RedirectResponse(nxt, status_code=303)
    r.set_cookie(auth.COOKIE, auth.new_session(), max_age=auth.SESSION_DAYS * 86400,
                 httponly=True, secure=True, samesite="lax", path="/")
    return r


@app.get("/logout")
def logout():
    r = RedirectResponse("/login", status_code=303)
    r.delete_cookie(auth.COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    return r


@app.get("/")
def dashboard(request: Request):
    if not has_session(request):
        return login_redirect(request)
    cur = CUR.get()
    if cur.html is None:
        return page("No data yet", "<div class=card><h1>No data uploaded yet</h1>"
                    "<p class=muted>The dashboard appears after the first upload from the refresh pipeline.</p></div>",
                    status=503)
    body = cur.html
    i = body.rfind(b"</body>")
    if i >= 0:
        body = body[:i] + BAR.encode() + body[i:]
    return Response(body, media_type="text/html; charset=utf-8", headers=NOSTORE)


DOWNLOADS = [
    ("workbook.xlsx", "Everything in one Excel workbook (latest snapshot, full P/E panel, calendarized, prices, Consistency)"),
    ("latest.csv", "Latest snapshot: each name's P/E, 1Y/3Y/5Y average, high and low, percentile, z-score, share price"),
    ("latest.xlsx", "Latest snapshot (Excel)"),
    ("pe_panel.csv", "Full FY+1 P/E panel: every trading day by every name"),
    ("pe_panel.xlsx", "Full FY+1 P/E panel (Excel)"),
    ("names.csv", "Names, sub-sectors and calendarized series"),
    ("calendarized.csv", "Calendarized P/E for the non-December year-end names"),
    ("prices.csv", "Adjusted total-return price index (for returns, not a share price)"),
    ("spot.csv", "Latest share price and currency per name"),
    ("consistency.csv", "Consistency tab: one row per curated pair"),
    ("consistency_quarters.csv", "Consistency tab: every pair's quarterly trades"),
    ("backtest.json", "Backtest results (JSON)"),
    ("data.json", "Raw P/E panel file, as the dashboard embeds it (JSON)"),
]


@app.get("/downloads")
def downloads_page(request: Request):
    if not has_session(request):
        return login_redirect(request)
    cur = CUR.get()
    p = cur.panel
    asof = p.asof if p else "no data yet"
    rows = "".join(f"<tr><td><a href='/downloads/{n}'>{n}</a></td><td>{d}</td></tr>" for n, d in DOWNLOADS)
    api = "".join(f"<tr><td><code>{e}</code></td><td>{d}</td></tr>" for e, d in API_DOC)
    return page("Downloads", f"""<div class=card><h1>Downloads</h1>
<p class=muted>Data as of {asof}{' · prices as of ' + str(p.px.get('asof')) if p else ''}. Licensed Bloomberg and S&amp;P Global data: do not redistribute.
<a href="/">Back to the dashboard</a> · <a href="/logout">Log out</a></p>
<table><tr><th>File</th><th>Contents</th></tr>{rows}</table></div>
<div class=card><h2>API</h2><p class=muted>Send your key in an <code>X-API-Key</code> header. Add <code>format=csv</code> (or <code>xlsx</code>) to get a file.
Windows: <code>window=1y|3y|5y|max</code> or <code>start=YYYY-MM-DD&amp;end=YYYY-MM-DD</code>.
Legs: a ticker (<code>CME US</code>) or a sub-sector aggregate (<code>avg:Exchanges</code>, <code>med:Exchanges</code>).</p>
<table><tr><th>Endpoint</th><th>Returns</th></tr>{api}</table></div>""")


def file_response(content: bytes, filename: str, media: str) -> Response:
    return Response(content, media_type=media, headers={
        **NOSTORE, "Content-Disposition": f'attachment; filename="{filename}"'})


CSV = "text/csv; charset=utf-8"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@app.get("/downloads/{name}")
def download(name: str, request: Request):
    if not (has_session(request) or has_key(request)):
        return login_redirect(request) if "x-api-key" not in request.headers else deny_api()
    p = CUR.get().panel
    if p is None:
        return no_data()
    stem, _, ext = name.rpartition(".")
    tag = p.asof
    tables = {"latest": lambda: exports.latest(p), "pe_panel": lambda: exports.pe_panel(p),
              "names": lambda: exports.names(p), "calendarized": lambda: exports.calendarized(p),
              "prices": lambda: exports.prices(p), "spot": lambda: exports.spot(p),
              "consistency": lambda: exports.consistency(p),
              "consistency_quarters": lambda: exports.consistency_quarters(p)}
    if name == "workbook.xlsx":
        return file_response(exports.workbook(p), f"relative_pe_{tag}.xlsx", XLSX)
    if name == "backtest.json":
        return file_response(CUR.raw["bt_results"], f"backtest_{tag}.json", "application/json")
    if name == "data.json":
        return file_response(CUR.raw["data"], f"pe_data_{tag}.json", "application/json")
    if stem in tables and ext in ("csv", "xlsx"):
        header, rows = tables[stem]()
        if ext == "csv":
            return file_response(exports.to_csv(header, rows), f"{stem}_{tag}.csv", CSV)
        return file_response(exports.to_xlsx([(stem, header, rows)]), f"{stem}_{tag}.xlsx", XLSX)
    return JSONResponse({"error": f"unknown file {name!r}"}, status_code=404, headers=NOSTORE)


# ------------------------------------------------------------------ data API
API_DOC = [
    ("/data-api/meta", "as-of dates, date span, sub-sectors and their names"),
    ("/data-api/latest?sector=", "every name's latest P/E against its 1Y/3Y/5Y history (table)"),
    ("/data-api/pe?ticker=CME US&window=5y", "one name's daily FY+1 P/E and its stats; basis=cal for calendarized"),
    ("/data-api/pair?a=LPLA US&b=RJF US&window=3y", "premium of A over B, with average, percentile and z (as the Pairs tab)"),
    ("/data-api/sector?name=Exchanges&stat=median&exclude=CME US", "sub-sector average or median series"),
    ("/data-api/prices?ticker=CME US", "adjusted price index (for returns) and latest share price"),
    ("/data-api/consistency?a=&b=", "Consistency records (table), or one pair's full record"),
    ("/data-api/backtest", "backtest results"),
]


def api_guard(request: Request):
    if not (has_key(request) or has_session(request)):
        return deny_api()
    p = CUR.get().panel
    if p is None:
        return no_data()
    return p


def table_or_json(fmt: str, header: list[str], rows: list[list], stem: str, p: Panel, payload=None):
    fmt = (fmt or "json").lower()
    if fmt == "csv":
        return file_response(exports.to_csv(header, rows), f"{stem}_{p.asof}.csv", CSV)
    if fmt == "xlsx":
        return file_response(exports.to_xlsx([(stem, header, rows)]), f"{stem}_{p.asof}.xlsx", XLSX)
    if payload is None:
        payload = [dict(zip(header, r)) for r in rows]
    return JSONResponse({"asof": p.asof, "data": payload} if isinstance(payload, list) else payload,
                        headers=NOSTORE)


def handle(fn):
    try:
        return fn()
    except LegError as e:
        return JSONResponse({"error": str(e)}, status_code=400, headers=NOSTORE)


@app.get("/data-api/meta")
def api_meta(request: Request):
    p = api_guard(request)
    if not isinstance(p, Panel):
        return p
    m = p.meta()
    m["version"] = CUR.version
    return JSONResponse(m, headers=NOSTORE)


@app.get("/data-api/latest")
def api_latest(request: Request, sector: str | None = None, format: str = "json"):
    p = api_guard(request)
    if not isinstance(p, Panel):
        return p
    return handle(lambda: table_or_json(format, *exports.latest(p, sector), "latest", p))


@app.get("/data-api/pe")
def api_pe(request: Request, ticker: str, window: str = "max", start: str | None = None,
           end: str | None = None, basis: str | None = None, format: str = "json"):
    p = api_guard(request)
    if not isinstance(p, Panel):
        return p

    def go():
        r = p.name_history(ticker, window, start, end, basis)
        h, rows = exports.series_table(r["series"])
        r["asof"] = p.asof
        return table_or_json(format, h, rows, "pe_" + r["ticker"].replace(" ", "_"), p, payload=r)
    return handle(go)


@app.get("/data-api/calendarized")
def api_cal(request: Request, ticker: str, window: str = "max", start: str | None = None,
            end: str | None = None, format: str = "json"):
    return api_pe(request, ticker, window, start, end, "cal", format)


@app.get("/data-api/pair")
def api_pair(request: Request, a: str, b: str, window: str = "3y", start: str | None = None,
             end: str | None = None, a_basis: str | None = None, b_basis: str | None = None,
             format: str = "json"):
    p = api_guard(request)
    if not isinstance(p, Panel):
        return p

    def go():
        r = p.pair(a, b, window, start, end, a_basis, b_basis)
        h, rows = exports.series_table(r["series"])
        r["asof"] = p.asof
        return table_or_json(format, h, rows, "pair", p, payload=r)
    return handle(go)


@app.get("/data-api/sector")
def api_sector(request: Request, name: str, stat: str = "avg", exclude: str | None = None,
               window: str = "max", start: str | None = None, end: str | None = None, format: str = "json"):
    p = api_guard(request)
    if not isinstance(p, Panel):
        return p

    def go():
        r = p.sector(name, stat, exclude, window, start, end)
        h, rows = exports.series_table(r["series"])
        r["asof"] = p.asof
        return table_or_json(format, h, rows, "sector", p, payload=r)
    return handle(go)


@app.get("/data-api/prices")
def api_prices(request: Request, ticker: str, window: str = "max", start: str | None = None,
               end: str | None = None, format: str = "json"):
    p = api_guard(request)
    if not isinstance(p, Panel):
        return p

    def go():
        r = p.prices(ticker, window, start, end)
        h, rows = exports.series_table(r["series"])
        return table_or_json(format, h, rows, "prices", p, payload=r)
    return handle(go)


@app.get("/data-api/consistency")
def api_consistency(request: Request, a: str | None = None, b: str | None = None, format: str = "json"):
    p = api_guard(request)
    if not isinstance(p, Panel):
        return p
    if a and b:
        rec = next((r for r in p.q_pairs if {r["a"].upper(), r["b"].upper()} == {a.upper(), b.upper()}), None)
        if not rec:
            return JSONResponse({"error": f"no Consistency record for {a} / {b}"}, status_code=404, headers=NOSTORE)
        return JSONResponse({"asof": p.asof, **rec}, headers=NOSTORE)
    return table_or_json(format, *exports.consistency(p), "consistency", p)


@app.get("/data-api/backtest")
def api_backtest(request: Request):
    p = api_guard(request)
    if not isinstance(p, Panel):
        return p
    return JSONResponse({"asof": p.asof, **p.bt}, headers=NOSTORE)


# ------------------------------------------------------------------ upload
def _decode(b: bytes) -> bytes:
    if b[:2] == b"\x1f\x8b":
        d = gzip.GzipFile(fileobj=__import__("io").BytesIO(b))
        out = d.read(MAX_FILE + 1)
        if len(out) > MAX_FILE:
            raise ValueError("file too large")
        return out
    if len(b) > MAX_FILE:
        raise ValueError("file too large")
    return b


def validate(raw: dict[str, bytes]) -> dict:
    data = json.loads(raw["data"])
    for k in ("asof", "dates", "pe", "sectors", "sector_of"):
        if k not in data:
            raise ValueError(f"data.json lacks {k}")
    n = len(data["dates"])
    if data["dates"][-1] != data["asof"]:
        raise ValueError("data.json: last date != asof")
    bad = [t for t, v in data["pe"].items() if len(v) != n]
    if bad:
        raise ValueError(f"data.json: series not aligned to dates: {bad[:5]}")
    px = json.loads(raw["daily_px"])
    badpx = [t for t, v in (px.get("px") or {}).items() if len(v) != n]
    if badpx:
        raise ValueError(f"daily_px.json: not aligned to data.json dates: {badpx[:5]}")
    if "series" not in json.loads(raw["xs_data"]):
        raise ValueError("xs_data.json lacks series")
    if not isinstance(json.loads(raw["q_pairs"]), list):
        raise ValueError("q_pairs.json is not a list")
    if not isinstance(json.loads(raw["bt_results"]), dict):
        raise ValueError("bt_results.json is not an object")
    h = raw["html"]
    if b"<html" not in h[:5000].lower() or b"</html>" not in h[-5000:].lower():
        raise ValueError("html does not look like a complete page")
    if f'"asof":"{data["asof"]}"'.encode() not in h:
        raise ValueError(f"html does not embed data as of {data['asof']}")
    return {"asof": data["asof"], "rows": n, "tickers": len(data["pe"]), "prices_asof": px.get("asof")}


@app.post("/admin/upload")
async def upload(request: Request):
    if not auth.upload_key_ok(request.headers.get("x-upload-key")):
        return JSONResponse({"error": "forbidden"}, status_code=403, headers=NOSTORE)
    form = await request.form()
    raw: dict[str, bytes] = {}
    try:
        for name, required in FILES.items():
            f = form.get(name)
            if f is None or isinstance(f, str):
                if required:
                    raise ValueError(f"missing file field {name!r}")
                continue
            raw[name] = _decode(await f.read())
        info = validate(raw)
    except (ValueError, json.JSONDecodeError, OSError) as e:
        return JSONResponse({"error": f"rejected: {e}"}, status_code=400, headers=NOSTORE)
    now = dt.datetime.now(dt.timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    version = f"{now.strftime('%Y%m%dT%H%M%S%f')}_{info['asof']}"   # sortable and unique per upload
    gz = {k: gzip.compress(v, 6) for k, v in raw.items()}
    ptr = {"version": version, **info, "uploaded_at": stamp,
           "files": {k: {"bytes": len(v), "sha256": hashlib.sha256(v).hexdigest()} for k, v in raw.items()}}
    with CUR.lock:
        pruned = CUR._store().publish(version, gz, ptr)
        CUR.load_version(ptr, raw)
        CUR.checked = time.time()
    return JSONResponse({"ok": True, "version": version, **info, "pruned": pruned,
                         "files": ptr["files"]}, headers=NOSTORE)


@app.get("/admin/status")
def status(request: Request):
    if not auth.upload_key_ok(request.headers.get("x-upload-key")):
        return JSONResponse({"error": "forbidden"}, status_code=403, headers=NOSTORE)
    cur = CUR.get(force=True)
    return JSONResponse({"pointer": cur.pointer, "loaded_version": cur.version, "error": cur.error,
                         "versions": cur._store().versions(), "secrets_set": auth.configured()},
                        headers=NOSTORE)
