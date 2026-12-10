#!/usr/bin/env python3
"""Upload the built dashboard and its data files to the Replit app (refresh step, after the gate).

    python replit/upload.py                 # upload; URL from REPLIT_APP_URL
    python replit/upload.py --status        # show what the app is serving
    python replit/upload.py --url https://<app>.replit.app

The upload key: REPLIT_UPLOAD_KEY if set. Otherwise a placeholder is sent, for the case where this
environment's network proxy injects the real X-Upload-Key for the app's host (a saved credential), so
the key never sits in the shell or in this repo. Standard library only.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import pathlib
import sys
import urllib.error
import urllib.request
import uuid

ROOT = pathlib.Path(__file__).resolve().parents[1]
FILES = {"html": "Relative_PE_Dashboard.html", "data": "data.json", "daily_px": "daily_px.json",
         "xs_data": "xs_data.json", "q_pairs": "q_pairs.json", "bt_results": "bt_results.json"}
PLACEHOLDER = "injected-by-proxy-" + "x" * 24


def key() -> str:
    return os.environ.get("REPLIT_UPLOAD_KEY") or PLACEHOLDER


def call(req: urllib.request.Request, timeout: int = 180) -> tuple[int, dict | str]:
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode()
            code = r.status
    except urllib.error.HTTPError as e:
        body, code = e.read().decode(errors="replace"), e.code
    try:
        return code, json.loads(body)
    except json.JSONDecodeError:
        return code, body[:500]


def upload(url: str) -> int:
    data = json.loads((ROOT / "data.json").read_text())
    html = (ROOT / "Relative_PE_Dashboard.html").read_bytes()
    if f'"asof":"{data["asof"]}"'.encode() not in html:
        print("refusing: Relative_PE_Dashboard.html does not embed data.json's asof; run build.py first")
        return 2
    boundary = uuid.uuid4().hex
    parts = []
    for field, fn in FILES.items():
        gz = gzip.compress((ROOT / fn).read_bytes(), 9)
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="{fn}.gz"\r\n'
                     f"Content-Type: application/gzip\r\n\r\n".encode() + gz + b"\r\n")
    body = b"".join(parts) + f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(url.rstrip("/") + "/admin/upload", data=body, method="POST", headers={
        "Content-Type": f"multipart/form-data; boundary={boundary}", "X-Upload-Key": key(),
        "User-Agent": "pehistory-refresh"})
    print(f"uploading asof {data['asof']} ({len(body) / 1e6:.2f} MB compressed) to {url}")
    code, res = call(req)
    print(code, json.dumps(res, indent=1) if isinstance(res, dict) else res)
    ok = code == 200 and isinstance(res, dict) and res.get("asof") == data["asof"]
    print("OK" if ok else "UPLOAD FAILED")
    return 0 if ok else 1


def status(url: str) -> int:
    req = urllib.request.Request(url.rstrip("/") + "/admin/status",
                                 headers={"X-Upload-Key": key(), "User-Agent": "pehistory-refresh"})
    code, res = call(req, 60)
    print(code, json.dumps(res, indent=1) if isinstance(res, dict) else res)
    return 0 if code == 200 else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=os.environ.get("REPLIT_APP_URL"))
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args()
    if not a.url:
        sys.exit("set REPLIT_APP_URL or pass --url")
    sys.exit(status(a.url) if a.status else upload(a.url))
