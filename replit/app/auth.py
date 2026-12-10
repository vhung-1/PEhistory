"""Password sessions, API keys, the upload key and a small login rate limit.

Secrets (Replit Secrets tool; never logged):
  DASHBOARD_PASSWORD  one shared password for the dashboard, downloads and browser API calls
  API_KEYS            comma-separated keys for X-API-Key; delete one and Republish to revoke it
  UPLOAD_KEY          >= 32 characters; only for POST /admin/upload and GET /admin/status
  SESSION_SECRET      signs the session cookie

The session cookie is stateless (HMAC-signed expiry), so it works across Autoscale instances.
It also binds a hash of the current password: changing DASHBOARD_PASSWORD logs everyone out.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import threading
import time

COOKIE = "pe_session"
SESSION_DAYS = int(os.environ.get("SESSION_DAYS", "30"))
MAX_FAILS = 10          # failed logins per client IP ...
FAIL_WINDOW = 15 * 60   # ... per 15 minutes


def _env(name: str) -> str:
    return os.environ.get(name, "") or ""


def _eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def configured() -> dict:
    """Which secrets are set (booleans only), for /admin/status and startup checks."""
    return {
        "DASHBOARD_PASSWORD": bool(_env("DASHBOARD_PASSWORD")),
        "API_KEYS": bool(api_keys()),
        "UPLOAD_KEY": len(_env("UPLOAD_KEY")) >= 32,
        "SESSION_SECRET": len(_env("SESSION_SECRET")) >= 16,
    }


def _pw_tag() -> str:
    return hashlib.sha256(("pw:" + _env("DASHBOARD_PASSWORD")).encode()).hexdigest()[:16]


def _sign(msg: str) -> str:
    key = _env("SESSION_SECRET").encode()
    return base64.urlsafe_b64encode(hmac.new(key, msg.encode(), hashlib.sha256).digest()).decode().rstrip("=")


def check_password(pw: str) -> bool:
    want = _env("DASHBOARD_PASSWORD")
    return bool(want) and bool(pw) and _eq(pw, want)


def new_session() -> str:
    exp = str(int(time.time()) + SESSION_DAYS * 86400)
    msg = f"{exp}.{_pw_tag()}"
    return f"{msg}.{_sign(msg)}"


def session_ok(token: str | None) -> bool:
    if not token or len(_env("SESSION_SECRET")) < 16 or not _env("DASHBOARD_PASSWORD"):
        return False
    parts = token.split(".")
    if len(parts) != 3:
        return False
    exp, tag, sig = parts
    if not exp.isdigit() or int(exp) < time.time():
        return False
    if not _eq(tag, _pw_tag()):
        return False
    return _eq(sig, _sign(f"{exp}.{tag}"))


def api_keys() -> list[str]:
    return [k.strip() for k in _env("API_KEYS").split(",") if len(k.strip()) >= 16]


def api_key_ok(key: str | None) -> bool:
    if not key:
        return False
    ok = False
    for k in api_keys():          # no early exit: compare against every key
        ok |= _eq(key, k)
    return ok


def upload_key_ok(key: str | None) -> bool:
    want = _env("UPLOAD_KEY")
    return len(want) >= 32 and bool(key) and _eq(key, want)


class LoginLimiter:
    def __init__(self):
        self.fails: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def blocked(self, ip: str) -> bool:
        now = time.time()
        with self.lock:
            f = [t for t in self.fails.get(ip, []) if now - t < FAIL_WINDOW]
            self.fails[ip] = f
            return len(f) >= MAX_FAILS

    def fail(self, ip: str) -> None:
        with self.lock:
            self.fails.setdefault(ip, []).append(time.time())

    def clear(self, ip: str) -> None:
        with self.lock:
            self.fails.pop(ip, None)


def client_ip(request) -> str:
    """Rightmost X-Forwarded-For entry is the one Replit's proxy appended; earlier ones can be forged."""
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        return xff.split(",")[-1].strip()
    return request.client.host if request.client else "?"
