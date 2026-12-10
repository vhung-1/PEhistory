"""End-to-end tests against the repo's real data files, with a local folder standing in for Object Storage.

Run from the repo:  PEHISTORY_REPO=. python -m pytest replit/app/tests -q
On Replit (no repo data there) the tests that need the data files are skipped.
"""
import gzip
import io
import json
import os
import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
REPO = pathlib.Path(os.environ.get("PEHISTORY_REPO", HERE.parents[2]))
NEED = ["Relative_PE_Dashboard.html", "data.json", "daily_px.json", "xs_data.json", "q_pairs.json", "bt_results.json"]
HAVE = all((REPO / f).exists() for f in NEED)
pytestmark = pytest.mark.skipif(not HAVE, reason="repo data files not present")

PW, KEY, UP = "correct horse battery", "k" * 20 + "API1", "u" * 40


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    os.environ.update(PEHISTORY_LOCAL_STORE=str(tmp_path_factory.mktemp("store")), DASHBOARD_PASSWORD=PW,
                      API_KEYS=f"{KEY}, other-key-0123456789", UPLOAD_KEY=UP, SESSION_SECRET="s" * 32,
                      PEHISTORY_POINTER_TTL="0")
    import main
    from fastapi.testclient import TestClient
    c = TestClient(main.app, base_url="https://testserver")
    c.main = main
    return c


def files(gz=True):
    names = {"html": "Relative_PE_Dashboard.html", "data": "data.json", "daily_px": "daily_px.json",
             "xs_data": "xs_data.json", "q_pairs": "q_pairs.json", "bt_results": "bt_results.json"}
    out = {}
    for field, fn in names.items():
        b = (REPO / fn).read_bytes()
        if gz:
            b = gzip.compress(b)
        out[field] = (fn + (".gz" if gz else ""), io.BytesIO(b), "application/octet-stream")
    return out


def test_health_and_gates(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/data-api/meta").status_code == 401
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    assert client.post("/admin/upload").status_code == 403
    assert client.post("/admin/upload", headers={"X-Upload-Key": "wrong"}).status_code == 403


def test_no_data_yet(client):
    assert client.get("/data-api/meta", headers={"X-API-Key": KEY}).status_code == 503


def test_upload_rejects_bad(client):
    f = files()
    f["data"] = ("data.json", io.BytesIO(b'{"asof":"x"}'), "application/json")
    r = client.post("/admin/upload", headers={"X-Upload-Key": UP}, files=f)
    assert r.status_code == 400, r.text


def test_upload_and_serve(client):
    r = client.post("/admin/upload", headers={"X-Upload-Key": UP}, files=files())
    assert r.status_code == 200, r.text
    data = json.loads((REPO / "data.json").read_text())
    assert r.json()["asof"] == data["asof"]
    st = client.get("/admin/status", headers={"X-Upload-Key": UP}).json()
    assert st["loaded_version"] == r.json()["version"] and st["secrets_set"]["UPLOAD_KEY"]
    # second upload (uncompressed) also works and becomes current
    r2 = client.post("/admin/upload", headers={"X-Upload-Key": UP}, files=files(gz=False))
    assert r2.status_code == 200 and r2.json()["version"] != r.json()["version"]


def test_login_and_dashboard(client):
    r = client.post("/login", data={"password": "nope", "next": "/"}, follow_redirects=False)
    assert "e=1" in r.headers["location"]
    r = client.post("/login", data={"password": PW, "next": "/downloads"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/downloads"
    assert "pe_session" in r.cookies or "pe_session" in client.cookies
    page = client.get("/")
    assert page.status_code == 200 and b'id="pe-host-bar"' in page.content
    html = (REPO / "Relative_PE_Dashboard.html").read_bytes()
    assert len(page.content) == len(html) + len(client.main.BAR.encode())
    assert client.get("/downloads").status_code == 200
    assert client.get("/data-api/meta").status_code == 200        # session works for the API too
    client.get("/logout")
    client.cookies.clear()
    assert client.get("/data-api/meta").status_code == 401


def test_open_redirect_blocked(client):
    r = client.post("/login", data={"password": PW, "next": "//evil.example"}, follow_redirects=False)
    assert r.headers["location"] == "/"
    client.cookies.clear()


def H():
    return {"X-API-Key": KEY}


def test_meta_latest(client):
    data = json.loads((REPO / "data.json").read_text())
    m = client.get("/data-api/meta", headers=H()).json()
    assert m["asof"] == data["asof"] and m["rows"] == len(data["dates"]) and m["tickers"] == len(data["pe"])
    lat = client.get("/data-api/latest", headers=H()).json()["data"]
    assert len(lat) == len(data["pe"])
    cme = next(r for r in lat if r["ticker"] == "CME US")
    v = [x for x in data["pe"]["CME US"] if x is not None]
    assert cme["pe"] == v[-1]
    assert abs(cme["mean_full"] - sum(v) / len(v)) < 1e-9
    csv = client.get("/data-api/latest?format=csv&sector=Exchanges", headers=H())
    assert csv.headers["content-type"].startswith("text/csv") and csv.text.count("\n") == 1 + len(data["sectors"]["Exchanges"])


def js_cut(last, m):
    import datetime as dt
    d = dt.date.fromisoformat(last)
    y, mo = d.year, d.month - m
    while mo < 1:
        mo += 12; y -= 1
    return (dt.date(y, mo, 1) + dt.timedelta(days=d.day - 1)).isoformat()


def test_pair_matches_dashboard_math(client):
    data = json.loads((REPO / "data.json").read_text())
    D, A, B = data["dates"], data["pe"]["LPLA US"], data["pe"]["RJF US"]
    idx = [i for i in range(len(D)) if A[i] is not None and B[i] is not None]
    cut = js_cut(D[idx[-1]], 36)
    v = [A[i] / B[i] - 1 for i in idx if D[i] >= cut]
    r = client.get("/data-api/pair", params={"a": "LPLA US", "b": "RJF US", "window": "3y"}, headers=H()).json()
    s = r["stats"]
    mean = sum(v) / len(v)
    sd = (sum((x - mean) ** 2 for x in v) / (len(v) - 1)) ** 0.5
    assert s["n"] == len(v) and abs(s["mean"] - mean) < 1e-12 and abs(s["sd"] - sd) < 1e-12
    assert abs(s["percentile"] - sum(x < v[-1] for x in v) / len(v) * 100) < 1e-9


def test_sector_leg_excludes_other_name(client):
    data = json.loads((REPO / "data.json").read_text())
    r = client.get("/data-api/pair", params={"a": "CME US", "b": "avg:Exchanges", "window": "max"}, headers=H()).json()
    i = len(data["dates"]) - 1
    names = [t for t in data["sectors"]["Exchanges"] if t != "CME US" and data["pe"][t][i] is not None]
    avg = sum(data["pe"][t][i] for t in names) / len(names)
    last = r["series"][-1]
    assert last["date"] == data["dates"][i] and abs(last["b"] - avg) < 1e-12
    sec = client.get("/data-api/sector", params={"name": "exchanges", "stat": "median", "exclude": "CME US"}, headers=H()).json()
    assert "CME US" not in sec["members"]


def test_calendarized_and_prices(client):
    r = client.get("/data-api/calendarized", params={"ticker": "V US"}, headers=H())
    assert r.status_code == 200 and "calendarized" in r.json()["label"]
    assert client.get("/data-api/calendarized", params={"ticker": "CME US"}, headers=H()).status_code == 400
    p = client.get("/data-api/prices", params={"ticker": "CME", "window": "1y"}, headers=H()).json()
    assert p["ticker"] == "CME US" and p["spot"][1] == "USD" and p["series"]


def test_errors(client):
    assert client.get("/data-api/pe", params={"ticker": "NOPE"}, headers=H()).status_code == 400
    assert client.get("/data-api/pe", params={"ticker": "CME US", "window": "7q"}, headers=H()).status_code == 400
    assert client.get("/data-api/pair", params={"a": "CME US", "b": "CME US"}, headers=H()).status_code == 400


def test_downloads(client):
    for n in ["latest.csv", "pe_panel.csv", "names.csv", "calendarized.csv", "prices.csv", "spot.csv",
              "consistency.csv", "consistency_quarters.csv", "backtest.json", "data.json", "latest.xlsx"]:
        r = client.get("/downloads/" + n, headers=H())
        assert r.status_code == 200, n
        assert "attachment" in r.headers["content-disposition"]
    wb = client.get("/downloads/workbook.xlsx", headers=H())
    from openpyxl import load_workbook
    book = load_workbook(io.BytesIO(wb.content), read_only=True)
    assert "FY+1 P-E" in book.sheetnames and "Latest" in book.sheetnames
    panel = client.get("/downloads/pe_panel.csv", headers=H()).text.splitlines()
    data = json.loads((REPO / "data.json").read_text())
    assert len(panel) == 1 + len(data["dates"])
    assert client.get("/downloads/nope.csv", headers=H()).status_code == 404


def test_fresh_instance_loads_from_storage(client):
    """A second Autoscale instance has nothing in memory: it must rebuild from the stored version."""
    cur = client.main.Current()
    cur.get(force=True)
    assert cur.error is None and cur.panel is not None
    assert cur.version == client.main.CUR.version
    assert cur.html == (REPO / "Relative_PE_Dashboard.html").read_bytes()


def test_prune_keeps_latest(client, monkeypatch):
    import store
    monkeypatch.setattr(store, "KEEP", 1)
    st = client.main.CUR._store()
    dropped = st.prune(keep_also=client.main.CUR.version)
    assert st.versions() == [client.main.CUR.version] and len(dropped) >= 1
