"""The entry ticket: the only way Jarvis buys, and only on Deval's Confirm click on the HUD.

Deval picks CALL or PUT, 2 or 3 contracts and a stop % (default 15). The ticket is for today's
at-the-money QQQ option (strike nearest QQQ's last price) and is priced from its ask:

    stop = ask - stop%  (rounded up)   PT1 = ask + 10%   PT2 = ask + 20% (3 contracts)
    risk = (ask - stop) x contracts x 100

A preview hands back a single-use token that lasts 10 s and is bound to that preview (symbol,
contracts, stop %). Confirm re-checks every rule against the latest reading, prices the legs
again from the ask then with the same percentages (refused if the ask moved more than 5% from the
preview's), then builds the `enter` command for tv/trades.mjs: one market order per contract,
each with its own stop, the first with PT1 as its take-profit, the second (of 3) with PT2, the
last (the runner) stop only.
Everything is checked here in Python. tv/trades.mjs re-checks all of it before it places
anything, except the confirm token: only Python sees the HUD, so the token is checked here alone.

Refused unless: the account can be seen (a fresh reading), the broker is allowed, it's a market
day between 09:30 ET and the time exit, there is no QQQ option position and no entry working.
There is no Claude tool for this: only the HUD button and its API endpoint.
"""

from __future__ import annotations

import itertools
import math
import secrets
from datetime import date, datetime

from core.scheduler import ET, is_market_day
from core.trade_rules import exit_dt, up
from core.trades import contract

QQQ = "NASDAQ:QQQ"
TOKEN_TTL_S = 10.0     # a preview's token is good for this long, once
ASK_MOVE = 0.05        # confirm refuses if the ask moved more than this (a fraction) since the preview
FRESH_S = 25.0         # a reading older than this is too old to buy on (the watcher re-sends every 20 s)
STOP_PCT = (1, 50)     # the stop % the ticket accepts
SIDES = ("call", "put")
OPENS = (9, 30)


def atm_symbol(side: str, qqq_last: float, day: date) -> str:
    """Today's at-the-money QQQ option: $1 strikes, a half rounds up (656.4 -> 656, 655.5 -> 656)."""
    strike = math.floor(qqq_last + 0.5)
    return f"OPRA:QQQ{day:%y%m%d}{'C' if side == 'call' else 'P'}{strike}.0"


def is_family(symbol: str, test_symbol: str | None) -> bool:
    """A QQQ option (any strike or expiry), or the paper test symbol."""
    return str(symbol).startswith("OPRA:QQQ") or (test_symbol is not None and symbol == test_symbol)


class TicketDesk:
    """Previews tickets and turns a confirmed one into the `enter` command."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.tickets: dict[str, dict] = {}
        self.entry: dict | None = None    # the last confirmed entry (for the watcher to keep as pending)
        self._req = itertools.count(1)

    # ---------- public ----------

    def stop_pct_default(self) -> float:
        """The ticket's default stop, in percent (config "entry_stop_pct", a fraction)."""
        return round(self.cfg["entry_stop_pct"] * 100, 6)

    def preview(self, side, qty, stop_pct, snap: dict, now: float, pending: dict | None = None) -> dict:
        self.tickets.clear()  # one ticket at a time: a new preview voids the last
        if stop_pct is None:
            stop_pct = self.stop_pct_default()
        if side not in SIDES:
            return {"error": "Pick a call or a put."}
        if isinstance(qty, bool) or not isinstance(qty, int) or qty not in (2, 3):
            return {"error": "An entry is 2 or 3 contracts."}
        if isinstance(stop_pct, bool) or not isinstance(stop_pct, (int, float)) or not STOP_PCT[0] <= stop_pct <= STOP_PCT[1]:
            return {"error": f"The stop must be {STOP_PCT[0]}% to {STOP_PCT[1]}% below the ask."}
        err = self._refusal(snap, now, pending)
        if err:
            return {"error": err}
        symbol, err = self._symbol(side, snap, now)
        if err:
            return {"error": err}
        ask = self._ask(symbol, snap)
        if ask is None:
            return {"error": f"No price for {self._name(symbol)} yet. Try again in a moment."}
        stop, pt1, pt2 = self._prices(ask, qty, stop_pct)
        if stop >= ask:
            return {"error": "That stop is at the ask; widen it."}
        token = secrets.token_urlsafe(16)
        t = {"token": token, "symbol": symbol, "name": self._name(symbol), "qty": qty, "ask": ask, "stop": stop,
             "pt1": pt1, "pt2": pt2, "risk": round((ask - stop) * qty * 100, 2)}
        self.tickets[token] = {**t, "side": side, "stop_pct": stop_pct, "at": now}
        return t

    def confirm(self, token: str, snap: dict, now: float, pending: dict | None = None) -> tuple[dict | None, str | None]:
        t = self.tickets.pop(str(token), None)  # single use, whatever happens next
        if t is None or not 0 <= now - t["at"] <= TOKEN_TTL_S:
            return None, "ticket expired"
        err = self._refusal(snap, now, pending)  # every rule again, against the reading now
        if err:
            return None, err
        symbol, err = self._symbol(t["side"], snap, now)
        if err:
            return None, err
        if symbol != t["symbol"]:
            return None, f"The at-the-money strike moved to {self._name(symbol)}. Preview again."
        # his choice was percentages: price the legs from the ask now, unless it moved too far from the card he saw
        ask = self._ask(symbol, snap)
        if ask is None or abs(ask - t["ask"]) > ASK_MOVE * t["ask"] + 1e-9:
            return None, "Price moved, preview again."
        stop, pt1, pt2 = self._prices(ask, t["qty"], t["stop_pct"])
        if stop >= ask:
            return None, "Price moved, preview again."
        legs = [("pt1", pt1)] + ([("pt2", pt2)] if t["qty"] == 3 else []) + [("runner", None)]
        req = f"enter-{next(self._req)}"
        x = exit_dt(self.cfg, now)
        cmd = {"cmd": "enter", "req": req, "symbol": symbol, "side": 1,
               "legs": [{"tp": tp, "stop": stop} for _, tp in legs],
               "test_symbol": self._test_symbol(snap), "exit_by": int(x.timestamp() * 1000) if x else None}
        self.entry = {"symbol": symbol, "name": t["name"], "qty": t["qty"],
                      "legs": [{"role": role, "tp": tp, "stop": stop} for role, tp in legs],
                      "stop_pct": t["stop_pct"], "ask": ask, "sent_at": now, "req": req}
        return cmd, None

    def watch_symbols(self, snap: dict, now: float) -> list[str] | None:
        """What the ticket needs quoted: today's ATM call and put (plus the paper test symbol).
        [] while QQQ's own price isn't known yet (watching [] still streams QQQ)."""
        if snap.get("status") != "ok":
            return None
        test = self._test_symbol(snap)
        last = ((snap.get("quotes") or {}).get(QQQ) or {}).get("last")
        day = datetime.fromtimestamp(now, ET).date()
        atm = [atm_symbol(s, last, day) for s in SIDES] if isinstance(last, (int, float)) and last > 0 else []
        return atm + ([test] if test else [])

    def quotes(self, snap: dict, now: float) -> list[dict]:
        """What the ticket shows quoted: today's ATM call and put (and the paper test symbol), bid and ask."""
        out = []
        test = self._test_symbol(snap)
        for sym in self.watch_symbols(snap, now) or []:
            q = (snap.get("quotes") or {}).get(sym) or {}
            side = "test" if sym == test else contract(sym).get("right", "")
            out.append({"side": side, "name": self._name(sym), "bid": q.get("bid"), "ask": q.get("ask")})
        return out

    def _prices(self, ask: float, qty: int, stop_pct: float) -> tuple[float, float, float | None]:
        """(stop, PT1, PT2 or None) from an ask: the stop % below it, the config's PT1/PT2 % above it."""
        tick = self.cfg["tick"]
        stop = up(ask * (1 - stop_pct / 100), tick)
        pt1 = up(ask * (1 + self.cfg["pt1"]), tick)
        pt2 = up(ask * (1 + self.cfg["pt2"]), tick) if qty == 3 else None
        return stop, pt1, pt2

    # ---------- the rules ----------

    def _refusal(self, snap: dict, now: float, pending: dict | None) -> str | None:
        if not snap or snap.get("status") != "ok":
            return "I can't see your account right now."
        seen = snap.get("at")
        if not isinstance(seen, (int, float)) or now - seen / 1000 > FRESH_S:
            return "My reading of your account is out of date."
        b = (snap.get("broker_id") or "").lower()
        if not b or not any(a.lower() in b for a in self.cfg["brokers"]):
            return f"Entries only go through {', '.join(self.cfg['brokers'])}, not {snap.get('broker')}."
        if any(m.lower() in b for m in self.cfg.get("entry_merging_brokers") or []):
            return (f"{snap.get('broker') or 'This broker'} keeps one bracket for the whole position, so the split entry "
                    "can't work there. Use IBKR.")
        d = datetime.fromtimestamp(now, ET)
        x = exit_dt(self.cfg, now)
        if not is_market_day(d.date()) or x is None:
            return "The market is closed today."
        if (d.hour, d.minute) < OPENS:
            return "The market isn't open yet."
        if d >= x:
            return f"It's past the {x:%H:%M} exit; no new entries today."
        test = self._test_symbol(snap)
        if any(is_family(p.get("symbol"), test) and p.get("qty") for p in snap.get("positions") or []):
            return "You already have a QQQ option position."
        if pending is not None:
            return "An entry is already working."
        if any(is_family(o.get("symbol"), test) and o.get("side") == "buy" for o in snap.get("working") or []):
            return "A QQQ option buy is already working."
        return None

    def _symbol(self, side: str, snap: dict, now: float) -> tuple[str | None, str | None]:
        test = self._test_symbol(snap)
        if test:
            return test, None
        last = ((snap.get("quotes") or {}).get(QQQ) or {}).get("last")
        if not isinstance(last, (int, float)) or last <= 0:
            return None, "No QQQ price yet. Try again in a moment."
        return atm_symbol(side, last, datetime.fromtimestamp(now, ET).date()), None

    def _test_symbol(self, snap: dict) -> str | None:
        """The paper test symbol: only ever on a paper broker."""
        test = self.cfg.get("entry_test_symbol")
        return test if test and "paper" in (snap.get("broker_id") or "").lower() else None

    @staticmethod
    def _ask(symbol: str, snap: dict) -> float | None:
        ask = ((snap.get("quotes") or {}).get(symbol) or {}).get("ask")
        return float(ask) if isinstance(ask, (int, float)) and not isinstance(ask, bool) and ask > 0 else None

    @staticmethod
    def _name(symbol: str) -> str:
        c = contract(symbol)
        if c["kind"] != "option":
            return symbol
        return f"{c['root']} {c['strike']} {c['right'].title()} (today)"
