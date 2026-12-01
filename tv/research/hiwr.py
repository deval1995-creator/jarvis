"""High-win-rate QQQ candidates, tested offline on bars pulled from TradingView (tv/research/pull_bars.mjs).

    python tv/research/hiwr.py <bars.json> [--split 0.67]

A trade is long or short QQQ "as a 0DTE ATM option": option % move = QQQ % move / scale(t), where
scale(t) = 2 * K * sqrt(time left / day) (premium ~ K * S * sqrt(time left), delta 0.5).
Conservative: entry at the next bar's open plus 1% option slippage; a bar touching target and stop = stop;
open at 15:30 = closed at that bar's close.

Two scores per trade:
- win: PT1 reached before the -15% stop (what the 75% goal is about)
- plan: P&L (option %, per contract, averaged over 3 contracts) under Jarvis's plan: PT1 sells 1, the
  stop goes to break-even (+0.75%); PT2 = max(PT1 + 10, 20)% sells 1 and the runner locks +10%; once the
  runner is +20% it trails 10% below its high; anything left is closed at 15:30.
"""

from __future__ import annotations

import json
import math
import sys
from dataclasses import dataclass
from datetime import datetime
from itertools import product
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
K = 0.0064
SLIP = 1.0      # option %
STOP = 15.0     # option %
BE = 0.75       # option %: entry + 0.03 on a ~$4 option
PATH = "ohlc"   # "worst": a bar touching both = stop; "ohlc": the usual bar-path rule


@dataclass
class Bar:
    t: datetime
    o: float
    h: float
    l: float
    c: float
    v: float
    mins: int       # minutes since midnight ET (bar open)
    day: int        # trading-day index


def load(path: str) -> list[Bar]:
    raw = json.load(open(path))["bars"]
    out, day, last = [], -1, None
    for t, o, h, l, c, v in raw:
        dt = datetime.fromtimestamp(t, ET)
        m = dt.hour * 60 + dt.minute
        if m < 570 or m >= 960:   # regular session only
            continue
        if dt.date() != last:
            day, last = day + 1, dt.date()
        out.append(Bar(dt, o, h, l, c, v or 0.0, m, day))
    return out


def scale(mins: int) -> float:
    return 2 * K * math.sqrt(max(960 - mins, 1) / 390)


# ---------------- indicators ----------------

def indicators(bars: list[Bar], step: int) -> list[dict]:
    """Per bar, values known at its close."""
    out, ema, atr, prev_c = [], None, None, None
    trs, dms_p, dms_m, adx = [], [], [], None
    pd_h = pd_l = None
    d_h = d_l = None
    cur = -1
    pv = vv = vsq = 0.0
    d_open = or_h = or_l = None
    or_bars = max(1, 15 // step)
    n_in_day = 0
    a = 2 / 10
    prev_h = prev_l = None
    for b in bars:
        if b.day != cur:
            if cur >= 0:
                pd_h, pd_l = d_h, d_l
            cur, pv, vv, vsq, n_in_day = b.day, 0.0, 0.0, 0.0, 0
            d_open, d_h, d_l, or_h, or_l = b.o, b.h, b.l, b.h, b.l
        n_in_day += 1
        d_h, d_l = max(d_h, b.h), min(d_l, b.l)
        if n_in_day <= or_bars:
            or_h, or_l = max(or_h, b.h), min(or_l, b.l)
        tp = (b.h + b.l + b.c) / 3
        w = b.v if b.v > 0 else 1.0
        pv += tp * w
        vv += w
        vsq += tp * tp * w
        vwap = pv / vv
        sd = math.sqrt(max(vsq / vv - vwap * vwap, 0.0))
        ema = b.c if ema is None else ema + a * (b.c - ema)
        tr = b.h - b.l if prev_c is None else max(b.h - b.l, abs(b.h - prev_c), abs(b.l - prev_c))
        atr = tr if atr is None else atr + (tr - atr) / 14
        up = b.h - prev_h if prev_h is not None else 0
        dn = prev_l - b.l if prev_l is not None else 0
        dms_p.append(up if up > dn and up > 0 else 0)
        dms_m.append(dn if dn > up and dn > 0 else 0)
        trs.append(tr)
        if len(trs) >= 14:
            s_tr = sum(trs[-14:]) or 1e-9
            dip, dim = 100 * sum(dms_p[-14:]) / s_tr, 100 * sum(dms_m[-14:]) / s_tr
            dx = 100 * abs(dip - dim) / ((dip + dim) or 1e-9)
            adx = dx if adx is None else adx + (dx - adx) / 14
        out.append(dict(ema=ema, atr=atr, vwap=vwap, sd=sd, adx=adx, d_open=d_open, or_h=or_h, or_l=or_l,
                        or_done=n_in_day > or_bars, pd_h=pd_h, pd_l=pd_l, n=n_in_day))
        prev_c, prev_h, prev_l = b.c, b.h, b.l
    # ATR relative to its own ~5-day average
    win = max(1, (390 // step) * 5)
    run = 0.0
    for i, x in enumerate(out):
        run += x["atr"]
        if i >= win:
            run -= out[i - win]["atr"]
        x["atr_rel"] = x["atr"] / (run / min(i + 1, win))
    return out


# ---------------- trade simulation ----------------

def simulate(bars: list[Bar], i: int, d: int, pt1: float) -> dict | None:
    """Enter at bar i's open (signal on bar i-1's close), direction d. None if no bar left today."""
    if i >= len(bars) or bars[i].day != bars[i - 1].day or bars[i].mins >= 930:
        return None
    b0 = bars[i]
    sc = scale(b0.mins)
    entry = b0.o * (1 + d * SLIP / 100 * sc)

    def opt(px: float) -> float:   # option % at QQQ price px
        return d * (px - entry) / entry / sc * 100

    pt2 = max(pt1 + 10, 20.0)
    left, pnl = 3, 0.0
    stop = -STOP
    hit1 = hit2 = False
    high = 0.0
    win = None
    for j in range(i, len(bars)):
        b = bars[j]
        if b.day != b0.day:
            break
        worst, best = (opt(b.l), opt(b.h)) if d == 1 else (opt(b.h), opt(b.l))
        last = b.mins >= 930 or j == len(bars) - 1 or bars[j + 1].day != b.day
        # a bar that reaches both: PATH decides (green bar open->low->high->close, red open->high->low->close)
        both = worst <= stop and not hit1 and best >= pt1
        if both and PATH == "ohlc":
            good_first = (b.c >= b.o) != (d == 1)   # the bar went our way first
            if good_first:
                worst = stop + 1e-9                     # handle the target on this bar, the stop next bar
        if worst <= stop:
            pnl += left * stop
            left = 0
            if win is None:
                win = False
            break
        if not hit1 and best >= pt1:
            hit1, win = True, True
            pnl += pt1
            left -= 1
            stop = BE
        if hit1 and not hit2 and best >= pt2:
            hit2 = True
            pnl += pt2
            left -= 1
            stop = max(stop, 10.0)
        if hit2:
            high = max(high, best)
            if high >= 20:
                stop = max(stop, (1 + high / 100) * 0.9 * 100 - 100)
        if last:
            pnl += left * opt(b.c)
            left = 0
            if win is None:
                win = False
            break
    if left:
        pnl += left * opt(bars[min(j, len(bars) - 1)].c)
        if win is None:
            win = False
    return dict(day=b0.day, win=bool(win), plan=pnl / 3, mins=b0.mins, d=d)


# ---------------- candidates ----------------

def signals(name: str, bars: list[Bar], ind: list[dict], p: dict) -> list[tuple[int, int]]:
    """(index of the signal bar, direction). One position at a time is enforced by the runner."""
    out = []
    used = set()
    for i in range(1, len(bars)):
        b, x, xp = bars[i], ind[i], ind[i - 1]
        if b.mins < 575 or b.mins >= 925 or x["adx"] is None:
            continue
        key = (b.day,)
        if name == "H1_vwap_fade":
            k = p["k"]
            up_p, lo_p = xp["vwap"] + k * xp["sd"], xp["vwap"] - k * xp["sd"]
            prev = bars[i - 1]
            if prev.c > up_p and b.c < x["vwap"] + k * x["sd"] and x["sd"] > 0:
                out.append((i, -1))
            elif prev.c < lo_p and b.c > x["vwap"] - k * x["sd"] and x["sd"] > 0:
                out.append((i, 1))
        elif name == "H2_ema_stretch":
            if x["adx"] >= p["adx"]:
                continue
            dist = (b.c - x["ema"]) / x["atr"]
            if dist > p["m"]:
                out.append((i, -1))
            elif dist < -p["m"]:
                out.append((i, 1))
        elif name == "H3_trend_vwap_pullback":
            mv = (b.c - x["d_open"]) / x["d_open"]
            for d in (1, -1):
                if d * mv < p["mv"] or not (0.8 <= x["atr_rel"] < 1.25):
                    continue
                if (b.day, d) in used:
                    continue
                touch = (b.l <= x["vwap"] + p["t"] * x["atr"] and b.c > x["vwap"]) if d == 1 else \
                        (b.h >= x["vwap"] - p["t"] * x["atr"] and b.c < x["vwap"])
                if touch:
                    used.add((b.day, d))
                    out.append((i, d))
        elif name == "H5_with_day_pullback":
            mv = (b.c - x["d_open"]) / x["d_open"]
            d = 1 if mv > 0 else -1
            if abs(mv) < p["mv"] or b.mins >= p["until"]:
                continue
            lvl = x["ema"] if p["to"] == "ema" else x["vwap"]
            touch = (b.l <= lvl + 0.1 * x["atr"] and b.c > lvl) if d == 1 else (b.h >= lvl - 0.1 * x["atr"] and b.c < lvl)
            if touch:
                out.append((i, d))
        elif name == "R2_with_strong_day":
            mv = (b.c - x["d_open"]) / x["d_open"]
            if (i * 7919) % p["every"] == 0 and abs(mv) >= p["mv"] and b.mins < p["until"]:
                out.append((i, 1 if mv > 0 else -1))
        elif name == "H6_new_extreme":
            mv = (b.c - x["d_open"]) / x["d_open"]
            if abs(mv) < p["mv"] or b.mins >= p["until"] or x["n"] < 4:
                continue
            prev_hi = max(bb.h for bb in bars[i - x["n"] + 1:i])
            prev_lo = min(bb.l for bb in bars[i - x["n"] + 1:i])
            if mv > 0 and b.c > prev_hi:
                out.append((i, 1))
            elif mv < 0 and b.c < prev_lo:
                out.append((i, -1))
        elif name == "R0_random":
            if (i * 7919) % p["every"] == 0:
                out.append((i, 1 if (i * 104729) % 2 else -1))
        elif name == "R1_with_day":
            if (i * 7919) % p["every"] == 0 and b.c != x["d_open"]:
                out.append((i, 1 if b.c > x["d_open"] else -1))
        elif name == "H4_level_reject":
            rng = b.h - b.l
            if rng <= 0:
                continue
            levels = []
            if p["lvl"] in ("pd", "both") and x["pd_h"] is not None:
                levels += [("pdh", x["pd_h"], -1), ("pdl", x["pd_l"], 1)]
            if p["lvl"] in ("or", "both") and x["or_done"]:
                levels += [("orh", x["or_h"], -1), ("orl", x["or_l"], 1)]
            for nm, lv, d in levels:
                if (b.day, nm) in used:
                    continue
                if d == -1 and b.h > lv and b.c < lv and (b.h - max(b.o, b.c)) / rng >= p["wick"]:
                    used.add((b.day, nm))
                    out.append((i, d))
                elif d == 1 and b.l < lv and b.c > lv and (min(b.o, b.c) - b.l) / rng >= p["wick"]:
                    used.add((b.day, nm))
                    out.append((i, d))
    return out


GRID = {
    "R2_with_strong_day": [dict(every=7, mv=mv, until=u) for mv, u in product((0.003, 0.006, 0.01), (720, 930))],
    "H6_new_extreme": [dict(mv=mv, until=u) for mv, u in product((0.003, 0.006, 0.01), (720, 930))],
    "H5_with_day_pullback": [dict(mv=mv, to=to, until=u) for mv, to, u in product((0.003, 0.005, 0.008), ("ema", "vwap"), (660, 930))],
    "R0_random": [dict(every=13)],
    "R1_with_day": [dict(every=13)],
    "H1_vwap_fade": [dict(k=k) for k in (2.0, 2.5, 3.0)],
    "H2_ema_stretch": [dict(m=m, adx=a) for m, a in product((2.0, 2.5, 3.0), (20, 25))],
    "H3_trend_vwap_pullback": [dict(mv=mv, t=t) for mv, t in product((0.004, 0.006, 0.008), (0.1, 0.25))],
    "H4_level_reject": [dict(lvl=l, wick=w) for l, w in product(("pd", "or", "both"), (0.5, 0.65))],
}


def run(bars, ind, name, p, pt1, days, max_per_day=2):
    trades, busy_until, per_day = [], -1, {}
    for i, d in signals(name, bars, ind, p):
        if bars[i].day not in days or i <= busy_until or per_day.get(bars[i].day, 0) >= max_per_day:
            continue
        t = simulate(bars, i + 1, d, pt1)
        if t is None:
            continue
        trades.append(t)
        per_day[bars[i].day] = per_day.get(bars[i].day, 0) + 1
        # one position at a time: skip signals until this trade's day ends or it resolves (approx: 6 bars)
        busy_until = i + 6
    return trades


def stats(tr: list[dict], ndays: int) -> dict:
    n = len(tr)
    if not n:
        return dict(n=0)
    w = sum(t["win"] for t in tr)
    gw = sum(t["plan"] for t in tr if t["plan"] > 0)
    gl = -sum(t["plan"] for t in tr if t["plan"] < 0)
    return dict(n=n, per_day=round(n / ndays, 2), wr=round(100 * w / n, 1),
                pf=round(gw / gl, 2) if gl else float("inf"), avg=round(sum(t["plan"] for t in tr) / n, 2))


def main() -> None:
    path = sys.argv[1]
    split = float(sys.argv[sys.argv.index("--split") + 1]) if "--split" in sys.argv else 0.67
    bars = load(path)
    step = round((bars[1].t - bars[0].t).total_seconds() / 60)
    ind = indicators(bars, step)
    ndays = bars[-1].day + 1
    cut = int(ndays * split)
    ins, oos = set(range(cut)), set(range(cut, ndays))
    print(f"{path}: {ndays} days ({bars[0].t:%Y-%m-%d}..{bars[-1].t:%Y-%m-%d}), {step}m, in-sample {cut}, out {ndays - cut}")
    rows = []
    for name, grid in GRID.items():
        for p in grid:
            for pt1 in (10.0, 15.0, 20.0):
                a = stats(run(bars, ind, name, p, pt1, ins), len(ins))
                b = stats(run(bars, ind, name, p, pt1, oos), len(oos))
                rows.append((name, p, pt1, a, b))
    rows.sort(key=lambda r: (r[0].startswith("R"), r[3].get("wr", 0) if r[3].get("n", 0) >= 20 else 0), reverse=True)
    print(f"{'candidate':24} {'params':28} {'PT1':>4} | {'IS n':>5} {'/day':>5} {'WR':>5} {'PF':>5} | {'OOS n':>5} {'/day':>5} {'WR':>5} {'PF':>5}")
    for name, p, pt1, a, b in rows[:40]:
        ps = ",".join(f"{k}={v}" for k, v in p.items())
        print(f"{name:24} {ps:28} {pt1:4.0f} | {a.get('n',0):5} {a.get('per_day',0):5} {a.get('wr',0):5} {a.get('pf',0):5} | "
              f"{b.get('n',0):5} {b.get('per_day',0):5} {b.get('wr',0):5} {b.get('pf',0):5}")


if __name__ == "__main__":
    main()
