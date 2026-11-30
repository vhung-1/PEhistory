"""
rerate_email.py — weekly re-rating / de-rating monitor email (Mondays).

For every name in the coverage panel (data.json, FY+1 P/E) it reports:
  1. the biggest re-ratings and de-ratings over the past week and the past month, each split
     into its share-price part and its FY+1 EPS-estimate part (P/E move = price move - EPS move,
     in log terms), so a multiple that fell because estimates rose is not read as a de-rating
     on price;
  2. acceleration and deceleration in the multiple's move: last week's change set against the
     pace of the three weeks before it, both scaled by the name's OWN typical weekly move.

Definitions (all moves are log changes, shown in %):
  * week  = asof vs the last panel date on or before asof - 7 calendar days;
    month = asof vs the last panel date on or before asof - 1 calendar month.
  * weekly sigma = robust (1.4826 x median absolute deviation) stdev of the name's
    non-overlapping calendar-week P/E changes over the 52 weeks before the last week. Robust,
    so one annual FY+1 roll step (CLAUDE.md §9b) does not inflate it.
  * Name-level momentum uses the name's P/E move MINUS the median name's move each week, so a
    market-wide week is not read as dozens of separate accelerations; the market (median name)
    and each sub-sector median get the same test on their own moves.
  * w0 = last week's change; pace = (change over weeks 2-4) / 3, the average weekly move before.
  * Accelerating: |w0| >= 1.5 sigma and either same sign as pace with |w0| >= 2 x |pace|, or
    pace was flat (|pace| < 0.5 sigma) - a new move.
  * Reversing: |w0| >= 1.5 sigma, opposite sign to a meaningful pace (|pace| >= 0.5 sigma).
  * Decelerating: a strong prior trend (|pace| >= 1 sigma) that stalled: |w0| <= 0.5 x |pace|.
  * EPS step: a single day inside the window on which the P/E moved >5% more than the share
    price explains - usually the annual FY+1 roll or a results-day estimate reset, not a
    re-rating. Flagged so it can be read for what it is.

Prices are the dashboard's own S&P adjusted (total-return) closes from daily_px.json; only
their returns are used, so the splice basis does not matter. A name with no price on either end
shows the P/E move only.

Usage:  python rerate_email.py           # build /tmp/rerate_email.html only
        python rerate_email.py --send    # build and send via Brevo (same sender as pair_email)
Env:    BREVO_API_KEY (required to send), PE_SRC, PX_SRC, PE_RECIPIENT, PE_SENDER, PE_SENDER_NAME
"""
import json, os, sys, math, datetime, statistics, urllib.request
from pair_email import CTX, send_brevo, INK, MUTED, FAINT, LINE, GREEN, RED, SERIES, DASH_URL

SRC    = os.environ.get('PE_SRC', 'data.json')
PX_SRC = os.environ.get('PX_SRC', 'daily_px.json')
TOPN   = 10
STEP   = 5.0      # % unexplained one-day move that marks an EPS step

def load(src):
    if src.startswith('http'):
        return json.loads(urllib.request.urlopen(src, timeout=60, context=CTX).read())
    return json.load(open(src))

D = lambda s: datetime.date.fromisoformat(s)

def back_months(d, m):
    y, mo = d.year, d.month - m
    while mo < 1: mo += 12; y -= 1
    last = (datetime.date(y + (mo == 12), mo % 12 + 1, 1) - datetime.timedelta(days=1)).day
    return datetime.date(y, mo, min(d.day, last))

def idx_on_or_before(dates, day):
    """Index of the last panel date <= day."""
    lo, hi = 0, len(dates) - 1
    if D(dates[0]) > day: return None
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if D(dates[mid]) <= day: lo = mid
        else: hi = mid - 1
    return lo

def lv(arr, i):
    """Last non-null value at or before index i (P/E can carry an isolated null, e.g. DROP)."""
    while i >= 0 and arr[i] is None: i -= 1
    return (arr[i], i) if i >= 0 else (None, None)

def lchg(a, b):
    return 100 * math.log(b / a) if a and b and a > 0 and b > 0 else None

def analyse(d, px):
    dates, pe = d['dates'], d['pe']
    n = len(dates) - 1
    asof = D(dates[n])
    iw = idx_on_or_before(dates, asof - datetime.timedelta(days=7))
    im = idx_on_or_before(dates, back_months(asof, 1))
    i4 = idx_on_or_before(dates, asof - datetime.timedelta(days=28))
    # Calendar-week anchors: anchors[0] = asof, anchors[k] = last date <= asof - 7k days.
    anchors = [idx_on_or_before(dates, asof - datetime.timedelta(days=7 * k)) for k in range(0, 54)]
    rows = []
    for t, s in pe.items():
        cur, ic = lv(s, n)
        if cur is None or ic < n - 5: continue          # stale series (e.g. carried) - skip
        p = px.get(t) or []
        def pmove(i0, i1):
            a = p[i0] if i0 is not None and i0 < len(p) else None
            b = p[i1] if i1 < len(p) else None
            return lchg(a, b)
        def window(i0):
            v0, j0 = lv(s, i0)
            if v0 is None: return None
            pe_m = lchg(v0, cur); pr_m = pmove(i0, n)
            eps_m = (pr_m - pe_m) if (pe_m is not None and pr_m is not None) else None
            # largest one-day unexplained move inside the window
            step = None
            for k in range(i0 + 1, n + 1):
                a, b = s[k - 1], s[k]
                if a is None or b is None: continue
                pm = pmove(k - 1, k)
                if pm is None: continue
                g = lchg(a, b) - pm
                if abs(g) >= STEP and (step is None or abs(g) > abs(step[1])):
                    step = (dates[k], g)
            return dict(pe=pe_m, px=pr_m, eps=eps_m, step=step, start=v0)
        wk, mo = window(iw), window(im)
        if wk is None or mo is None: continue
        # weekly P/E changes, week k = anchors[k+1] -> anchors[k]  (k = 0 is the last week)
        weekly = []
        for k in range(len(anchors) - 1):
            a0, a1 = anchors[k + 1], anchors[k]
            x = s[a0] if a0 is not None else None; y = s[a1] if a1 is not None else None
            weekly.append(lchg(x, y) if x and y else None)
        v4, _ = lv(s, i4); vw, _ = lv(s, iw)
        rows.append(dict(t=t, sec=d['sector_of'].get(t, ''), cur=cur, wk=wk, mo=mo,
                         weekly=weekly, p3=lchg(v4, vw) if v4 and vw else None))
    # Market (median name) and sub-sector median moves.
    nw = len(anchors) - 1
    def medser(rs):
        out = []
        for k in range(nw):
            v = [r['weekly'][k] for r in rs if r['weekly'][k] is not None]
            out.append(statistics.median(v) if v else None)
        p3 = statistics.median(r['p3'] for r in rs if r['p3'] is not None)
        return out, p3
    mkt, mkt_p3 = medser(rows)
    secmed, secmom = {}, {}
    for sec in set(r['sec'] for r in rows):
        rs = [r for r in rows if r['sec'] == sec]
        secmed[sec] = dict(wk=statistics.median(r['wk']['pe'] for r in rs),
                           mo=statistics.median(r['mo']['pe'] for r in rs), n=len(rs))
        ser, p3 = medser(rs)
        secmom[sec] = momentum(ser, p3)
    market = momentum(mkt, mkt_p3)
    # Name-level momentum on the move relative to the median name, so a market-wide week
    # (every multiple up together) is not read as forty separate accelerations.
    for r in rows:
        ex = [(w - m) if (w is not None and m is not None) else None for w, m in zip(r['weekly'], mkt)]
        p3x = (r['p3'] - mkt_p3) if r['p3'] is not None else None
        r['mom'] = momentum(ex, p3x)
        r['wk_x'] = ex[0]
    return dict(asof=dates[n], wk_from=dates[iw], mo_from=dates[im], w4_from=dates[i4],
                rows=rows, secmed=secmed, secmom=secmom, market=market)

def momentum(weekly, p3):
    """Last week vs the pace of the 3 weeks before, scaled by a robust sigma of the weekly
    changes over the 52 weeks before the last one."""
    hist = [w for w in weekly[1:53] if w is not None]
    sig = None
    if len(hist) >= 26:
        med = statistics.median(hist)
        sig = 1.4826 * statistics.median([abs(w - med) for w in hist])
    w0 = weekly[0]
    pace = p3 / 3 if p3 is not None else None
    return dict(w0=w0, pace=pace, sig=sig)

def classify(m):
    s, w0, p = m['sig'], m['w0'], m['pace']
    if not s or s <= 0 or p is None or w0 is None: return None
    z0, zp = w0 / s, p / s
    if abs(z0) >= 1.5 and (abs(zp) < 0.5 or (w0 * p > 0 and abs(w0) >= 2 * abs(p))):
        return ('accel', z0, zp)
    if abs(z0) >= 1.5 and w0 * p < 0 and abs(zp) >= 0.5:
        return ('reverse', z0, zp)
    if abs(zp) >= 1.0 and abs(w0) <= 0.5 * abs(p):
        return ('decel', z0, zp)
    return None

LABEL = {'accel': 'accelerating', 'reverse': 'reversing', 'decel': 'stalling'}

# ------------------------------------------------------------------ HTML
def pct(x, dp=1):
    if x is None: return '<span style="color:%s">–</span>' % MUTED
    c = RED if x > 0.05 else GREEN if x < -0.05 else INK
    return '<span style="color:%s">%s%.*f%%</span>' % (c, '+' if x >= 0 else '−', dp, abs(x))

def plain(x, dp=1):
    if x is None: return '–'
    return '%s%.*f%%' % ('+' if x >= 0 else '−', dp, abs(x))

TH = ('style="text-align:right;font-weight:600;color:%s;font-size:10.5px;padding:4px 6px;'
      'border-bottom:1px solid %s;white-space:nowrap"' % (MUTED, LINE))
THL = TH.replace('text-align:right', 'text-align:left')
TD = 'style="text-align:right;padding:4px 6px;border-bottom:1px solid %s;white-space:nowrap"' % FAINT
TDL = TD.replace('text-align:right', 'text-align:left')

def sym(t): return t.rsplit(' ', 1)[0]

def note(w):
    if w['step']:
        dd, g = w['step']
        return '<span style="color:%s">EPS step %s %s</span>' % (
            MUTED, datetime.date.fromisoformat(dd).strftime('%d %b'), plain(g))
    return ''

def move_table(rows, key, secmed, title, sub):
    h = ['<div style="font-weight:700;font-size:13px;margin:18px 0 2px">%s</div>' % title,
         '<div style="color:%s;font-size:11px;margin-bottom:6px">%s</div>' % (MUTED, sub),
         '<table cellspacing="0" style="border-collapse:collapse;font-size:12px;width:100%">',
         '<tr><th %s>Name</th><th %s>Sub-sector</th><th %s>P/E now</th><th %s>P/E move</th>'
         '<th %s>vs sub-sector</th><th %s>Price</th><th %s>FY+1 EPS</th><th %s>Note</th></tr>'
         % (THL, THL, TH, TH, TH, TH, TH, THL)]
    for r in rows:
        w = r[key]
        rel = w['pe'] - secmed[r['sec']][key]
        h.append('<tr><td %s><b>%s</b></td><td %s style="color:%s">%s</td><td %s>%.1fx</td>'
                 '<td %s><b>%s</b></td><td %s>%s</td><td %s>%s</td><td %s>%s</td><td %s>%s</td></tr>'
                 % (TDL, sym(r['t']), TDL, MUTED, r['sec'], TD, r['cur'], TD, pct(w['pe']),
                    TD, pct(rel), TD, plain(w['px']), TD, plain(w['eps']), TDL, note(w)))
    h.append('</table>')
    return ''.join(h)

def accel_table(items, title, sub):
    if not items:
        return ('<div style="font-weight:700;font-size:13px;margin:18px 0 2px">%s</div>'
                '<div style="color:%s;font-size:11px">None this week.</div>' % (title, MUTED))
    h = ['<div style="font-weight:700;font-size:13px;margin:18px 0 2px">%s</div>' % title,
         '<div style="color:%s;font-size:11px;margin-bottom:6px">%s</div>' % (MUTED, sub),
         '<table cellspacing="0" style="border-collapse:collapse;font-size:12px;width:100%">',
         '<tr><th %s>Name</th><th %s>P/E now</th><th %s>P/E last wk</th><th %s>vs market last wk</th>'
         '<th %s>vs market, prior 3 wks / wk</th><th %s>Typical wk (σ)</th><th %s>Last wk in σ</th>'
         '<th %s>Last wk: price / EPS</th><th %s>Note</th></tr>' % (THL, TH, TH, TH, TH, TH, TH, TH, THL)]
    for r, (_, z0, zp) in items:
        w, m = r['wk'], r['mom']
        h.append('<tr><td %s><b>%s</b> <span style="color:%s">%s</span></td><td %s>%.1fx</td>'
                 '<td %s>%s</td><td %s><b>%s</b></td><td %s>%s</td><td %s>±%.1f%%</td><td %s>%+.1f</td>'
                 '<td %s>%s / %s</td><td %s>%s</td></tr>'
                 % (TDL, sym(r['t']), MUTED, r['sec'], TD, r['cur'], TD, pct(w['pe']), TD, pct(m['w0']),
                    TD, pct(m['pace']), TD, m['sig'], TD, z0, TD, plain(w['px']), plain(w['eps']),
                    TDL, note(w)))
    h.append('</table>')
    return ''.join(h)

def fmt_d(s): return datetime.date.fromisoformat(s).strftime('%a %d %b %Y')

def build(a):
    rows, sm = a['rows'], a['secmed']
    by = lambda k, rev: sorted(rows, key=lambda r: r[k]['pe'], reverse=rev)[:TOPN]
    cls = [(r, classify(r['mom'])) for r in rows]
    acc = sorted([(r, c) for r, c in cls if c and c[0] == 'accel'], key=lambda x: -abs(x[1][1]))
    acc_up = [x for x in acc if x[1][1] > 0][:8]; acc_dn = [x for x in acc if x[1][1] < 0][:8]
    rev = sorted([(r, c) for r, c in cls if c and c[0] == 'reverse'], key=lambda x: -abs(x[1][1]))[:8]
    dec = sorted([(r, c) for r, c in cls if c and c[0] == 'decel'], key=lambda x: -abs(x[1][2]))[:8]

    wk_med = statistics.median(r['wk']['pe'] for r in rows)
    mo_med = statistics.median(r['mo']['pe'] for r in rows)
    h = ['<div style="font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;color:%s;'
         'max-width:760px;font-size:12.5px;line-height:1.45">' % INK,
         '<div style="font-size:17px;font-weight:700">Weekly re-rating monitor</div>',
         '<div style="color:%s;margin:2px 0 10px">FY+1 P/E, %d names, to %s. Week from %s; '
         'month from %s.</div>' % (MUTED, len(rows), fmt_d(a['asof']), fmt_d(a['wk_from']),
                                   fmt_d(a['mo_from']))]
    # headline bullets
    def nm(r, k): return '%s %s' % (sym(r['t']), plain(r[k]['pe']))
    up_w, dn_w, up_m, dn_m = by('wk', True), by('wk', False), by('mo', True), by('mo', False)
    h.append('<ul style="margin:0 0 8px 18px;padding:0">')
    h.append('<li><b>Past week:</b> median name %s. Biggest re-ratings %s; de-ratings %s.</li>'
             % (plain(wk_med), ', '.join(nm(r, 'wk') for r in up_w[:3]),
                ', '.join(nm(r, 'wk') for r in dn_w[:3])))
    h.append('<li><b>Past month:</b> median name %s. Biggest re-ratings %s; de-ratings %s.</li>'
             % (plain(mo_med), ', '.join(nm(r, 'mo') for r in up_m[:3]),
                ', '.join(nm(r, 'mo') for r in dn_m[:3])))
    mk = a['market']; mc = classify(mk)
    secl = []
    for sec, m in sorted(a['secmom'].items()):
        c = classify(m)
        if c: secl.append('%s %s (%s last wk vs %s/wk before)' % (sec, LABEL[c[0]], plain(m['w0']), plain(m['pace'])))
    h.append('<li><b>Market momentum:</b> the median multiple moved %s last week against %s a week '
             'over the three weeks before (typical week ±%.1f%%)%s.%s</li>'
             % (plain(mk['w0']), plain(mk['pace']), mk['sig'] or 0,
                ': ' + LABEL[mc[0]] + ', a %+.1fσ week' % mc[1] if mc else '',
                (' Sub-sectors: ' + '; '.join(secl) + '.') if secl else ''))
    if acc_up or acc_dn or rev or dec:
        bits = []
        if acc_up: bits.append('accelerating up: ' + ', '.join(sym(r['t']) for r, _ in acc_up[:4]))
        if acc_dn: bits.append('accelerating down: ' + ', '.join(sym(r['t']) for r, _ in acc_dn[:4]))
        if rev: bits.append('reversing: ' + ', '.join(sym(r['t']) for r, _ in rev[:4]))
        if dec: bits.append('stalling: ' + ', '.join(sym(r['t']) for r, _ in dec[:4]))
        h.append('<li><b>Name momentum, relative to the median name:</b> %s.</li>' % '; '.join(bits))
    h.append('</ul>')
    # sub-sector strip
    h.append('<table cellspacing="0" style="border-collapse:collapse;font-size:12px;margin:6px 0 4px">'
             '<tr><th %s>Sub-sector median</th><th %s>Week</th><th %s>Month</th>'
             '<th %s>Prior 3 wks / wk</th><th %s>Momentum</th><th %s>Names</th></tr>'
             % (THL, TH, TH, TH, THL, TH))
    for sec in sorted(sm, key=lambda s: sm[s]['mo']):
        m = a['secmom'][sec]; c = classify(m)
        h.append('<tr><td %s>%s</td><td %s>%s</td><td %s>%s</td><td %s>%s</td><td %s>%s</td><td %s>%d</td></tr>'
                 % (TDL, sec, TD, pct(sm[sec]['wk']), TD, pct(sm[sec]['mo']), TD, pct(m['pace']),
                    TDL, (LABEL[c[0]] + ' (%+.1fσ)' % c[1]) if c else '', TD, sm[sec]['n']))
    h.append('</table>')
    sub_w = 'P/E change %s → %s. Price and EPS split the move: P/E = price − EPS (log).' % (
        fmt_d(a['wk_from']), fmt_d(a['asof']))
    sub_m = 'P/E change %s → %s.' % (fmt_d(a['mo_from']), fmt_d(a['asof']))
    h.append(move_table(up_w, 'wk', sm, 'Biggest re-ratings — past week', sub_w))
    h.append(move_table(dn_w, 'wk', sm, 'Biggest de-ratings — past week', sub_w))
    h.append(move_table(up_m, 'mo', sm, 'Biggest re-ratings — past month', sub_m))
    h.append(move_table(dn_m, 'mo', sm, 'Biggest de-ratings — past month', sub_m))
    sub_a = ('Each name\'s P/E move relative to the median name: last week (%s → %s) against '
             'the average weekly relative move over the three weeks before (from %s), both scaled '
             'by the name\'s own typical weekly relative move.'
             % (fmt_d(a['wk_from']), fmt_d(a['asof']), fmt_d(a['w4_from'])))
    h.append(accel_table(acc_up, 'Accelerating re-rating', sub_a + ' Last week ≥1.5σ up, at least double the prior pace or from flat.'))
    h.append(accel_table(acc_dn, 'Accelerating de-rating', sub_a + ' Last week ≥1.5σ down, at least double the prior pace or from flat.'))
    h.append(accel_table(rev, 'Reversals', sub_a + ' Last week ≥1.5σ against a prior trend of ≥0.5σ a week.'))
    h.append(accel_table(dec, 'Decelerating (trend stalled)', sub_a + ' Prior trend ≥1σ a week; last week at most half that pace.'))
    h.append('<div style="font-size:10.5px;color:%s;margin-top:20px;border-top:1px solid %s;'
             'padding-top:8px;line-height:1.55">Red = multiple up (richer), green = down '
             '(cheaper), as on the dashboard. Source: Bloomberg 1-year-forward (FY+1) consensus '
             'P/E from the coverage panel and S&amp;P Global adjusted closes, settled closes only, '
             'asof %s. FY+1 EPS move is implied (price move − P/E move). The FY+1 denominator '
             'steps once a year at each company\'s results (the annual roll), which shows here as '
             'a de-rating with an "EPS step" note rather than a change in sentiment. Weekly σ is '
             'the robust (median-absolute-deviation) spread of the name\'s weekly P/E changes over '
             'the past year. <a href="%s" style="color:%s">Open the dashboard</a>.</div></div>'
             % (MUTED, LINE, a['asof'], DASH_URL, SERIES))
    return ''.join(h)

if __name__ == '__main__':
    d, px = load(SRC), load(PX_SRC)
    a = analyse(d, px['px'])
    html = build(a)
    open('/tmp/rerate_email.html', 'w').write(html)
    print('built /tmp/rerate_email.html (%.0f KB) asof %s, %d names, week from %s, month from %s'
          % (len(html) / 1024, a['asof'], len(a['rows']), a['wk_from'], a['mo_from']))
    if '--send' in sys.argv:
        subj = 'Relative P/E Agent — weekly re-rating monitor — %s%s' % (
            a['asof'], os.environ.get('PAIR_SUBJECT_TAG', ''))
        sys.exit(0 if send_brevo(html, subj) else 1)
