"""The trade rules against a simulated broker: every action is applied the way TradingView would.

The simulated broker enforces IBKR's rule from Mon 30 Nov 2026: working sell orders may never add
up to more than the position ("THIS ACCOUNT MAY NOT HOLD UNCOVERED OPTIONS POSITIONS").
"""
from datetime import datetime

from core import trade_rules as tr
from core.scheduler import ET

SYM = "OPRA:QQQ261130P640.0"
T0 = datetime(2026, 11, 30, 10, 0, tzinfo=ET).timestamp()  # a Monday, 10:00 ET
UNCOVERED = "THIS ACCOUNT MAY NOT HOLD UNCOVERED OPTIONS POSITIONS"


class Broker:
    """A tiny IBKR-like broker: one long position, working orders, fills, a price."""

    def __init__(self, qty, avg=4.00, stop=3.20, broker_id="paper"):
        self.qty, self.avg, self.last = qty, avg, avg
        self.bid = avg
        self.broker_id = broker_id
        self.orders = {}  # id -> order
        self.fills = []
        self.n = 0
        self.rejected = []  # every order the broker refused, with why
        if stop is not None:
            self._new("stop", qty, stop, parent="entry")
        self.reject_modify = False   # e.g. a bracket child that can't be changed
        self.reject_stops = 0        # refuse the next N new stops
        self.reject_market = 0       # refuse the next N market orders

    def _new(self, kind, qty, price, parent=None):
        self.n += 1
        oid = f"o{self.n}"
        self.orders[oid] = {"id": oid, "symbol": SYM, "side": "sell", "qty": qty, "status": 6, "parent": parent,
                            "type": kind, "stop": price if kind == "stop" else None, "limit": price if kind == "limit" else None}
        return oid

    def snap(self):
        pos = [{"id": "1", "symbol": SYM, "name": "QQQ 640 Put", "qty": self.qty, "side": "long", "avg": self.avg,
                "pl": None, "last": self.last, "bid": self.bid}] if self.qty else []
        return {"status": "ok", "broker": "Paper Trading", "broker_id": self.broker_id, "positions": pos,
                "working": [dict(o) for o in self.orders.values()], "fills": list(self.fills)}

    def _covered(self, skip=None):
        return sum(o["qty"] for oid, o in self.orders.items() if oid != skip)

    def _refuse(self, r, why):
        self.rejected.append(why)
        return {**r, "ok": False, "error": why}

    def apply(self, a):
        """Run an action like tv/trades.mjs and IBKR would, and return its result line."""
        r = {"type": "result", "req": a["req"], "ok": True}
        if a["cmd"] == "place":
            assert a["qty"] <= self.qty, "never sell more than is held"
            if self._covered() + a["qty"] > self.qty:
                return self._refuse(r, UNCOVERED)
            if a["kind"] == "stop" and self.reject_stops:
                self.reject_stops -= 1
                return self._refuse(r, "stop refused")
            if a["kind"] == "market":
                if self.reject_market:
                    self.reject_market -= 1
                    return self._refuse(r, "market refused")
                self.n += 1
                r["id"] = f"o{self.n}"
                self.qty -= a["qty"]
                self.fills.append({"id": r["id"], "symbol": SYM, "side": "sell", "avg": self.bid, "type": "market"})
            else:
                r["id"] = self._new(a["kind"], a["qty"], a["price"])
        elif a["cmd"] == "modify":
            assert self.orders[a["id"]]["type"] == "stop"
            if self.reject_modify:
                return self._refuse(r, "bracket child can't be changed")
            if self._covered(skip=a["id"]) + a["qty"] > self.qty:
                return self._refuse(r, UNCOVERED)
            self.orders[a["id"]].update(qty=a["qty"], stop=a["price"])
            r["id"] = a["id"]
        elif a["cmd"] == "cancel":
            self.orders.pop(a["id"], None)
        elif a["cmd"] == "close":
            if self._covered():
                return self._refuse(r, UNCOVERED)
            self.fill_market(self.qty)
        return r

    def fill_market(self, q):
        self.qty -= q
        self.fills.append({"id": f"m{len(self.fills)}", "symbol": SYM, "side": "sell", "avg": self.last, "type": "market"})

    def move(self, price):
        """Price moves (bid and last together): resting orders fill."""
        self.last = self.bid = price
        for oid, o in list(self.orders.items()):
            hit = (o["type"] == "limit" and price >= o["limit"]) or (o["type"] == "stop" and price <= o["stop"])
            if hit and self.qty:
                q = min(o["qty"], self.qty)
                self.qty -= q
                del self.orders[oid]
                self.fills.append({"id": oid, "symbol": SYM, "side": "sell", "avg": o["limit"] or o["stop"], "type": o["type"]})
        if not self.qty:
            for oid, o in list(self.orders.items()):
                if o.get("parent") == "entry":  # a bracket child goes with the position
                    del self.orders[oid]


def run(book, b, now, acts=None, events=None):
    """Feed results back until nothing more happens. Returns all events."""
    events = list(events or [])
    acts = list(acts or [])
    for _ in range(20):
        while acts:
            a = acts.pop(0)
            more_a, more_e = book.result(b.apply(a), now)
            acts += more_a
            events += more_e
        now += 5  # past the settle time
        a2, e2 = book.step(b.snap(), now)
        events += e2
        if not a2:
            return events, now
        acts = a2
    raise AssertionError("rules never settled")


def texts(events):
    return [e["text"] for e in events]


def armed(qty, **kw):
    b = Broker(qty, **kw)
    book = tr.RuleBook(dict(tr.DEFAULTS))
    book.step(b.snap(), T0)
    assert book.public()["state"] == "offered"
    acts, events, err = book.arm(T0)
    assert err is None
    events, now = run(book, b, T0, acts, events)
    return book, b, events, now


def stops(b):
    return [o for o in b.orders.values() if o["type"] == "stop"]


def test_arming_swaps_his_bracket_stop_cancel_first():
    """Monday's failure: arming placed a second stop and a PT1 limit beside his bracket stop; IBKR refused both.
    Now his bracket stop is cancelled, then a plain stop goes in at the same price; nothing else rests."""
    b = Broker(2, avg=3.84, stop=3.61, broker_id="IBKR")
    book = tr.RuleBook({**tr.DEFAULTS, "brokers": ["ibkr"]})
    book.step(b.snap(), T0)
    acts, events, err = book.arm(T0)
    assert err is None and [a["cmd"] for a in acts] == ["cancel"]
    assert texts(events) == ["Armed, sir. PT1 at 4.23, then I trail the runner."]
    events, now = run(book, b, T0, acts)
    [s] = stops(b)
    assert (s["qty"], s["stop"], s["parent"]) == (2, 3.61, None)
    assert not [o for o in b.orders.values() if o["type"] != "stop"] and b.rejected == []
    assert any("plain stop" in t for t in texts(events))
    b.move(4.23)                                    # PT1: one change to that same stop, then the sale
    events, now = run(book, b, now)
    [s2] = stops(b)
    assert s2["id"] == s["id"] and (s2["qty"], s2["stop"]) == (1, 3.87) and b.qty == 1


def test_swap_refused_once_is_retried():
    b = Broker(2)
    b.reject_stops = 1
    book = tr.RuleBook(dict(tr.DEFAULTS))
    book.step(b.snap(), T0)
    acts, events, _ = book.arm(T0)
    events, now = run(book, b, T0, acts, events)
    [s] = stops(b)
    assert (s["qty"], s["stop"], s["parent"]) == (2, 3.20, None)
    assert any("Trying again" in t for t in texts(events))


def test_swap_refused_twice_says_he_has_no_stop():
    b = Broker(2)
    b.reject_stops = 2
    book = tr.RuleBook(dict(tr.DEFAULTS))
    book.step(b.snap(), T0)
    acts, events, _ = book.arm(T0)
    events, now = run(book, b, T0, acts, events)
    assert not stops(b)
    assert any(t.startswith("Sir, you have no stop") and "3.20" in t for t in texts(events))


def test_three_contracts_full_run():
    book, b, ev, now = armed(3)
    assert not [o for o in b.orders.values() if o["type"] == "limit"]   # no resting profit orders
    b.move(4.40)                                    # PT1 reached
    ev, now = run(book, b, now)
    assert b.qty == 2
    [s] = stops(b)
    assert (s["qty"], s["stop"]) == (2, 4.03)       # break-even + 0.03 on the rest, same stop changed
    assert texts(ev) == ["PT1 sold, sir. 1 at 4.40. Stop to break-even: 4.03. PT2 at 4.80 next."]
    b.move(4.80)                                    # PT2 reached (+20%)
    ev, now = run(book, b, now)
    [s] = stops(b)
    assert b.qty == 1 and (s["qty"], s["stop"]) == (1, 4.40)  # runner locked at +10%
    assert texts(ev) == ["PT2 sold, sir. 1 at 4.80. Runner locked at 4.40."]
    for px in (5.30, 5.60, 6.20):                   # runs: stop 10% below the highest bid
        b.move(px)
        ev, now = run(book, b, now)
    assert stops(b)[0]["stop"] == 5.58
    b.move(5.58)                                    # trailing stop hit
    ev, now = run(book, b, now)
    assert b.qty == 0 and not b.orders and book.plan is None
    assert b.rejected == []                         # IBKR never had a reason to refuse anything


def test_stop_never_covers_less_than_needed_while_taking_profit():
    """Between cutting the stop and the sale, sells add up to exactly the position, never more."""
    book, b, ev, now = armed(2)
    b.move(4.40)
    acts, _ = book.step(b.snap(), now + 5)
    [cut] = acts
    assert (cut["cmd"], cut["qty"], cut["price"]) == ("modify", 1, 4.03)
    more, _ = book.result(b.apply(cut), now + 5)
    [sale] = more
    assert (sale["cmd"], sale["kind"], sale["qty"]) == ("place", "market", 1)
    assert stops(b)[0]["qty"] + 1 == b.qty         # stop on 1 + the sale of 1 = the 2 held


def test_two_contracts_runner_trails_with_a_floor():
    book, b, ev, now = armed(2)
    b.move(4.40)
    ev, now = run(book, b, now)
    assert stops(b)[0]["stop"] == 4.03 and stops(b)[0]["qty"] == 1
    b.move(4.70)                                    # below +20%: no trail yet
    ev, now = run(book, b, now)
    assert stops(b)[0]["stop"] == 4.03
    b.move(4.80)                                    # +20%: 10% below = 4.32, floor +10% = 4.40
    ev, now = run(book, b, now)
    assert stops(b)[0]["stop"] == 4.40
    b.move(4.93)                                    # 4.44: a move smaller than 0.05 isn't sent
    ev, now = run(book, b, now)
    assert stops(b)[0]["stop"] == 4.40
    b.move(5.60)
    ev, now = run(book, b, now)
    assert stops(b)[0]["stop"] == 5.04
    b.move(5.40)                                    # never moves down
    ev, now = run(book, b, now)
    assert stops(b)[0]["stop"] == 5.04
    assert b.rejected == []


def test_stop_out_before_pt1():
    book, b, ev, now = armed(3)
    b.move(3.20)
    ev, now = run(book, b, now)
    assert b.qty == 0 and not b.orders and book.plan is None


def test_bracket_that_cant_be_changed_is_cancelled_then_replaced():
    book, b, ev, now = armed(2)
    b.reject_modify = True
    b.move(4.40)
    ev, now = run(book, b, now)
    [s] = stops(b)
    assert (s["qty"], s["stop"], s["parent"]) == (1, 4.03, None) and b.qty == 1
    assert texts(ev) == ["PT1 sold, sir. 1 at 4.40. Stop to break-even: 4.03."]
    assert b.rejected == ["bracket child can't be changed"]


def test_replacement_refused_puts_his_stop_back():
    book, b, ev, now = armed(2)
    b.reject_modify = True
    b.reject_stops = 1                              # the new stop is refused once, after the old was cancelled
    b.move(4.40)
    ev, now = run(book, b, now)
    [s] = stops(b)
    assert (s["qty"], s["stop"]) == (2, 3.20) and b.qty == 2   # protected again, nothing sold
    assert any("Putting your stop back at 3.20" in t for t in texts(ev))
    assert book.plan.pending is None
    ev, now = run(book, b, now + 30)                # after the pause it tries again and it works
    [s] = stops(b)
    assert (s["qty"], s["stop"]) == (1, 4.03) and b.qty == 1


def test_market_sale_refused_widens_the_stop_back():
    book, b, ev, now = armed(2)
    b.reject_market = 1
    b.move(4.40)
    ev, now = run(book, b, now)
    [s] = stops(b)
    assert b.qty == 2 and s["qty"] == 2            # the stop covers everything again
    assert any("couldn't sell PT1" in t and "Stop back on all 2" in t for t in texts(ev))
    ev, now = run(book, b, now + 30)                # tries again
    assert b.qty == 1 and stops(b)[0]["qty"] == 1


def test_moving_the_stop_yourself_hands_over():
    book, b, ev, now = armed(3)
    b.move(4.40)
    ev, now = run(book, b, now)
    [s] = stops(b)
    s["stop"] = 3.90                                # Deval drags the stop
    ev, now = run(book, b, now)
    assert book.plan is None and "Understood, sir: you moved the stop. I've stepped back." in texts(ev)
    assert stops(b)[0]["stop"] == 3.90              # his stop left alone


def test_his_own_sell_order_hands_over():
    book, b, ev, now = armed(2)
    stops(b)[0]["qty"] = 1                          # he shrinks his stop and places his own target
    b._new("limit", 1, 4.60)
    ev, now = run(book, b, now)
    assert book.plan is None and any("you placed your own sell order" in t for t in texts(ev))


def test_selling_yourself_hands_over_after_a_moment():
    book, b, ev, now = armed(3)
    b.fill_market(1)                                # Deval sells 1 himself
    a, e = book.step(b.snap(), now + 10)
    assert book.plan is not None                    # waits for TradingView to catch up
    a, e = book.step(b.snap(), now + 14)
    assert book.plan is None and "sold part" in e[0]["text"]


def test_time_exit_cancels_the_stop_then_closes():
    book, b, ev, now = armed(2)
    late = datetime(2026, 11, 30, 15, 30, 1, tzinfo=ET).timestamp()
    acts, ev = book.step(b.snap(), late)
    assert [a["cmd"] for a in acts] == ["cancel"]   # IBKR won't take the sale while the stop covers it
    ev, now = run(book, b, late, acts, ev)
    assert b.qty == 0 and not b.orders and book.plan is None
    assert any("Closed you out at market" in t for t in texts(ev)) and b.rejected == []


def test_half_day_exit_is_30_minutes_before_the_early_close():
    book = tr.RuleBook(dict(tr.DEFAULTS))
    assert book._exit_dt(datetime(2026, 11, 27, 11, 0, tzinfo=ET).timestamp()).strftime("%H:%M") == "12:30"


def test_live_broker_refused_until_allowed():
    b = Broker(2, broker_id="IBKR")
    book = tr.RuleBook(dict(tr.DEFAULTS))
    book.step(b.snap(), T0)
    assert book.public()["allowed"] is False
    acts, events, err = book.arm(T0)
    assert acts == [] and "paper" in err


def test_only_one_to_three_long_contracts_are_offered():
    book = tr.RuleBook(dict(tr.DEFAULTS))
    book.step(Broker(4).snap(), T0)
    assert book.public()["state"] == "off"
    book.step(Broker(1).snap(), T0)
    assert book.public()["state"] == "offered"


def test_one_contract_only_gets_the_time_exit():
    book, b, ev, now = armed(1)
    b.move(4.80)
    ev, now = run(book, b, now)
    assert b.qty == 1 and stops(b)[0]["stop"] == 3.20   # his stop, untouched, nothing sold


def test_restart_mid_trade_carries_on():
    class Mem:
        v = None
        def load(self): return self.v
        def save(self, v): self.v = v
    mem = Mem()
    b = Broker(3)
    book = tr.RuleBook(dict(tr.DEFAULTS), store=mem)
    book.step(b.snap(), T0)
    acts, events, _ = book.arm(T0)
    run(book, b, T0, acts, events)
    b.move(4.40)
    run(book, b, T0 + 10)
    again = tr.RuleBook(dict(tr.DEFAULTS), store=mem)
    again.step(b.snap(), T0 + 60)
    assert again.plan and again.plan.k == 1 and again.plan.stop_price == 4.03


def test_restart_with_an_old_saved_plan():
    """Plans saved before this change had resting-order fields; they still load."""
    class Mem:
        v = {"symbol": SYM, "name": "x", "n0": 2, "avg": 4.0, "broker": "paper", "armed_at": T0, "k": 0, "high": 4.0,
             "pt_ids": {"1": "o9"}, "stop_id": "o1", "stop_price": 3.2, "closing": False, "swapped": True, "swap_done": False}
        def load(self): return self.v
        def save(self, v): self.v = v
    book = tr.RuleBook(dict(tr.DEFAULTS), store=Mem())
    book.step(Broker(2).snap(), T0)
    assert book.plan and book.plan.n0 == 2


def test_no_arming_after_the_time_exit():
    b = Broker(2)
    book = tr.RuleBook(dict(tr.DEFAULTS))
    late = datetime(2026, 11, 30, 15, 40, tzinfo=ET).timestamp()
    book.step(b.snap(), late)
    acts, events, err = book.arm(late)
    assert acts == [] and "15:30" in err


def test_stop_moved_by_him_before_pt1_is_followed_not_a_takeover():
    book, b, ev, now = armed(2)
    stops(b)[0]["stop"] = 3.50                                       # he tightens it before PT1
    ev, now = run(book, b, now)
    b.move(4.40)
    ev, now = run(book, b, now)
    assert book.plan is not None and stops(b)[0]["stop"] == 4.03


def test_takeover_stop_shrinks_then_is_cancelled_when_flat():
    """3 SOL, PT1 sold, then he market-sold 1.9999 himself: his stop for 2 would have opened a short."""
    book, b, ev, now = armed(3)
    b.move(4.40)
    ev, now = run(book, b, now)
    assert b.qty == 2 and stops(b)[0]["qty"] == 2
    b.qty = 0.0001                                   # his market sell of 1.9999
    ev, now = run(book, b, now + 10)
    assert book.plan is None
    [s] = stops(b)
    assert s["qty"] == 0.0001 and s["stop"] == 4.03  # shrunk to what he holds, same price
    assert any("Shrunk it to match" in t for t in texts(ev))
    b.qty = 0                                        # he closes the rest; the stop is left over
    ev, now = run(book, b, now)
    assert not stops(b) and any("Cancelled the leftover stop at 4.03" in t for t in texts(ev))
    assert book.guard is None


def test_stop_shrink_falls_back_to_cancel_and_replace():
    book, b, ev, now = armed(2)
    b.move(4.40)
    ev, now = run(book, b, now)
    b.fill_market(0.5)                               # he sells half a contract's worth (crypto-style)
    ev, now = run(book, b, now + 10)
    b.reject_modify = True
    b.qty = 0.25
    ev, now = run(book, b, now)
    [s] = stops(b)
    assert s["qty"] == 0.25 and any("Replaced it to match" in t for t in texts(ev))


def test_guard_leaves_a_right_sized_stop_alone():
    book, b, ev, now = armed(3)
    b.move(4.40)
    ev, now = run(book, b, now)
    [s] = stops(b)
    s["stop"] = 3.90                                 # he moves his stop: takeover, but the size is right
    ev, now = run(book, b, now)
    assert book.plan is None and stops(b)[0]["qty"] == 2 and stops(b)[0]["stop"] == 3.90


def test_trail_follows_the_bid_not_a_spike_print():
    book, b, ev, now = armed(2)
    b.move(4.40)
    ev, now = run(book, b, now)
    b.move(5.40)                                     # bid 5.40: 10% below = 4.86
    ev, now = run(book, b, now)
    assert stops(b)[0]["stop"] == 4.86
    b.last = 6.20                                    # one print at the ask, bid still 5.40
    ev, now = run(book, b, now)
    assert stops(b)[0]["stop"] == 4.86 and book.plan.high == 5.40


def test_pt_waits_for_the_bid_not_the_last_print():
    book, b, ev, now = armed(2)
    b.last = 4.50                                    # a print at the ask; the bid is still 4.00
    ev, now = run(book, b, now)
    assert b.qty == 2 and book.plan.k == 0


def test_no_new_stop_while_a_stop_out_settles():
    """30 Nov 10:15: the stop filled, TradingView still showed 2 held, and Jarvis sent a new stop (refused)."""
    book, b, ev, now = armed(3)
    b.move(4.40)
    ev, now = run(book, b, now)
    [s] = stops(b)
    del b.orders[s["id"]]                            # the stop fills...
    b.fills.append({"id": s["id"], "symbol": SYM, "side": "sell", "avg": 4.01, "type": "stop"})
    acts, ev = book.step(b.snap(), now + 5)         # ...but the position still shows 2
    assert acts == []
    b.qty = 0
    acts, ev = book.step(b.snap(), now + 6)
    assert book.plan is None and not [a for a in acts if a["cmd"] == "place"]


def test_a_stop_he_cancels_after_pt1_is_put_back_after_a_moment():
    book, b, ev, now = armed(2)
    b.move(4.40)
    ev, now = run(book, b, now)
    b.orders.clear()                                 # gone without a fill
    acts, _ = book.step(b.snap(), now + 5)
    assert acts == []                                # not straight away
    acts, _ = book.step(b.snap(), now + 9)
    assert [(a["cmd"], a["qty"], a["price"]) for a in acts] == [("place", 1, 4.03)]


def test_ibkr_defaults_are_off_and_paper(tmp_path):
    cfg = tr.load_config(tmp_path / "none.json")
    assert cfg["ibkr"] == {"enabled": False, "host": "127.0.0.1", "port": 4001, "client_id": 0, "account": None,
                           "live": False, "auto_protect": True, "entry_fill_s": 5.0, "reconnect_s": 5.0,
                           "target_a": 0.20, "target_b": 0.40, "runner_be_offset": 0.0,
                           "entry_ask_min": 2.50, "entry_ask_max": 3.30}


def test_ibkr_override_merges_not_replaces(tmp_path):
    p = tmp_path / "trade_rules.json"
    p.write_text('{"ibkr": {"port": 7497}}', encoding="utf-8")
    cfg = tr.load_config(p)
    assert cfg["ibkr"]["port"] == 7497 and cfg["ibkr"]["enabled"] is False and cfg["ibkr"]["client_id"] == 0
    assert tr.DEFAULTS["ibkr"]["port"] == 4001  # the defaults themselves are untouched
