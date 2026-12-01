"""The split rules against a simulated IBKR broker with linked brackets.

Each entry order buys 1 contract; once it fills, its bracket children appear: a stop and (for the PT legs) a
take-profit limit, both with `parent` = the entry order's id. A bracket's TP and stop are linked: when one
fills, the broker cancels the other. Working sell orders may never add up to more than the position, where a
bracket's TP + stop count once ("THIS ACCOUNT MAY NOT HOLD UNCOVERED OPTIONS POSITIONS").
"""
import asyncio
import time
from datetime import datetime

from core import trade_rules as tr
from core import trades
from core.scheduler import ET
from core.split_rules import SplitRules

SYM = "OPRA:QQQ261130C656.0"
T0 = datetime(2026, 11, 30, 10, 0, tzinfo=ET).timestamp()  # a Monday, 10:00 ET
UNCOVERED = "THIS ACCOUNT MAY NOT HOLD UNCOVERED OPTIONS POSITIONS"
CFG = dict(tr.DEFAULTS)


class Broker:
    """A tiny IBKR-like broker: entry orders with brackets, one long position, fills, a price."""

    def __init__(self, broker_id="paper"):
        self.qty, self.avg, self.bid = 0, None, None
        self.broker_id = broker_id
        self.orders = {}       # id -> order (buys and sells)
        self.legs = {}         # entry id -> {"tp", "stop"} its bracket, for when it fills
        self.fills = []
        self.n = 0
        self.rejected = []     # every order the broker refused, with why
        self.uncovered = []    # any moment the working sells added up to more than the position
        self.reject_legs = {}  # leg index -> error, at entry
        self.linger = False    # a filled TP's own stop stays working (IBKR hasn't cancelled it yet)
        self.reject_cancel = False  # entry buys refuse to cancel

    def _id(self, p="o"):
        self.n += 1
        return f"{p}{self.n}"

    def _new(self, kind, price, parent=None, qty=1):
        oid = self._id()
        self.orders[oid] = {"id": oid, "symbol": SYM, "side": "sell", "qty": qty, "status": 6, "parent": parent,
                            "type": kind, "stop": price if kind == "stop" else None, "limit": price if kind == "limit" else None}
        return oid

    def sells(self):
        return [o for o in self.orders.values() if o["side"] == "sell"]

    def covered(self, change=None):
        """What the working sells add up to; a bracket (same parent) counts once, at its larger leg."""
        groups = {}
        for o in self.sells():
            q = change[1] if change and o["id"] == change[0] else o["qty"]
            key = o["parent"] or o["id"]
            groups[key] = max(groups.get(key, 0), q)
        return sum(groups.values())

    def _check(self):
        if self.covered() > self.qty:
            self.uncovered.append((self.covered(), self.qty))

    def snap(self):
        pos = [{"id": "1", "symbol": SYM, "name": "QQQ 656 Call", "qty": self.qty, "side": "long", "avg": self.avg,
                "pl": None, "last": self.bid, "bid": self.bid}] if self.qty else []
        return {"status": "ok", "broker": "Paper Trading", "broker_id": self.broker_id, "positions": pos,
                "working": [dict(o) for o in self.orders.values()], "fills": list(self.fills)}

    def _refuse(self, r, why):
        self.rejected.append(why)
        return {**r, "ok": False, "error": why}

    def apply(self, a):
        """Run an action like tv/trades.mjs and IBKR would, and return its result line."""
        r = {"type": "result", "req": a["req"], "ok": True}
        if a["cmd"] == "enter":
            ids, errors = [], []
            for i, leg in enumerate(a["legs"]):
                if i in self.reject_legs:
                    ids.append(None)
                    errors.append(self.reject_legs[i])
                    continue
                oid = self._id("e")
                self.orders[oid] = {"id": oid, "symbol": SYM, "side": "buy", "qty": 1, "status": 6, "parent": None,
                                    "type": "market", "stop": None, "limit": None}
                self.legs[oid] = leg
                ids.append(oid)
                errors.append(None)
            return {**r, "ok": any(e is None for e in errors), "ids": ids, "errors": errors}
        if a["cmd"] == "cancel":
            o = self.orders.get(a["id"])
            if o is None:
                return r
            if o["side"] == "buy" and a["id"] not in (a.get("entry_ids") or []):
                return self._refuse(r, "not a sell order")
            if o["side"] == "buy" and self.reject_cancel:
                return self._refuse(r, "cancel refused")
            del self.orders[a["id"]]
            return r
        if a["cmd"] == "modify":
            o = self.orders[a["id"]]
            if a.get("kind") == "limit":
                assert o["type"] == "limit" and o["parent"], "only a bracket TP is modified as a limit"
            else:
                assert o["type"] == "stop"
            if self.covered((a["id"], a["qty"])) > self.qty:
                return self._refuse(r, UNCOVERED)
            o.update(qty=a["qty"], **({"limit": a["price"]} if a.get("kind") == "limit" else {"stop": a["price"]}))
            return {**r, "id": a["id"]}
        if a["cmd"] == "place":
            assert a["kind"] in ("stop", "limit")
            if self.covered() + a["qty"] > self.qty:
                return self._refuse(r, UNCOVERED)
            return {**r, "id": self._new(a["kind"], a["price"], qty=a["qty"])}
        if a["cmd"] == "close":
            if self.covered():
                return self._refuse(r, UNCOVERED)
            self.fills.append({"id": self._id("m"), "symbol": SYM, "side": "sell", "avg": self.bid, "type": "market",
                               "qty": self.qty, "filled": self.qty})
            self.qty = 0
            return r
        raise AssertionError(f"unknown command {a}")

    def fill_entries(self, which=None, avg=2.66, no_stop=(), at=T0 + 1):
        """The entry orders fill (all, or the given leg indexes), at TradingView's average `avg`, at time `at`.
        Legs in `no_stop` show no bracket stop (only their TP, if they have one)."""
        entries = [oid for oid, o in self.orders.items() if o["side"] == "buy"]
        for i, oid in enumerate(entries):
            if which is not None and i not in which:
                continue
            del self.orders[oid]
            self.fills.append({"id": oid, "symbol": SYM, "side": "buy", "avg": avg, "type": "market", "qty": 1, "filled": 1,
                               "time": at * 1000})
            self.qty += 1
            leg = self.legs[oid]
            if i not in no_stop:
                self._new("stop", leg["stop"], parent=oid)
            if leg["tp"] is not None:
                self._new("limit", leg["tp"], parent=oid)
        self.avg, self.bid = avg, avg

    def move(self, price):
        """The bid moves: resting orders fill, and a filled bracket child cancels its sibling."""
        self.bid = price
        for oid, o in list(self.orders.items()):
            if oid not in self.orders or o["side"] != "sell" or not self.qty:
                continue
            hit = (o["type"] == "limit" and price >= o["limit"]) or (o["type"] == "stop" and price <= o["stop"])
            if not hit:
                continue
            q = min(o["qty"], self.qty)
            self.qty -= q
            del self.orders[oid]
            self.fills.append({"id": oid, "symbol": SYM, "side": "sell", "avg": o["limit"] or o["stop"], "type": o["type"],
                               "qty": q, "filled": q})
            if o["parent"] and not (self.linger and o["type"] == "limit"):
                for sid, s in list(self.orders.items()):
                    if s["parent"] == o["parent"]:
                        del self.orders[sid]
        self._check()


def entry(qty=3, req="enter-1"):
    legs = [{"role": "pt1", "tp": 2.91, "stop": 2.25}] + ([{"role": "pt2", "tp": 3.17, "stop": 2.25}] if qty == 3 else []) \
        + [{"role": "runner", "tp": None, "stop": 2.25}]
    return {"symbol": SYM, "name": "QQQ 656 Call (today)", "qty": qty, "legs": legs, "stop_pct": 15, "ask": 2.64,
            "sent_at": T0, "req": req}


def enter_cmd(e):
    return {"cmd": "enter", "req": e["req"], "symbol": e["symbol"], "side": 1,
            "legs": [{"tp": leg["tp"], "stop": leg["stop"]} for leg in e["legs"]]}


def run(sr, b, now, acts=None, events=None):
    """Feed results back until nothing more happens. Returns all events. Checks coverage after every action."""
    events = list(events or [])
    acts = list(acts or [])
    for _ in range(20):
        while acts:
            a = acts.pop(0)
            more_a, more_e = sr.result(b.apply(a), now)
            b._check()
            acts += more_a
            events += more_e
        now += 5  # past the settle time
        a2, e2 = sr.step(b.snap(), now)
        events += e2
        if not a2:
            return events, now
        acts = a2
    raise AssertionError("rules never settled")


def started(qty=3, store=None, reject=None):
    """Entry sent and answered; nothing filled yet."""
    b = Broker()
    b.reject_legs = dict(reject or {})
    sr = SplitRules(dict(CFG), store)
    e = entry(qty)
    sr.expect(e)
    acts, events = sr.result(b.apply(enter_cmd(e)), T0 + 0.5)
    assert acts == []
    return sr, b, events


def entered(qty=3, fill=None, avg=2.66, store=None):
    sr, b, events = started(qty, store)
    b.fill_entries(fill, avg)
    events, now = run(sr, b, T0 + 1, None, events)
    return sr, b, events, now


def stops(b):
    return sorted((o for o in b.orders.values() if o["type"] == "stop"), key=lambda o: int(o["id"][1:]))


def tps(b):
    return sorted((o for o in b.orders.values() if o["type"] == "limit"), key=lambda o: int(o["id"][1:]))


def texts(events):
    return [e["text"] for e in events]


# ---------- the simulated broker itself ----------

def test_simulator_links_brackets_and_refuses_uncovered_sells():
    b = Broker()
    b.apply(enter_cmd(entry(2)) | {"req": "x"})
    b.fill_entries()
    assert b.qty == 2 and b.covered() == 2                  # 2 brackets: stop+TP count once, runner's stop once
    r = b.apply({"cmd": "place", "req": "p", "symbol": SYM, "kind": "stop", "qty": 1, "price": 2.0})
    assert r["ok"] is False and b.rejected == [UNCOVERED]  # an unlinked third sell would exceed the 2 held
    [tp] = tps(b)
    b.move(tp["limit"])                                     # the TP fills: its own stop goes with it
    assert b.qty == 1 and len(stops(b)) == 1 and stops(b)[0]["parent"] != tp["parent"]


# ---------- after the fills ----------

def test_fills_correct_prices_to_the_real_average():
    sr, b, ev, now = entered(3, avg=2.66)                   # asked 2.64, filled 2.66
    assert [s["stop"] for s in stops(b)] == [2.27, 2.27, 2.27]
    assert [t["limit"] for t in tps(b)] == [2.93, 3.20]
    assert any("3.20" in t and "2.93" in t and "2.27" in t for t in texts(ev))
    pub = sr.public()
    assert pub["mode"] == "split" and pub["state"] == "armed" and pub["n0"] == 3 and pub["k"] == 0
    assert pub["name"] == "QQQ 656 Call (today)"
    assert [s["label"] for s in pub["steps"]] == ["PT1 2.93", "PT2 3.20"] and pub["stop"] == 2.27
    assert sr.entry is None and b.rejected == [] and b.uncovered == []
    assert sorted(leg["role"] for leg in sr.plan.legs) == ["pt1", "pt2", "runner"]


def test_drag_one_stop_before_pt1_moves_the_others():
    sr, b, ev, now = entered(3)
    stops(b)[1]["stop"] = 2.40                              # Deval drags one stop line
    ev, now = run(sr, b, now)
    assert [s["stop"] for s in stops(b)] == [2.40, 2.40, 2.40]
    assert sr.plan is not None and sr.public()["stop"] == 2.40
    stops(b)[2]["stop"] = 2.35                              # the last one he moved wins
    ev, now = run(sr, b, now)
    assert [s["stop"] for s in stops(b)] == [2.35, 2.35, 2.35] and b.rejected == []


def test_pt1_fill_moves_remaining_stops_to_break_even():
    sr, b, ev, now = entered(2)
    b.move(2.93)                                            # PT1 rests at IBKR and fills there
    ev, now = run(sr, b, now)
    assert b.qty == 1 and [s["stop"] for s in stops(b)] == [2.69] and tps(b) == []
    assert texts(ev) == ["PT1 sold, sir. 1 at 2.93. Stop to break-even: 2.69."]
    sr, b, ev, now = entered(3)
    b.move(2.93)
    ev, now = run(sr, b, now)
    assert b.qty == 2 and [s["stop"] for s in stops(b)] == [2.69, 2.69]
    assert texts(ev) == ["PT1 sold, sir. 1 at 2.93. Stop to break-even: 2.69. PT2 at 3.20 next."]
    assert b.rejected == [] and b.uncovered == []


def test_pt1_waits_for_ibkr_to_cancel_the_filled_brackets_stop():
    sr, b, ev, now = entered(2)
    b.linger = True
    b.move(2.93)                                            # PT1 filled; its own stop still shows working
    acts, ev = sr.step(b.snap(), now + 5)
    assert acts == []                                       # a modify now would be refused as uncovered
    pt1_entry = next(iter(b.legs))
    for s in [s for s in stops(b) if s["parent"] == pt1_entry]:
        del b.orders[s["id"]]                               # IBKR catches up
    ev, now = run(sr, b, now + 5)
    assert [s["stop"] for s in stops(b)] == [2.69] and b.rejected == []


def test_pt2_fill_locks_runner():
    sr, b, ev, now = entered(3)
    b.move(2.93)
    ev, now = run(sr, b, now)
    b.move(3.20)
    ev, now = run(sr, b, now)
    assert b.qty == 1 and [s["stop"] for s in stops(b)] == [2.93]   # +10%
    assert texts(ev) == ["PT2 sold, sir. 1 at 3.20. Runner locked at 2.93."]
    assert sr.public()["k"] == 2 and all(s["done"] for s in sr.public()["steps"])


def test_runner_trails_the_bid():
    sr, b, ev, now = entered(2)
    b.move(2.93)
    ev, now = run(sr, b, now)
    b.move(3.10)                                            # below +20%: no trail yet
    ev, now = run(sr, b, now)
    assert stops(b)[0]["stop"] == 2.69
    b.move(3.20)                                            # +20%: 10% below = 2.88, floor +10% = 2.93
    ev, now = run(sr, b, now)
    assert stops(b)[0]["stop"] == 2.93 and sr.public()["trailing"]
    b.move(3.30)                                            # 2.97: a step under 0.05 isn't sent
    ev, now = run(sr, b, now)
    assert stops(b)[0]["stop"] == 2.93
    b.move(3.60)
    ev, now = run(sr, b, now)
    assert stops(b)[0]["stop"] == 3.24 and "Trailing. Stop up to 3.24." in texts(ev)
    b.move(3.40)                                            # never moves down
    ev, now = run(sr, b, now)
    assert stops(b)[0]["stop"] == 3.24
    b.move(3.24)                                            # trailing stop hit
    ev, now = run(sr, b, now)
    assert b.qty == 0 and not b.orders and sr.plan is None and b.rejected == []


def test_stop_dragged_after_pt1_is_takeover():
    sr, b, ev, now = entered(3)
    b.move(2.93)
    ev, now = run(sr, b, now)
    stops(b)[0]["stop"] = 2.50                              # he moves a stop after PT1
    ev, now = run(sr, b, now)
    assert sr.plan is None and "Understood, sir: you moved the stop. I've stepped back." in texts(ev)
    assert sorted(s["stop"] for s in stops(b)) == [2.50, 2.69]   # his stop left alone
    assert sr.handover == SYM                               # the trade watcher's guard takes it from here


# ---------- partial fills ----------

def test_partial_fill_replans():
    # 3 ordered, the PT1 and PT2 legs filled: roles pt1 + runner; the PT2 leg's TP is cancelled
    sr, b, ev = started(3)
    b.fill_entries({0, 1})
    acts, _ = sr.step(b.snap(), T0 + 2)
    assert acts == []                                       # not yet: the third may still fill
    acts, ev2 = sr.step(b.snap(), T0 + 5.5)                 # no fill within 5 s: cancel what's still working
    [c] = acts
    assert c["cmd"] == "cancel" and b.orders[c["id"]]["side"] == "buy" and c["id"] in c["entry_ids"]
    ev, now = run(sr, b, T0 + 5.5, acts, ev + ev2)
    assert not [o for o in b.orders.values() if o["side"] == "buy"]
    assert sorted(leg["role"] for leg in sr.plan.legs) == ["pt1", "runner"]
    assert [t["limit"] for t in tps(b)] == [2.93] and [s["stop"] for s in stops(b)] == [2.27, 2.27]
    assert sr.entry is None and any("2 of 3" in t for t in texts(ev))
    # the PT2 and runner legs filled: the PT2 leg becomes PT1, its TP moved down to PT1
    sr, b, ev = started(3)
    b.fill_entries({1, 2})
    ev, now = run(sr, b, T0 + 1, None, ev)
    assert sorted(leg["role"] for leg in sr.plan.legs) == ["pt1", "runner"]
    assert [t["limit"] for t in tps(b)] == [2.93]
    b.move(2.93)
    ev, now = run(sr, b, now)
    assert b.qty == 1 and [s["stop"] for s in stops(b)] == [2.69] and b.rejected == []
    # one filled: the runner, time exit only, its TP cancelled, its stop kept
    sr, b, ev = started(3)
    b.fill_entries({0})
    ev, now = run(sr, b, T0 + 1, None, ev)
    assert [leg["role"] for leg in sr.plan.legs] == ["runner"] and tps(b) == []
    assert [s["stop"] for s in stops(b)] == [2.27] and sr.public()["steps"] == []
    b.move(3.60)
    ev, now = run(sr, b, now)
    assert [s["stop"] for s in stops(b)] == [2.27] and b.rejected == [] and b.uncovered == []


def test_rejected_leg_replans_to_what_was_placed():
    sr, b, ev = started(3, reject={1: "margin"})
    assert any("margin" in t for t in texts(ev))
    b.fill_entries()
    ev, now = run(sr, b, T0 + 1, None, ev)
    assert sorted(leg["role"] for leg in sr.plan.legs) == ["pt1", "runner"]
    assert [t["limit"] for t in tps(b)] == [2.93] and b.rejected == []


def test_entry_refused_clears_the_entry():
    sr = SplitRules(dict(CFG))
    sr.expect(entry(3))
    acts, ev = sr.result({"type": "result", "req": "enter-1", "ok": False, "error": "a QQQ option buy is already working"}, T0)
    assert sr.entry is None and sr.public()["state"] == "off"
    assert texts(ev) == ["Entry refused: a QQQ option buy is already working."]


def test_no_fill_in_5s_cancels_the_entry_and_clears():
    sr, b, ev = started(2)
    acts, _ = sr.step(b.snap(), T0 + 3)
    assert acts == [] and sr.public()["state"] == "entering"
    assert sr.public()["name"] == "QQQ 656 Call (today)"
    acts, ev = sr.step(b.snap(), T0 + 5.5)
    assert [a["cmd"] for a in acts] == ["cancel", "cancel"] and all(a["entry_ids"] for a in acts)
    ev, now = run(sr, b, T0 + 5.5, acts, ev)
    assert not b.orders and sr.entry is None and sr.plan is None and b.rejected == []
    assert any("No fill" in t for t in texts(ev))


def test_no_answer_to_the_entry_gives_up():
    sr = SplitRules(dict(CFG))
    sr.expect(entry(2))
    acts, ev = sr.step(Broker().snap(), T0 + 20)
    assert acts == [] and sr.entry is None and ev and ev[0]["level"] == "warn"


# ---------- his TP ----------

def test_tp_dragged_by_him_is_kept():
    # dragged before the correction: the correction leaves it
    sr, b, ev = started(3)
    b.fill_entries()
    tps(b)[0]["limit"] = 3.05
    ev, now = run(sr, b, T0 + 1, None, ev)
    assert [t["limit"] for t in tps(b)] == [3.05, 3.20]
    assert [leg["tp_moved_by_him"] for leg in sr.plan.legs if leg["role"] != "runner"] == [True, False]
    # dragged after: no modify, no takeover
    tps(b)[1]["limit"] = 3.50
    acts, ev = sr.step(b.snap(), now + 5)
    assert acts == [] and sr.plan is not None
    ev, now = run(sr, b, now)
    assert [t["limit"] for t in tps(b)] == [3.05, 3.50] and sr.plan.legs[1]["tp_moved_by_him"]
    assert [s["label"] for s in sr.public()["steps"]] == ["PT1 3.05", "PT2 3.50"]
    b.move(3.05)                                            # his target fills: that's PT1
    ev, now = run(sr, b, now)
    assert sr.plan.k == 1 and [s["stop"] for s in stops(b)] == [2.69, 2.69]


# ---------- the time exit ----------

def test_time_exit_cancels_all_then_closes():
    sr, b, ev, now = entered(3)
    late = datetime(2026, 11, 30, 15, 30, 1, tzinfo=ET).timestamp()
    acts, ev = sr.step(b.snap(), late)
    assert [a["cmd"] for a in acts] == ["cancel"] * 5       # 3 stops + 2 TPs, before any sale
    ev, now = run(sr, b, late, acts, ev)
    assert b.qty == 0 and not b.orders and sr.plan is None
    assert any("Closed you out at market" in t for t in texts(ev))
    assert b.rejected == [] and b.uncovered == []


# ---------- restart ----------

class Mem:
    v = None

    def load(self):
        return self.v

    def save(self, v):
        self.v = v


def test_restart_restores_split_plan():
    mem = Mem()
    sr, b, ev, now = entered(3, store=mem)
    b.move(2.93)
    ev, now = run(sr, b, now)
    again = SplitRules(dict(CFG), store=mem)
    assert again.active()
    again.step(b.snap(), now + 60)
    assert again.plan and again.plan.k == 1 and len(again.plan.legs) == 3
    b.move(3.20)
    ev, now = run(again, b, now + 60)
    assert [s["stop"] for s in stops(b)] == [2.93] and "PT2 sold" in texts(ev)[0]


def test_restart_with_the_position_gone_forgets_the_plan():
    mem = Mem()
    sr, b, ev, now = entered(2, store=mem)
    again = SplitRules(dict(CFG), store=mem)
    again.step(Broker().snap(), now + 60)
    assert again.plan is None and not again.active() and mem.v is None


def test_settings_store_keeps_its_own_key(tmp_path):
    from core import db
    conn = db.connect(tmp_path / "j.db")
    tr.SettingsStore(conn).save({"a": 1})
    s = tr.SettingsStore(conn, SplitRules.KEY)
    assert s.load() is None
    s.save({"b": 2})
    assert s.load() == {"b": 2} and tr.SettingsStore(conn).load() == {"a": 1}


# ---------- a whole trade ----------

def test_simulator_never_sees_uncovered():
    sr, b, ev, now = entered(3, avg=2.66)
    stops(b)[0]["stop"] = 2.40                              # he drags a stop before PT1
    ev, now = run(sr, b, now)
    for px in (2.80, 2.93, 3.05, 3.20, 3.40, 3.70, 4.00):   # PT1, PT2, then the runner trails
        b.move(px)
        ev, now = run(sr, b, now)
    assert stops(b)[0]["stop"] == 3.60
    b.move(3.55)                                            # trailing stop hit
    ev, now = run(sr, b, now)
    assert b.qty == 0 and not b.orders and sr.plan is None
    assert b.rejected == [] and b.uncovered == []


# ---------- the trade watcher ----------

def watcher():
    """The watcher steps the rules on the real clock: no time exit, and entries stamped now."""
    cfg = {**CFG, "time_exit": False}
    w = trades.TradeWatcher(rules=tr.RuleBook(cfg), split=SplitRules(dict(cfg)))
    sent = []

    async def send(cmd):
        sent.append(cmd)

    w.send = send
    return w, sent


def test_watcher_routes_to_the_split_rules_and_clears_the_pending_entry():
    w, sent = watcher()
    b = Broker()
    e = {**entry(3), "sent_at": time.time()}
    w.pending_entry = e
    w.split.expect(e)
    asyncio.run(w.handle(b.apply(enter_cmd(e))))
    assert w.pending_entry is not None and w.status()["rules"]["state"] == "entering"
    b.fill_entries()
    asyncio.run(w.handle(b.snap()))
    assert w.pending_entry is None and w.status()["rules"]["mode"] == "split"
    orders = [c for c in sent if c["cmd"] != "watch"]
    assert orders and all(c["req"].startswith("split-") for c in orders)
    assert {c["cmd"] for c in orders} == {"modify"}
    assert any(c.get("kind") == "limit" for c in orders)   # the TP corrections go out as limit modifies
    res = asyncio.run(w.rules_action("disarm"))
    assert res["ok"] and w.split.plan is None and w.status()["rules"]["state"] != "armed"


def test_watcher_cancel_of_an_entry_carries_its_ids():
    w, sent = watcher()
    b = Broker()
    e = {**entry(2), "sent_at": time.time()}
    w.pending_entry = e
    w.split.expect(e)
    asyncio.run(w.handle(b.apply(enter_cmd(e))))
    w.split.cfg = {**w.split.cfg, "entry_fill_s": -1}       # the 5 s are up
    asyncio.run(w.handle(b.snap()))
    cancels = [c for c in sent if c["cmd"] == "cancel"]
    assert len(cancels) == 2 and all(c["entry_ids"] == ["e1", "e2"] for c in cancels)


def test_watcher_manual_trade_still_goes_to_the_rule_book():
    w, sent = watcher()
    asyncio.run(w.handle({"status": "ok", "broker_id": "paper", "positions": [], "working": [], "fills": []}))
    pos = {"id": "1", "symbol": SYM, "name": "x", "qty": 2, "side": "long", "avg": 4.0, "pl": None, "last": 4.0, "bid": 4.0}
    asyncio.run(w.handle({"status": "ok", "broker_id": "paper", "positions": [pos], "working": [], "fills": []}))
    assert w.status()["rules"]["state"] == "offered" and "mode" not in w.status()["rules"]


# ---------- never abandon what Jarvis bought ----------

def given_up(qty=3, store=None):
    """Entry placed at the broker, but its answer hasn't arrived: after the time limit Jarvis stops waiting."""
    b = Broker()
    sr = SplitRules(dict(CFG), store)
    e = entry(qty)
    sr.expect(e)
    res = b.apply(enter_cmd(e))                         # the answer is held back
    acts, ev = sr.step(b.snap(), T0 + 14)
    assert acts == [] and sr.entry is None and len(sr.lost) == 1 and ev[0]["level"] == "warn"
    return sr, b, res


def test_late_enter_answer_after_the_give_up_is_adopted():
    sr, b, res = given_up(3)
    acts, ev = sr.result(res, T0 + 20)                  # the answer turns up late: its ids are kept
    assert acts == [] and sr.lost[0]["ids"] == ["e1", "e2", "e3"]
    b.fill_entries()
    ev, now = run(sr, b, T0 + 20)
    assert sr.plan is not None and sr.lost == [] and any("You're in" in t for t in texts(ev))
    assert [s["stop"] for s in stops(b)] == [2.27, 2.27, 2.27] and [t["limit"] for t in tps(b)] == [2.93, 3.20]
    b.move(2.93)
    ev, now = run(sr, b, now)
    assert [s["stop"] for s in stops(b)] == [2.69, 2.69] and b.rejected == [] and b.uncovered == []


def test_lost_entry_is_adopted_from_its_fills_even_after_a_restart():
    mem = Mem()
    sr, b, res = given_up(2, store=mem)                 # no answer ever arrives
    again = SplitRules(dict(CFG), store=mem)
    b.fill_entries()                                    # the buys fill later
    ev, now = run(again, b, T0 + 30)
    assert again.plan is not None and sorted(leg["role"] for leg in again.plan.legs) == ["pt1", "runner"]
    assert [s["stop"] for s in stops(b)] == [2.27, 2.27] and [t["limit"] for t in tps(b)] == [2.93]
    assert again.lost == [] and b.rejected == [] and b.uncovered == []


def test_a_leg_without_a_visible_stop_gets_one_and_both_are_managed():
    sr, b, ev = started(3)
    b.fill_entries(no_stop={1})                         # the PT2 leg's bracket stop never shows
    ev, now = run(sr, b, T0 + 1, None, ev)
    assert sr.plan is None                              # a moment for it to show...
    ev, now = run(sr, b, T0 + 9, None, ev)              # ...then the contracts are adopted anyway
    assert sr.plan is not None and sr.entry is None
    assert [s["stop"] for s in stops(b)] == [2.27, 2.27, 2.27]   # its TP made room for a stop of its own
    assert [t["limit"] for t in tps(b)] == [2.93]
    assert any("had no stop" in t for t in texts(ev)) and any("Stop placed at 2.27" in t for t in texts(ev))
    assert sorted(leg["role"] for leg in sr.plan.legs) == ["pt1", "runner", "runner"]
    b.move(2.93)                                        # PT1: both remaining contracts to break-even
    ev, now = run(sr, b, now)
    assert [s["stop"] for s in stops(b)] == [2.69, 2.69]
    b.move(3.20)                                        # then they trail together
    ev, now = run(sr, b, now)
    assert [s["stop"] for s in stops(b)] == [2.93, 2.93]
    assert b.rejected == [] and b.uncovered == []


def test_an_entry_buy_that_wont_cancel_is_kept_and_adopted_when_it_fills():
    sr, b, ev = started(2)
    b.reject_cancel = True
    acts, ev = sr.step(b.snap(), T0 + 5.5)
    ev, now = run(sr, b, T0 + 5.5, acts, ev)
    warned = [t for t in texts(ev) if "couldn't cancel the unfilled entry" in t]
    assert len(warned) == 1 and sr.entry is not None   # still tracked, not dropped
    acts, ev = sr.step(b.snap(), T0 + 40)               # tries again a while later, without saying it again
    ev, now = run(sr, b, T0 + 40, acts, ev)
    assert not [t for t in texts(ev) if "couldn't cancel" in t] and sr.entry is not None
    b.fill_entries()                                    # the buys fill after all
    ev, now = run(sr, b, now)
    assert sr.plan is not None and sr.entry is None and [s["stop"] for s in stops(b)] == [2.27, 2.27]
    assert set(b.rejected) == {"cancel refused"} and b.uncovered == []


def test_time_exit_covers_legs_adopted_after_a_give_up():
    sr, b, res = given_up(3)
    late = datetime(2026, 11, 30, 15, 30, 1, tzinfo=ET).timestamp()
    b.fill_entries()                                    # the buys only show at the time exit
    acts, ev = sr.step(b.snap(), late)
    assert acts == [] and sr.plan is not None           # adopted, no corrections: the exit is next
    ev, now = run(sr, b, late, acts, ev)
    assert b.qty == 0 and not b.orders and sr.plan is None
    assert any("Closed you out at market" in t for t in texts(ev))
    assert b.rejected == [] and b.uncovered == []


def test_watcher_adopts_a_lost_entry_when_its_fills_show():
    w, sent = watcher()
    b = Broker()
    e = {**entry(2), "sent_at": time.time() - 20}       # sent 20 s ago, never answered
    w.pending_entry = e
    w.split.expect(e)
    b.apply(enter_cmd(e))
    asyncio.run(w.handle(b.snap()))
    assert w.pending_entry is None and w.split.lost and w.status()["rules"]["state"] == "off"
    b.fill_entries(at=e["sent_at"] + 1)
    asyncio.run(w.handle(b.snap()))
    assert w.status()["rules"]["mode"] == "split" and w.status()["rules"]["state"] == "armed"
    assert [c for c in sent if c["cmd"] == "modify"]


def test_a_lost_entry_never_adopts_his_own_later_buy():
    sr, b, res = given_up(2)
    late_buy = {"id": "his", "symbol": SYM, "side": "buy", "avg": 2.80, "type": "market", "qty": 1, "filled": 1,
                "time": (T0 + 600) * 1000}             # ten minutes later: his own trade, not the lost entry's
    b.orders.clear()
    b.qty, b.avg, b.bid = 1, 2.80, 2.80
    b.fills.append(late_buy)
    acts, ev = sr.step(b.snap(), T0 + 610)
    assert acts == [] and sr.plan is None
    sr.expect(entry(2, req="enter-2"))                  # a new confirmed entry ends the old record
    assert sr.lost == []


# ---------- a lost entry adopts only its own contracts ----------

def his_buy(b, qty=2, at=T0 + 1800, avg=3.10):
    """Deval buys the same contract himself later the same day."""
    b.qty, b.avg, b.bid = qty, avg, avg
    b.fills.append({"id": "his", "symbol": SYM, "side": "buy", "avg": avg, "type": "market", "qty": qty, "filled": qty,
                    "time": at * 1000})


def test_a_lost_entry_that_closed_never_adopts_his_later_trade():
    for answered in (False, True):                      # without ids, and with the late answer's ids
        sr, b, res = given_up(2)
        if answered:
            sr.result(res, T0 + 20)
        b.fill_entries()                                # its fills, during the outage...
        b.qty = 0
        b.orders.clear()                                # ...and stopped out before Jarvis saw a reading
        acts, ev = sr.step(b.snap(), T0 + 300)          # flat with the entry's fills: maybe just a lagging position...
        assert acts == [] and sr.plan is None and sr.lost
        acts, ev = sr.step(b.snap(), T0 + 305)          # ...still flat after the grace: it's over
        assert acts == [] and sr.plan is None and sr.lost == []
        his_buy(b)
        acts, ev = sr.step(b.snap(), T0 + 1810)
        assert acts == [] and sr.plan is None and not any("You're in" in t for t in texts(ev))


def test_a_lost_entry_never_adopts_a_position_it_did_not_see_close():
    """Jarvis is down while the entry fills, closes, and he buys the contract again: in doubt, it doesn't adopt."""
    for answered in (False, True):
        sr, b, res = given_up(2)
        if answered:
            sr.result(res, T0 + 20)
        b.fill_entries()
        b.qty = 0
        b.orders.clear()
        his_buy(b)                                      # the first reading Jarvis sees: his 2-lot
        acts, ev = sr.step(b.snap(), T0 + 1810)
        assert acts == [] and sr.plan is None and sr.lost == [] and not any("You're in" in t for t in texts(ev))
        assert not b.orders


def test_a_lost_entry_ignores_buys_without_a_time():
    sr, b, res = given_up(2)
    b.fill_entries()
    for f in b.fills:
        f["time"] = None                                # can't tell when they filled: not provably the entry's
    acts, ev = sr.step(b.snap(), T0 + 30)
    assert acts == [] and sr.plan is None


def test_watcher_offers_the_rules_for_his_trade_after_a_lost_entry():
    w, sent = watcher()
    b = Broker()
    e = {**entry(2), "sent_at": time.time() - 600}
    w.split.expect(e)
    b.apply(enter_cmd(e))                               # never answered
    w.split.step(b.snap(), e["sent_at"] + 14)
    assert w.split.lost
    b.fill_entries(at=e["sent_at"] + 1)
    b.qty = 0
    b.orders.clear()
    his_buy(b, at=time.time() - 10)
    asyncio.run(w.handle(b.snap()))
    assert w.split.plan is None and w.status()["rules"]["state"] == "offered"
    assert not [c for c in sent if c["cmd"] != "watch"]


def test_a_lost_entry_retires_at_once_when_a_sale_shows_it_closed():
    sr, b, res = given_up(2)
    sr.result(res, T0 + 20)
    b.fill_entries()
    b.move(2.25)                                        # its stops fill: the sells show
    acts, ev = sr.step(b.snap(), T0 + 300)
    assert acts == [] and sr.plan is None and sr.lost == []


def test_a_lost_entry_waits_out_a_lagging_position():
    """TradingView shows the entry's fills before the position (or the position before all its fills)."""
    sr, b, res = given_up(2)
    sr.result(res, T0 + 20)
    b.fill_entries()
    held = b.qty
    b.qty = 0                                           # the position hasn't caught up yet
    acts, ev = sr.step(b.snap(), T0 + 30)
    assert acts == [] and sr.plan is None and sr.lost
    b.qty = held                                        # the next reading agrees
    ev, now = run(sr, b, T0 + 31)
    assert sr.plan is not None and sr.lost == [] and [s["stop"] for s in stops(b)] == [2.27, 2.27]
    sr, b, res = given_up(2)
    sr.result(res, T0 + 20)
    b.fill_entries()
    second = b.fills.pop()                              # one fill row hasn't shown yet: 2 held, 1 seen
    acts, ev = sr.step(b.snap(), T0 + 30)
    assert acts == [] and sr.plan is None and sr.lost
    b.fills.append(second)
    ev, now = run(sr, b, T0 + 31)
    assert sr.plan is not None and len(sr.plan.legs) == 2 and b.rejected == [] and b.uncovered == []


# ---------- the grace timer for TradingView's lag ----------

def lag(snap, qty):
    """A reading where the position hasn't caught up with the fills yet."""
    snap["positions"][0]["qty"] = qty
    return snap


def test_a_short_mismatch_during_a_backoff_does_not_spend_the_next_grace():
    """A blip, then agreement while an order backoff holds the rules back; 20 s later PT1 fills and the position
    lags one reading: that lag gets its own grace, not a timer left over from the blip."""
    sr, b, ev, now = entered(3)
    sr.backoff_until = now + 60                         # an order was refused a moment ago
    now += 1
    assert sr.step(lag(b.snap(), 2), now) == ([], [])   # a one-reading blip
    now += 1
    assert sr.step(b.snap(), now) == ([], [])           # agrees again (still in the backoff)
    now += 20
    [tp1, _] = tps(b)
    b.move(tp1["limit"])                                # PT1 fills; the position shows 3 for one reading
    acts, ev = sr.step(lag(b.snap(), 3), now)
    assert sr.plan is not None and not any("stepped back" in t for t in texts(ev))
    sr.backoff_until = 0
    ev, now = run(sr, b, now)
    assert sr.plan is not None and [s["stop"] for s in stops(b)] == [2.69, 2.69]
    assert b.rejected == [] and b.uncovered == []


def test_a_timer_left_by_an_ended_plan_never_cuts_a_lost_entrys_grace():
    sr, b, ev, now = entered(3)
    sr.step(lag(b.snap(), 2), now + 1)                  # a mismatch starts the grace...
    b.qty = 0
    b.orders.clear()
    acts, ev = sr.step(b.snap(), now + 2)               # ...and the trade closes before it ends
    assert sr.plan is None
    e2 = {**entry(2, req="enter-2"), "sent_at": now + 100}
    b2 = Broker()
    sr.expect(e2)
    b2.apply(enter_cmd(e2))                             # its answer never arrives
    sr.step(b2.snap(), e2["sent_at"] + 14)
    assert sr.entry is None and len(sr.lost) == 1
    b2.fill_entries(at=e2["sent_at"] + 1)
    held = b2.qty
    b2.qty = 0                                          # the position lags its fills
    acts, ev = sr.step(b2.snap(), e2["sent_at"] + 30)
    assert acts == [] and sr.plan is None and sr.lost   # waits: a grace of its own
    b2.qty = held
    ev, now = run(sr, b2, e2["sent_at"] + 31)
    assert sr.plan is not None and sr.lost == [] and [s["stop"] for s in stops(b2)] == [2.27, 2.27]


def test_two_lost_entries_each_have_their_own_grace():
    """One lost entry's contracts look closed (maybe a lag); another's are fine. The fine one must not keep
    restarting the first one's grace: after the grace, the first is retired."""
    sr, b, res = given_up(2)
    sr.result(res, T0 + 20)
    b.fill_entries()
    b.qty = 0                                           # entry A: its fills, but nothing held
    b.orders.clear()
    sym2 = "OPRA:QQQ261130P650.0"
    t = T0 + 300
    rec_b = {**entry(1), "symbol": sym2, "qty": 1, "legs": [{"role": "runner", "tp": None, "stop": 1.70}],
             "req": "enter-9", "sent_at": t - 2, "ids": ["x1"], "cancel_sent": False}
    sr.lost.append(rec_b)                               # entry B: filled, its bracket stop not shown yet

    def reading():
        s = b.snap()
        s["fills"].append({"id": "x1", "symbol": sym2, "side": "buy", "avg": 2.0, "type": "market", "qty": 1,
                           "filled": 1, "time": (t - 1.5) * 1000})
        s["positions"].append({"id": "2", "symbol": sym2, "name": "QQQ 650 Put", "qty": 1, "side": "long",
                               "avg": 2.0, "pl": None, "last": 2.0, "bid": 2.0})
        return s

    for dt in (0, 2, 4, 6):
        acts, ev = sr.step(reading(), t + dt)
        assert acts == []
    assert [r["req"] for r in sr.lost] == ["enter-9"] and sr.plan is None


# ---------- one bad reading never takes the watcher down ----------

def test_a_reading_without_an_average_waits_for_one():
    sr, b, ev = started(2)
    b.fill_entries()
    b.avg = None                                        # TradingView hasn't priced the position yet
    for t in (T0 + 2, T0 + 20):                         # not even once overdue
        acts, ev2 = sr.step(b.snap(), t)
        assert acts == [] and sr.plan is None
    b.avg = 2.66
    ev, now = run(sr, b, T0 + 21)
    assert sr.plan is not None and sr.plan.avg == 2.66 and [s["stop"] for s in stops(b)] == [2.27, 2.27]


def test_a_restart_waits_for_a_reading_with_an_average():
    mem = Mem()
    sr, b, ev, now = entered(2, store=mem)
    again = SplitRules(dict(CFG), store=mem)
    b.avg = None
    assert again.step(b.snap(), now + 60) == ([], []) and again.active()
    b.avg = 2.66
    again.step(b.snap(), now + 61)
    assert again.plan is not None and len(again.plan.legs) == 2


def test_a_bracket_stop_without_a_price_is_taken_as_sent():
    sr, b, ev = started(2)
    b.fill_entries()
    for s in stops(b):
        s["stop"] = None                                # the stop shows, its price doesn't (yet)
    ev, now = run(sr, b, T0 + 1, None, ev)
    assert sr.plan is not None and [s["stop"] for s in stops(b)] == [2.27, 2.27]
    b.move(2.93)
    for leg in sr.plan.live():
        leg["stop"] = None                              # e.g. a plan saved by an older version
    ev, now = run(sr, b, now)
    assert [s["stop"] for s in stops(b)] == [2.69] and b.rejected == [] and b.uncovered == []


def test_watcher_survives_rules_that_raise(caplog):
    import logging
    caplog.set_level(logging.ERROR, logger="core.trades")
    w, sent = watcher()
    said = []

    async def announce(title, text, level="info", speak=None):
        said.append(text)

    w.announce = announce
    flat = {"status": "ok", "broker_id": "paper", "positions": [], "working": [], "fills": []}

    def boom(*a, **k):
        raise TypeError("unsupported operand type(s) for -: 'NoneType' and 'float'")

    real, w.rules.step = w.rules.step, boom
    asyncio.run(w.handle(flat))                         # returns: no exception escapes
    asyncio.run(w.handle(flat))
    assert len([t for t in said if "error" in t]) == 1  # said once, not on every reading
    assert any(r.name == "core.trades" and r.levelno >= logging.ERROR for r in caplog.records)
    w.split.result = boom
    asyncio.run(w.handle({"type": "result", "req": "enter-1", "ok": True, "ids": ["e1"]}))
    asyncio.run(w.handle({"type": "result", "req": "split-1", "ok": True}))
    w.rules.step = real                                 # the next good reading is handled as usual
    pos = {"id": "1", "symbol": SYM, "name": "x", "qty": 2, "side": "long", "avg": 4.0, "pl": None, "last": 4.0, "bid": 4.0}
    asyncio.run(w.handle({**flat, "positions": [pos]}))
    assert w.status()["rules"]["state"] == "offered"


# ---------- an entry whose answer was lost in transport ----------

def test_an_unsure_entry_failure_is_kept_and_adopted_when_its_fills_show():
    """CDP dropped after the buys went out: Node can't say, so Jarvis keeps watching instead of calling it refused."""
    b = Broker()
    sr = SplitRules(dict(CFG))
    e = entry(2)
    sr.expect(e)
    b.apply(enter_cmd(e))                               # the orders did go out...
    acts, ev = sr.result({"type": "result", "req": "enter-1", "ok": False, "unsure": True,
                          "error": "WebSocket is not open"}, T0 + 1)   # ...but the answer is a transport failure
    assert acts == [] and sr.entry is None and len(sr.lost) == 1
    assert texts(ev) == ["Sir, I can't tell if the entry went in; I'm watching for its fills."]
    assert not any("refused" in t for t in texts(ev))
    b.fill_entries(at=T0 + 1)
    ev, now = run(sr, b, T0 + 2)
    assert sr.plan is not None and sr.lost == [] and [s["stop"] for s in stops(b)] == [2.27, 2.27]
    assert b.rejected == [] and b.uncovered == []


def test_a_plain_entry_refusal_is_still_dropped():
    sr = SplitRules(dict(CFG))
    sr.expect(entry(2))
    acts, ev = sr.result({"type": "result", "req": "enter-1", "ok": False, "error": "already in a QQQ option position"}, T0)
    assert sr.entry is None and sr.lost == [] and not sr.active()
    assert texts(ev) == ["Entry refused: already in a QQQ option position."]


def test_an_unsure_answer_for_an_entry_already_lost_keeps_it():
    sr, b, res = given_up(2)
    acts, ev = sr.result({"type": "result", "req": "enter-1", "ok": False, "unsure": True, "error": "timeout"}, T0 + 20)
    assert len(sr.lost) == 1 and ev == []


def test_an_unsure_entry_whose_targets_show_no_price_is_still_adopted():
    """No ids came back and the TPs show without a price: Jarvis must not crash, it adopts the entry."""
    b = Broker()
    sr = SplitRules(dict(CFG))
    e = entry(2)
    sr.expect(e)
    b.apply(enter_cmd(e))
    sr.result({"type": "result", "req": "enter-1", "ok": False, "unsure": True, "error": "x"}, T0 + 1)
    b.fill_entries(at=T0 + 1)
    for t in tps(b):
        t["limit"] = None
    acts, ev = sr.step(b.snap(), T0 + 2)
    assert sr.plan is not None and sr.lost == []
    assert sorted(leg["role"] for leg in sr.plan.legs) == ["pt1", "runner"]


def test_a_second_different_rules_error_is_announced_too():
    w, sent = watcher()
    said = []

    async def announce(title, text, level="info", speak=None):
        said.append(text)

    w.announce = announce
    flat = {"status": "ok", "broker_id": "paper", "positions": [], "working": [], "fills": []}

    def boom(*a, **k):
        raise TypeError("boom")

    def bang(*a, **k):
        raise KeyError("bang")

    w.rules.step = boom
    asyncio.run(w.handle(flat))
    asyncio.run(w.handle(flat))                         # the same failure again: not said twice
    w.split.result = bang
    asyncio.run(w.handle({"type": "result", "req": "split-1", "ok": True}))   # a different one: said
    assert len([t for t in said if "error" in t]) == 2


def test_an_accepted_entry_without_ids_is_watched_and_adopted():
    """Paper (1 Dec 2026): placeOrder succeeded but gave no order ids. Not a refusal: watch for the fills, adopt."""
    b = Broker()
    sr = SplitRules(dict(CFG))
    e = entry(3)
    sr.expect(e)
    b.apply(enter_cmd(e))
    acts, ev = sr.result({"type": "result", "req": "enter-1", "ok": True, "ids": [None, None, None],
                          "errors": [None, None, None]}, T0 + 1)
    assert acts == [] and sr.entry is None and len(sr.lost) == 1
    assert not any("refused" in t for t in texts(ev))
    b.fill_entries(at=T0 + 1)
    acts, ev = sr.step(b.snap(), T0 + 2)
    assert sr.plan is not None and sr.lost == [] and len(sr.plan.legs) == 3
