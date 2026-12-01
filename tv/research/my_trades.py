"""Deval's own option round trips (IBKR fills) and what the winners had in common.

    python tv/research/my_trades.py <ibkr_trades.json> <qqq_5m.json> <qqq_15m.json>

Fills (from the IBKR connector's get_account_trades) carry no strike or right, so:
- round trips are rebuilt per underlying from flat to flat (one contract line at a time is assumed and checked);
- call vs put is inferred on QQQ: the option price change vs QQQ's change over the trade, from 5m bars.
Nothing personal is written to the repo; the data files live in %LOCALAPPDATA%\\Jarvis\\research.
"""

from __future__ import annotations

import json
import statistics as st
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from hiwr import ET, indicators, load  # noqa: E402
from levels import ZONES_CONFIG, day_zones  # noqa: E402


def trips(fills: list[dict]) -> list[dict]:
    out = []
    by = {}
    for f in sorted(fills, key=lambda f: f["trade_time"]):
        if f.get("sec_type") != "OPT":
            continue
        by.setdefault(f["symbol"], []).append(f)
    for sym, fs in by.items():
        pos, cur = 0, None
        for f in fs:
            q = f["size"] if f["side"] == "BUY" else -f["size"]
            if pos == 0:
                cur = dict(sym=sym, fills=[], odd=q < 0)
            cur["fills"].append(f)
            pos += q
            if pos == 0:
                out.append(cur)
                cur = None
        if cur:
            cur["open"] = True
            out.append(cur)
    res = []
    for c in out:
        if c.get("open") or c["odd"]:
            continue
        buys = [f for f in c["fills"] if f["side"] == "BUY"]
        sells = [f for f in c["fills"] if f["side"] == "SELL"]
        qty = sum(f["size"] for f in buys)
        avg_in = sum(f["price"] * f["size"] for f in buys) / qty
        avg_out = sum(f["price"] * f["size"] for f in sells) / qty
        comm = sum(f.get("commission") or 0 for f in c["fills"])
        gross = (avg_out - avg_in) * qty * 100
        t0 = datetime.fromisoformat(buys[0]["trade_time"].replace("Z", "+00:00")).astimezone(ET)
        t1 = datetime.fromisoformat(c["fills"][-1]["trade_time"].replace("Z", "+00:00")).astimezone(ET)
        res.append(dict(sym=c["sym"], t0=t0, t1=t1, qty=qty, avg_in=avg_in, avg_out=avg_out, net=gross - comm,
                        pct=(avg_out - avg_in) / avg_in * 100, mins=(t1 - t0).total_seconds() / 60,
                        stop_exit=any(f.get("order_type") == "STOP" for f in sells), adds=len(buys) > 1))
    return res


def summary(ts: list[dict], label: str) -> None:
    if not ts:
        print(f"{label}: none")
        return
    w = [t for t in ts if t["net"] > 0]
    gw, gl = sum(t["net"] for t in w), -sum(t["net"] for t in ts if t["net"] <= 0)
    days = len({t["t0"].date() for t in ts})
    print(f"{label}: {len(ts)} trades over {days} days ({len(ts) / days:.1f}/day) | win {100 * len(w) / len(ts):.0f}% | "
          f"PF {gw / gl if gl else 99:.2f} | net ${sum(t['net'] for t in ts):,.0f} | avg win {st.mean([t['pct'] for t in w]) if w else 0:+.1f}% "
          f"avg loss {st.mean([t['pct'] for t in ts if t['net'] <= 0]) if len(w) < len(ts) else 0:+.1f}% | median hold {st.median([t['mins'] for t in ts]):.0f} min")


def bucket_table(ts, name, fn, order):
    rows = {}
    for t in ts:
        k = fn(t)
        if k is None:
            continue
        rows.setdefault(k, []).append(t)
    print(f"\n{name}")
    for k in order:
        g = rows.get(k, [])
        if not g:
            continue
        w = [t for t in g if t["net"] > 0]
        gw, gl = sum(t["net"] for t in w), -sum(t["net"] for t in g if t["net"] <= 0)
        print(f"  {k:28} n {len(g):3}  win {100 * len(w) / len(g):3.0f}%  PF {gw / gl if gl else 99:5.2f}  net ${sum(t['net'] for t in g):8,.0f}")


def main():
    fills = json.load(open(sys.argv[1]))["trades"]
    bars = load(sys.argv[2])
    ind = indicators(bars, 5)
    zones = day_zones(json.load(open(sys.argv[3]))["bars"], bars)
    ts = trips(fills)
    print(f"{len(fills)} fills -> {len(ts)} complete round trips\n")
    summary(ts, "All")
    for s in sorted({t['sym'] for t in ts}):
        summary([t for t in ts if t["sym"] == s], s)

    # QQQ context at entry (bar containing the entry, values of the bar before)
    idx = {(b.t.date(), b.mins): i for i, b in enumerate(bars)}
    q = [t for t in ts if t["sym"] == "QQQ"]
    for t in q:
        m = t["t0"].hour * 60 + t["t0"].minute
        i = idx.get((t["t0"].date(), m - m % 5))
        j_m = t["t1"].hour * 60 + t["t1"].minute
        j = idx.get((t["t1"].date(), j_m - j_m % 5))
        t["ctx"] = None
        if i is None or i == 0 or j is None:
            continue
        x, b = ind[i - 1], bars[i - 1]
        dq = bars[j].c - bars[i].o
        if abs(dq) < 0.05 or abs(t["avg_out"] - t["avg_in"]) < 0.02:
            right = None
        else:
            right = "call" if (dq > 0) == (t["avg_out"] > t["avg_in"]) else "put"
        d = {"call": 1, "put": -1}.get(right)
        zs = zones.get(b.day) or []
        near = min((min(abs(b.c - lo), abs(b.c - hi)) for lo, hi in zs), default=None)
        inside = any(lo <= b.c <= hi for lo, hi in zs)
        t["ctx"] = dict(
            right=right,
            mins=m,
            day_dir=None if d is None else (1 if (b.c - x["d_open"]) * d > 0 else -1),
            day_mv=None if d is None else (b.c - x["d_open"]) / x["d_open"] * d * 100,
            vwap_side=None if d is None else (1 if (b.c - x["vwap"]) * d > 0 else -1),
            ema_side=None if d is None else (1 if (b.c - x["ema"]) * d > 0 else -1),
            orb=None if d is None or not x["or_done"] else (1 if (b.c > x["or_h"] if d == 1 else b.c < x["or_l"]) else
                                                             (-1 if (b.c < x["or_l"] if d == 1 else b.c > x["or_h"]) else 0)),
            zone_atr=None if near is None else (0 if inside else near / x["atr"]),
        )
    qc = [t for t in q if t["ctx"]]
    known = [t for t in qc if t["ctx"]["right"]]
    print(f"\nQQQ trades with 5m context: {len(qc)}; call/put inferred for {len(known)} "
          f"({sum(t['ctx']['right'] == 'call' for t in known)} calls, {sum(t['ctx']['right'] == 'put' for t in known)} puts)")

    def tod(t):
        m = t["ctx"]["mins"]
        return "09:30-10:00" if m < 600 else "10:00-11:00" if m < 660 else "11:00-13:30" if m < 810 else "13:30-16:00"
    bucket_table(qc, "Time of day", tod, ["09:30-10:00", "10:00-11:00", "11:00-13:30", "13:30-16:00"])
    bucket_table(known, "Call vs put", lambda t: t["ctx"]["right"], ["call", "put"])
    bucket_table(known, "With / against the day's direction", lambda t: {1: "with the day", -1: "against the day"}[t["ctx"]["day_dir"]],
                 ["with the day", "against the day"])
    bucket_table(known, "Day's move in the trade's direction", lambda t: "< -0.3%" if t["ctx"]["day_mv"] < -0.3 else
                 "-0.3..0.3%" if t["ctx"]["day_mv"] < 0.3 else "0.3..0.8%" if t["ctx"]["day_mv"] < 0.8 else "> 0.8%",
                 ["< -0.3%", "-0.3..0.3%", "0.3..0.8%", "> 0.8%"])
    bucket_table(known, "VWAP side", lambda t: {1: "trade side of VWAP", -1: "wrong side of VWAP"}[t["ctx"]["vwap_side"]],
                 ["trade side of VWAP", "wrong side of VWAP"])
    bucket_table(known, "5m 9 EMA side", lambda t: {1: "trade side of 9 EMA", -1: "wrong side of 9 EMA"}[t["ctx"]["ema_side"]],
                 ["trade side of 9 EMA", "wrong side of 9 EMA"])
    bucket_table(known, "Opening range (9:30-9:45)", lambda t: None if t["ctx"]["orb"] is None else
                 {1: "beyond OR, trade side", 0: "inside OR", -1: "beyond OR, against"}[t["ctx"]["orb"]],
                 ["beyond OR, trade side", "inside OR", "beyond OR, against"])
    bucket_table(qc, "Distance to nearest Jarvis zone", lambda t: None if t["ctx"]["zone_atr"] is None else
                 "inside a zone" if t["ctx"]["zone_atr"] == 0 else "< 1 ATR" if t["ctx"]["zone_atr"] < 1 else
                 "1-3 ATR" if t["ctx"]["zone_atr"] < 3 else "> 3 ATR", ["inside a zone", "< 1 ATR", "1-3 ATR", "> 3 ATR"])
    bucket_table(q, "Exit", lambda t: "stop order" if t["stop_exit"] else "other", ["stop order", "other"])
    bucket_table(q, "Hold time", lambda t: "< 3 min" if t["mins"] < 3 else "3-10 min" if t["mins"] < 10 else "10-30 min"
                 if t["mins"] < 30 else "> 30 min", ["< 3 min", "3-10 min", "10-30 min", "> 30 min"])
    bucket_table(q, "Trade # of the day", lambda t: f"#{min(sorted(x['t0'] for x in q if x['t0'].date() == t['t0'].date()).index(t['t0']) + 1, 4)}"
                 + ("+" if sorted(x['t0'] for x in q if x['t0'].date() == t['t0'].date()).index(t['t0']) >= 3 else ""),
                 ["#1", "#2", "#3", "#4+"])


if __name__ == "__main__":
    main()
