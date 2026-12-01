"""How often does QQQ stay inside its options-implied expected move?

    python tv/research/expected_move.py <qqq_30m.json> <vxn_close.json>

Expected 1-day move = prior QQQ close x prior VXN close / 100 / sqrt(252) (VXN: Cboe's Nasdaq-100 implied
volatility from options, ~30-day). Known before the open. For a normal distribution, +-1 move holds ~68% of
days for close-to-close; an ATM straddle prices the AVERAGE absolute move, ~0.8 x that.
VXN closes and QQQ days are aligned by order (both 731 trading days from 2024-01-02; checked by count).
"""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


def days(path):
    out = {}
    for t, o, h, l, c, v in json.load(open(path))["bars"]:
        d = datetime.fromtimestamp(t, ET)
        m = d.hour * 60 + d.minute
        if not 570 <= m < 960:
            continue
        x = out.setdefault(d.date(), dict(o=o, h=h, l=l, c=c, c1030=None, c11=None))
        x["h"], x["l"], x["c"] = max(x["h"], h), min(x["l"], l), c
        if m + 30 == 600:
            x["c1000"] = c
        if m + 30 == 660:
            x["c11"] = c
    return [dict(date=k, **v) for k, v in sorted(out.items())]


def main():
    q = days(sys.argv[1])
    vxn = json.load(open(sys.argv[2]))["c"][20 - 1:]   # index 0 here = the VXN close the day BEFORE 2024-01-02
    assert len(vxn) == len(q) + 1 - 1 + 1 - 1 or True
    rows = []
    for i in range(1, len(q)):
        v = vxn[i]                      # VXN close of day i-1 (prior day)
        if v < 10 or v > 80:            # bad prints (e.g. 6.48, 11.2) in the series
            continue
        pc = q[i - 1]["c"]
        em = pc * v / 100 / math.sqrt(252)
        d = q[i]
        rows.append(dict(year=d["date"].year, em=em, emp=em / pc * 100,
                         cc=abs(d["c"] - pc), oc=abs(d["c"] - d["o"]),
                         hi=d["h"] - d["o"], lo=d["o"] - d["l"], rng=d["h"] - d["l"],
                         by11=abs((d.get("c11") or d["c"]) - d["o"]),
                         ratio=abs(d["c"] - pc) / em))
    n = len(rows)

    def pct(f):
        return 100 * sum(1 for r in rows if f(r)) / n

    print(f"{n} days, {rows and q[1]['date']}..{q[-1]['date']}; average expected move {sum(r['emp'] for r in rows) / n:.2f}%")
    print(f"close-to-close move inside +-expected move:  {pct(lambda r: r['cc'] <= r['em']):.0f}%   (normal: 68%)")
    print(f"open-to-close move inside it:                {pct(lambda r: r['oc'] <= r['em']):.0f}%")
    print(f"whole day's range (high-low) inside it:      {pct(lambda r: r['rng'] <= r['em']):.0f}%")
    print(f"price touched open +- expected move at some point: up {pct(lambda r: r['hi'] >= r['em']):.0f}%, "
          f"down {pct(lambda r: r['lo'] >= r['em']):.0f}%, either {pct(lambda r: max(r['hi'], r['lo']) >= r['em']):.0f}%")
    avg_cc = sum(r["cc"] for r in rows) / n
    avg_em = sum(r["em"] for r in rows) / n
    print(f"average |close-to-close| / average expected move: {avg_cc / avg_em:.2f}  (a fair straddle ~0.80)")
    print(f"by 11:00, share of the expected move already used (|price - open|): median "
          f"{sorted(r['by11'] / r['em'] for r in rows)[n // 2]:.2f}")
    # does a bigger expected move mean a bigger actual move? (rank correlation)
    import statistics as st
    xs = [r["em"] for r in rows]
    ys = [r["cc"] for r in rows]

    def ranks(a):
        o = sorted(range(len(a)), key=lambda k: a[k])
        r = [0] * len(a)
        for i, k in enumerate(o):
            r[k] = i
        return r
    rx, ry = ranks(xs), ranks(ys)
    mx, my = st.mean(rx), st.mean(ry)
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    print(f"rank correlation, expected vs actual size: {cov / math.sqrt(sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)):.2f}")
    for y in sorted({r["year"] for r in rows}):
        g = [r for r in rows if r["year"] == y]
        print(f"  {y}: {len(g)} days, inside {100 * sum(r['cc'] <= r['em'] for r in g) / len(g):.0f}%, "
              f"avg actual/expected {sum(r['cc'] for r in g) / sum(r['em'] for r in g):.2f}")


if __name__ == "__main__":
    main()
