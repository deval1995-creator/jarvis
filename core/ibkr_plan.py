"""The IBKR exit structure and the decisions around it, as pure functions (no IBKR, no clock).

Deval's rules (3 Dec 2026): always 2 contracts, two separate 1-contract groups, linked one-cancels-all at IBKR:

    A          {target +20% limit, stop -15%}
    B (runner) {target +40% limit, stop -15%}      after A's target fills, B's stop moves to the entry price

Any other size (his own buy of 1 or 3): a -15% stop on each contract, no targets (never left unprotected).
Exits attached to a parent BUY can't be used: IBKR forces them to the parent's full size (paper, 1 Dec).
IBKR does NOT stop Jarvis putting more stops on a contract than it holds (paper: 4 stops on 1 contract were all
accepted), so the stop count is kept at or below the contracts held here, by Jarvis.
"""

from __future__ import annotations

from core.trade_rules import up

STOPS = ("STP", "TRAIL")


def exit_orders(n: int, avg: float, stop_pct: float, cfg: dict, tag: str) -> list[dict]:
    """The exits for n contracts bought at avg (stop_pct a fraction, e.g. 0.15). `place` actions without key/con_id."""
    tick, ib = cfg["tick"], cfg["ibkr"]
    stop = up(avg * (1 - stop_pct), tick)

    def o(role, typ, price, grp):
        return {"act": "place", "role": role, "type": typ, "qty": 1, "price": price, "trail_pct": None,
                "trail_stop": None, "oca": tag + grp}
    if n == 2:
        return [o("PT1", "LMT", up(avg * (1 + ib["target_a"]), tick), "A"), o("stopA", "STP", stop, "A"),
                o("PT2", "LMT", up(avg * (1 + ib["target_b"]), tick), "B"), o("runner", "STP", stop, "B")]
    return [o("runner", "STP", stop, "C")] + [o(f"extra{k}", "STP", stop, f"E{k}") for k in range(1, max(1, n))]


def protect_decision(held: float, his_buy_remaining: float, sells: list[dict],
                     fills: list[tuple[float, float]]) -> tuple[str, str | dict]:
    """Should Jarvis add exits to a position Deval bought himself? Called only for HIS BUY executions (a sale is never
    a reason: the 1 Dec 15:07 bug). sells: working SELL orders on the contract, {"ref","type","qty"}.
    fills: his BUY fills for this position, (qty, price). Returns ('protect', {n, avg}) | ('wait', why) | ('leave', why)."""
    if held <= 0:
        return "leave", "no long position"
    if his_buy_remaining > 0:
        return "wait", f"his order still has {his_buy_remaining:g} to fill"
    if any(s["ref"] != "jarvis" for s in sells):
        return "leave", "he has his own sell order on it"
    if sells:
        return "leave", "already protected by Jarvis (a later buy is not re-protected)"
    if held > 3:
        return "leave", f"{held:g} contracts: more than 3"
    q = sum(x for x, _ in fills)
    if q < held:
        return "wait", "fills not all seen yet"
    avg = round(sum(x * p for x, p in fills) / q + 1e-9, 2)
    return "protect", {"n": int(held), "avg": avg}


def shrink_to(held: float, exits: list[dict]) -> list[str]:
    """Roles to cancel so the stops left (STP/TRAIL) are at most what's held: extra stops first, then group A
    (target A + its stop); the runner's group B last. exits: live Jarvis exits, {"role","type"}."""
    stops = sum(1 for e in exits if e["type"] in STOPS)
    have = {e["role"] for e in exits}
    out = []
    extras = tuple(r for r in sorted(have) if r.startswith("extra"))
    for group in tuple((r,) for r in extras) + (("PT1", "stopA"), ("PT2", "runner")):
        if stops <= held:
            break
        drop = [r for r in group if r in have]
        stops -= sum(1 for e in exits if e["role"] in drop and e["type"] in STOPS)
        out += drop
    return out
