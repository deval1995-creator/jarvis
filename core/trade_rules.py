"""Deval's trade-management rules, run by code (no AI in the loop) once he arms them.

The rules, for a LONG position of 1-3 contracts that he opened himself:

  2 contracts   PT1 +10%: sell 1. The runner's stop goes to entry + 0.03 and, once the bid has
                reached +20%, trails: 10% below the highest bid (never below +10%).
  3 contracts   PT1 +10%: sell 1 -> stop to entry + 0.03 on 2.
                PT2 +20%: sell 1 -> runner's stop to +10%, then the same trail.
  1 contract    only the time exit.
  Always        anything still open 30 min before the close (15:30 ET) is closed at market.

How the orders work (IBKR): the broker adds up every working sell order on a position and
rejects any that could leave him short ("THIS ACCOUNT MAY NOT HOLD UNCOVERED OPTIONS POSITIONS").
So Jarvis keeps exactly ONE stop, covering exactly what he holds, and never rests profit orders
beside it. A profit target is taken when the bid reaches it: first the stop is changed in one
step (one contract fewer, raised to its next level), then that contract is sold at market. The
sell orders never add up to more than the position. When he arms, a bracket stop (which the
broker may not let Jarvis change) is swapped for a plain stop at the same price: cancelled first,
then placed, a gap of a fraction of a second he agreed to, at a calm moment rather than at PT1.
Any other stop the broker won't change is cancelled and replaced the same way.

Jarvis only ever REDUCES a position he opened: it never buys, adds or reverses, and a stop it
manages only moves up. If Deval changes anything himself (sells, adds, moves the stop after
PT1, places his own sell order), it steps back and leaves the rest to him.

Orders go through TradingView's broker connection (tv/trades.mjs), only on the brokers in the
config's "brokers" list (default: paper). Settings can be overridden in
%LOCALAPPDATA%\\Jarvis\\trade_rules.json.
"""

from __future__ import annotations

import itertools
import json
import logging
import math
import os
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from core.scheduler import ET, market_close
from core.trades import spoken_contract

log = logging.getLogger("core.trades")

DEFAULTS = {
    "pt1": 0.10,            # first profit: +10%
    "pt2": 0.20,            # second profit (3 contracts): +20%
    "be_offset": 0.03,      # break-even stop = entry + this (covers slippage)
    "lock": 0.10,           # runner's floor once trailing / after PT2: +10%
    "trail_start": 0.20,    # the trail starts once the highest bid reaches +20%
    "trail_wide": 0.10,     # 10% below the highest bid (stop = high x 0.90) ...
    "tight_after": 0.50,    # ... (a tighter step past +50% is possible;
    "trail_tight": 0.10,    #      set equal: one 10% trail throughout)
    "min_step": 0.05,       # don't send a trail move smaller than this
    "tick": 0.01,           # price increment (QQQ options: 1 cent)
    "exit_before_close_min": 30,
    "exit_at": None,        # "HH:MM" ET to override the time exit (testing)
    "time_exit": True,
    "brokers": ["paper"],   # broker ids (substring, any case) the rules may send orders through
    "settle_s": 3.0,        # after an order action, give TradingView this long to show it
    "timeout_s": 8.0,       # an order action with no answer for this long has failed
    "retry_s": 30.0,        # after a rejected order, wait this long before trying again
    "pt_fill_s": 15.0,      # a profit sale that hasn't shown as filled after this long has failed
    "entry_stop_pct": 0.15, # the entry ticket's default stop: 15% below the ask
    # Ticket entries and auto-protect through the IBKR API (core/ibkr.py). Off unless the local file turns it on;
    # the account id lives only in the local file. live False = paper (DU...) accounts only.
    "ibkr": {"enabled": False, "host": "127.0.0.1", "port": 4001, "client_id": 0, "account": None, "live": False,
             "auto_protect": True, "entry_fill_s": 5.0, "reconnect_s": 5.0,
             # his 2-contract rules (3 Dec 2026): A target +20%, B target +40%, both stops -15% (entry_stop_pct);
             # after A's target, B's stop to the entry price + runner_be_offset
             "target_a": 0.20, "target_b": 0.40, "runner_be_offset": 0.0,
             # the ticket's contract: today's call/put with the HIGHEST ask from entry_ask_min to entry_ask_max
             "entry_ask_min": 2.50, "entry_ask_max": 3.30},
}

SIZES = (1, 2, 3)
EPS = 1e-9


def config_path() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Jarvis" / "trade_rules.json"


def load_config(path: Path | None = None) -> dict:
    cfg = dict(DEFAULTS)
    cfg["ibkr"] = dict(DEFAULTS["ibkr"])
    p = path or config_path()
    try:
        over = json.loads(p.read_text(encoding="utf-8"))
        ibkr = over.pop("ibkr", None)
        cfg.update(over)
        if isinstance(ibkr, dict):
            cfg["ibkr"].update(ibkr)  # merged, so a local file sets only what it changes
    except FileNotFoundError:
        pass
    except Exception:  # a broken override file must not stop the Core; use the defaults
        pass
    return cfg


def up(x: float, tick: float) -> float:
    """Round up to the tick (the safe side for a long's stop and for a sell limit)."""
    return round(math.ceil(round(x / tick, 6)) * tick, 6)


def p2(x: float | None) -> str:
    return "–" if x is None else f"{x:.2f}"


@dataclass
class Plan:
    symbol: str
    name: str
    n0: int                 # contracts when armed
    avg: float              # entry price
    broker: str
    armed_at: float
    k: int = 0              # profit targets taken so far
    high: float = 0.0       # highest BID since arming (what he could actually have sold at)
    stop_id: str | None = None                   # the stop (his before PT1, then the one Jarvis manages)
    stop_price: float | None = None              # where it last was
    closing: bool = False   # time exit under way
    close_sent: bool = False
    pending: int | None = None   # profit target being taken (1 or 2)
    phase: str | None = None     # "shrink": stop being cut to make room; "sell": the contract sent to market
    pending_at: float = 0.0
    sold_id: str | None = None   # the market order that sold it
    swapped: bool = False        # his bracket stop was swapped for a plain one at arming
    trigger_bid: float | None = None  # the bid when a profit target fired (to measure slippage)
    trigger_at: float = 0.0
    sold_at: float = 0.0         # when the broker confirmed the sale

    @property
    def qty_now(self) -> int:
        return self.n0 - self.k

    @property
    def targets(self) -> int:
        return {2: 1, 3: 2}.get(self.n0, 0)

    def pt_price(self, n: int, cfg: dict) -> float:
        return up(self.avg * (1 + cfg["pt1" if n == 1 else "pt2"]), cfg["tick"])

    def runner(self, k: int | None = None) -> bool:
        return is_runner(self.n0, self.k if k is None else k)


class RuleBook:
    """Decides, from each snapshot, which orders should exist; emits actions and events.

    actions: dicts for tv/trades.mjs ({cmd, req, symbol, ...}).
    events:  {"title", "text", "say", "level"} to show and speak.
    """

    def __init__(self, cfg: dict | None = None, store=None):
        self.cfg = cfg or load_config()
        self.store = store          # (load() -> dict|None, save(dict|None)) for surviving a restart
        self.plan: Plan | None = None
        self.offer: dict | None = None
        self.declined: set[str] = set()
        self.inflight: dict[str, dict] = {}
        self.settle_until = 0.0
        self.mismatch_since: float | None = None
        self.last_snap: dict | None = None
        self.last_warn = 0.0
        self._req = itertools.count(1)
        self.restored: dict | None = store.load() if store else None
        self.backoff_until = 0.0  # after a rejected order: don't hammer the broker
        self.guard: str | None = None  # after he takes over: keep his stops no bigger than what he holds
        self.stop_missing_since: float | None = None

    # ---------- public state ----------

    def allowed(self, broker_id: str | None) -> bool:
        b = (broker_id or "").lower()
        return bool(b) and any(a.lower() in b for a in self.cfg["brokers"])

    def public(self) -> dict:
        if self.plan:
            p, c = self.plan, self.cfg
            steps = []
            if p.n0 >= 2:
                steps.append({"label": f"PT1 {p2(p.pt_price(1, c))}", "done": p.k >= 1})
            if p.n0 == 3:
                steps.append({"label": f"PT2 {p2(p.pt_price(2, c))}", "done": p.k >= 2})
            return {"state": "armed", "symbol": p.symbol, "n0": p.n0, "k": p.k, "steps": steps,
                    "stop": p.stop_price, "high": p.high or None, "trailing": self._trailing(p)}
        if self.offer:
            return {"state": "offered", **self.offer}
        return {"state": "off"}

    # ---------- arming ----------

    def arm(self, now: float | None = None) -> tuple[list[dict], list[dict], str | None]:
        now = now or time.time()
        snap = self.last_snap
        if self.plan:
            return [], [], "The rules are already armed."
        if not snap or snap.get("status") != "ok":
            return [], [], "I can't see your account right now."
        if not self.allowed(snap.get("broker_id")):
            return [], [], f"The rules only run on {', '.join(self.cfg['brokers'])} for now, not {snap.get('broker')}."
        pos = self._single_long(snap)
        if not pos:
            return [], [], "There's no single long position of 1 to 3 contracts to manage."
        if self.cfg["time_exit"] and self._past_exit(now):
            return [], [], f"It's past the {self._exit_time_text(now)} exit, so I won't arm the rules now."
        self.plan = Plan(symbol=pos["symbol"], name=pos.get("name") or pos["symbol"], n0=int(pos["qty"]),
                         avg=float(pos["avg"]), broker=snap.get("broker_id") or "", armed_at=now,
                         high=float(sell_price(pos) or pos["avg"]))
        self.offer = None
        p, c = self.plan, self.cfg
        if p.n0 == 1:
            text = "Armed, sir. One contract: just the time exit."
        elif p.n0 == 2:
            text = f"Armed, sir. PT1 at {p2(p.pt_price(1, c))}, then I trail the runner."
        else:
            text = f"Armed, sir. PT1 at {p2(p.pt_price(1, c))}, PT2 at {p2(p.pt_price(2, c))}, then I trail the runner."
        self._save()
        actions, events = self.step(snap, now)
        return actions, [self._ev("Rules armed", text)] + events, None

    def disarm(self, why: str = "Rules off, sir.") -> tuple[list[dict], list[dict]]:
        if not self.plan:
            self.offer = None
            return [], []
        self.plan = None
        self._save()
        return [], [self._ev("Rules off", why)]

    def decline(self) -> None:
        if self.offer:
            self.declined.add(self._key(self.offer))
        self.offer = None

    # ---------- each reading ----------

    def step(self, snap: dict, now: float | None = None) -> tuple[list[dict], list[dict]]:
        now = now or time.time()
        if snap.get("status") != "ok":
            return [], []
        self.last_snap = snap
        late = self._expire(now)
        acts, events = self._step(snap, now)
        return acts, late + events

    def _step(self, snap: dict, now: float) -> tuple[list[dict], list[dict]]:
        if self.restored is not None:
            self._restore(snap)
        if not self.plan:
            self._update_offer(snap)
            if self.guard and not self.inflight and now >= self.settle_until:
                return self._guard(snap, now)
            return [], []
        p, c = self.plan, self.cfg
        pos = next((x for x in snap.get("positions") or [] if x["symbol"] == p.symbol), None)
        mine = [o for o in snap.get("working") or [] if o["symbol"] == p.symbol and o["side"] == "sell"]
        if pos is None:  # closed: a sell order left working on a flat position would open a short, so cancel it
            acts = [self._act("cancel", id=o["id"], symbol=p.symbol, what="cancel the leftover stop") for o in mine]
            ev = self._ev("Rules done", "Trade closed. Rules off.", speak=False)
            self.plan = None
            self._save()
            return self._send(acts, now), [ev]
        if sell_price(pos) is not None:
            p.high = max(p.high, float(sell_price(pos)))
        if self.inflight or now < self.settle_until:
            return [], []

        # what changed since last time?
        q = float(pos["qty"])
        if pos["side"] != "long" or q > p.qty_now:
            return self._takeover("you added to or changed the position")
        if q != int(q):
            return self._takeover("you sold part of the position yourself")
        q = int(q)
        if q < p.qty_now:
            if p.phase == "sell" and q == p.qty_now - 1:  # the contract I sold for the profit target
                n = p.pending
                p.k += 1
                p.pending = p.phase = None
                self.mismatch_since = None
                self._save()
                ev = self._pt_event(n, snap, now)
                acts, more = self._orders(snap, pos, mine, now)
                return acts, [ev] + more
            if self._grace(now):
                return [], []
            return self._takeover("you sold part of the position yourself")
        self.mismatch_since = None
        return self._orders(snap, pos, mine, now)

    # ---------- results of order actions ----------

    def result(self, res: dict, now: float | None = None) -> tuple[list[dict], list[dict]]:
        now = now or time.time()
        a = self.inflight.pop(str(res.get("req")), None)
        if a is None:
            return [], []
        self.settle_until = now + self.cfg["settle_s"]
        p = self.plan
        if not res.get("ok"):
            err = res.get("error") or "rejected by the broker"
            if a["cmd"] == "modify" and a.get("fallback") and (p or a.get("guard")):
                # the broker won't change this stop (e.g. a bracket child): cancel it, then place the new one.
                # Placing first isn't possible: IBKR refuses stops that add up to more than he holds.
                return self._send([self._act("cancel", id=a["id"], symbol=a["symbol"], guard=a.get("guard"),
                                             pt=a.get("pt"), then=a["fallback"],
                                             what="cancel the old stop to replace it")], now), []
            if a.get("swap") and a["cmd"] == "place":  # his bracket stop is gone and its replacement was refused
                if not a.get("retried"):
                    again = {k: v for k, v in a.items() if k not in ("req", "sent_at")}
                    return self._send([self._act(**{**again, "retried": True})], now), [
                        self._ev("Order failed", f"Sir, your stop was refused: {err}. Trying again.", level="warn")]
                self.backoff_until = now + self.cfg["retry_s"]
                return [], [self._ev("No stop", f"Sir, you have no stop: {err}. Please put one in at "
                                                f"{p2(a['price'])}.", level="warn")]
            self.backoff_until = now + self.cfg["retry_s"]
            if p and a.get("pt") and p.pending == a["pt"]:
                return self._pt_failed(a, err, now)
            if a.get("swap"):  # couldn't cancel his bracket stop: nothing changed
                return [], [self._ev("Order failed", f"Sir, I couldn't swap your bracket stop: {err}. "
                                                     f"It's still working as it was.", level="warn")]
            if a["cmd"] == "close" and p:
                p.close_sent = False
                self._save()
            tail = " You have no stop right now." if a.get("replacing") else ""
            return [], [self._ev("Order failed", f"Sir, I couldn't {a['what']}: {err}.{tail}", level="warn")]
        if a.get("then"):  # the old stop is cancelled: place its replacement
            return self._send([self._act(**{**a["then"], "replacing": True})], now), []
        if a.get("done"):  # the stop guard's own message, once it worked
            return [], [self._ev("Stop fixed", a["done"], level="warn")]
        if not p:
            return [], []
        if a["cmd"] in ("place", "modify") and a.get("kind", "stop") == "stop":
            first = p.stop_price is None
            p.stop_id = res.get("id") or a.get("id")
            p.stop_price = a["price"]
            if a.get("pt") and p.pending == a["pt"]:  # the stop is cut: now sell the contract it freed
                p.phase, p.pending_at = "sell", now
                self._save()
                return self._send([self._act("place", symbol=p.symbol, kind="market", qty=1, pt=a["pt"],
                                             what=f"sell 1 for PT{a['pt']}")], now), []
            self._save()
            if a.get("swap"):
                return [], [self._ev("Stop ready", f"Stop {p2(a['price'])} is now a plain stop I can move.", speak=False)]
            if a.get("restore"):
                return [], []
            if a.get("trail"):
                return [], [self._ev("Trailing", f"Trailing. Stop up to {p2(a['price'])}.")]
            if p.k == 1:
                return [], [self._ev("Stop moved", f"Stop to break-even: {p2(a['price'])}.")]
            if p.k >= 2:
                return [], [self._ev("Stop moved", f"Runner locked at {p2(a['price'])}.")]
            what = spoken_contract(p.symbol, a["qty"], p.name)
            return [], [self._ev("Stop moved", f"Stop {'set' if first else 'moved'} to {p2(a['price'])} on {what}.")]
        if a["cmd"] == "place" and a.get("kind") == "market" and a.get("pt"):
            p.sold_id, p.sold_at = res.get("id"), now
            self._save()
            return [], []
        if a["cmd"] == "close":
            return [], [self._ev("Time exit", f"{self._exit_time_text(now)}, sir. Closed you out at market.")]
        return [], []

    def _pt_failed(self, a: dict, err: str, now: float) -> tuple[list[dict], list[dict]]:
        """Taking a profit target went wrong part-way. Whatever happened, leave him with a stop on everything."""
        p = self.plan
        n, q = a["pt"], p.qty_now
        p.pending = p.phase = None
        self._save()
        if a["cmd"] in ("cancel", "modify"):  # nothing changed: the old stop is still there as it was
            return [], [self._ev("Order failed", f"Sir, I couldn't take PT{n}: {err}. Your stop is unchanged.", level="warn")]
        if a.get("kind") == "stop":  # the old stop was cancelled and the new one refused: put the old one back
            acts = self._send([self._act("place", symbol=p.symbol, kind="stop", qty=q, price=p.stop_price, restore=True,
                                         replacing=True, what=f"put your stop back at {p2(p.stop_price)}")], now)
            return acts, [self._ev("Order failed", f"Sir, I couldn't {a['what']}: {err}. Putting your stop back at "
                                                   f"{p2(p.stop_price)}.", level="warn")]
        # the market sale failed: the stop covers one fewer than he holds, so widen it back over everything
        acts = self._send([self._act("modify", id=p.stop_id, symbol=p.symbol, qty=q, price=p.stop_price, restore=True,
                                     what=f"put the stop back on all {q}")], now) if p.stop_id else []
        return acts, [self._ev("Order failed", f"Sir, I couldn't sell PT{n}: {err}. Stop back on all {q} at "
                                               f"{p2(p.stop_price)}.", level="warn")]

    # ---------- internals ----------

    def _orders(self, snap: dict, pos: dict, mine: list[dict], now: float) -> tuple[list[dict], list[dict]]:
        p, c = self.plan, self.cfg
        q = int(pos["qty"])
        if now < self.backoff_until:  # an order was just rejected: try again in a little while
            return [], []
        if c["time_exit"] and self._past_exit(now):
            return self._time_exit(mine, q, now)
        if p.pending:
            return self._waiting(mine, q, now)
        stops = [o for o in mine if o["type"] in ("stop", "stop_limit")]
        if len(stops) > 1:
            return self._takeover("there is more than one stop working")
        if len(mine) > len(stops):
            return self._takeover("you placed your own sell order")
        s = stops[0] if stops else None
        if s and s.get("parent") and s.get("stop") and p.k == 0 and p.targets and not p.swapped:
            # his stop is a bracket child, which the broker may not let me change later. Swap it for a plain
            # stop at the same price now, while the price is far from it: cancel first, then place (IBKR refuses
            # a second stop beside it), a gap of a fraction of a second he agreed to.
            p.swapped, p.stop_id, p.stop_price = True, s["id"], s["stop"]
            self._save()
            return self._send([self._act("cancel", id=s["id"], symbol=p.symbol, swap=True,
                                         what="cancel your bracket stop to replace it",
                                         then={"cmd": "place", "symbol": p.symbol, "kind": "stop", "qty": q,
                                               "price": s["stop"], "swap": True,
                                               "what": f"place your stop at {p2(s['stop'])}"})], now), []
        # a profit target reached: take it
        n, bid = p.k + 1, sell_price(pos)
        if n <= p.targets and bid is not None and bid >= p.pt_price(n, c) - EPS:
            p.trigger_bid, p.trigger_at = float(bid), now
            return self._take_profit(n, s, q, now)
        if p.k == 0:  # before PT1 the stop is his: follow wherever he puts it
            if s and (p.stop_id, p.stop_price) != (s["id"], s.get("stop")):
                p.stop_id, p.stop_price = s["id"], s.get("stop")
                self._save()
            return [], []
        # after a profit: the stop is mine, on exactly what he holds
        want, base = self._stop_target(p)
        if s is None:
            # The stop has gone. Usually it just triggered and TradingView hasn't shown the position close
            # yet (30 Nov 10:15: a new stop sent then was refused). Never re-place over a stop that filled,
            # and give the position a moment to catch up before deciding the stop is really missing.
            if p.stop_id and any(f.get("id") == p.stop_id for f in snap.get("fills") or []):
                return [], []
            if self.stop_missing_since is None:
                self.stop_missing_since = now
            if now - self.stop_missing_since < self.cfg["settle_s"]:
                return [], []
            self.stop_missing_since = None
            return self._send([self._act("place", symbol=p.symbol, kind="stop", qty=q, price=want,
                                         what=f"place a stop at {p2(want)}")], now), []
        self.stop_missing_since = None
        cur = s.get("stop") or 0.0
        if p.stop_id == s["id"] and p.stop_price is not None and abs(cur - p.stop_price) > c["tick"] / 2:
            return self._takeover("you moved the stop")
        mandatory = float(s.get("qty") or 0) != q or cur < base - EPS
        if mandatory or (want - cur) >= c["min_step"] - EPS:
            act = self._act("modify", id=s["id"], symbol=p.symbol, qty=q, price=want, trail=not mandatory,
                            what=f"move the stop to {p2(want)}")
            if mandatory:
                act["fallback"] = {"cmd": "place", "symbol": p.symbol, "kind": "stop", "qty": q, "price": want,
                                   "what": f"place a stop at {p2(want)}"}
            return self._send([act], now), []
        return [], []

    def _take_profit(self, n: int, s: dict | None, q: int, now: float) -> tuple[list[dict], list[dict]]:
        """Cut the stop by one contract (raised to its next level), then sell that contract at market."""
        p = self.plan
        want, _ = self._stop_target(p, k=n)
        p.pending, p.phase, p.pending_at = n, "shrink", now
        if s is None:  # no stop to make room in: just sell
            p.phase = "sell"
            self._save()
            return self._send([self._act("place", symbol=p.symbol, kind="market", qty=1, pt=n,
                                         what=f"sell 1 for PT{n}")], now), []
        price = max(want, s.get("stop") or 0.0)
        self._save()
        return self._send([self._act("modify", id=s["id"], symbol=p.symbol, qty=q - 1, price=price, pt=n,
                                     what=f"make room for PT{n}",
                                     fallback={"cmd": "place", "symbol": p.symbol, "kind": "stop", "qty": q - 1,
                                               "price": price, "pt": n, "what": f"place the new stop at {p2(price)}"})],
                          now), []

    def _waiting(self, mine: list[dict], q: int, now: float) -> tuple[list[dict], list[dict]]:
        """A profit target is being taken. If it stalls, put the stop back over everything."""
        p, c = self.plan, self.cfg
        if now - p.pending_at <= max(c["pt_fill_s"], c["timeout_s"]):
            return [], []
        n = p.pending
        p.pending = p.phase = None
        self._save()
        self.backoff_until = now + c["retry_s"]
        s = next((o for o in mine if o["type"] in ("stop", "stop_limit")), None)
        acts = []
        if s and float(s.get("qty") or 0) != q:
            acts = self._send([self._act("modify", id=s["id"], symbol=p.symbol, qty=q, price=s.get("stop"), restore=True,
                                         what=f"put the stop back on all {q}")], now)
        return acts, [self._ev("Order failed", f"Sir, PT{n} didn't go through. Your stop covers all {q}.", level="warn")]

    def _time_exit(self, mine: list[dict], q: int, now: float) -> tuple[list[dict], list[dict]]:
        """Cancel the stop first (IBKR won't take a market sale while a stop already covers the position), then close."""
        p = self.plan
        if not p.closing:
            p.closing = True
            self._save()
        if mine:
            return self._send([self._act("cancel", id=o["id"], symbol=p.symbol, what="cancel the stop for the time exit")
                               for o in mine], now), []
        if not p.close_sent:
            p.close_sent = True
            self._save()
            return self._send([self._act("close", symbol=p.symbol, qty=q, what="close the position")], now), []
        return [], []

    def _stop_target(self, p: Plan, k: int | None = None) -> tuple[float, float]:
        """(where the stop should be, the lowest it may be) once `k` profit targets are taken."""
        return stop_target(p.avg, p.n0, p.k if k is None else k, p.high, self.cfg)

    def _trailing(self, p: Plan) -> bool:
        return trailing(p.avg, p.n0, p.k, p.high, self.cfg)

    def _single_long(self, snap: dict) -> dict | None:
        ps = snap.get("positions") or []
        if len(ps) != 1:
            return None
        pos = ps[0]
        if pos["side"] != "long" or pos.get("avg") is None or int(pos["qty"]) != pos["qty"] or int(pos["qty"]) not in SIZES:
            return None
        return pos

    def _update_offer(self, snap: dict) -> None:
        pos = self._single_long(snap)
        if not pos:
            self.offer = None
            return
        offer = {"symbol": pos["symbol"], "qty": int(pos["qty"]), "avg": pos["avg"],
                 "allowed": self.allowed(snap.get("broker_id")), "brokers": self.cfg["brokers"]}
        self.offer = None if self._key(offer) in self.declined else offer

    @staticmethod
    def _key(o: dict) -> str:
        return f"{o['symbol']}|{o['qty']}|{o['avg']}"

    def _restore(self, snap: dict) -> None:
        saved, self.restored = self.restored, None
        known = set(Plan.__dataclass_fields__)
        try:
            p = Plan(**{k: v for k, v in saved.items() if k in known})
        except Exception:
            return
        pos = next((x for x in snap.get("positions") or [] if x["symbol"] == p.symbol), None)
        if pos and pos["side"] == "long" and abs(float(pos["avg"]) - p.avg) <= 0.02 * p.avg and int(pos["qty"]) <= p.qty_now:
            self.plan = p
        else:
            self._save()

    def _takeover(self, why: str) -> tuple[list[dict], list[dict]]:
        self.guard = self.plan.symbol
        self.settle_until = 0.0
        self.plan = None
        self.mismatch_since = None
        self._save()
        ev = self._ev("Rules off", f"Understood, sir: {why}. I've stepped back.", level="warn")
        if self.inflight or not self.last_snap:
            return [], [ev]
        acts, more = self._guard(self.last_snap, time.time())  # an oversized stop gets fixed straight away
        return acts, [ev] + more

    def _guard(self, snap: dict, now: float) -> tuple[list[dict], list[dict]]:
        """After he takes over: a sell stop bigger than his position would open a short if hit.
        Shrink it to what he holds, or cancel it once he's flat. Only ever reduces risk."""
        sym = self.guard
        pos = next((x for x in snap.get("positions") or [] if x["symbol"] == sym), None)
        held = float(pos["qty"]) if pos and pos["side"] == "long" else 0.0
        sells = [o for o in snap.get("working") or [] if o["symbol"] == sym and o["side"] == "sell"]
        acts = []
        for o in sells:
            size = float(o.get("qty") or 0)
            if size <= held + EPS:
                continue
            px = o.get("stop") if o["type"] in ("stop", "stop_limit") else o.get("limit")
            if held <= EPS:
                acts.append(self._act("cancel", id=o["id"], symbol=sym, guard=True, what=f"cancel the leftover order at {p2(px)}",
                                      done=f"You're flat, sir. Cancelled the leftover {o['type'].replace('_', '-')} at {p2(px)}."))
            elif o["type"] in ("stop", "stop_limit"):
                n = f"{held:g}"
                acts.append(self._act("modify", id=o["id"], symbol=sym, qty=held, price=o.get("stop"), guard=True,
                                      what=f"shrink your stop to {n}",
                                      done=f"Sir, your stop was for {size:g}; you hold {n}. Shrunk it to match.",
                                      fallback={"cmd": "place", "symbol": sym, "kind": "stop", "qty": held, "price": o.get("stop"),
                                                "guard": True, "what": f"replace your stop for {n}",
                                                "done": f"Sir, your stop was for {size:g}; you hold {n}. Replaced it to match."}))
        if not acts and held <= EPS:
            self.guard = None  # flat and nothing left working: done
        return self._send(acts, now), []

    def _grace(self, now: float) -> bool:
        """TradingView updates positions and orders separately: allow a moment for them to agree."""
        if self.mismatch_since is None:
            self.mismatch_since = now
        return now - self.mismatch_since < self.cfg["settle_s"]

    def _pt_event(self, n: int, snap: dict, now: float) -> dict:
        p, c = self.plan, self.cfg
        fills = snap.get("fills") or []
        fill = next((f for f in fills if p.sold_id and f.get("id") == p.sold_id), None) or (fills[-1] if fills else None)
        at = p2((fill or {}).get("avg") or p.pt_price(n, c))
        p.sold_id = None
        if fill and fill.get("avg") is not None:  # how much the sale slipped, to judge market vs a limit
            target, fired = p.pt_price(n, c), p.trigger_bid
            log.info("PT%d slippage: target %.2f, bid at trigger %s, filled %.2f (%+.2f vs target, %s vs trigger), "
                     "%.2f s from trigger to the sale confirmed", n, target, p2(fired), fill["avg"], fill["avg"] - target,
                     f"{fill['avg'] - fired:+.2f}" if fired is not None else "-", (p.sold_at or now) - p.trigger_at)
        if n == 1:
            nxt = f" PT2 at {p2(p.pt_price(2, c))} next." if p.n0 == 3 else ""
            return self._ev("PT1 sold", f"PT1 sold, sir. 1 at {at}. Stop to break-even: {p2(p.stop_price)}.{nxt}")
        return self._ev(f"PT{n} sold", f"PT{n} sold, sir. 1 at {at}. Runner locked at {p2(p.stop_price)}.")

    def _past_exit(self, now: float) -> bool:
        t = self._exit_dt(now)
        return t is not None and datetime.fromtimestamp(now, ET) >= t

    def _exit_dt(self, now: float) -> datetime | None:
        return exit_dt(self.cfg, now)

    def _exit_time_text(self, now: float | None = None) -> str:
        t = self._exit_dt(now or time.time())
        return t.strftime("%H:%M") if t else "time"

    def _act(self, cmd: str, **kw) -> dict:
        return {"cmd": cmd, **kw}

    def _send(self, acts: list[dict], now: float) -> list[dict]:
        out = []
        for a in acts:
            a = dict(a)
            a["req"] = str(next(self._req))
            a.setdefault("what", a["cmd"])
            a["sent_at"] = now
            self.inflight[a["req"]] = a
            out.append(a)
        return out

    def _expire(self, now: float) -> list[dict]:
        late = []
        for req, a in list(self.inflight.items()):
            if now - a["sent_at"] > self.cfg["timeout_s"]:
                self.inflight.pop(req)
                late.append(self._ev("Order not confirmed", f"Sir, no answer on {a['what']}. Checking.", level="warn"))
        return late

    def _ev(self, title: str, text: str, level: str = "info", speak: bool = True) -> dict:
        return event(title, text, level, speak)

    def _save(self) -> None:
        if self.store:
            self.store.save(asdict(self.plan) if self.plan else None)


def is_runner(n0: int, k: int) -> bool:
    """Is the one contract left the runner (all its profit targets taken)?"""
    return (n0 == 2 and k == 1) or (n0 == 3 and k == 2)


def stop_target(avg: float, n0: int, k: int, high: float, cfg: dict) -> tuple[float, float]:
    """(where the stop should be, the lowest it may be) for `n0` contracts once `k` profit targets are taken:
    break-even (entry + be_offset) after PT1, +10% after PT2, and the runner trails 10% below the highest bid
    once that has reached +20%, never below +10%."""
    base = avg * (1 + cfg["lock"]) if (n0 == 3 and k >= 2) else avg + cfg["be_offset"]
    want = base
    if is_runner(n0, k) and high >= avg * (1 + cfg["trail_start"]) - EPS:
        gap = cfg["trail_tight"] if high >= avg * (1 + cfg["tight_after"]) - EPS else cfg["trail_wide"]
        want = max(base, avg * (1 + cfg["lock"]), high * (1 - gap))
    base_t = up(base, cfg["tick"])
    return max(up(want, cfg["tick"]), base_t), base_t


def trailing(avg: float, n0: int, k: int, high: float, cfg: dict) -> bool:
    return is_runner(n0, k) and high >= avg * (1 + cfg["trail_start"]) - EPS


def event(title: str, text: str, level: str = "info", speak: bool = True) -> dict:
    """Something to show and (unless speak=False) say."""
    return {"title": title, "text": text, "say": (text if speak else None), "level": level}


def exit_dt(cfg: dict, now: float) -> datetime | None:
    """Today's time exit (ET): the config's "exit_at", else 30 min before the close; None when the market is shut."""
    d = datetime.fromtimestamp(now, ET)
    if cfg.get("exit_at"):
        hh, mm = map(int, cfg["exit_at"].split(":"))
        return d.replace(hour=hh, minute=mm, second=0, microsecond=0)
    close = market_close(d.date())
    if not close:
        return None
    hh, mm = map(int, close.split(":"))
    return d.replace(hour=hh, minute=mm, second=0, microsecond=0) - timedelta(minutes=cfg["exit_before_close_min"])


def sell_price(pos: dict) -> float | None:
    """The price the trail follows: the bid (what he could sell at right now), not the last print, which on
    options can spike at the ask. Falls back to the last trade only when there's no bid."""
    return pos.get("bid") if pos.get("bid") is not None else pos.get("last")


class SettingsStore:
    """Keeps the armed plan in the settings table, so a Core restart mid-trade carries on."""

    KEY = "trade_rules_plan"

    def __init__(self, conn, key: str | None = None):
        self.conn = conn
        self.key = key or self.KEY

    def load(self) -> dict | None:
        row = self.conn.execute("select value from settings where key = ?", (self.key,)).fetchone()
        try:
            return json.loads(row[0]) if row and row[0] != "null" else None
        except ValueError:
            return None

    def save(self, plan: dict | None) -> None:
        self.conn.execute("insert into settings (key, value) values (?, ?) on conflict(key) do update set value = excluded.value",
                          (self.key, json.dumps(plan)))
        self.conn.commit()
