"""IbkrTrader: IBKR events in, (actions, announcements) out. No IBKR, no clock: every test feeds plain dicts."""
from datetime import datetime

from core.ibkr_trade import IbkrTrader
from core.scheduler import ET
from core.trade_rules import DEFAULTS


def at(hh, mm, ss=0):
    return datetime(2026, 12, 1, hh, mm, ss, tzinfo=ET).timestamp()


NOW = at(10, 0)
CON = {"con_id": 111, "expiry": "20261201", "right": "C", "strike": 664.0}


def cfg(**ibkr):
    c = dict(DEFAULTS)
    c["ibkr"] = {**DEFAULTS["ibkr"], "enabled": True, **ibkr}
    return c


class Store:
    def __init__(self, data=None):
        self.data = data

    def load(self):
        return self.data

    def save(self, d):
        self.data = d


def trader(store=None, **ibkr):
    t = IbkrTrader(cfg(**ibkr), store or Store())
    t.on_event({"kind": "link", "state": "up", "account_ok": True, "why": ""}, NOW)
    return t


def ex(side, qty, price, order_id, ref="", exec_id=None, con=CON):
    ex.n = getattr(ex, "n", 0) + 1
    return {"kind": "exec", "exec_id": exec_id or f"e{ex.n}", "order_id": order_id, "ref": ref, "contract": con,
            "side": side, "qty": qty, "price": price}


def order(order_id, action, typ, qty, status, ref="", price=None, filled=0, remaining=None, oca="", con_id=111):
    return {"kind": "order", "order_id": order_id, "ref": ref, "con_id": con_id, "action": action, "type": typ,
            "qty": qty, "price": price, "status": status, "filled": filled,
            "remaining": qty - filled if remaining is None else remaining, "oca": oca}


def places(acts):
    return [a for a in acts if a["act"] == "place"]


def placed_all(t, acts, first_id=100):
    """The link's answer to each action: its order id."""
    ids = {}
    for i, a in enumerate(acts):
        oid = first_id + i
        ids[a.get("role") or a["act"]] = oid
        t.on_event({"kind": "placed", "key": a["key"], "order_id": oid, "con_id": 111}, NOW)
    return ids


def entered(t, qty=3, fill=2.64):
    acts, _ = t.enter({"contract": dict(CON, con_id=None), "qty": qty, "stop_pct": 0.15, "req": "r1"}, NOW)
    t.on_event({"kind": "placed", "key": acts[0]["key"], "order_id": 50, "con_id": 111}, NOW)
    acts, evs = t.on_event(ex("BOT", qty, fill, 50, ref="jarvis"), NOW + 0.2)
    return acts, evs


# ---------- Task 3: entry and auto-protect ----------

def test_enter_sends_one_buy():
    t = trader()
    acts, _ = t.enter({"contract": dict(CON, con_id=None), "qty": 3, "stop_pct": 0.15, "req": "r1"}, NOW)
    assert [a["act"] for a in acts] == ["buy"] and acts[0]["qty"] == 3 and acts[0]["contract"]["strike"] == 664.0
    again, evs = t.enter({"contract": dict(CON, con_id=None), "qty": 2, "stop_pct": 0.15, "req": "r2"}, NOW)
    assert again == [] and "already" in evs[0]["text"]


def test_enter_refused_while_ibkr_down():
    t = trader()
    t.on_event({"kind": "link", "state": "down", "account_ok": False, "why": "gateway closed"}, NOW)
    acts, evs = t.enter({"contract": CON, "qty": 3, "stop_pct": 0.15, "req": "r1"}, NOW)
    assert acts == [] and evs and evs[0]["level"] == "warn"


def test_fills_then_exits_from_exec_avg():
    t = trader()
    acts, evs = entered(t, 3, 2.64)
    p = places(acts)
    assert [a["role"] for a in p] == ["PT1", "stopA", "PT2", "stopB", "runner"]
    assert all(a["con_id"] == 111 and a["key"] for a in p)
    assert {a["role"]: a["price"] for a in p} == {"PT1": 2.91, "stopA": 2.25, "PT2": 3.17, "stopB": 2.25, "runner": 2.25}
    assert any("You're in, sir: 3 at 2.64" in e["text"] for e in evs)


def test_partial_fill_timeout_cancels_rest_and_protects_filled():
    t = trader()
    acts, _ = t.enter({"contract": dict(CON, con_id=None), "qty": 3, "stop_pct": 0.15, "req": "r1"}, NOW)
    t.on_event({"kind": "placed", "key": acts[0]["key"], "order_id": 50, "con_id": 111}, NOW)
    acts, _ = t.on_event(ex("BOT", 2, 2.64, 50, ref="jarvis"), NOW + 0.2)
    assert places(acts) == []  # still waiting for the third
    t.on_event(order(50, "BUY", "MKT", 3, "Submitted", ref="jarvis", filled=2), NOW + 0.3)
    acts, _ = t.tick(NOW + 5.1)
    assert [a for a in acts if a["act"] == "cancel" and a["order_id"] == 50]
    assert [a["role"] for a in places(acts)] == ["PT1", "stopA", "runner"]


def test_buy_result_unclear_never_rebuys():
    t = trader()
    acts, _ = t.enter({"contract": dict(CON, con_id=None), "qty": 3, "stop_pct": 0.15, "req": "r1"}, NOW)
    t.on_event({"kind": "link", "state": "down", "account_ok": False, "why": "lost"}, NOW + 0.1)
    out = []
    for k in range(20):
        out += t.tick(NOW + k)[0]
    out += t.on_event({"kind": "link", "state": "up", "account_ok": True, "why": ""}, NOW + 30)[0]
    assert not [a for a in out if a["act"] == "buy"]


def test_auto_protect_his_buy():
    t = trader()
    acts, evs = t.on_event(ex("BOT", 3, 0.56, 900), NOW)
    assert [a["role"] for a in places(acts)] == ["PT1", "stopA", "PT2", "stopB", "runner"]
    assert {a["role"]: a["price"] for a in places(acts)}["runner"] == 0.48
    assert any("protected your 3 at 0.56" in e["text"] for e in evs)
    off = trader(auto_protect=False)
    assert places(off.on_event(ex("BOT", 3, 0.56, 900), NOW)[0]) == []


def test_auto_protect_ignores_sales():
    t = trader()
    acts, _ = t.on_event(ex("BOT", 3, 0.56, 900), NOW)
    ids = placed_all(t, acts)
    later = []
    later += t.on_event(ex("SLD", 1, 0.62, ids["PT1"], ref="jarvis"), NOW + 60)[0]
    later += t.on_event({"kind": "position", "contract": CON, "qty": 2, "avg_cost": 0.56}, NOW + 60)[0]
    later += t.on_event({"kind": "position", "contract": CON, "qty": 1, "avg_cost": 0.56}, NOW + 61)[0]
    assert places(later) == []


def test_auto_protect_waits_for_his_order():
    t = trader()
    t.on_event(order(900, "BUY", "MKT", 3, "Submitted", filled=1, remaining=2), NOW)
    acts, _ = t.on_event(ex("BOT", 1, 0.56, 900), NOW)
    assert places(acts) == []
    acts, _ = t.on_event(ex("BOT", 2, 0.56, 900), NOW + 0.01)  # the order's status may still lag: the fills count
    assert len(places(acts)) == 5


def test_auto_protect_leaves_his_own_stop():
    t = trader()
    t.on_event(order(901, "SELL", "STP", 3, "PreSubmitted", price=0.45), NOW)
    acts, _ = t.on_event(ex("BOT", 3, 0.56, 900), NOW)
    assert places(acts) == []


def test_auto_protect_over_3_leaves_it():
    t = trader()
    acts, evs = t.on_event(ex("BOT", 4, 0.56, 900), NOW)
    assert places(acts) == [] and evs


def test_exit_rejected_retried_once_then_warns():
    t = trader()
    acts, _ = entered(t)
    ids = placed_all(t, acts)
    again, _ = t.on_event({"kind": "error", "order_id": ids["stopA"], "code": 201, "text": "rejected"}, NOW + 1)
    assert [a["role"] for a in places(again)] == ["stopA"]
    t.on_event({"kind": "placed", "key": again[0]["key"], "order_id": 300, "con_id": 111}, NOW + 1)
    last, evs = t.on_event({"kind": "error", "order_id": 300, "code": 201, "text": "rejected"}, NOW + 2)
    assert places(last) == [] and any(e["level"] == "warn" and "no stop" in e["text"] for e in evs)


def test_auto_protect_only_todays_expiry():
    t = trader()
    old = dict(CON, con_id=222, expiry="20261130")
    assert places(t.on_event(ex("BOT", 3, 0.56, 900, con=old), NOW)[0]) == []
