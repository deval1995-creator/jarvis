"""Deval's trade rules for a position Jarvis entered itself, as one-contract brackets (the HUD ticket).

Each contract is its own bracket at IBKR: a stop and, on the profit legs, a take-profit limit. The two are
linked (one cancels the other), so the profit targets rest at the exchange and still work if Jarvis is down,
and the sell orders never add up to more than the position.

  3 contracts   pt1 (TP at +10%), pt2 (TP at +20%), runner (stop only)
  2 contracts   pt1, runner
  fewer filled  re-planned to what filled: 2 -> pt1 + runner, 1 -> runner with only the time exit

After the fills every stop and TP is corrected to TradingView's average fill (a TP he already dragged is
kept). Before PT1 the stops are his and stay together: drag one and Jarvis moves the others to it. When a
TP fills, IBKR cancels its own stop; Jarvis then moves the remaining stops to break-even (PT1) or +10% (PT2),
and the runner trails 10% below the highest bid once that has reached +20%, never below +10% (the same
math as core/trade_rules.py). After PT1, a stop he moves hands the trade back to him. At the time exit
(15:30 ET) every working TP and stop is cancelled first, then the rest is closed at market.

The entry itself: `expect()` holds the confirmed entry until its orders fill. Market orders should fill at
once; whatever hasn't after a few seconds is cancelled, and the rules run on what did fill. Jarvis never
abandons contracts it bought: an entry it loses track of (no answer, fills it can't see yet) is kept for the
rest of the day and adopted when its answer or its fills turn up, and a contract whose bracket stop can't be
seen gets a stop of its own.
"""

from __future__ import annotations

import itertools
import time
from dataclasses import asdict, dataclass
from datetime import datetime

from core.scheduler import ET
from core.trade_rules import EPS, event, exit_dt, load_config, p2, sell_price, stop_target, trailing, up

ROLES = {1: ["runner"], 2: ["pt1", "runner"], 3: ["pt1", "pt2", "runner"]}
RANK = {"pt1": 0, "pt2": 1, "runner": 2}


@dataclass
class SplitPlan:
    symbol: str
    name: str
    n0: int                 # contracts that filled
    avg: float              # TradingView's average fill
    armed_at: float
    legs: list              # one per contract: {role, entry_id, stop_id, tp_id, tp_moved_by_him, stop, tp, done}
    k: int = 0              # profit targets filled so far
    high: float = 0.0       # highest bid since the fills
    closing: bool = False   # time exit under way
    close_sent: bool = False

    def live(self) -> list[dict]:
        return [leg for leg in self.legs if not leg["done"]]

    @property
    def size(self) -> int:
        """The contract count the targets and trail follow: one per profit target, plus the runner(s)."""
        return sum(1 for leg in self.legs if leg["role"] != "runner") + 1


class SplitRules:
    """Like RuleBook: step() on each reading, result() on each order answer; emits actions and events."""

    KEY = "split_rules_plan"

    def __init__(self, cfg: dict | None = None, store=None):
        self.cfg = cfg or load_config()
        self.store = store
        self.entry: dict | None = None   # the confirmed entry, until its orders are filled (or lost track of)
        self.lost: list[dict] = []       # entries lost track of today: adopted if their answer or fills turn up
        self.plan: SplitPlan | None = None
        self.inflight: dict[str, dict] = {}
        self.settle_until = 0.0
        self.backoff_until = 0.0
        self.mismatch_since: dict[str, float] = {}  # per check: when it first disagreed (see _grace)
        self.handover: str | None = None  # he took over: the trade watcher's stop guard takes this symbol
        self._req = itertools.count(1)
        self.restored: dict | None = store.load() if store else None

    # ---------- public state ----------

    def active(self) -> bool:
        return bool(self.entry or self.plan or self.restored)

    def expect(self, entry: dict | None) -> None:
        """The entry Deval confirmed (TradeWatcher.pending_entry), or None to forget it (it wasn't sent)."""
        self.restored = None
        if entry:  # confirmed only with no QQQ option held and no buy working: earlier lost entries are over
            for rec in self.lost:
                self._drop_lost(rec)
        self.entry = {**entry, "ids": None, "cancel_sent": False} if entry else None
        self._save()

    def public(self) -> dict:
        p = self.plan
        if p:
            targets = sorted((leg for leg in p.legs if leg["role"] != "runner"), key=lambda leg: RANK[leg["role"]])
            steps = [{"label": f"PT{RANK[leg['role']] + 1} {p2(leg['tp'])}", "done": leg["done"] == "tp"} for leg in targets]
            stop = min((leg["stop"] for leg in p.live() if leg["stop"] is not None), default=None)
            return {"state": "armed", "mode": "split", "symbol": p.symbol, "name": p.name, "n0": p.n0, "k": p.k, "steps": steps,
                    "stop": stop, "high": p.high or None, "trailing": trailing(p.avg, p.size, p.k, p.high, self.cfg)}
        if self.entry:
            return {"state": "entering", "mode": "split", "symbol": self.entry["symbol"],
                    "name": self.entry.get("name") or self.entry["symbol"], "n0": self.entry["qty"], "k": 0,
                    "steps": [], "stop": None, "high": None, "trailing": False}
        return {"state": "off", "mode": "split"}

    def disarm(self, why: str = "Rules off, sir.") -> tuple[list[dict], list[dict]]:
        if not self.plan:
            return [], []
        self.handover = self.plan.symbol
        self.plan = None
        self._agree()
        self._save()
        return [], [event("Rules off", why)]

    # ---------- each reading ----------

    def step(self, snap: dict, now: float | None = None) -> tuple[list[dict], list[dict]]:
        now = now or time.time()
        if snap.get("status") != "ok":
            return [], []
        if self.restored is not None and not self._restore(snap):
            return [], []
        late = self._expire(now)
        if self.plan:
            acts, events = self._step(snap, now)
        elif self.entry:
            acts, events = self._entering(snap, now)
        elif self.lost:
            acts, events = self._lost(snap, now)
        else:
            acts, events = [], []
        return acts, late + events

    def _entering(self, snap: dict, now: float) -> tuple[list[dict], list[dict]]:
        e, c = self.entry, self.cfg
        if e["ids"] is None:  # the enter command hasn't been answered
            if now - e["sent_at"] > c["entry_fill_s"] + c["timeout_s"]:
                return self._lose("Sir, no answer on the entry yet. I'm watching for its fills: anything it bought, "
                                  "I'll manage.")
            return [], []
        return self._resolve(e, snap, now)

    def _lost(self, snap: dict, now: float) -> tuple[list[dict], list[dict]]:
        """Entries given up on earlier today: if their fills turn up, the contracts are still Jarvis's to manage."""
        today = datetime.fromtimestamp(now, ET).date()
        kept = [r for r in self.lost if datetime.fromtimestamp(r["sent_at"], ET).date() == today]
        if len(kept) != len(self.lost):
            for rec in [r for r in self.lost if r not in kept]:
                self._drop_lost(rec)
            self._save()
        for rec in list(self.lost):
            acts, events = self._resolve(rec, snap, now)
            if acts or events or self.plan:
                return acts, events
        return [], []

    def _resolve(self, rec: dict, snap: dict, now: float) -> tuple[list[dict], list[dict]]:
        """An entry's orders: cancel what hasn't filled in time, then adopt what did, leg by leg."""
        c = self.cfg
        if self.inflight or now < self.settle_until:
            return [], []
        sym = rec["symbol"]
        ids = [i for i in rec.get("ids") or [] if i]
        filled = self._filled(rec, snap)
        buys = [o for o in snap.get("working") or [] if o.get("side") == "buy" and str(o["id"]) in ids]
        pos = self._pos(snap, sym)
        held = float(pos["qty"]) if pos and pos["side"] == "long" else 0.0
        late = now - rec["sent_at"] >= c["entry_fill_s"]
        overdue = now - rec["sent_at"] > c["entry_fill_s"] + c["timeout_s"]
        past = c["time_exit"] and self._past_exit(now)
        if buys:  # never adopt beside a buy that may still fill; cancel it once it's late (again if refused)
            if (late or past) and now >= rec.get("cancel_next", 0.0):
                rec["cancel_next"], rec["cancel_sent"] = now + c["retry_s"], True
                self._save()
                return self._send([self._act("cancel", id=str(o["id"]), symbol=sym, entry_ids=ids, entry_req=rec["req"],
                                             what="cancel the unfilled entry order") for o in buys], now), []
            return [], []
        if not filled:
            self._agree(f"lost:{rec['req']}")  # nothing to disagree about yet
            if rec is self.entry and late and held == 0:
                how = "I cancelled it." if rec.get("cancel_sent") else "Nothing was bought."
                return self._lose(f"No fill on the entry within {c['entry_fill_s']:g} seconds, sir. {how}", "No fill")
            if rec is self.entry and overdue:
                return self._lose("Sir, I can't see the entry's fills yet. I'm watching for them: anything it bought, "
                                  "I'll manage.")
            return [], []
        if rec is not self.entry:  # lost track of: adopt only contracts that are provably this entry's own
            why, sure = self._not_its_own(rec, snap, filled, held)
            key = f"lost:{rec['req']}"
            if why and not sure and self._grace(key, now):  # the position or a fill row may just be late: wait a moment
                return [], []
            self._agree(key)
            if why:
                self._drop_lost(rec)
                self._save()
                if held <= 0:
                    return [], [event("Entry over", f"The entry I lost track of is over ({why}).", speak=False)]
                return [], [event("Entry over", f"Sir, the position in {rec.get('name') or sym} isn't the entry I lost "
                                                f"track of ({why}), so it's not under my rules.", level="warn")]
        if pos is None or pos["side"] != "long" or pos.get("avg") is None:  # (no average fill yet: not ready)
            return [], []
        if (held == len(filled) and all(self._child(snap, i, "stop") for i in filled)) or overdue or past:
            return self._adopt(rec, snap, pos, filled, now, past)
        return [], []

    def _filled(self, rec: dict, snap: dict) -> list[str]:
        """The entry's orders that filled: by their ids, or (no answer from the enter command) the buys on its
        symbol within a minute of sending it (market orders fill at once; a later buy, or one whose time
        isn't known, isn't provably the entry's)."""
        buys = [f for f in snap.get("fills") or [] if f.get("symbol") == rec["symbol"] and f.get("side") == "buy"]
        if rec.get("ids") is not None:
            got = {str(f.get("id")) for f in buys}
            return [i for i in rec["ids"] if i and i in got]
        since, until = (rec["sent_at"] - 5) * 1000, (rec["sent_at"] + 60) * 1000
        return [str(f["id"]) for f in buys if f.get("time") is not None and since <= f["time"] <= until][:len(rec["legs"])]

    @staticmethod
    def _not_its_own(rec: dict, snap: dict, filled: list[str], held: float) -> tuple[str | None, bool]:
        """(Why the position can't be shown to come from this lost entry's own orders, or None; and whether that's
        certain: a later buy or sale is, a position that doesn't match its fills may only be TradingView lagging)."""
        fills = [f for f in snap.get("fills") or [] if f.get("symbol") == rec["symbol"]]
        times = [f.get("time") for f in fills if f.get("side") == "buy" and str(f.get("id")) in filled]
        start = min(times) if times and None not in times else None

        def since(f: dict) -> bool:  # after the entry's fills, or can't tell
            return start is None or f.get("time") is None or f["time"] >= start

        if any(f.get("side") == "buy" and str(f.get("id")) not in filled and since(f) for f in fills):
            return "another buy came after it", True
        if any(f.get("side") == "sell" and since(f) for f in fills):
            return "contracts were sold since", True
        if held <= 0:
            return "its contracts have closed", False
        if held > len(filled):
            return "more is held than it bought", False
        return None, False

    def _sent_leg(self, rec: dict, i: str, tp: dict | None) -> dict:
        """The leg as sent (its role and ask-based prices); without ids, told apart by its TP's price. A TP whose
        price can't be seen still marks a profit leg: the first one sent (the correction then fixes its price)."""
        if rec.get("ids") and i in rec["ids"]:
            return rec["legs"][rec["ids"].index(i)]
        with_tp = [x for x in rec["legs"] if x["tp"] is not None]
        if tp is None or not with_tp:
            return rec["legs"][-1]
        if tp.get("limit") is None:
            return with_tp[0]
        return min(with_tp, key=lambda x: abs(x["tp"] - tp["limit"]))

    def _adopt(self, rec: dict, snap: dict, pos: dict, filled: list[str], now: float,
               past: bool) -> tuple[list[dict], list[dict]]:
        """The entry filled: re-plan to what filled, correct every stop and TP to the real average fill, and give
        any contract whose bracket stop can't be seen a stop of its own."""
        c = self.cfg
        tick, sym = c["tick"], rec["symbol"]
        avg = float(pos["avg"])
        legs, sent_stops = [], []
        for i in filled:
            s, t = self._child(snap, i, "stop"), self._child(snap, i, "limit")
            if t and t.get("limit") is None:  # a target whose price can't be seen: taken as sent
                t = {**t, "limit": self._sent_leg(rec, i, t)["tp"]}
            sent = self._sent_leg(rec, i, t)
            moved = bool(t and sent["tp"] is not None and t["limit"] is not None and abs(t["limit"] - sent["tp"]) > tick / 2)
            seen = s.get("stop") if s else None  # a stop whose price can't be seen yet: taken as sent
            legs.append({"role": sent["role"], "entry_id": i, "stop_id": str(s["id"]) if s else None,
                         "tp_id": str(t["id"]) if t else None, "tp_moved_by_him": moved,
                         "stop": (seen if seen is not None else sent["stop"]) if s else None,
                         "tp": t["limit"] if t else None, "done": None})
            sent_stops.append(sent["stop"])
        # the profit roles go to the legs with a TP (and a stop), in order; every other leg is a runner
        n = len(legs)
        with_tp = sorted((leg for leg in legs if leg["tp_id"] and leg["stop_id"]), key=lambda leg: RANK[leg["role"]])
        for leg in legs:
            leg["role"] = "runner"
        for leg, role in zip(with_tp, [r for r in ROLES[n] if r != "runner"]):
            leg["role"] = role
        # a stop he dragged before the correction sets the price for all; else the stop % below the fill
        dragged = [leg for leg, was in zip(legs, sent_stops) if leg["stop"] is not None and abs(leg["stop"] - was) > tick / 2]
        stop = dragged[-1]["stop"] if dragged else up(avg * (1 - rec["stop_pct"] / 100), tick)
        acts = []
        for leg in legs if not past else []:  # past the time exit: no corrections, the exit cancels everything
            if leg["stop_id"] is None:
                acts += self._restop(leg, stop, sym)
                continue
            if abs(leg["stop"] - stop) > tick / 2:
                acts.append(self._act("modify", id=leg["stop_id"], symbol=sym, qty=1, price=stop, leg=leg["entry_id"],
                                      what=f"correct a stop to {p2(stop)} (it stays at {p2(leg['stop'])})"))
            if leg["tp_id"] and leg["role"] == "runner":
                acts.append(self._act("cancel", id=leg["tp_id"], symbol=sym, leg=leg["entry_id"], tp=True,
                                      what=f"cancel the extra target at {p2(leg['tp'])}"))
            elif leg["tp_id"] and not leg["tp_moved_by_him"]:
                want = up(avg * (1 + c[leg["role"]]), tick)
                if leg["tp"] is None or abs(leg["tp"] - want) > tick / 2:
                    acts.append(self._act("modify", id=leg["tp_id"], symbol=sym, kind="limit", qty=1, price=want,
                                          leg=leg["entry_id"], what=f"correct a target to {p2(want)} (it stays at {p2(leg['tp'])})"))
        self.plan = SplitPlan(symbol=sym, name=rec.get("name") or sym, n0=n, avg=avg, armed_at=now, legs=legs,
                              high=float(sell_price(pos) or avg))
        if rec is self.entry:
            self.entry = None
        else:
            self._drop_lost(rec)
        self._agree()  # a new plan starts with no timers running
        self._save()
        targets = []
        for leg in sorted(legs, key=lambda leg: RANK[leg["role"]]):
            if leg["role"] != "runner":
                px = leg["tp"] if leg["tp_moved_by_him"] else up(avg * (1 + c[leg["role"]]), tick)
                targets.append(f"PT{RANK[leg['role']] + 1} {p2(px)}")
        head = f"You're in, sir: {n} at {p2(avg)}." if n == rec["qty"] else f"Only {n} of {rec['qty']} filled, sir, at {p2(avg)}."
        plan = ", ".join([f"Stop {p2(stop)}"] + targets) + (", then I trail the runner." if targets else "; just the time exit.")
        bare = sum(1 for leg in legs if leg["stop_id"] is None)
        if bare and not past:
            plan += f" {bare} had no stop I could see: placing one at {p2(stop)}."
        return self._send(acts, now), [event("Rules armed", f"{head} {plan}", level="warn" if bare else "info")]

    def _restop(self, leg: dict, price: float, sym: str) -> list[dict]:
        """A stop for a contract that has none. Its TP goes first: a plain stop beside it would be uncovered."""
        place = {"cmd": "place", "symbol": sym, "kind": "stop", "qty": 1, "price": price, "leg": leg["entry_id"],
                 "what": f"place a stop at {p2(price)}"}
        if leg["tp_id"]:
            return [self._act("cancel", id=leg["tp_id"], symbol=sym, leg=leg["entry_id"], tp=True, then=place,
                              what="cancel a target to make room for its missing stop")]
        return [self._act(**place)]

    def _step(self, snap: dict, now: float) -> tuple[list[dict], list[dict]]:
        p, c = self.plan, self.cfg
        pos = self._pos(snap, p.symbol)
        mine = [o for o in snap.get("working") or [] if o["symbol"] == p.symbol and o["side"] == "sell"]
        if pos is None:  # closed: a sell left working on a flat position would open a short, so cancel it
            acts = [self._act("cancel", id=str(o["id"]), symbol=p.symbol, what="cancel a leftover order") for o in mine]
            self.plan = None
            self._agree()
            self._save()
            return self._send(acts, now), [event("Rules done", "Trade closed. Rules off.", speak=False)]
        if sell_price(pos) is not None:
            p.high = max(p.high, float(sell_price(pos)))
        if self.inflight or now < self.settle_until:
            return [], []

        # which brackets filled since last time (a TP fill is a profit target taken)
        sold = {str(f.get("id")): f for f in snap.get("fills") or [] if f.get("symbol") == p.symbol and f.get("side") == "sell"}
        events = []
        for leg in p.live():
            if leg["tp_id"] and leg["tp_id"] in sold:
                leg["done"] = "tp"
                p.k += 1
                events.append(self._pt_event(p.k, sold[leg["tp_id"]], leg))
            elif leg["stop_id"] in sold:
                leg["done"] = "stop"
        if events or any(leg["done"] for leg in p.legs):
            self._save()
        live = p.live()

        # the position must match the brackets still open (TradingView shows fills and positions separately)
        q = float(pos["qty"])
        if pos["side"] != "long" or abs(q - len(live)) > EPS:
            if pos["side"] == "long" and self._grace("position", now):
                return [], events
            why = "you added to or changed the position" if pos["side"] != "long" or q > len(live) else \
                "you sold part of the position yourself"
            return self._takeover(why, events)
        self._agree("position")  # now, before any early return: a stale timer would cut the next lag's grace
        if c["time_exit"] and self._past_exit(now):
            return self._time_exit(mine, int(q), now, events)
        if now < self.backoff_until:  # an order was just refused: try again in a little while
            return [], events

        by_id = {str(o["id"]): o for o in mine}
        for leg in live:  # a stop Jarvis placed but whose id the broker didn't say: the plain stop that appeared
            if leg["stop_id"] == "?":
                taken = {x["stop_id"] for x in live} | {x["tp_id"] for x in live}
                new = next((o for o in mine if not o.get("parent") and o["type"] in ("stop", "stop_limit")
                            and str(o["id"]) not in taken), None)
                if new:
                    leg["stop_id"] = str(new["id"])
                    self._save()
        known = {leg["stop_id"] for leg in live if leg["stop_id"]} | {leg["tp_id"] for leg in live if leg["tp_id"]}
        done = {leg["entry_id"] for leg in p.legs if leg["done"]}
        lingering = [o for o in mine if str(o["id"]) not in known and o.get("parent") in done]
        if [o for o in mine if str(o["id"]) not in known and o.get("parent") not in done]:
            return self._takeover("you placed your own sell order", events)
        missing = [leg for leg in live if (leg["stop_id"] and leg["stop_id"] not in by_id)
                   or (leg["tp_id"] and leg["tp_id"] not in by_id)]
        if lingering or missing:  # a filled bracket's other half not cancelled yet, or a fill not shown yet
            if self._grace("orders", now):
                return [], events
            if missing:
                return self._takeover("you cancelled a stop or a target", events)
            return self._send([self._act("cancel", id=str(o["id"]), symbol=p.symbol, what="cancel a filled bracket's leftover")
                               for o in lingering], now), events
        self._agree("orders")
        bare = [leg for leg in live if leg["stop_id"] is None]
        if bare:  # a contract without a stop (its bracket stop never showed, or placing one was refused): never leave it
            price = min((leg["stop"] for leg in live if leg["stop"] is not None), default=None) or \
                up(p.avg * (1 - c["entry_stop_pct"]), c["tick"])
            return self._send([a for leg in bare for a in self._restop(leg, price, p.symbol)], now), events

        tick = c["tick"]
        moved = []  # stops he dragged
        for leg in live:
            s = by_id.get(leg["stop_id"])
            if s is None:  # placed, not shown yet
                continue
            if leg["stop"] is None and s.get("stop") is not None:  # a price not known yet: what the broker shows
                leg["stop"] = s["stop"]
                self._save()
            if s.get("stop") is not None and leg["stop"] is not None and abs(s["stop"] - leg["stop"]) > tick / 2:
                moved.append((leg, s["stop"]))
            t = by_id.get(leg["tp_id"]) if leg["tp_id"] else None
            if t and t.get("limit") is not None and (leg["tp"] is None or abs(t["limit"] - leg["tp"]) > tick / 2):  # his TP
                leg["tp"], leg["tp_moved_by_him"] = t["limit"], True
                self._save()
                events.append(event("Target moved", f"Target moved to {p2(t['limit'])}. I'll leave it there.", speak=False))
        if p.k == 0:  # before PT1 the stops are his: keep them together, the last one he moved wins
            if not moved:
                return [], events
            price = moved[-1][1]
            for leg, px in moved:
                leg["stop"] = px
            self._save()
            acts = [self._act("modify", id=leg["stop_id"], symbol=p.symbol, qty=1, price=price, leg=leg["entry_id"],
                              what=f"move the other stops to {p2(price)}")
                    for leg in live if leg["stop_id"] != "?" and (leg["stop"] is None or abs(leg["stop"] - price) > tick / 2)]
            if acts:
                acts[-1]["say"] = f"Stops together at {p2(price)}."
            return self._send(acts, now), events
        if moved:
            return self._takeover("you moved the stop", events)
        # after a profit: the stops are mine
        want, base = stop_target(p.avg, p.size, p.k, p.high, c)
        acts = []
        for leg in (x for x in live if x["stop_id"] != "?"):  # (a stop placed but not seen yet waits a reading)
            mandatory = leg["stop"] is None or leg["stop"] < base - EPS
            if mandatory or (want - leg["stop"]) >= c["min_step"] - EPS:
                acts.append(self._act("modify", id=leg["stop_id"], symbol=p.symbol, qty=1, price=want, leg=leg["entry_id"],
                                      trail=not mandatory, what=f"move the stop to {p2(want)}"))
        return self._send(acts, now), events

    def _time_exit(self, mine: list[dict], q: int, now: float, events: list[dict]) -> tuple[list[dict], list[dict]]:
        """Cancel every TP and stop first (IBKR won't take a market sale beside them), then close."""
        p = self.plan
        if not p.closing:
            p.closing = True
            self._save()
        if mine:
            return self._send([self._act("cancel", id=str(o["id"]), symbol=p.symbol, what="cancel the orders for the time exit")
                               for o in mine], now), events
        if not p.close_sent:
            p.close_sent = True
            self._save()
            return self._send([self._act("close", symbol=p.symbol, qty=q, what="close the position")], now), events
        return [], events

    # ---------- results of order actions ----------

    def result(self, res: dict, now: float | None = None) -> tuple[list[dict], list[dict]]:
        now = now or time.time()
        rec = self._record(res.get("req"))
        if rec is not None:
            return self._entry_result(rec, res)
        a = self.inflight.pop(str(res.get("req")), None)
        if a is None:
            return [], []
        self.settle_until = now + self.cfg["settle_s"]
        p = self.plan
        if not res.get("ok"):
            err = res.get("error") or "rejected by the broker"
            if a.get("entry_req"):  # an unfilled entry buy wouldn't cancel: keep watching it, say so once
                rec = self._record(a["entry_req"])
                if rec is None or rec.get("cancel_warned"):
                    return [], []
                rec["cancel_warned"] = True
                self._save()
                return [], [event("Order failed", f"Sir, I couldn't cancel the unfilled entry order: {err}. "
                                                  f"I'll keep trying, and manage it if it fills.", level="warn")]
            self.backoff_until = now + self.cfg["retry_s"]
            if a["cmd"] == "close" and p:
                p.close_sent = False
                self._save()
            return [], [event("Order failed", f"Sir, I couldn't {a['what']}: {err}.", level="warn")]
        if a["cmd"] == "close":
            return [], [event("Time exit", f"{self._exit_time_text(now)}, sir. Closed you out at market.")]
        leg = next((x for x in p.legs if x["entry_id"] == a.get("leg")), None) if p else None
        if leg is None:
            return [], []
        if a["cmd"] == "modify":
            leg["tp" if a.get("kind") == "limit" else "stop"] = a["price"]
            self._save()
            if a.get("trail"):
                return [], [event("Trailing", f"Trailing. Stop up to {p2(a['price'])}.")]
            if a.get("say"):
                return [], [event("Stops moved", a["say"], speak=False)]
        elif a["cmd"] == "cancel" and a.get("tp"):
            leg["tp_id"] = leg["tp"] = None
            self._save()
            if a.get("then"):  # its target is gone: now the stop it was missing
                return self._send([self._act(**a["then"])], now), []
        elif a["cmd"] == "place":
            leg["stop_id"], leg["stop"] = (str(res["id"]) if res.get("id") else "?"), a["price"]
            self._save()
            return [], [event("Stop placed", f"Stop placed at {p2(a['price'])} on the contract that had none.")]
        return [], []

    def _record(self, req) -> dict | None:
        """The entry (pending or lost track of) that an `enter` command's req belongs to."""
        return next((r for r in ([self.entry] if self.entry else []) + self.lost if r["req"] == str(req)), None)

    def _entry_result(self, e: dict, res: dict) -> tuple[list[dict], list[dict]]:
        ids = [str(i) if i else None for i in res.get("ids") or []]
        errors = [x for x in res.get("errors") or [] if x]
        if not res.get("ok") and res.get("unsure"):  # no answer from the page: orders may have gone out
            if e is not self.entry:  # already lost track of: keep watching for its fills
                return [], []
            return self._lose("Sir, I can't tell if the entry went in; I'm watching for its fills.")
        if res.get("ok") and not any(ids) and not errors:  # accepted, but the broker gave no ids (TradingView Paper)
            if e is not self.entry:
                return [], []
            return self._lose("Sir, the entry went in but the broker gave me no order ids; I'm watching for its fills.",
                              title="Entry sent")
        if not res.get("ok") or not any(ids):
            if e is self.entry:
                self.entry = None
            else:
                self._drop_lost(e)
            self._save()
            why = res.get("error") or (errors[0] if errors else "no order was placed")
            return [], [{"title": "Entry refused", "text": f"Entry refused: {why}.",
                         "say": f"Sir, the entry was refused: {why}.", "level": "warn"}]
        e["ids"] = (ids + [None] * len(e["legs"]))[:len(e["legs"])]
        self._save()
        if not errors:
            return [], []
        n = len(errors)
        return [], [event("Entry", f"Sir, {n} of {len(e['legs'])} entry orders {'was' if n == 1 else 'were'} refused: "
                                   f"{errors[0]}.", level="warn")]

    # ---------- internals ----------

    def _pt_event(self, n: int, fill: dict, leg: dict) -> dict:
        p = self.plan
        want, _ = stop_target(p.avg, p.size, n, p.high, self.cfg)
        at = p2(fill.get("avg") or leg["tp"])
        if n == 1:
            rest = [x for x in p.live() if x["tp_id"]]
            nxt = f" PT2 at {p2(rest[0]['tp'])} next." if rest else ""
            return event("PT1 sold", f"PT1 sold, sir. 1 at {at}. Stop to break-even: {p2(want)}.{nxt}")
        return event(f"PT{n} sold", f"PT{n} sold, sir. 1 at {at}. Runner locked at {p2(want)}.")

    def _takeover(self, why: str, events: list[dict] = ()) -> tuple[list[dict], list[dict]]:
        self.handover = self.plan.symbol
        self.plan = None
        self._agree()
        self.settle_until = 0.0
        self._save()
        return [], [*events, event("Rules off", f"Understood, sir: {why}. I've stepped back.", level="warn")]

    def _lose(self, text: str, title: str = "Entry unclear") -> tuple[list[dict], list[dict]]:
        """Stop waiting on the entry (a new ticket may go), but keep watching for it for the rest of the day."""
        self.lost.append(self.entry)
        self.entry = None
        self._save()
        return [], [event(title, text, level="warn")]

    def _grace(self, key: str, now: float) -> bool:
        """TradingView updates positions, orders and fills separately: allow a moment for them to agree. Each check
        (`key`) has its own timer, running from when it first disagreed until _agree() sees it agree again."""
        since = self.mismatch_since.setdefault(key, now)
        return now - since < self.cfg["settle_s"]

    def _agree(self, key: str | None = None) -> None:
        """That check agrees (its timer stops); no key: every timer stops (the plan ended or a new one began)."""
        if key is None:
            self.mismatch_since.clear()
        else:
            self.mismatch_since.pop(key, None)

    def _drop_lost(self, rec: dict) -> None:
        self.lost = [r for r in self.lost if r is not rec]
        self._agree(f"lost:{rec['req']}")

    @staticmethod
    def _pos(snap: dict, symbol: str) -> dict | None:
        return next((x for x in snap.get("positions") or [] if x["symbol"] == symbol and x.get("qty")), None)

    @staticmethod
    def _child(snap: dict, parent: str, kind: str) -> dict | None:
        """An entry's working bracket child: its stop, or its take-profit limit."""
        types = ("stop", "stop_limit") if kind == "stop" else ("limit",)
        return next((o for o in snap.get("working") or [] if o.get("side") == "sell" and str(o.get("parent")) == parent
                     and o.get("type") in types), None)

    def _restore(self, snap: dict) -> bool:
        """Pick up the saved state; False (try again on the next reading) while the position's average isn't known."""
        saved, self.restored = self.restored, None
        if not isinstance(saved, dict):
            return True
        try:
            p = SplitPlan(**{k: v for k, v in (saved.get("plan") or {}).items() if k in SplitPlan.__dataclass_fields__})
        except TypeError:
            p = None
        pos = self._pos(snap, p.symbol) if p else None
        if pos and pos.get("avg") is None:
            self.restored = saved
            return False
        self.entry = saved.get("entry")  # an entry under way: its own time limits apply
        self.lost = list(saved.get("lost") or [])
        if p and pos and pos["side"] == "long" and abs(float(pos["avg"]) - p.avg) <= 0.02 * p.avg \
                and float(pos["qty"]) <= len(p.live()):
            self.plan = p
        self._save()
        return True

    def _past_exit(self, now: float) -> bool:
        t = exit_dt(self.cfg, now)
        return t is not None and datetime.fromtimestamp(now, ET) >= t

    def _exit_time_text(self, now: float) -> str:
        t = exit_dt(self.cfg, now)
        return t.strftime("%H:%M") if t else "time"

    def _act(self, cmd: str, **kw) -> dict:
        return {"cmd": cmd, **kw}

    def _send(self, acts: list[dict], now: float) -> list[dict]:
        out = []
        for a in acts:
            a = dict(a)
            a["req"] = f"split-{next(self._req)}"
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
                late.append(event("Order not confirmed", f"Sir, no answer on {a['what']}. Checking.", level="warn"))
        return late

    def _save(self) -> None:
        if self.store:
            state = {"entry": self.entry, "plan": asdict(self.plan) if self.plan else None, "lost": self.lost}
            self.store.save(state if (self.entry or self.plan or self.lost) else None)
