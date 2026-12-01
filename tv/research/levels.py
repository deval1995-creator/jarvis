"""Break-and-retest / break-and-pullback at Jarvis's own 15-minute zones, target = the next zone.

    python tv/research/levels.py <bars_5m.json> <bars_15m.json> [--split 0.67]

Each day's zones are rebuilt exactly as Jarvis marks them premarket (core.zones.find_zones on the last
700 15-minute bars before 09:30 ET, with ZONES_CONFIG). Entries on 5m bars; option model, slippage and the
bar-path rule as in hiwr.py. Stop = -15% option (fixed, as Jarvis). Target = the near edge of the next
zone in the trade's direction; the whole position exits there (or at the stop, or at 15:30).
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from itertools import product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.tradingview import ZONES_CONFIG  # noqa: E402
from core.zones import find_zones  # noqa: E402
from hiwr import ET, SLIP, STOP, indicators, load, scale  # noqa: E402

ZOPT = {k: ZONES_CONFIG[k] for k in ("lookback_days", "half_life_days", "per_side", "min_per_side", "max_width_atr",
                                      "max_width_pct", "pivot_bars", "min_gap_atr", "max_distance_atr")}


def day_zones(raw15: list, bars5) -> dict[int, list[tuple[float, float]]]:
    """Trading-day index -> zones [(lo, hi)] sorted by price, as marked before that day's open."""
    out = {}
    first = {}
    for b in bars5:
        first.setdefault(b.day, b.t)
    for day, t0 in first.items():
        open_ts = t0.replace(hour=9, minute=30, second=0).timestamp()
        hist = [r for r in raw15 if r[0] < open_ts][-ZONES_CONFIG["bars"]:]
        if len(hist) < 100:
            continue
        try:
            z = find_zones(hist, **ZOPT)
        except Exception:
            continue
        out[day] = sorted((x["lo"], x["hi"]) for x in z["resistance"] + z["support"])
    return out


def exit_at_target(bars, i, d, target) -> dict | None:
    if i >= len(bars) or bars[i].day != bars[i - 1].day or bars[i].mins >= 930:
        return None
    b0 = bars[i]
    sc = scale(b0.mins)
    entry = b0.o * (1 + d * SLIP / 100 * sc)
    opt = lambda px: d * (px - entry) / entry / sc * 100  # noqa: E731
    tgt_pct = opt(target)
    if tgt_pct <= 0:
        return None
    for j in range(i, len(bars)):
        b = bars[j]
        if b.day != b0.day:
            break
        worst, best = (opt(b.l), opt(b.h)) if d == 1 else (opt(b.h), opt(b.l))
        hit_s, hit_t = worst <= -STOP, best >= tgt_pct
        if hit_s and hit_t:
            hit_s = (b.c >= b.o) == (d == 1)   # bar-path rule: the bar went against us first
            hit_t = not hit_s
        if hit_s:
            return dict(day=b0.day, win=False, pnl=-STOP, tgt=tgt_pct)
        if hit_t:
            return dict(day=b0.day, win=True, pnl=tgt_pct, tgt=tgt_pct)
        if b.mins >= 930 or j + 1 >= len(bars) or bars[j + 1].day != b.day:
            return dict(day=b0.day, win=False, pnl=opt(b.c), tgt=tgt_pct)
    return None


def signals(bars, ind, zones, p):
    """(signal bar index, direction, target price)."""
    out = []
    state = {}  # (day, zone index, dir) -> bar index of the break
    for i in range(1, len(bars)):
        b, x = bars[i], ind[i]
        zs = zones.get(b.day)
        if not zs or b.mins < 575 or b.mins >= 925:
            continue
        for k, (lo, hi) in enumerate(zs):
            for d in (1, -1):
                key = (b.day, k, d)
                edge, far = (hi, lo) if d == 1 else (lo, hi)
                nxt = zs[k + 1][0] if d == 1 and k + 1 < len(zs) else zs[k - 1][1] if d == -1 and k > 0 else None
                if nxt is None:
                    continue
                broke = state.get(key)
                if broke is None:
                    # a close beyond the zone, coming from inside/the other side
                    if d * (b.c - edge) > 0 and d * (bars[i - 1].c - edge) <= 0:
                        state[key] = i
                    continue
                if broke == -1 or i - broke > p["within"]:
                    continue
                if d * (b.c - far) < 0:   # closed back through the whole zone: the break failed
                    state[key] = -1
                    continue
                if p["mode"] == "retest":
                    back = (b.l <= edge + p["tol"] * x["atr"]) if d == 1 else (b.h >= edge - p["tol"] * x["atr"])
                    hold = d * (b.c - edge) > 0
                    ok = i > broke and back and hold
                else:  # pullback to the 9 EMA, still beyond the zone
                    ema = x["ema"]
                    touch = (b.l <= ema + 0.1 * x["atr"] and b.c > ema) if d == 1 else (b.h >= ema - 0.1 * x["atr"] and b.c < ema)
                    ok = i > broke + 1 and touch and d * (b.l - edge if d == 1 else b.h - edge) > 0
                if ok and p.get("orb"):   # only beyond the 9:30-9:45 opening range, in the trade's direction
                    ok = x["or_done"] and (b.c > x["or_h"] if d == 1 else b.c < x["or_l"])
                if ok:
                    state[key] = -1
                    out.append((i, d, nxt))
    return out


def run(bars, ind, zones, p, days, step=5):
    trades, busy, per_day = [], -1, {}
    for i, d, tgt in signals(bars, ind, zones, p):
        if bars[i].day not in days or i <= busy or per_day.get(bars[i].day, 0) >= 2:
            continue
        t = exit_at_target(bars, i + 1, d, tgt)
        if t is None or t["tgt"] < p["min_t"] or t["tgt"] > p["max_t"]:
            continue
        trades.append(t)
        per_day[bars[i].day] = per_day.get(bars[i].day, 0) + 1
        busy = i + max(1, 30 // step)
    return trades


def stats(tr, ndays):
    if not tr:
        return dict(n=0)
    n, w = len(tr), sum(t["win"] for t in tr)
    gw = sum(t["pnl"] for t in tr if t["pnl"] > 0)
    gl = -sum(t["pnl"] for t in tr if t["pnl"] < 0)
    return dict(n=n, per_day=round(n / ndays, 2), wr=round(100 * w / n, 1), pf=round(gw / gl, 2) if gl else 99,
                tgt=round(sum(t["tgt"] for t in tr) / n, 1))


MIN_N = 15


def main():
    p5, p15 = sys.argv[1], sys.argv[2]
    split = float(sys.argv[sys.argv.index("--split") + 1]) if "--split" in sys.argv else 0.67
    bars = load(p5)
    step = round((bars[1].t - bars[0].t).total_seconds() / 60)
    ind = indicators(bars, step)
    raw15 = json.load(open(p15))["bars"]
    zones = day_zones(raw15, bars)
    ndays = bars[-1].day + 1
    cut = int(ndays * split)
    ins, oos = set(range(cut)), set(range(cut, ndays))
    print(f"{ndays} days, zones for {len(zones)}; in-sample {cut}, out {ndays - cut}")
    wins = (6, 12) if step >= 5 else (15, 30)
    grid = [dict(mode=m, within=w, tol=t, min_t=mn, max_t=mx, orb=o)
            for m, w, t, mn, mx, o in product(("retest", "pullback"), wins, (0.1, 0.25), (8, 10), (25, 60), (False, True))]
    rows = []
    for p in grid:
        if p["mode"] == "pullback" and p["tol"] != 0.1:
            continue
        a, b = stats(run(bars, ind, zones, p, ins, step), len(ins)), stats(run(bars, ind, zones, p, oos, step), len(oos))
        rows.append((p, a, b))
    rows.sort(key=lambda r: r[1].get("wr", 0) if r[1].get("n", 0) >= MIN_N else 0, reverse=True)
    print(f"{'params':48} | {'IS n':>4} {'/day':>5} {'WR':>5} {'PF':>5} {'tgt%':>5} | {'OOS n':>5} {'/day':>5} {'WR':>5} {'PF':>5} {'tgt%':>5}")
    for p, a, b in rows:
        ps = f"{p['mode']}{' ORB' if p['orb'] else ''} within={p['within']} tol={p['tol']} tgt {p['min_t']}-{p['max_t']}%"
        print(f"{ps:48} | {a.get('n',0):4} {a.get('per_day',0):5} {a.get('wr',0):5} {a.get('pf',0):5} {a.get('tgt',0):5} | "
              f"{b.get('n',0):5} {b.get('per_day',0):5} {b.get('wr',0):5} {b.get('pf',0):5} {b.get('tgt',0):5}")


if __name__ == "__main__":
    main()
