"""Kaufman ER(5) > 50 on 1m + beyond the 9:30-9:45 opening range + 9 EMA pullback entry, QQQ 1m.

    python tv/research/er_pullback.py <qqq_1m.json>

Setup: a candle whose low touches the 1m 9 EMA (+-0.05%) and closes above it (mirror for puts).
Entry: the next 2 candles, at the setup high when traded through (stop entry); a close below the EMA cancels.
Filters are read at the setup candle's close (known before the entry). Exits as Jarvis (hiwr.py model):
stop -15% option, PT1 10/15/20, then break-even, PT2, trail, out at 15:30. One trade at a time.
"""

from __future__ import annotations

import math
import sys
from itertools import product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hiwr import BE, SLIP, STOP, indicators, load, scale  # noqa: E402

TOL = 0.0005


def er(bars, i, n):
    if i - n < 0:
        return 0.0
    tot = sum(abs(bars[k].c - bars[k - 1].c) for k in range(i - n + 1, i + 1))
    return 100 * (bars[i].c - bars[i - n].c) / tot if tot else 0.0


def sim(bars, i, d, px, pt1):
    """Enter on bar i at price px (stop entry), direction d."""
    b0 = bars[i]
    sc = scale(b0.mins)
    entry = px * (1 + d * SLIP / 100 * sc)
    opt = lambda p: d * (p - entry) / entry / sc * 100  # noqa: E731
    pt2 = max(pt1 + 10, 20.0)
    left, pnl, stop, hit1, hit2, high, win = 3, 0.0, -STOP, False, False, 0.0, None
    for j in range(i, len(bars)):
        b = bars[j]
        if b.day != b0.day:
            break
        worst, best = (opt(b.l), opt(b.h)) if d == 1 else (opt(b.h), opt(b.l))
        if j == i:  # the entry bar: only what happens after the entry price
            best = max(best, 0.0)
        last = b.mins >= 930 or j + 1 >= len(bars) or bars[j + 1].day != b.day
        if worst <= stop and not hit1 and best >= pt1 and (b.c >= b.o) != (d == 1):
            worst = stop + 1e-9  # bar-path rule: it went our way first
        if worst <= stop:
            pnl += left * stop
            left = 0
            win = bool(win)
            break
        if not hit1 and best >= pt1:
            hit1, win, stop = True, True, BE
            pnl += pt1
            left -= 1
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
            win = bool(win)
            break
    return dict(day=b0.day, win=bool(win), plan=pnl / 3, mins=b0.mins), j


def run(bars, ind, f, pt1, days):
    trades, busy_to, pend = [], -1, None   # pend = (setup index, dir, trigger, until)
    for i in range(1, len(bars)):
        b, x = bars[i], ind[i]
        if i <= busy_to:
            pend = None
            continue
        if pend and b.day == bars[pend[0]].day and i <= pend[3]:
            s, d, trig, _ = pend
            if (d == 1 and b.h > trig) or (d == -1 and b.l < trig):
                if b.day in days and b.mins < 930:
                    t, end = sim(bars, i, d, max(trig, b.o) if d == 1 else min(trig, b.o), pt1)
                    trades.append(t)
                    busy_to = end
                pend = None
                continue
            if (d == 1 and b.c < x["ema"]) or (d == -1 and b.c > x["ema"]):
                pend = None
        if b.mins < 575 or b.mins >= 925:
            continue
        for d in (1, -1):
            touch = (b.l <= x["ema"] * (1 + TOL) and b.l >= x["ema"] * (1 - TOL) and b.c > x["ema"]) if d == 1 else \
                    (b.h >= x["ema"] * (1 - TOL) and b.h <= x["ema"] * (1 + TOL) and b.c < x["ema"])
            if not touch:
                continue
            if f["er"] and er(bars, i, 5) * d < 50:
                continue
            if f["orb"] and not (x["or_done"] and (b.c > x["or_h"] if d == 1 else b.c < x["or_l"])):
                continue
            if f["aplus"] and not ((b.c - x["d_open"]) * d > 0 and (b.c - x["vwap"]) * d > 0 and b.mins < 660):
                continue
            pend = (i, d, b.h if d == 1 else b.l, i + 2)
    return trades


def stats(tr, nd):
    if not tr:
        return "n   0"
    n, w = len(tr), sum(t["win"] for t in tr)
    gw = sum(t["plan"] for t in tr if t["plan"] > 0)
    gl = -sum(t["plan"] for t in tr if t["plan"] < 0)
    return f"n {n:3} ({n / nd:3.1f}/day) win {100 * w / n:3.0f}% PF {gw / gl if gl else 99:4.2f}"


def main():
    bars = load(sys.argv[1])
    ind = indicators(bars, 1)
    nd = bars[-1].day + 1
    half = nd // 2
    sets = {"all": set(range(nd)), "first half": set(range(half)), "second half": set(range(half, nd))}
    print(f"QQQ 1m, {nd} days {bars[0].t:%Y-%m-%d}..{bars[-1].t:%Y-%m-%d}")
    variants = [("9 EMA pullback only", dict(er=False, orb=False, aplus=False)),
                ("+ ER(5) >= 50", dict(er=True, orb=False, aplus=False)),
                ("+ beyond OR", dict(er=False, orb=True, aplus=False)),
                ("+ ER(5) >= 50 + beyond OR  (your test)", dict(er=True, orb=True, aplus=False)),
                ("  ... + day direction, VWAP, before 11", dict(er=True, orb=True, aplus=True)),
                ("+ ER + A+ (no OR)", dict(er=True, orb=False, aplus=True))]
    for pt1 in (10.0, 15.0, 20.0):
        print(f"\nPT1 +{pt1:.0f}% (break-even win rate {100 * 15 / (15 + pt1):.0f}%)")
        for name, f in variants:
            row = " | ".join(f"{k}: {stats(run(bars, ind, f, pt1, s), len(s))}" for k, s in sets.items())
            print(f"  {name:42} {row}")


if __name__ == "__main__":
    main()
