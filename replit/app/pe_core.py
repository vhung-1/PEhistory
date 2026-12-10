"""P/E panel logic for the Replit app: legs, windows and statistics.

Everything here mirrors the dashboard (template.html), so an API answer matches what the
corresponding tab shows:
  - pair series = A / B - 1 (premium of A over B), on dates where both legs have a value
    (pairSeriesG)
  - a sub-sector leg is the equal-weighted average or median of that sub-sector's names on
    each date, leaving out the other leg's ticker (legSeries)
  - preset windows count calendar months back from the series' last date, with JavaScript
    Date.setMonth overflow semantics (sliceMonths); custom windows are inclusive ISO dates
  - stat(): mean, sample standard deviation (n-1), current, min, max, percentile = share of
    values strictly below the current one, z = (current - mean) / sd
  - nameStats()/npHiLo(): 1Y/3Y/5Y averages, highs and lows from the name's latest observation

No I/O here: the app hands in the parsed JSON files.
"""
from __future__ import annotations

import calendar
import datetime as _dt
import math
from typing import Iterable

WINDOWS = {"1y": 12, "3y": 36, "5y": 60, "max": 0}


class LegError(ValueError):
    """A leg, sub-sector, ticker or window the panel does not know."""


def _d(s: str) -> _dt.date:
    return _dt.date.fromisoformat(s)


def js_month_back(day: str, months: int) -> str:
    """JavaScript `d.setMonth(d.getMonth() - months)`: keep the day number and let it overflow
    into the next month when the target month is shorter (31 Mar - 1 month -> 3 Mar)."""
    d = _d(day)
    y, m = d.year, d.month - months
    while m < 1:
        m += 12
        y -= 1
    first = _dt.date(y, m, 1)
    return (first + _dt.timedelta(days=d.day - 1)).isoformat()


def median(vals: list[float]) -> float | None:
    a = sorted(v for v in vals if v is not None)
    n = len(a)
    if not n:
        return None
    return a[(n - 1) // 2] if n % 2 else (a[n // 2 - 1] + a[n // 2]) / 2


def stat(vals: list[float]) -> dict | None:
    """The dashboard's stat(): sample sd, percentile of the last value (share strictly below)."""
    n = len(vals)
    if not n:
        return None
    mean = sum(vals) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in vals) / (n - 1 if n > 1 else 1))
    cur = vals[-1]
    below = sum(1 for x in vals if x < cur)
    return {
        "current": cur, "mean": mean, "sd": sd, "n": n,
        "min": min(vals), "max": max(vals),
        "percentile": below / n * 100, "z": (cur - mean) / sd if sd else 0.0,
    }


class Panel:
    def __init__(self, data: dict, xs: dict | None = None, px: dict | None = None,
                 q_pairs: list | None = None, bt: dict | None = None):
        self.asof: str = data["asof"]
        self.dates: list[str] = data["dates"]
        self.n = len(self.dates)
        self.pos = {d: i for i, d in enumerate(self.dates)}
        self.pe: dict[str, list] = data["pe"]
        self.sectors: dict[str, list[str]] = data["sectors"]
        self.sector_of: dict[str, str] = data["sector_of"]
        self.tickers = [t for s in self.sectors.values() for t in s if t in self.pe]
        self.px = px or {}
        self.q_pairs = q_pairs or []
        self.bt = bt or {}
        # reference series (calendarized P/E), aligned to the panel dates like XPE in the page
        self.xs_meta: dict[str, dict] = {}
        self.xpe: dict[str, list] = {}
        for key, s in ((xs or {}).get("series") or {}).items():
            row = [None] * self.n
            for d, v in zip(s["dates"], s["pe"]):
                i = self.pos.get(d)
                if i is not None:
                    row[i] = v
            self.xpe[key] = row
            self.xs_meta[key] = {k: s.get(k) for k in ("base", "label", "short", "kind", "desc", "note")}
            self.xs_meta[key].update(first=s["dates"][0] if s["dates"] else None,
                                     last=s["dates"][-1] if s["dates"] else None)
        self.cal_of = {m["base"]: k for k, m in self.xs_meta.items() if m.get("base")}

    # ---------------- legs ----------------
    def parse_leg(self, leg: str) -> tuple[str, str | None, str | None]:
        """-> (kind, sector_or_ticker, stat). kind 'agg' (sector, 'avg'|'med') or 'name' (ticker)."""
        leg = (leg or "").strip()
        for pre, st in (("avg:", "avg"), ("med:", "med"), ("~avg~", "avg"), ("~med~", "med")):
            if leg.lower().startswith(pre):
                sec = leg[len(pre):].strip()
                match = next((s for s in self.sectors if s.lower() == sec.lower()), None)
                if not match:
                    raise LegError(f"unknown sub-sector {sec!r}; use one of {list(self.sectors)}")
                return "agg", match, st
        t = self.resolve_ticker(leg)
        return "name", t, None

    def resolve_ticker(self, t: str) -> str:
        t = (t or "").strip()
        if t in self.pe:
            return t
        up = t.upper()
        for k in self.pe:
            if k.upper() == up:
                return k
        # allow a bare US root ("CME" -> "CME US") when it is unambiguous
        hits = [k for k in self.pe if k.split(" ")[0].upper() == up]
        if len(hits) == 1:
            return hits[0]
        raise LegError(f"unknown ticker {t!r}" + (f"; did you mean one of {hits}?" if hits else ""))

    def sector_series(self, sector: str, how: str, exclude: str | None = None) -> list:
        names = [t for t in self.sectors[sector] if t in self.pe and t != exclude]
        out = [None] * self.n
        for i in range(self.n):
            vv = [self.pe[t][i] for t in names if self.pe[t][i] is not None]
            if not vv:
                continue
            out[i] = median(vv) if how == "med" else sum(vv) / len(vv)
        return out

    def leg_series(self, leg: str, other: str | None, basis: str | None = None) -> tuple[list, str, str | None]:
        """-> (series, label, ticker or None). `other` is the other leg's raw string: a ticker on
        the other side is left out of this side's sub-sector aggregate."""
        kind, x, how = self.parse_leg(leg)
        if kind == "agg":
            excl = None
            if other:
                ok, ox, _ = self.parse_leg(other)
                if ok == "name":
                    excl = ox
            return self.sector_series(x, how, excl), f"{x} {'median' if how == 'med' else 'avg'}", None
        if basis and basis.lower() in ("cal", "calendarized"):
            key = self.cal_of.get(x)
            if not key:
                raise LegError(f"{x} has no calendarized series (only {sorted(self.cal_of)})")
            return self.xpe[key], self.xs_meta[key]["label"] or key, x
        return self.pe[x], x, x

    # ---------------- windows ----------------
    def window(self, idx: list[int], window: str | int | None = None,
               start: str | None = None, end: str | None = None) -> list[int]:
        """Positions of `idx` (panel indices, ascending) inside the window."""
        if start or end:
            lo, hi = start or self.dates[0], end or self.dates[-1]
            if lo > hi:
                lo, hi = hi, lo
            return [k for k, i in enumerate(idx) if lo <= self.dates[i] <= hi]
        m = window
        if isinstance(m, str):
            key = m.strip().lower()
            if key in WINDOWS:
                m = WINDOWS[key]
            elif key.endswith("m") and key[:-1].isdigit():
                m = int(key[:-1])
            elif key.endswith("y") and key[:-1].isdigit():
                m = 12 * int(key[:-1])
            else:
                raise LegError(f"unknown window {window!r}; use 1y, 3y, 5y, max, <n>m or start/end dates")
        if not m or not idx:
            return list(range(len(idx)))
        cut = js_month_back(self.dates[idx[-1]], int(m))
        return [k for k, i in enumerate(idx) if self.dates[i] >= cut]

    # ---------------- series ----------------
    def obs(self, series: list) -> tuple[list[int], list[float]]:
        idx = [i for i, v in enumerate(series) if v is not None]
        return idx, [series[i] for i in idx]

    def pair(self, a: str, b: str, window="3y", start=None, end=None, a_basis=None, b_basis=None) -> dict:
        A, la, ta = self.leg_series(a, b, a_basis)
        B, lb, tb = self.leg_series(b, a, b_basis)
        if ta and tb and ta == tb:
            raise LegError("both legs are the same name")
        idx = [i for i in range(self.n) if A[i] is not None and B[i] is not None]
        prem = [A[i] / B[i] - 1 for i in idx]
        keep = self.window(idx, window, start, end)
        idx = [idx[k] for k in keep]
        prem = [prem[k] for k in keep]
        s = stat(prem)
        return {
            "a": la, "b": lb,
            "window": {"preset": None if (start or end) else (window or "max"),
                       "from": self.dates[idx[0]] if idx else None,
                       "to": self.dates[idx[-1]] if idx else None},
            "definition": "premium = P/E(A) / P/E(B) - 1; stats over the window; sample sd; "
                          "percentile = share of window values below the latest",
            "stats": s,
            "series": [{"date": self.dates[i], "a": A[i], "b": B[i], "premium": p}
                       for i, p in zip(idx, prem)],
        }

    def name_history(self, t: str, window="max", start=None, end=None, basis=None) -> dict:
        series, label, t = self.leg_series(t, None, basis)
        idx, vals = self.obs(series)
        keep = self.window(idx, window, start, end)
        idx = [idx[k] for k in keep]
        vals = [vals[k] for k in keep]
        return {"ticker": t, "label": label, "sector": self.sector_of.get(t),
                "stats": stat(vals),
                "series": [{"date": self.dates[i], "pe": v} for i, v in zip(idx, vals)]}

    def hilo(self, series: list) -> dict:
        """npHiLo(): 1Y/3Y/5Y high (latest date of the max), average, low, from the last observation."""
        idx, vals = self.obs(series)
        out = {}
        if not idx:
            return out
        last = self.dates[idx[-1]]
        for m in (12, 36, 60):
            keep = self.window(idx, m)
            v = [vals[k] for k in keep]
            ii = [idx[k] for k in keep]
            hi = lo = 0
            for k in range(len(v)):
                if v[k] >= v[hi]:
                    hi = k
                if v[k] <= v[lo]:
                    lo = k
            cut = js_month_back(last, m)
            out[f"{m // 12}y"] = {
                "high": v[hi], "high_date": self.dates[ii[hi]],
                "avg": sum(v) / len(v),
                "low": v[lo], "low_date": self.dates[ii[lo]],
                "from": self.dates[ii[0]],
                "short_history": (_d(self.dates[ii[0]]) - _d(cut)).days > 7,
            }
        return out

    def name_snapshot(self, t: str) -> dict | None:
        """nameStats() + npHiLo() for one name: latest P/E against its own history."""
        idx, vals = self.obs(self.pe[t])
        if not idx:
            return None
        s = stat(vals)
        hl = self.hilo(self.pe[t])
        cur = vals[-1]
        row = {"ticker": t, "sector": self.sector_of.get(t), "date": self.dates[idx[-1]], "pe": cur,
               "pct_full": s["percentile"], "z_full": s["z"], "mean_full": s["mean"],
               "history_from": self.dates[idx[0]]}
        for k in ("1y", "3y", "5y"):
            h = hl.get(k, {})
            avg = h.get("avg")
            row[f"avg_{k}"] = avg
            row[f"vs_avg_{k}"] = (cur / avg - 1) if avg and avg > 0 and cur > 0 else None
            row[f"high_{k}"] = h.get("high")
            row[f"high_{k}_date"] = h.get("high_date")
            row[f"low_{k}"] = h.get("low")
            row[f"low_{k}_date"] = h.get("low_date")
        spot = (self.px.get("spot") or {}).get(t)
        if spot:
            row.update(price=spot[0], currency=spot[1], price_date=spot[2])
        return row

    def latest(self, sector: str | None = None) -> list[dict]:
        names = self.tickers
        if sector:
            sec = next((s for s in self.sectors if s.lower() == sector.lower()), None)
            if not sec:
                raise LegError(f"unknown sub-sector {sector!r}")
            names = [t for t in self.sectors[sec] if t in self.pe]
        return [r for r in (self.name_snapshot(t) for t in names) if r]

    def sector(self, name: str, how: str = "avg", exclude: str | None = None,
               window="max", start=None, end=None) -> dict:
        sec = next((s for s in self.sectors if s.lower() == (name or "").lower()), None)
        if not sec:
            raise LegError(f"unknown sub-sector {name!r}; use one of {list(self.sectors)}")
        how = "med" if (how or "").lower().startswith("med") else "avg"
        excl = self.resolve_ticker(exclude) if exclude else None
        series = self.sector_series(sec, how, excl)
        idx, vals = self.obs(series)
        keep = self.window(idx, window, start, end)
        idx = [idx[k] for k in keep]
        vals = [vals[k] for k in keep]
        return {"sector": sec, "stat": "median" if how == "med" else "average",
                "members": [t for t in self.sectors[sec] if t in self.pe and t != excl],
                "excluded": excl, "stats": stat(vals),
                "series": [{"date": self.dates[i], "pe": v} for i, v in zip(idx, vals)]}

    def prices(self, t: str, window="max", start=None, end=None) -> dict:
        t = self.resolve_ticker(t)
        series = (self.px.get("px") or {}).get(t) or [None] * self.n
        idx, vals = self.obs(series)
        keep = self.window(idx, window, start, end)
        idx = [idx[k] for k in keep]
        vals = [vals[k] for k in keep]
        return {"ticker": t, "asof": self.px.get("asof"),
                "note": "Adjusted total-return price index on a single back-adjustment basis. Use it for "
                        "returns between dates; its level is not the share price (see spot).",
                "spot": (self.px.get("spot") or {}).get(t),
                "series": [{"date": self.dates[i], "px": v} for i, v in zip(idx, vals)]}

    def meta(self) -> dict:
        return {"asof": self.asof, "prices_asof": self.px.get("asof"),
                "first_date": self.dates[0], "last_date": self.dates[-1], "rows": self.n,
                "tickers": len(self.tickers), "sectors": self.sectors,
                "calendarized": sorted(self.cal_of), "excluded": []}


def pick(rows: Iterable[dict], cols: list[str]) -> list[list]:
    return [[r.get(c) for c in cols] for r in rows]
