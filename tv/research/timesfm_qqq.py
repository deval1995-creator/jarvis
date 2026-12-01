"""Zero-shot TimesFM-3 on QQQ: does it call direction or size of the next move better than simple rules?

    <timesfm venv python> tv/research/timesfm_qqq.py <bars.json> <horizons, e.g. 15,30> <every N bars> [since YYYY-MM-DD]

Only data after the model's release (31 Aug 2026) is scored, so it can't have seen it in training.
Context: the last 512 regular-session closes (days joined), as log prices. At each decision time the model
forecasts H bars ahead; scored against what QQQ actually did.
"""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np

ET = ZoneInfo("America/New_York")
CTX = 512


def load(path, since):
    rows = []
    for t, o, h, l, c, v in json.load(open(path))["bars"]:
        dt = datetime.fromtimestamp(t, ET)
        m = dt.hour * 60 + dt.minute
        if 570 <= m < 960:
            rows.append((dt, m, o, c))
    return rows


def spearman(a, b):
    ra, rb = np.argsort(np.argsort(a)), np.argsort(np.argsort(b))
    return float(np.corrcoef(ra, rb)[0, 1])


def main():
    path, hs, every = sys.argv[1], [int(x) for x in sys.argv[2].split(",")], int(sys.argv[3])
    since = sys.argv[4] if len(sys.argv) > 4 else "2026-09-01"
    rows = load(path, since)
    logc = np.log(np.array([r[3] for r in rows], dtype=np.float64))
    step = round((rows[1][0] - rows[0][0]).total_seconds() / 60)
    # decision points: scored days only, from 9:45 until H bars before 15:30, every `every` bars
    day_open = {}
    for i, r in enumerate(rows):
        day_open.setdefault(r[0].date(), (i, r[2]))
    from timesfm3 import TimesFM3Evaluator, ModelConfig

    fc = TimesFM3Evaluator(ModelConfig(checkpoint_path="google/timesfm-3.0-pytorch", per_core_batch_size=64, device="cuda"))
    print(f"{path}: {step}m bars, scoring from {since}")
    for H in hs:
        pts = [i for i, r in enumerate(rows) if i >= CTX and str(r[0].date()) >= since and r[1] >= 585
               and r[1] + (H + 1) * step <= 930 and (r[1] - 585) // step % every == 0
               and i + H < len(rows) and rows[i + H][0].date() == r[0].date()]
        ctx = [logc[i - CTX + 1:i + 1].astype(np.float32) for i in pts]
        outs = list(fc.predict_batch(ctx, horizon=H, return_quantiles=True, use_symmetric_averaging=False, make_positive=False))
        pred = np.array([o.forecast[H - 1] for o in outs]) - np.array([logc[i] for i in pts])
        q10 = np.array([o.quantiles[H - 1][0] for o in outs]) - np.array([logc[i] for i in pts])
        q90 = np.array([o.quantiles[H - 1][8] for o in outs]) - np.array([logc[i] for i in pts])
        act = np.array([logc[i + H] - logc[i] for i in pts])
        mom = np.array([logc[i] - logc[i - H] for i in pts])
        dayd = np.array([logc[i] - math.log(day_open[rows[i][0].date()][1]) for i in pts])
        rv = np.array([np.std(np.diff(logc[i - 30:i + 1])) * math.sqrt(H) for i in pts])
        ok = act != 0

        def acc(sig, mask=None):
            m = ok & (sig != 0) if mask is None else ok & (sig != 0) & mask
            return f"{100 * np.mean(np.sign(sig[m]) == np.sign(act[m])):4.1f}% (n {m.sum()})" if m.any() else "n 0"

        big = np.abs(pred) >= np.quantile(np.abs(pred), 0.75)
        sure = (q10 > 0) | (q90 < 0)
        days = len({rows[i][0].date() for i in pts})
        print(f"\nHorizon {H} bars ({H * step} min), {len(pts)} forecasts over {days} days")
        print(f"  direction right: TimesFM {acc(pred)} | momentum {acc(mom)} | opposite of momentum {acc(-mom)} | day's direction {acc(dayd)}")
        print(f"  TimesFM, its biggest 25% calls: {acc(pred, big)} | whole 10-90% range one side: {acc(pred, sure)}")
        inside = np.mean((act >= q10) & (act <= q90))
        print(f"  10-90% range contained the actual move {100 * inside:.0f}% of the time (80% if calibrated)")
        print(f"  size of the move (rank corr. with |actual|): TimesFM range width {spearman(q90 - q10, np.abs(act)):.2f} | "
              f"recent realised vol {spearman(rv, np.abs(act)):.2f}")
        print(f"  avg |forecast| {np.mean(np.abs(pred)) * 100:.3f}% vs avg |actual| {np.mean(np.abs(act)) * 100:.3f}%")


if __name__ == "__main__":
    main()
