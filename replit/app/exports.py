"""CSV and Excel builders for the downloads page and ?format=csv / ?format=xlsx API answers."""
from __future__ import annotations

import csv
import io

from pe_core import Panel

LATEST_COLS = ["ticker", "sector", "date", "pe", "avg_1y", "vs_avg_1y", "avg_3y", "vs_avg_3y",
               "avg_5y", "vs_avg_5y", "high_1y", "high_1y_date", "low_1y", "low_1y_date",
               "high_5y", "high_5y_date", "low_5y", "low_5y_date", "pct_full", "z_full",
               "mean_full", "history_from", "price", "currency", "price_date"]
CONS_COLS = ["a", "b", "sec", "nq", "hit", "avgq", "cum", "ic", "devnow"]


def to_csv(header: list[str], rows: list[list]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    for r in rows:
        w.writerow(["" if v is None else v for v in r])
    return buf.getvalue().encode("utf-8")


def to_xlsx(sheets: list[tuple[str, list[str], list[list]]]) -> bytes:
    from openpyxl import Workbook
    wb = Workbook(write_only=True)
    for title, header, rows in sheets:
        ws = wb.create_sheet(title=title[:31])
        ws.append(header)
        for r in rows:
            ws.append(list(r))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------- tables ----------
def pe_panel(p: Panel) -> tuple[list[str], list[list]]:
    ts = p.tickers
    return ["date"] + ts, [[d] + [p.pe[t][i] for t in ts] for i, d in enumerate(p.dates)]


def names(p: Panel) -> tuple[list[str], list[list]]:
    return ["ticker", "sector", "calendarized_series"], [[t, p.sector_of.get(t), p.cal_of.get(t)] for t in p.tickers]


def latest(p: Panel, sector: str | None = None) -> tuple[list[str], list[list]]:
    rows = p.latest(sector)
    return LATEST_COLS, [[r.get(c) for c in LATEST_COLS] for r in rows]


def calendarized(p: Panel) -> tuple[list[str], list[list]]:
    keys = sorted(p.xpe)
    rows = []
    for i, d in enumerate(p.dates):
        vals = [p.xpe[k][i] for k in keys]
        if any(v is not None for v in vals):
            rows.append([d] + vals)
    return ["date"] + keys, rows


def prices(p: Panel) -> tuple[list[str], list[list]]:
    px = p.px.get("px") or {}
    ts = [t for t in p.tickers if t in px]
    return ["date"] + ts, [[d] + [px[t][i] for t in ts] for i, d in enumerate(p.dates)]


def spot(p: Panel) -> tuple[list[str], list[list]]:
    sp = p.px.get("spot") or {}
    return ["ticker", "price", "currency", "date"], [[t] + list(sp[t]) for t in p.tickers if t in sp]


def consistency(p: Panel) -> tuple[list[str], list[list]]:
    return CONS_COLS, [[r.get(c) for c in CONS_COLS] for r in p.q_pairs]


def consistency_quarters(p: Panel) -> tuple[list[str], list[list]]:
    cols = ["a", "b", "quarter", "decision_month", "deviation_pct", "long", "return_pct", "win"]
    rows = [[r["a"], r["b"], q.get("p"), q.get("dm"), q.get("dev"), q.get("long"), q.get("ret"), q.get("win")]
            for r in p.q_pairs for q in r.get("q", [])]
    return cols, rows


def series_table(series: list[dict]) -> tuple[list[str], list[list]]:
    if not series:
        return ["date"], []
    cols = list(series[0].keys())
    return cols, [[r.get(c) for c in cols] for r in series]


def readme(p: Panel) -> tuple[list[str], list[list]]:
    return ["item", "value"], [
        ["P/E as of", p.asof], ["Prices as of", p.px.get("asof")],
        ["Dates", f"{p.dates[0]} to {p.dates[-1]} ({p.n} weekday rows)"],
        ["Names", len(p.tickers)],
        ["P/E", "Bloomberg 1-year-forward (FY+1) P/E; blanks = no sourced value"],
        ["Calendarized", "FY+1 P/E calendarized to a December year-end, for non-December year-end names"],
        ["Price index", "S&P adjusted total-return close on one back-adjustment basis: use for returns, "
                        "not as a share price (see Spot)"],
        ["Licence", "Licensed Bloomberg / S&P Global data: do not redistribute"],
    ]


def workbook(p: Panel) -> bytes:
    return to_xlsx([
        ("Read me", *readme(p)),
        ("Latest", *latest(p)),
        ("FY+1 P-E", *pe_panel(p)),
        ("Names", *names(p)),
        ("Calendarized P-E", *calendarized(p)),
        ("Price index", *prices(p)),
        ("Spot", *spot(p)),
        ("Consistency", *consistency(p)),
        ("Consistency quarters", *consistency_quarters(p)),
    ])
