"""Are you in a trade? Watches your broker positions through TradingView Desktop.

`tv/trades.mjs` streams TradingView's broker connection (Interactive Brokers): open
positions, working orders, today's fills and the daily P&L. This module turns those
readings into the HUD's Position panel and entry / exit announcements (written and
spoken). Orders through TradingView are only ever sent by the trade rules (core/trade_rules.py),
after Deval arms them for a trade. The HUD's entry ticket (core/trade_entry.py, only on his Confirm)
and auto-protect of his own buys go through the IBKR API (core/ibkr.py), managed by
core/ibkr_trade.py.

When it can't see your account (TradingView closed, broker disconnected), the panel
says so; it never shows "flat" for a blind spot.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import math
import os
import re
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path

from core.ibkr import IbkrLink
from core.scheduler import ET

log = logging.getLogger(__name__)
REPO = Path(__file__).resolve().parent.parent
WATCHER = REPO / "tv" / "trades.mjs"
STALE_SECONDS = 45  # no reading for this long = the watcher is stuck

# Contract multipliers (P&L per 1.00 move per contract). Options: 100.
FUTURES_MULT = {"NQ": 20, "MNQ": 2, "ES": 50, "MES": 5, "YM": 5, "MYM": 0.5, "RTY": 50, "M2K": 5, "CL": 1000, "MCL": 100,
                "GC": 100, "MGC": 10}

CRYPTO_EXCHANGES = {"COINBASE", "BINANCE", "BINANCEUS", "BITSTAMP", "KRAKEN", "BYBIT", "OKX", "BITFINEX", "GEMINI",
                    "CRYPTO", "CRYPTOCAP", "BITGET", "KUCOIN", "MEXC"}

STATUS_TEXT = {
    "no_tv": "Can't see positions: TradingView is closed",
    "loading": "Can't see positions: TradingView is still loading",
    "no_broker": "Can't see positions: TradingView isn't connected to your broker",
    "connecting": "Connecting to your broker…",
    "disconnected": "Can't see positions: the broker connection dropped",
    "error": "Can't see positions: TradingView gave an error",
    "stale": "Can't see positions: the trade watcher stopped answering",
    "starting": "Starting the trade watcher…",
}


# ---------- contracts ----------

def contract(symbol: str, name: str | None = None) -> dict:
    """What a symbol is, for speaking and for P&L: OPRA:QQQ261127P640.0 -> QQQ 640 put."""
    tick = (symbol or "").split(":")[-1]
    m = re.match(r"^([A-Z.]+)(\d{6})([CP])(\d+(?:\.\d+)?)$", tick)
    if m:
        strike = float(m.group(4))
        return {"kind": "option", "root": m.group(1), "right": "put" if m.group(3) == "P" else "call",
                "strike": f"{strike:g}", "expiry": m.group(2), "mult": 100}
    exch = (symbol or "").split(":")[0].upper() if ":" in (symbol or "") else ""
    cm = re.match(r"^([A-Z0-9]{2,10}?)(USDT|USDC|USD|EUR|BTC)$", tick)
    if cm and (exch in CRYPTO_EXCHANGES or cm.group(2) in ("USDT", "USDC")):
        return {"kind": "crypto", "root": cm.group(1), "mult": 1}
    fut = re.match(r"^(M?[A-Z]{1,3}?)(?:1!|[FGHJKMNQUVXZ]\d{2,4})$", tick)
    if fut and fut.group(1) in FUTURES_MULT:
        return {"kind": "future", "root": fut.group(1), "mult": FUTURES_MULT[fut.group(1)]}
    return {"kind": "stock", "root": tick or (name or "?"), "mult": 1}


def spoken_contract(symbol: str, qty: float, name: str | None = None) -> str:
    c = contract(symbol, name)
    n = int(qty) if float(qty).is_integer() else qty
    if c["kind"] == "option":
        return f"{n} {c['root']} {c['strike']} {c['right']}{'' if n == 1 else 's'}"
    if c["kind"] == "future":
        return f"{n} {c['root']} contract{'' if n == 1 else 's'}"
    if c["kind"] == "crypto":
        return f"{n} {c['root']}"
    return f"{n} {c['root']} share{'' if n == 1 else 's'}"


def money(x: float | None, spoken: bool = False) -> str:
    if x is None:
        return "–"
    v = round(x)
    if spoken:
        return ("plus " if v > 0 else "minus " if v < 0 else "") + f"{abs(v):,} dollars"
    return ("+" if v > 0 else "−" if v < 0 else "") + f"${abs(v):,}"


def price(x: float | None) -> str:
    return "–" if x is None else f"{x:.2f}"


# ---------- reading the snapshot ----------

def brackets(pos: dict, working: list[dict]) -> tuple[float | None, float | None]:
    """The stop and target protecting a position: its working exit orders."""
    exit_side = "sell" if pos["side"] == "long" else "buy"
    stop = target = None
    for o in working:
        if o["symbol"] != pos["symbol"] or o["side"] != exit_side:
            continue
        if o["type"] in ("stop", "stop_limit") and o.get("stop") is not None:
            stop = o["stop"]
        elif o["type"] == "limit" and o.get("limit") is not None:
            target = o["limit"]
    return stop, target


def day_trades(fills: list[dict]) -> int:
    """Round trips today: each time a symbol goes from flat to a position (assumes flat at the open)."""
    pos: dict[str, float] = {}
    trades = 0
    for f in sorted(fills, key=lambda f: (f.get("time") or 0, f.get("parent") is not None)):
        q = abs(f.get("filled") or f.get("qty") or 0) * (1 if f["side"] == "buy" else -1)
        before = pos.get(f["symbol"], 0)
        if before == 0 and q:
            trades += 1
        pos[f["symbol"]] = before + q
    return trades


def entry_time(pos: dict, fills: list[dict]) -> float | None:
    side = "buy" if pos["side"] == "long" else "sell"
    times = [f["time"] for f in fills if f["symbol"] == pos["symbol"] and f["side"] == side and f.get("time")]
    return max(times) / 1000 if times else None


def view(pos: dict, working: list[dict], fills: list[dict], seen_at: float) -> dict:
    c = contract(pos["symbol"], pos.get("name"))
    stop, target = brackets(pos, working)
    sign = 1 if pos["side"] == "long" else -1
    per_point = pos["qty"] * c["mult"] * sign
    now = pos.get("last")
    if now is None and pos.get("pl") is not None and pos.get("avg") is not None and per_point:
        now = round(pos["avg"] + pos["pl"] / per_point, 4)
    pl = pos.get("pl")
    if pl is None and now is not None and pos.get("avg") is not None:
        pl = (now - pos["avg"]) * per_point
    cost = (pos.get("avg") or 0) * pos["qty"] * c["mult"]
    return {
        "symbol": pos["symbol"], "name": pos.get("name") or pos["symbol"], "side": pos["side"], "qty": pos["qty"],
        "avg": pos.get("avg"), "now": now, "pl": pl, "pl_pct": (pl / cost) if pl is not None and cost else None,
        "stop": stop, "target": target,
        "at_stop": round((stop - pos["avg"]) * per_point, 2) if stop is not None and pos.get("avg") is not None else None,
        "at_target": round((target - pos["avg"]) * per_point, 2) if target is not None and pos.get("avg") is not None else None,
        "since": entry_time(pos, fills) or seen_at,
    }


# ---------- entries and exits ----------

EXIT_WAIT_S = 5.0  # how long a close waits for its fills to show before it's announced without a price


def fill_key(f: dict):
    return f.get("id") or (f.get("symbol"), f.get("time"), f.get("avg"), fill_qty(f))


def fill_qty(f: dict) -> float:
    return float(f.get("filled") or f.get("qty") or 0)


TICKET_PUSH_S = 0.25  # the ticket's prices go out at most this often (IBKR's own quote rate)

class Tracker:
    """Keeps the last reading and works out what changed."""

    def __init__(self):
        self.state: dict = {"status": "starting", "text": STATUS_TEXT["starting"], "positions": []}
        self.prev: dict[str, dict] | None = None  # symbol -> position, from the last good reading
        self.first_seen: dict[str, float] = {}
        self.updated = 0.0
        self.prev_fills: set = set()      # fills already seen at the last good reading
        self.pending_exits: dict[str, dict] = {}  # closed, but the fills that closed it haven't shown yet

    def update(self, snap: dict, now: float | None = None) -> list[dict]:
        now = now or time.time()
        self.updated = now
        status = snap.get("status")
        if status != "ok":
            self.state = {"status": status, "text": STATUS_TEXT.get(status, "Can't see positions"),
                          "broker": snap.get("broker"), "positions": self.state.get("positions", []) if status == "connecting" else [],
                          "error": snap.get("error")}
            return []  # never announce from a blind reading; the next good one is compared with the last good one
        working, fills = snap.get("working") or [], snap.get("fills") or []
        current = {p["symbol"]: p for p in snap.get("positions") or []}
        for s in current:
            self.first_seen.setdefault(s, now)
        events: list[dict] = []
        for s, pe in list(self.pending_exits.items()):  # an earlier close, now with its fills (or out of time)
            closing = self._closing_fills(pe["old"], fills, pe["seen"])
            if closing or now >= pe["until"]:
                events.append(self._exit(pe["old"], closing))
                del self.pending_exits[s]
        if self.prev is not None:
            for s, p in current.items():
                old = self.prev.get(s)
                if old is None or old["side"] != p["side"]:
                    if old is not None:
                        events.append(self._exit(old, self._closing_fills(old, fills, self.prev_fills)))
                    events.append(self._entry(p, working))
                elif p["qty"] != old["qty"]:
                    events.append(self._resize(old, p))
            for s, old in self.prev.items():
                if s not in current:
                    self.first_seen.pop(s, None)
                    closing = self._closing_fills(old, fills, self.prev_fills)
                    if closing:
                        events.append(self._exit(old, closing))
                    else:  # TradingView shows the position gone before the fill: wait a moment for it
                        self.pending_exits[s] = {"old": old, "seen": set(self.prev_fills), "until": now + EXIT_WAIT_S}
        self.prev = current
        self.prev_fills = {fill_key(f) for f in fills}
        views = [view(p, working, fills, self.first_seen.get(p["symbol"], now)) for p in current.values()]
        self.state = {"status": "ok", "broker": snap.get("broker"), "account": snap.get("account"),
                      "text": "In a trade" if views else "Flat", "positions": views,
                      "working": len(working), "daily_pnl": snap.get("daily_pnl"),
                      "unrealized_pnl": snap.get("unrealized_pnl"), "trades_today": day_trades(fills)}
        return events

    @staticmethod
    def _entry(p: dict, working: list[dict]) -> dict:
        stop, target = brackets(p, working)
        what = spoken_contract(p["symbol"], p["qty"], p.get("name"))
        parts = [f"{p['side']} {what} at {price(p.get('avg'))}"]
        if stop is not None:
            parts.append(f"stop {price(stop)}")
        if target is not None:
            parts.append(f"target {price(target)}")
        text = ", ".join(parts)
        warn = "" if stop is not None else " No stop is working."
        return {"kind": "entry", "symbol": p["symbol"], "title": "Trade opened", "text": text + "." + warn,
                "say": f"You're in, sir: {text}.{' There is no stop on it.' if warn else ''}", "level": "info" if stop else "warn"}

    @staticmethod
    def _resize(old: dict, p: dict) -> dict:
        verb = "Added to" if p["qty"] > old["qty"] else "Trimmed"
        what = spoken_contract(p["symbol"], p["qty"], p.get("name"))
        text = f"{verb} the position: now {p['side']} {what}, average {price(p.get('avg'))}"
        return {"kind": "resize", "title": "Position changed", "text": text + ".", "say": text + ", sir.", "level": "info",
                "symbol": p["symbol"], "down": p["qty"] < old["qty"]}

    @staticmethod
    def _closing_fills(old: dict, fills: list[dict], seen: set) -> list[dict]:
        """The new fills on the exit side that add up to the closed quantity, or [] if they haven't all shown yet."""
        exit_side = "sell" if old["side"] == "long" else "buy"
        new = [f for f in fills if f["symbol"] == old["symbol"] and f["side"] == exit_side and fill_key(f) not in seen
               and f.get("avg") is not None]
        done = sum(fill_qty(f) for f in new)
        return new if new and done >= float(old["qty"]) - 1e-9 else []

    @staticmethod
    def _exit(old: dict, closing: list[dict]) -> dict:
        """closing: the fills that closed it. Empty when they never showed: then TradingView's last P&L, no price."""
        last = closing[-1] if closing else None
        how = {"stop": "Stopped out", "stop_limit": "Stopped out", "limit": "Target hit"}.get((last or {}).get("type"), "Closed")
        what = spoken_contract(old["symbol"], old["qty"], old.get("name"))
        c = contract(old["symbol"], old.get("name"))
        pl, avg = None, None
        if closing:
            q = sum(fill_qty(f) for f in closing)
            avg = sum(f["avg"] * fill_qty(f) for f in closing) / q if q else last["avg"]
        if avg is not None and old.get("avg") is not None:
            pl = (avg - old["avg"]) * old["qty"] * c["mult"] * (1 if old["side"] == "long" else -1)
        elif old.get("pl") is not None:
            pl = old["pl"]
        at = f" at {price(avg)}" if avg is not None else ""
        text = f"{how}: {what}{at}" + (f", {money(pl)}" if pl is not None else "")
        say = f"{how}, sir: {what}{at}" + (f", {money(pl, spoken=True)}" if pl is not None else "") + "."
        return {"kind": "exit", "symbol": old["symbol"], "title": "Trade closed", "text": text + ".", "say": say,
                "level": "info" if (pl or 0) >= 0 else "warn"}


# ---------- the watcher process ----------

class TradeWatcher:
    """Runs tv/trades.mjs for as long as the Core runs; restarts it if it dies."""

    def __init__(self, broadcast: Callable[[dict], Awaitable[None]] | None = None,
                 announce: Callable[..., Awaitable[None]] | None = None, rules=None, ibkr=None, link=None):
        from core.ibkr_trade import IbkrTrader
        from core.trade_entry import TicketDesk
        from core.trade_rules import RuleBook

        self.tracker = Tracker()
        self.rules = rules or RuleBook()
        self.desk = TicketDesk(self.rules.cfg)  # the HUD's entry ticket (core/trade_entry.py)
        self.snap: dict = {"status": "starting"}  # the latest reading, whatever it says
        self.watching: list[str] | None = None  # what the `watch` command last asked to quote
        self.watch_sent_at = 0.0
        self._watch_req = itertools.count(1)
        self.broadcast = broadcast
        self.announce = announce
        self.proc: asyncio.subprocess.Process | None = None
        self.rules_failing: set[str] = set()  # rules calls that raised last time (said once, until that call works)
        # Ticket entries and auto-protect: the IBKR API (core/ibkr.py) and its trade manager (core/ibkr_trade.py)
        self.ibkr = ibkr or IbkrTrader(self.rules.cfg)
        self.link = link if link is not None else IbkrLink(self.rules.cfg, self._ibkr_push)
        self._ibq: asyncio.Queue = asyncio.Queue()
        self._quote_watched: int | None = None
        self._refused = ""  # why IBKR refused the last ticket buy
        self.chain: dict[str, dict] = {}  # IBKR's live quotes for a window of today's strikes, by TradingView symbol
        self._chain_centre: tuple | None = None
        self._chain_bc = 0.0  # last broadcast caused by a chain quote (they're frequent)
        self._ticket_bc = (0.0, "")  # (when, what) the ticket's prices were last pushed
        self._blocked_sent: object = object()  # the ticket's reason as last sent (nothing sent yet)

    def status(self, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        s = dict(self.tracker.state)
        if s.get("status") == "ok" and time.time() - self.tracker.updated > STALE_SECONDS:
            s = {"status": "stale", "text": STATUS_TEXT["stale"], "positions": []}
        s["updated"] = self.tracker.updated or None
        s["rules"] = self.rules.public()
        # pre-fills the ticket's stop %; the quotes are what the ticket shows (the ATM call and put, bid/ask);
        # blocked: why a preview would be refused now (the same check Confirm runs), or None
        s["ticket"] = {"stop_pct_default": self.desk.stop_pct_default(), "quotes": self._quotes(),
                       "card": self.desk.card(self.snap, now, self.chain),  # the open preview, live
                       "blocked": self.desk.blocked(self.snap, now, pending=self.ibkr.trade, ibkr=self.ibkr_view())}
        s["ibkr"] = {**self.ibkr.public(), "link": self.link.status()}
        return s

    def ibkr_view(self) -> dict:
        """What the ticket needs to know about IBKR."""
        st = self.link.status()
        return {"state": st["state"], "up": st["state"] == "up" and st["account_ok"],
                "why": st.get("why") or st["state"], "holding": self.ibkr.holding()}

    def _ibkr_symbol(self) -> str | None:
        """TradingView's symbol for the contract the IBKR manager holds (for its bid, and to keep the RuleBook off it)."""
        t = self.ibkr.trade
        c = t and t.get("contract")
        return self.link.tv_symbol(c) if c and c.get("con_id") else None

    def _ibkr_quiet_symbol(self) -> str | None:
        """The contract whose announcements are the IBKR manager's: the one it holds, and for 2 minutes after its trade
        ends (TradingView's tracker sees the close seconds later and would say "Closed" again, with a partial figure)."""
        now = time.time()  # the same clock as TradingView's tracker
        sym = self._ibkr_symbol()
        if sym:
            self._ibkr_recent = (sym, now + 120)
            return sym
        recent = getattr(self, "_ibkr_recent", None)
        return recent[0] if recent and now < recent[1] else None

    def _ibkr_push(self, ev: dict) -> None:
        """IbkrLink's callback: never waits, just queues."""
        self._ibq.put_nowait(ev)

    async def run_ibkr(self) -> None:
        """The IBKR side: the connection, its events and a 1 s tick (entry timeout, time exit, his cancels)."""
        link_task = asyncio.create_task(self.link.run())
        try:
            while True:
                try:
                    ev = await asyncio.wait_for(self._ibq.get(), 1.0)
                except asyncio.TimeoutError:
                    ev = None
                try:
                    await self.ibkr_step(ev)
                except Exception:
                    log.exception("ibkr step failed")
        finally:
            link_task.cancel()

    async def ibkr_step(self, ev: dict | None, now: float | None = None) -> None:
        now = now or time.time()
        if ev is not None and ev.get("kind") == "chain_quote":  # a strike's live quote: the ticket's prices
            sym = self.link.tv_symbol(ev)
            self.chain[sym] = {"bid": ev["bid"], "ask": ev["ask"], "at": now, "con_id": ev["con_id"]}
            self.ibkr.bids[ev["con_id"]] = ev["bid"] or self.ibkr.bids.get(ev["con_id"])
            if self.broadcast:  # the ticket's prices, as fast as IBKR sends them (~4/s), only when they change
                tk = {"quotes": self._quotes(), "card": self.desk.card(self.snap, now, self.chain)}
                key = json.dumps(tk, sort_keys=True, default=str)
                if key != self._ticket_bc[1] and now - self._ticket_bc[0] >= TICKET_PUSH_S:
                    self._ticket_bc = (now, key)
                    await self.broadcast({"type": "ticket", "ticket": tk})
            if self.broadcast and now - self._chain_bc >= 1.0:  # the full status, at most once a second
                self._chain_bc = now
                await self.broadcast({"type": "position", **self.status()})
            return
        before = json.dumps(self._public(), sort_keys=True, default=str)
        if ev is None:
            acts, events = self._rules_call(lambda n: self.ibkr.tick(n), now)
        else:
            acts, events = self._rules_call(lambda e: self.ibkr.on_event(e, now), ev)
            if ev.get("kind") == "link" and ev.get("state") == "up" and ev.get("account_ok"):
                try:
                    snap = await self.link.snapshot()
                    more_a, more_e = self._rules_call(lambda s: self.ibkr.reconcile(s, now), snap)
                    acts, events = acts + more_a, events + more_e
                except Exception:
                    log.exception("ibkr: reconcile failed")
        self._ibkr_quiet_symbol()  # remember the contract while its trade is still on
        await self._ibkr_send(acts)
        t = self.ibkr.trade
        cid = t and t["contract"].get("con_id")
        if cid and cid != self._quote_watched:
            self._quote_watched = cid
            try:
                await self.link.watch_quote(cid)
            except Exception:
                log.exception("ibkr: couldn't stream the option's quote")
        for e in events:
            await self._say(e)
        # the ticket's reason can change with time alone (09:30, the exit time, a reading going stale): send it
        blocked = self.desk.blocked(self.snap, now, pending=self.ibkr.trade, ibkr=self.ibkr_view())
        moved, self._blocked_sent = blocked != self._blocked_sent, blocked
        if self.broadcast and (events or moved or json.dumps(self._public(), sort_keys=True, default=str) != before):
            await self.broadcast({"type": "position", **self.status(now)})

    async def _ibkr_send(self, acts: list[dict]) -> None:
        for a in acts:
            log.info("ibkr: %s", a)
            if a["act"] == "need_orders":  # his position went up: read all open orders, then protect (or not)
                try:
                    snap = await self.link.snapshot()
                except Exception:
                    log.exception("ibkr: couldn't read the open orders")
                    continue
                more, events = self._rules_call(lambda s: self.ibkr.protect_position(a["con_id"], s, time.time()), snap)
                await self._ibkr_send(more)
                for e in events:
                    await self._say(e)
                continue
            try:
                await self.link.execute(a)
            except Exception as e:
                log.warning("ibkr: %s refused: %s", a.get("act"), e)
                if a["act"] == "buy":
                    self._refused = str(e)
                    for ev in self.ibkr.abandon(str(e)):
                        await self._say(ev)
                else:
                    await self._say({"title": "IBKR refused", "level": "warn",
                                     "text": f"Sir, IBKR refused an order ({a['act']}): {e}",
                                     "say": "Sir, IBKR refused one of my orders. Check your stops."})

    def _snap_time(self) -> float:
        """The time of TradingView's latest reading (what "today" means for the ticket), else now."""
        at = self.snap.get("at")
        return at / 1000 if isinstance(at, (int, float)) else time.time()

    def _quotes(self) -> list[dict]:
        return self.desk.quotes(self.snap, self._snap_time(), self.chain)

    def _chain_price(self) -> float | None:
        """QQQ's price implied by IBKR's own option quotes (strike + call - put, at the strike where they're closest).
        TradingView's QQQ last can be stale (before the open it's yesterday's), which would centre the window wrong."""
        now = self._snap_time()
        day = datetime.fromtimestamp(now, ET).strftime("%y%m%d")
        mids = {}
        for sym, q in self.chain.items():
            if not sym.startswith(f"OPRA:QQQ{day}") or now - q.get("at", 0) > 5.0:
                continue
            b, a = q.get("bid"), q.get("ask")
            if not (isinstance(a, (int, float)) and a > 0):
                continue
            right, strike = sym[len(f"OPRA:QQQ{day}")], float(sym[len(f"OPRA:QQQ{day}") + 1:])
            mids[(right, strike)] = (a + b) / 2 if isinstance(b, (int, float)) and b > 0 else a
        pairs = [(abs(mids[("C", k)] - mids[("P", k)]), k + mids[("C", k)] - mids[("P", k)])
                 for (r, k) in mids if r == "C" and ("P", k) in mids]
        return min(pairs)[1] if pairs else None

    async def _watch_chain(self, snap: dict) -> None:
        """Keep IBKR streaming a window of today's strikes around QQQ's price, for the ticket's $2.50-$3.30 pick."""
        last = self._chain_price() or ((snap.get("quotes") or {}).get("NASDAQ:QQQ") or {}).get("last")
        st = self.link.status()
        if not isinstance(last, (int, float)) or last <= 0 or st["state"] != "up":
            return
        k = math.floor(last + 0.5)
        expiry = datetime.fromtimestamp(self._snap_time(), ET).strftime("%Y%m%d")
        if self._chain_centre == (expiry, k):
            return
        self._chain_centre = (expiry, k)
        strikes = [("C", float(x)) for x in range(k - 3, k + 11)] + [("P", float(x)) for x in range(k - 10, k + 4)]
        try:
            await self.link.watch_chain(expiry, strikes)
        except Exception:
            log.exception("ibkr: couldn't stream the strike window")
            self._chain_centre = None

    async def handle(self, snap: dict) -> None:
        if snap.get("type") == "result" and str(snap.get("req", "")).startswith("watch-"):
            if not snap.get("ok"):
                self.watching = None  # ask again on the next reading
            return
        before = json.dumps(self._public(), sort_keys=True, default=str)
        if snap.get("type") == "result":  # an order command answered
            log.info("trade rules: result %s", snap)
            actions, rule_events = self._rules_call(self.rules.result, snap)
            events = []
        else:
            self.snap = snap
            await self._watch(snap)
            await self._watch_chain(snap)
            ibkr_sym = self._ibkr_symbol()
            rules_snap = snap
            if ibkr_sym:
                q = (snap.get("quotes") or {}).get(ibkr_sym) or {}
                if isinstance(q.get("bid"), (int, float)) and q["bid"] > 0:
                    cid = self.ibkr.trade["contract"]["con_id"]
                    b_acts, b_events = self._rules_call(lambda b: self.ibkr.on_bid(cid, b, time.time()), q["bid"])
                    await self._ibkr_send(b_acts)
                    for e in b_events:
                        await self._say(e)
                # the IBKR manager runs that contract: the RuleBook never sees it (the HUD still does)
                rules_snap = {**snap,
                              "positions": [p for p in snap.get("positions") or [] if p.get("symbol") != ibkr_sym],
                              "working": [o for o in snap.get("working") or [] if o.get("symbol") != ibkr_sym]}
            managed = self.rules.plan.symbol if self.rules.plan else None  # before the step, which may end the plan
            actions, rule_events = self._rules_call(self.rules.step, rules_snap)
            quiet = self._ibkr_quiet_symbol()

            def theirs(e: dict) -> bool:
                """The rules announce their own sales ("PT1 sold ..."), so don't also say "Trimmed the position";
                the IBKR manager announces everything about its contract."""
                if quiet and e.get("symbol") == quiet:
                    return True
                return bool(managed) and e.get("symbol") == managed and e["kind"] == "resize" and e.get("down")

            events = [e for e in self.tracker.update(snap) if not theirs(e)]
            offer = self.rules.offer
            for e in events:
                if e["kind"] == "entry" and offer and offer.get("allowed"):
                    e["text"] += " Arm the rules?"
                    e["say"] += " Shall I arm the rules?"
        await self._send(actions)
        for e in events + rule_events:
            await self._say(e)
        if self.broadcast and (events or rule_events or json.dumps(self._public(), sort_keys=True, default=str) != before):
            await self.broadcast({"type": "position", **self.status()})

    async def rules_action(self, action: str) -> dict:
        """Arm, disarm or decline the trade rules (from the panel's buttons or Jarvis's tool)."""
        err = None
        if action == "arm":
            actions, events, err = self.rules.arm()
        elif action == "disarm":
            actions, events = self.rules.disarm()
        elif action == "decline":
            self.rules.decline()
            actions, events = [], []
        else:
            return {"ok": False, "error": f"unknown action {action}"}
        await self._send(actions)
        for e in events:
            await self._say(e)
        if self.broadcast:
            await self.broadcast({"type": "position", **self.status()})
        return {"ok": err is None, "error": err, "rules": self.rules.public()}

    async def ticket(self, side, qty, stop_pct, now: float | None = None) -> dict:
        """The HUD's entry ticket: a preview with a single-use token (core/trade_entry.py)."""
        return self.desk.preview(side, qty, stop_pct, self.snap, now or time.time(), pending=self.ibkr.trade,
                                 ibkr=self.ibkr_view(), chain=self.chain)

    async def confirm_ticket(self, token: str, now: float | None = None) -> dict:
        """Deval clicked Confirm: every rule is checked again on the latest reading, then ONE BUY goes to IBKR."""
        now = now or time.time()
        entry, err = self.desk.confirm(token, self.snap, now, pending=self.ibkr.trade, ibkr=self.ibkr_view(),
                                       chain=self.chain)
        if err:
            return {"ok": False, "error": err}
        log.info("trade entry: %s", entry)
        acts, events = self.ibkr.enter(entry, now)
        for e in events:
            await self._say(e)
        if not acts:
            return {"ok": False, "error": events[0]["text"] if events else "refused"}
        await self._ibkr_send(acts)
        if not self.ibkr.active():  # IBKR refused the buy before it was sent (already said)
            return {"ok": False, "error": "IBKR refused the entry: " + (self._refused or "see the log")}
        return {"ok": True, "error": None}

    async def send(self, cmd: dict) -> None:
        """Write one command line to tv/trades.mjs. Raises if the watcher isn't running."""
        if not (self.proc and self.proc.stdin):
            raise RuntimeError("no watcher process")
        self.proc.stdin.write((json.dumps(cmd) + "\n").encode())
        await self.proc.stdin.drain()

    async def _watch(self, snap: dict) -> None:
        """Keep tv/trades.mjs quoting today's ATM call and put (and QQQ), so the ticket is instant."""
        now = snap["at"] / 1000 if isinstance(snap.get("at"), (int, float)) else time.time()
        want = self.desk.watch_symbols(snap, now)
        if want is None:
            return
        sym = self._ibkr_symbol()
        if sym and sym not in want:
            want = want + [sym]  # the IBKR trade's own contract, for its bid
        lost = "NASDAQ:QQQ" not in (snap.get("quotes") or {}) and now - self.watch_sent_at > 5  # e.g. TradingView reloaded
        if want == self.watching and not lost:
            return
        self.watching, self.watch_sent_at = want, now
        try:
            await self.send({"cmd": "watch", "req": f"watch-{next(self._watch_req)}", "symbols": want})
        except Exception:
            log.exception("couldn't send the watch list")
            self.watching = None

    async def _send(self, actions: list[dict]) -> None:
        engine = self.rules
        for a in actions:
            log.info("trade rules: %s", a)
            line = {k: v for k, v in a.items() if k in ("cmd", "req", "symbol", "kind", "qty", "price", "id", "entry_ids")}
            try:
                await self.send(line)
            except Exception as e:
                log.exception("couldn't send an order command")
                more_a, more_e = self._rules_call(engine.result, {"req": a["req"], "ok": False, "error": f"watcher not running ({e})"})
                for ev in more_e:
                    await self._say(ev)

    def _rules_call(self, fn, arg) -> tuple[list[dict], list[dict]]:
        """Run one step or result of the rules. One bad reading must never take the watcher down (the same reading
        would only come round again): log it, say so once, and carry on with the next reading."""
        name = getattr(fn, "__qualname__", repr(fn))
        try:
            out = fn(arg)
        except Exception:
            log.exception("trade rules failed on %s", str(arg)[:500])
            if name in self.rules_failing:  # this function's failure was already said; another's still is
                return [], []
            self.rules_failing.add(name)
            text = "Sir, my trade rules hit an error on a reading. I'm carrying on; keep an eye on the position."
            return [], [{"title": "Rules error", "text": text, "say": text, "level": "warn"}]
        self.rules_failing.discard(name)
        return out

    async def _say(self, e: dict) -> None:
        log.info("trade: %s", e["text"])
        if self.announce:
            try:
                await self.announce(e["title"], e["text"], level=e["level"], speak=e.get("say"))
            except Exception:
                log.exception("trade announcement failed")

    def _public(self) -> dict:
        return {**self.tracker.state, "rules": self.rules.public(), "quotes": self._quotes(),
                "ibkr": self.ibkr.public()}

    async def run(self) -> None:
        backoff = 5
        while True:
            started = time.time()
            self.watching = None  # a new watcher process: send the watch list again
            try:
                self.proc = await asyncio.create_subprocess_exec(
                    "node", str(WATCHER), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                    cwd=str(REPO), creationflags=0x08000000 if os.name == "nt" else 0,
                    env={**os.environ, "JARVIS_TRADES_BROKERS": ",".join(self.rules.cfg["brokers"])})
                assert self.proc.stdout
                async for line in self.proc.stdout:
                    try:
                        snap = json.loads(line)
                    except ValueError:
                        continue
                    await self.handle(snap)
                await self.proc.wait()
                log.warning("trade watcher exited (%s); restarting", self.proc.returncode)
            except asyncio.CancelledError:
                await self.stop()
                raise
            except Exception:
                log.exception("trade watcher failed")
            await self.handle({"status": "stale"})
            backoff = 5 if time.time() - started > 60 else min(backoff * 2, 120)
            await asyncio.sleep(backoff)

    async def stop(self) -> None:
        if self.proc and self.proc.returncode is None:
            self.proc.kill()
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except asyncio.TimeoutError:
                pass


def describe(state: dict) -> dict:
    """For Jarvis's tool: the state in plain terms."""
    out = {k: state.get(k) for k in ("status", "text", "broker", "daily_pnl", "trades_today", "working", "rules")}
    out["positions"] = [{**p, "since_et": datetime.fromtimestamp(p["since"], ET).strftime("%H:%M:%S") if p.get("since") else None}
                        for p in state.get("positions") or []]
    if state.get("status") != "ok":
        out["note"] = "Jarvis can't see the account through TradingView right now; the IBKR connector can still answer."
    return out
