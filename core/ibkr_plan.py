"""The IBKR exit structure and the decisions around it, as pure functions (no IBKR, no clock).

Proven on the IBKR paper account (1 Dec 2026): exits attached to a parent BUY are forced to its full size, so
after a plain BUY fills, each contract gets its own 1-contract sell orders in linked one-cancels-all groups:

    3 contracts   A {PT1 limit, stop}   B {PT2 limit, stop}   C {runner stop}
    2 contracts   A {PT1 limit, stop}   C {runner stop}
    1 contract    C {stop}

IBKR does NOT stop Jarvis putting more stops on a contract than it holds (paper: 4 stops on 1 contract were all
accepted), so the stop count is kept at or below the contracts held here, by Jarvis.
"""

from __future__ import annotations

from core.trade_rules import up

STOPS = ("STP", "TRAIL")


def exit_orders(n: int, avg: float, stop_pct: float, cfg: dict, tag: str) -> list[dict]:
    """The exits for n contracts bought at avg (stop_pct a fraction, e.g. 0.15). `place` actions without key/con_id."""
    tick = cfg["tick"]
    stop = up(avg * (1 - stop_pct), tick)
    pt1, pt2 = up(avg * (1 + cfg["pt1"]), tick), up(avg * (1 + cfg["pt2"]), tick)

    def o(role, typ, price, grp):
        return {"act": "place", "role": role, "type": typ, "qty": 1, "price": price, "trail_pct": None,
                "trail_stop": None, "oca": tag + grp}
    out = []
    if n >= 2:
        out += [o("PT1", "LMT", pt1, "A"), o("stopA", "STP", stop, "A")]
    if n >= 3:
        out += [o("PT2", "LMT", pt2, "B"), o("stopB", "STP", stop, "B")]
    return out + [o("runner", "STP", stop, "C")]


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
    """Roles to cancel so the stops left (STP/TRAIL) are at most what's held: group B (PT2 + its stop) first, then
    group A (PT1 + its stop); the runner's last. exits: live Jarvis exits, {"role","type"}."""
    stops = sum(1 for e in exits if e["type"] in STOPS)
    have = {e["role"] for e in exits}
    out = []
    extras = tuple(r for r in sorted(have) if r.startswith("extra"))
    for group in tuple((r,) for r in extras) + (("PT2", "stopB"), ("PT1", "stopA"), ("runner", "trail")):
        if stops <= held:
            break
        drop = [r for r in group if r in have]
        stops -= sum(1 for e in exits if e["role"] in drop and e["type"] in STOPS)
        out += drop
    return out


def trail_switch_due(avg: float, bid_high: float, cfg: dict) -> bool:
    """Is it time to hand the runner to an IBKR 10% trailing stop? With a proven initial trail price (trail_initial_ok)
    at +20%; otherwise once high x 0.90 is already at the +10% lock (+22.3%), so the trail never starts below it."""
    if cfg["ibkr"]["trail_initial_ok"]:
        return bid_high >= avg * (1 + cfg["trail_start"]) - 1e-9
    return bid_high * (1 - cfg["trail_wide"]) >= avg * (1 + cfg["lock"]) - 1e-9
