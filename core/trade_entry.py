"""The entry ticket: the only way Jarvis buys, and only on Deval's Confirm click on the HUD.

Deval picks CALL or PUT and a stop % (default 15); always 2 contracts (his rules, 3 Dec 2026). The ticket is for
today's QQQ call (or put) with the HIGHEST ask from $2.50 to $3.30, never above $3.30 (his rule); asks come from IBKR's
live quotes for a window of strikes (core/ibkr.py watch_chain), else TradingView's. Priced from that ask:

    stop = ask - stop%  (rounded up)   target A = ask + 20%   target B = ask + 40%
    risk = (ask - stop) x 2 x 100   (the card's figures; the exits are priced from the actual fill)

A preview hands back a single-use token that lasts 10 s and is bound to that preview (symbol,
contracts, stop %). Confirm re-checks every rule against the latest reading, prices the legs
again from the ask then with the same percentages (refused if the ask moved more than 5% from the
preview's), then returns the IBKR entry: one market BUY for the contracts, through the IBKR
API (core/ibkr.py). The exits are priced from the actual fill by the IBKR trade manager
(core/ibkr_trade.py), not from the ask.

Refused unless: the account can be seen (a fresh TradingView reading, for the prices), IBKR is
connected to the right account, it's a market day between 09:30 ET and the time exit, and there
is no QQQ option position (TradingView or IBKR), no QQQ option order and no entry working.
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
CHAIN_FRESH_S = 5.0    # an IBKR quote older than this isn't used to pick or price the ticket
ASK_MOVE = 0.05        # confirm refuses if the ask moved more than this (a fraction) since the preview
FRESH_S = 25.0         # a reading older than this is too old to buy on (the watcher re-sends every 20 s)
STOP_PCT = (1, 50)     # the stop % the ticket accepts
SIDES = ("call", "put")
OPENS = (9, 30)


def atm_symbol(side: str, qqq_last: float, day: date) -> str:
    """Today's at-the-money QQQ option: $1 strikes, a half rounds up (656.4 -> 656, 655.5 -> 656)."""
    strike = math.floor(qqq_last + 0.5)
    return f"OPRA:QQQ{day:%y%m%d}{'C' if side == 'call' else 'P'}{strike}.0"


def is_family(symbol: str) -> bool:
    """A QQQ option (any strike or expiry)."""
    return str(symbol).startswith("OPRA:QQQ")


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

    def preview(self, side, qty, stop_pct, snap: dict, now: float, pending: dict | None = None,
                ibkr: dict | None = None, chain: dict | None = None) -> dict:
        self.tickets.clear()  # one ticket at a time: a new preview voids the last
        if stop_pct is None:
            stop_pct = self.stop_pct_default()
        if side not in SIDES:
            return {"error": "Pick a call or a put."}
        if isinstance(qty, bool) or not isinstance(qty, int) or qty != 2:
            return {"error": "An entry is always 2 contracts."}
        if isinstance(stop_pct, bool) or not isinstance(stop_pct, (int, float)) or not STOP_PCT[0] <= stop_pct <= STOP_PCT[1]:
            return {"error": f"The stop must be {STOP_PCT[0]}% to {STOP_PCT[1]}% below the ask."}
        err = self._refusal(snap, now, pending, ibkr)
        if err:
            return {"error": err}
        symbol, ask, err = self._pick(side, self._book(snap, chain, now), now)
        if err:
            return {"error": err}
        stop, pt1, pt2 = self._prices(ask, qty, stop_pct)
        if stop >= ask:
            return {"error": "That stop is at the ask; widen it."}
        token = secrets.token_urlsafe(16)
        bid = self._num((self._book(snap, chain, now).get(symbol) or {}).get("bid"))
        t = {"token": token, "symbol": symbol, "name": self._name(symbol), "qty": qty, "bid": bid, "ask": ask, "stop": stop,
             "pt1": pt1, "pt2": pt2, "risk": round((ask - stop) * qty * 100, 2)}
        self.tickets[token] = {**t, "side": side, "stop_pct": stop_pct, "at": now}
        return t

    def confirm(self, token: str, snap: dict, now: float, pending: dict | None = None,
                ibkr: dict | None = None, chain: dict | None = None) -> tuple[dict | None, str | None]:
        """The IBKR entry {"contract", "qty", "stop_pct" (a fraction), "req"}, or why not."""
        t = self.tickets.pop(str(token), None)  # single use, whatever happens next
        if t is None or not 0 <= now - t["at"] <= TOKEN_TTL_S:
            return None, "ticket expired"
        err = self._refusal(snap, now, pending, ibkr)  # every rule again, against the reading now
        if err:
            return None, err
        symbol = t["symbol"]  # the contract on the card he confirmed
        # his choice was percentages: price from the ask now, unless it moved too far from the card he saw
        ask = self._ask(symbol, self._book(snap, chain, now))
        if ask is None or abs(ask - t["ask"]) > ASK_MOVE * t["ask"] + 1e-9:
            return None, "Price moved, preview again."
        lo, hi = self._band()
        if not lo - 1e-9 <= ask <= hi + 1e-9:
            return None, f"{self._name(symbol)} is now {ask:.2f}, outside ${lo:.2f}-${hi:.2f}. Preview again."
        stop, _, _ = self._prices(ask, t["qty"], t["stop_pct"])
        if stop >= ask:
            return None, "Price moved, preview again."
        c = contract(symbol)
        if c["kind"] != "option":
            return None, "IBKR entries are QQQ options only."
        con_id = (self._book(snap, chain, now).get(symbol) or {}).get("con_id")  # known from IBKR's quotes: no lookup
        entry = {"contract": {"con_id": con_id, "expiry": "20" + c["expiry"], "right": "C" if c["right"] == "call" else "P",
                              "strike": float(c["strike"])},
                 "qty": t["qty"], "stop_pct": t["stop_pct"] / 100, "req": f"enter-{next(self._req)}"}
        self.entry = entry
        return entry, None

    def watch_symbols(self, snap: dict, now: float) -> list[str] | None:
        """What the ticket needs quoted: today's ATM call and put (plus the paper test symbol).
        [] while QQQ's own price isn't known yet (watching [] still streams QQQ)."""
        if snap.get("status") != "ok":
            return None
        last = ((snap.get("quotes") or {}).get(QQQ) or {}).get("last")
        day = datetime.fromtimestamp(now, ET).date()
        return [atm_symbol(s, last, day) for s in SIDES] if isinstance(last, (int, float)) and last > 0 else []

    def card(self, snap: dict, now: float, chain: dict | None = None) -> dict | None:
        """The open preview, re-priced from the live ask (Confirm prices the exits from the ask at that moment),
        with why Confirm would refuse it now. None when no preview is open."""
        t = next(iter(self.tickets.values()), None)
        if t is None or not 0 <= now - t["at"] <= TOKEN_TTL_S:
            return None
        book = self._book(snap, chain, now)
        q = book.get(t["symbol"]) or {}
        ask = self._ask(t["symbol"], book)
        out = {"token": t["token"], "bid": self._num(q.get("bid")), "ask": ask,
               "stop": None, "pt1": None, "pt2": None, "risk": None, "warn": None}
        if ask is None:
            out["warn"] = "No live price for this contract."
            return out
        stop, pt1, pt2 = self._prices(ask, t["qty"], t["stop_pct"])
        out.update(stop=stop, pt1=pt1, pt2=pt2, risk=round((ask - stop) * t["qty"] * 100, 2))
        lo, hi = self._band()
        if abs(ask - t["ask"]) > ASK_MOVE * t["ask"] + 1e-9:
            out["warn"] = f"Moved more than 5% from {t['ask']:.2f}; preview again."
        elif not lo - 1e-9 <= ask <= hi + 1e-9:
            out["warn"] = f"Now outside ${lo:.2f}-${hi:.2f}; preview again."
        elif stop >= ask:
            out["warn"] = "Stop at the ask; preview again."
        return out

    def quotes(self, snap: dict, now: float, chain: dict | None = None) -> list[dict]:
        """What the ticket shows: the call and the put it would pick now (highest ask in the band), bid and ask."""
        book = self._book(snap, chain, now)
        out = []
        if not any(contract(k)["kind"] == "option" for k in book):
            return out  # no option prices yet
        for side in SIDES:
            sym, ask, _ = self._pick(side, book, now)
            if sym:
                out.append({"side": side, "name": self._name(sym), "bid": book[sym].get("bid"), "ask": ask})
            else:
                lo, hi = self._band()
                out.append({"side": side, "name": f"no {side} at ${lo:.2f}-${hi:.2f}", "bid": None, "ask": None})
        return out

    def _band(self) -> tuple[float, float]:
        ib = self.cfg["ibkr"]
        return ib["entry_ask_min"], ib["entry_ask_max"]

    def _book(self, snap: dict, chain: dict | None, now: float) -> dict:
        """Today's QQQ option quotes {symbol: {"bid","ask"}}: TradingView's, overridden by IBKR's fresh ones."""
        day = datetime.fromtimestamp(now, ET).strftime("%y%m%d")
        book = {s: q for s, q in (snap.get("quotes") or {}).items() if str(s).startswith(f"OPRA:QQQ{day}") and q}
        for s, q in (chain or {}).items():
            if str(s).startswith(f"OPRA:QQQ{day}") and now - q.get("at", 0) <= CHAIN_FRESH_S:
                book[s] = q
        return book

    def _pick(self, side: str, book: dict, now: float) -> tuple[str | None, float | None, str | None]:
        """Today's call (or put) with the highest ask from the band's low to its high; never above it."""
        lo, hi = self._band()
        right = "C" if side == "call" else "P"
        asks = []
        for sym, q in book.items():
            c = contract(sym)
            a = self._num(q.get("ask"))
            if c["kind"] == "option" and c["right"][:1].upper() == right and a:
                asks.append((a, sym))
        ok = [(a, s) for a, s in asks if lo - 1e-9 <= a <= hi + 1e-9]
        if ok:
            a, s = max(ok, key=lambda x: (x[0], -abs(float(contract(x[1])["strike"]))))
            return s, a, None
        if not asks:
            return None, None, f"No prices for today's QQQ {side}s yet. Try again in a moment."
        a, s = min(asks, key=lambda x: min(abs(x[0] - lo), abs(x[0] - hi)))
        return None, None, (f"No QQQ {side} is priced ${lo:.2f}-${hi:.2f} right now (nearest: {self._name(s)} at "
                            f"{a:.2f}).")

    @staticmethod
    def _num(x):
        return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0 else None

    def _prices(self, ask: float, qty: int, stop_pct: float) -> tuple[float, float, float]:
        """(stop, target A, target B) from an ask: the stop % below it, +20% / +40% above it (his rules)."""
        tick, ib = self.cfg["tick"], self.cfg["ibkr"]
        stop = up(ask * (1 - stop_pct / 100), tick)
        return stop, up(ask * (1 + ib["target_a"]), tick), up(ask * (1 + ib["target_b"]), tick)

    def blocked(self, snap: dict | None, now: float, pending: dict | None = None,
                ibkr: dict | None = None) -> str | None:
        """Why a preview would be refused right now (the same check Confirm runs), or None. The HUD shows it."""
        return self._refusal(snap, now, pending, ibkr)

    # ---------- the rules ----------

    def _refusal(self, snap: dict, now: float, pending: dict | None, ibkr: dict | None = None) -> str | None:
        """ibkr: the watcher's view of the IBKR connection {"state","up","why","holding"} (None: not checked here)."""
        if ibkr is not None:
            if ibkr.get("state") == "off":
                return 'IBKR entries are off: turn on "ibkr" in trade_rules.json.'
            if not ibkr.get("up"):
                return f"IBKR isn't connected ({ibkr.get('why') or 'no connection'})."
            if ibkr.get("holding"):
                return "You already have a QQQ option position or order at IBKR."
        if not snap or snap.get("status") != "ok":
            return "I can't see your account right now."
        seen = snap.get("at")
        if not isinstance(seen, (int, float)) or now - seen / 1000 > FRESH_S:
            return "My reading of your account is out of date."
        d = datetime.fromtimestamp(now, ET)
        x = exit_dt(self.cfg, now)
        if not is_market_day(d.date()) or x is None:
            return "The market is closed today."
        if (d.hour, d.minute) < OPENS:
            return "The market isn't open yet."
        if d >= x:
            return f"It's past the {x:%H:%M} exit; no new entries today."
        if any(is_family(p.get("symbol")) and p.get("qty") for p in snap.get("positions") or []):
            return "You already have a QQQ option position."
        if pending is not None:
            return "An entry is already working."
        if any(is_family(o.get("symbol")) and o.get("side") == "buy" for o in snap.get("working") or []):
            return "A QQQ option buy is already working."
        return None

    def _symbol(self, side: str, snap: dict, now: float) -> tuple[str | None, str | None]:
        last = ((snap.get("quotes") or {}).get(QQQ) or {}).get("last")
        if not isinstance(last, (int, float)) or last <= 0:
            return None, "No QQQ price yet. Try again in a moment."
        return atm_symbol(side, last, datetime.fromtimestamp(now, ET).date()), None

    @staticmethod
    def _ask(symbol: str, book: dict) -> float | None:
        ask = (book.get(symbol) or {}).get("ask")
        return float(ask) if isinstance(ask, (int, float)) and not isinstance(ask, bool) and ask > 0 else None

    @staticmethod
    def _name(symbol: str) -> str:
        c = contract(symbol)
        if c["kind"] != "option":
            return symbol
        return f"{c['root']} {c['strike']} {c['right'].title()} (today)"
