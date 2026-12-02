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


def order(order_id, action, typ, qty, status, ref="", price=None, filled=0, remaining=None, oca="", con_id=111,
          perm_id=None):
    return {"kind": "order", "order_id": order_id, "perm_id": perm_id, "client_id": 7 if ref == "jarvis" else 0,
            "ref": ref, "con_id": con_id, "action": action, "type": typ,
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
    acts, evs = t.on_event(ex("BOT", qty, fill, 50, ref="jarvis", exec_id="x-buy"), NOW + 0.2)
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


# ---------- Task 4: management ----------

def managed(qty=3, fill=2.64, **ibkr):
    t = trader(**ibkr)
    acts, _ = entered(t, qty, fill)
    ids = placed_all(t, acts)
    for role, oid in ids.items():
        e = next(a for a in acts if a.get("role") == role)
        t.on_event(order(oid, "SELL", e["type"], 1, "Submitted" if e["type"] == "LMT" else "PreSubmitted",
                         ref="jarvis", price=e["price"], oca=e["oca"]), NOW + 0.5)
    return t, ids


def acts_of(acts, kind):
    return [a for a in acts if a["act"] == kind]


def test_pt1_fill_raises_other_stops_to_break_even():
    t, ids = managed()
    acts, evs = t.on_event(ex("SLD", 1, 2.91, ids["PT1"], ref="jarvis"), NOW + 60)
    mods = {a["order_id"]: a["price"] for a in acts_of(acts, "modify")}
    assert mods == {ids["stopB"]: 2.67, ids["runner"]: 2.67}
    assert any("PT1 sold 1 at 2.91" in e["text"] and "2.67" in e["text"] for e in evs)


def test_pt2_fill_switches_runner_to_trail():
    t, ids = managed(trail_initial_ok=True)
    t.on_event(ex("SLD", 1, 2.91, ids["PT1"], ref="jarvis"), NOW + 60)
    acts, _ = t.on_event(ex("SLD", 1, 3.17, ids["PT2"], ref="jarvis"), NOW + 120)
    assert acts_of(acts, "cancel") == [{"act": "cancel", "key": acts_of(acts, "cancel")[0]["key"], "order_id": ids["runner"]}]
    assert places(acts) == []  # the trail only after IBKR confirms the stop is gone
    acts, evs = t.on_event(order(ids["runner"], "SELL", "STP", 1, "Cancelled", ref="jarvis", price=2.67), NOW + 120.1)
    p = places(acts)
    assert len(p) == 1 and p[0]["type"] == "TRAIL" and p[0]["trail_pct"] == 10 and p[0]["trail_stop"] == 2.91
    assert p[0]["oca"].endswith("D") and any("trailing at IBKR" in e["text"] for e in evs)


def test_pt2_without_proven_trail_floor_locks_then_waits_for_the_bid():
    t, ids = managed(trail_initial_ok=False)
    t.on_event(ex("SLD", 1, 2.91, ids["PT1"], ref="jarvis"), NOW + 60)
    acts, _ = t.on_event(ex("SLD", 1, 3.17, ids["PT2"], ref="jarvis"), NOW + 120)
    assert {a["order_id"]: a["price"] for a in acts_of(acts, "modify")} == {ids["runner"]: 2.91}  # +10% lock
    assert acts_of(t.on_bid(111, 3.22, NOW + 130)[0], "cancel") == []
    assert acts_of(t.on_bid(111, 3.23, NOW + 131)[0], "cancel")  # 3.23 x 0.90 >= 2.91: the trail starts at the lock


def test_two_contracts_switch_on_bid():
    t, ids = managed(qty=2, trail_initial_ok=True)
    t.on_event(ex("SLD", 1, 2.91, ids["PT1"], ref="jarvis"), NOW + 60)
    assert acts_of(t.on_bid(111, 3.16, NOW + 70)[0], "cancel") == []
    acts, _ = t.on_bid(111, 3.17, NOW + 71)
    assert [a["order_id"] for a in acts_of(acts, "cancel")] == [ids["runner"]]
    assert acts_of(t.on_bid(111, 3.30, NOW + 72)[0], "cancel") == []  # once


def test_trail_estimate():
    t, ids = managed(trail_initial_ok=True)
    t.on_event(ex("SLD", 1, 2.91, ids["PT1"], ref="jarvis"), NOW + 60)
    t.on_event(ex("SLD", 1, 3.17, ids["PT2"], ref="jarvis"), NOW + 120)
    acts, _ = t.on_event(order(ids["runner"], "SELL", "STP", 1, "Cancelled", ref="jarvis"), NOW + 120.1)
    t.on_event({"kind": "placed", "key": places(acts)[0]["key"], "order_id": 400, "con_id": 111}, NOW + 120.2)
    t.on_bid(111, 3.20, NOW + 121)
    assert t.public()["trail_est"] == 2.91  # 3.20 x 0.90 = 2.88: the floor
    t.on_bid(111, 3.50, NOW + 122)
    assert t.public()["trail_est"] == 3.15


def test_stop_out_all_then_flat_announces_result():
    t, ids = managed()
    out, evs = [], []
    for r in ("stopA", "stopB", "runner"):
        a, e = t.on_event(ex("SLD", 1, 2.25, ids[r], ref="jarvis"), NOW + 90)
        out += a
        evs += e
    assert {a["act"] for a in out} <= {"cancel"} and not t.active()  # only belt-and-braces cancels of the PTs
    assert sorted(a["order_id"] for a in out) == sorted([ids["PT1"], ids["PT2"]])
    assert any(e["title"] == "Closed" and "-$117" in e["text"] for e in evs)


def test_time_exit_cancels_then_sells_once():
    t, ids = managed()
    acts, _ = t.tick(at(15, 30))
    assert sorted(a["order_id"] for a in acts_of(acts, "cancel")) == sorted(ids.values())
    t.on_event(ex("SLD", 1, 2.91, ids["PT1"], ref="jarvis"), at(15, 30, 1))  # PT1 filled before its cancel landed
    sells = []
    for r in ("stopA", "PT2", "stopB", "runner"):
        sells += acts_of(t.on_event(order(ids[r], "SELL", "X", 1, "Cancelled", ref="jarvis"), at(15, 30, 1))[0], "sell_mkt")
    sells += acts_of(t.tick(at(15, 30, 2))[0], "sell_mkt")
    assert len(sells) == 1 and sells[0]["qty"] == 2


def test_already_filled_error_is_a_fill():
    t, ids = managed()
    t.on_event(ex("SLD", 1, 2.91, ids["PT1"], ref="jarvis"), NOW + 60)
    acts, evs = t.on_event({"kind": "error", "order_id": ids["stopB"], "code": 104, "text": "Cannot modify a filled order"},
                           NOW + 61)
    assert acts == [] and evs == []


def test_stops_only_move_up():
    t, ids = managed()
    t.trade["exits"]["runner"]["price"] = 3.00  # e.g. already locked higher
    acts, _ = t.on_event(ex("SLD", 1, 2.91, ids["PT1"], ref="jarvis"), NOW + 60)
    assert ids["runner"] not in [a["order_id"] for a in acts_of(acts, "modify")]


# ---------- Task 5: his changes, leftovers, restart ----------

def test_his_full_sale_cancels_leftover_exits():
    t, ids = managed()
    acts, evs = t.on_event(ex("SLD", 3, 2.80, 777), NOW + 60)
    assert sorted(a["order_id"] for a in acts_of(acts, "cancel")) == sorted(ids.values()) and not t.active()
    assert places(acts) == [] and evs


def test_his_partial_sale_shrinks_exits():
    t, ids = managed()
    acts, evs = t.on_event(ex("SLD", 1, 2.80, 777), NOW + 60)
    assert sorted(a["order_id"] for a in acts_of(acts, "cancel")) == sorted([ids["PT2"], ids["stopB"]])
    assert places(acts) == [] and any("cancelled" in e["text"] for e in evs)
    acts, _ = t.on_event(ex("SLD", 1, 2.80, 778), NOW + 70)
    assert sorted(a["order_id"] for a in acts_of(acts, "cancel")) == sorted([ids["PT1"], ids["stopA"]])


def test_his_change_to_a_jarvis_order_steps_back():
    t, ids = managed()
    acts, evs = t.on_event(order(ids["runner"], "SELL", "STP", 1, "PreSubmitted", ref="jarvis", price=2.10), NOW + 30)
    assert acts == [] and any("moved" in e["text"] for e in evs)
    acts, _ = t.on_event(ex("SLD", 1, 2.91, ids["PT1"], ref="jarvis"), NOW + 60)
    assert ids["runner"] not in [a["order_id"] for a in acts_of(acts, "modify")]  # his now


def test_our_own_modify_is_not_his_change():
    t, ids = managed()
    t.on_event(ex("SLD", 1, 2.91, ids["PT1"], ref="jarvis"), NOW + 60)  # stops -> 2.67
    late = order(ids["runner"], "SELL", "STP", 1, "PreSubmitted", ref="jarvis", price=2.25)  # old price, arriving late
    _, evs = t.on_event(late, NOW + 60.1)
    _, evs2 = t.on_event(order(ids["runner"], "SELL", "STP", 1, "PreSubmitted", ref="jarvis", price=2.67), NOW + 60.2)
    assert evs == [] and evs2 == []


def test_his_cancel_of_a_stop_warns():
    t, ids = managed()
    t.on_event(order(ids["runner"], "SELL", "STP", 1, "Cancelled", ref="jarvis"), NOW + 30)
    _, evs = t.tick(NOW + 33)
    assert any(e["level"] == "warn" and "no stop" in e["text"] for e in evs)
    assert t.tick(NOW + 40)[1] == []  # said once


def test_oca_cancel_after_a_pt_fill_is_not_a_warning():
    t, ids = managed()
    t.on_event(order(ids["stopA"], "SELL", "STP", 1, "Cancelled", ref="jarvis"), NOW + 60)  # IBKR: PT1 filled
    t.on_event(ex("SLD", 1, 2.91, ids["PT1"], ref="jarvis"), NOW + 60.5)
    assert t.tick(NOW + 65)[1] == []


def snapshot(orders=(), positions=(), execs=()):
    return {"orders": list(orders), "positions": list(positions), "execs": list(execs)}


def test_restart_restores_and_reconciles():
    store = Store()
    t, ids = managed()
    t.store = store
    t._save()
    again = IbkrTrader(cfg(), store)
    again.on_event({"kind": "link", "state": "up", "account_ok": True, "why": ""}, NOW + 100)
    live = [order(oid, "SELL", "LMT" if r.startswith("PT") else "STP", 1, "PreSubmitted", ref="jarvis") for r, oid in ids.items()]
    acts, _ = again.reconcile(snapshot(live, [{"kind": "position", "contract": CON, "qty": 3, "avg_cost": 2.64}]), NOW + 100)
    assert acts == [] and again.active() and again.public()["qty"] == 3
    gone = [o for o in live if o["order_id"] != ids["runner"]]  # the runner's stop vanished while Jarvis was down
    acts, _ = IbkrTrader(cfg(), Store(store.data)).reconcile(
        snapshot(gone, [{"kind": "position", "contract": CON, "qty": 3, "avg_cost": 2.64}]), NOW + 100)
    assert [a["role"] for a in places(acts)] == ["runner"]


def test_reconcile_after_lost_buy_protects_what_filled():
    store = Store()
    t = trader(store)
    acts, _ = t.enter({"contract": dict(CON, con_id=None), "qty": 3, "stop_pct": 0.15, "req": "r1"}, NOW)
    t.on_event({"kind": "placed", "key": acts[0]["key"], "order_id": 50, "con_id": 111}, NOW)
    again = IbkrTrader(cfg(), Store(store.data))
    acts, evs = again.reconcile(snapshot([], [{"kind": "position", "contract": CON, "qty": 3, "avg_cost": 2.65}],
                                         [ex("BOT", 3, 2.64, 50, ref="jarvis")]), NOW + 30)
    assert not [a for a in acts if a["act"] == "buy"] and len(places(acts)) == 5


def test_reconcile_lost_buy_that_never_filled_clears():
    store = Store()
    t = trader(store)
    acts, _ = t.enter({"contract": dict(CON, con_id=None), "qty": 3, "stop_pct": 0.15, "req": "r1"}, NOW)
    t.on_event({"kind": "placed", "key": acts[0]["key"], "order_id": 50, "con_id": 111}, NOW)
    again = IbkrTrader(cfg(), Store(store.data))
    acts, evs = again.reconcile(snapshot(), NOW + 30)
    assert acts == [] and not again.active() and evs


def test_link_down_mid_trade_warns():
    t, _ = managed()
    _, evs = t.on_event({"kind": "link", "state": "down", "account_ok": False, "why": "x"}, NOW + 5)
    assert evs and evs[0]["level"] == "warn" and "still working" in evs[0]["text"]
    _, evs = t.on_event({"kind": "link", "state": "up", "account_ok": True, "why": ""}, NOW + 9)
    assert evs and "back" in evs[0]["text"]


# ---------- final review: regressions (each a sequence that left more stops than contracts, or none) ----------

import json  # noqa: E402


def stops_sent(acts):
    return [a for a in places(acts) if a["type"] in ("STP", "TRAIL")]


def test_c1_cancel_confirmation_202_is_not_a_reject():
    t, ids = managed()
    t.on_event(ex("SLD", 1, 2.80, 777), NOW + 60)  # his partial sale: PT2 + stopB cancelled by Jarvis
    out = []
    for r in ("PT2", "stopB"):
        out += t.on_event(order(ids[r], "SELL", "X", 1, "Cancelled", ref="jarvis"), NOW + 60.1)[0]
        out += t.on_event({"kind": "error", "order_id": ids[r], "code": 202, "text": "Order Canceled - reason:"}, NOW + 60.1)[0]
    out += t.on_event({"kind": "error", "order_id": ids["stopA"], "code": 161, "text": "not cancellable"}, NOW + 61)[0]
    assert places(out) == []


def test_c1_warning_codes_dont_replace_a_live_order():
    t, ids = managed()
    for code in (110, 321, 399, 404, 434):
        acts, _ = t.on_event({"kind": "error", "order_id": ids["stopA"], "code": code, "text": "warning"}, NOW + 5)
        assert places(acts) == []
    assert t.trade["exits"]["stopA"]["status"] not in ("gone", "Cancelled")


def restart(t, snap_orders, positions, execs, now=NOW + 100):
    data = json.loads(json.dumps(t.store.data))
    again = IbkrTrader(cfg(), Store(data))
    again.on_event({"kind": "link", "state": "up", "account_ok": True, "why": ""}, now)
    return again, again.reconcile(snapshot(snap_orders, positions, execs), now)


def live_orders(ids, roles):
    return [order(ids[r], "SELL", "LMT" if r.startswith("PT") else "STP", 1, "PreSubmitted", ref="jarvis") for r in roles]


def test_c2_restart_does_not_replay_counted_execs():
    t, ids = managed()
    t.store = Store()
    t.on_event(ex("SLD", 1, 2.91, ids["PT1"], ref="jarvis", exec_id="x-pt1"), NOW + 60)
    t._save()
    pos = [{"kind": "position", "contract": CON, "qty": 2, "avg_cost": 2.64}]
    execs = [ex("BOT", 3, 2.64, 50, ref="jarvis", exec_id="x-buy"), ex("SLD", 1, 2.91, ids["PT1"], ref="jarvis", exec_id="x-pt1")]
    again, (acts, evs) = restart(t, live_orders(ids, ("PT2", "stopB", "runner")), pos, execs)
    assert places(acts) == [] and again.trade["held"] == 2 and not any("You're in" in e["text"] for e in evs)


def test_c2_restart_after_pt2_keeps_the_runner():
    t, ids = managed(trail_initial_ok=False)
    t.store = Store()
    t.on_event(ex("SLD", 1, 2.91, ids["PT1"], ref="jarvis", exec_id="x-pt1"), NOW + 60)
    t.on_event(ex("SLD", 1, 3.17, ids["PT2"], ref="jarvis", exec_id="x-pt2"), NOW + 70)
    t._save()
    pos = [{"kind": "position", "contract": CON, "qty": 1, "avg_cost": 2.64}]
    execs = [ex("BOT", 3, 2.64, 50, ref="jarvis", exec_id="x-buy"),
             ex("SLD", 1, 2.91, ids["PT1"], ref="jarvis", exec_id="x-pt1"),
             ex("SLD", 1, 3.17, ids["PT2"], ref="jarvis", exec_id="x-pt2")]
    again, (acts, evs) = restart(t, live_orders(ids, ("runner",)), pos, execs)
    assert again.active() and again.trade["held"] == 1 and not acts_of(acts, "cancel")
    assert not any(e["title"] == "Closed" for e in evs)


def test_c3_position_drop_without_an_exec_cancels_the_leftovers():
    t, ids = managed()
    t.on_event({"kind": "position", "contract": CON, "qty": 0, "avg_cost": 0}, NOW + 60)  # he sold 3; no exec reached us
    acts, _ = t.tick(NOW + 63)
    assert sorted(a["order_id"] for a in acts_of(acts, "cancel")) == sorted(ids.values()) and not t.active()


def test_c3_position_partial_drop_shrinks():
    t, ids = managed()
    t.on_event({"kind": "position", "contract": CON, "qty": 2, "avg_cost": 2.64}, NOW + 60)
    acts, _ = t.tick(NOW + 63)
    assert sorted(a["order_id"] for a in acts_of(acts, "cancel")) == sorted([ids["PT2"], ids["stopB"]])


def test_c3_position_drop_explained_by_its_exec_does_nothing_more():
    t, ids = managed()
    t.on_event({"kind": "position", "contract": CON, "qty": 2, "avg_cost": 2.64}, NOW + 60)
    t.on_event(ex("SLD", 1, 2.91, ids["PT1"], ref="jarvis"), NOW + 60.2)
    acts, _ = t.tick(NOW + 63)
    assert acts_of(acts, "cancel") == []


def test_c3_reconcile_absent_position_means_flat():
    t, ids = managed()
    t.store = Store()
    t._save()
    again, (acts, _) = restart(t, live_orders(ids, list(ids.keys())), [], [])
    assert sorted(a["order_id"] for a in acts_of(acts, "cancel")) == sorted(ids.values())
    assert places(acts) == [] and not again.active()


def test_c4_late_entry_fill_covers_only_the_extra_contract():
    t = trader()
    acts, _ = t.enter({"contract": dict(CON, con_id=None), "qty": 3, "stop_pct": 0.15, "req": "r1"}, NOW)
    t.on_event({"kind": "placed", "key": acts[0]["key"], "order_id": 50, "con_id": 111}, NOW)
    t.on_event(ex("BOT", 2, 2.64, 50, ref="jarvis"), NOW + 0.2)
    first, _ = t.tick(NOW + 5.1)
    assert len(stops_sent(first)) == 2
    late, evs = t.on_event(ex("BOT", 1, 2.65, 50, ref="jarvis"), NOW + 5.2)
    assert [a["type"] for a in places(late)] == ["STP"] and t.trade["held"] == 3 and evs


def test_i1_time_exit_during_a_trail_switch_sells_once_and_places_no_trail():
    t, ids = managed(trail_initial_ok=True)
    t.on_event(ex("SLD", 1, 2.91, ids["PT1"], ref="jarvis"), at(15, 29, 50))
    t.on_event(ex("SLD", 1, 3.17, ids["PT2"], ref="jarvis"), at(15, 29, 59))  # runner cancel sent (switching)
    for r in ("stopA", "stopB"):  # IBKR's own OCA cancels after PT1 / PT2
        t.on_event(order(ids[r], "SELL", "STP", 1, "Cancelled", ref="jarvis"), at(15, 29, 59))
    out = list(t.tick(at(15, 30))[0])
    out += t.on_event(order(ids["runner"], "SELL", "STP", 1, "Cancelled", ref="jarvis"), at(15, 30) + 0.5)[0]
    out += t.tick(at(15, 30, 1))[0]
    assert [a for a in places(out) if a["type"] == "TRAIL"] == []
    assert [a["qty"] for a in acts_of(out, "sell_mkt")] == [1]


def test_i2_entry_kept_until_its_cancel_is_confirmed():
    t = trader()
    acts, _ = t.enter({"contract": dict(CON, con_id=None), "qty": 3, "stop_pct": 0.15, "req": "r1"}, NOW)
    t.on_event({"kind": "placed", "key": acts[0]["key"], "order_id": 50, "con_id": 111}, NOW)
    acts, _ = t.tick(NOW + 5.1)
    assert acts_of(acts, "cancel") and t.active()
    late, _ = t.on_event(ex("BOT", 3, 2.64, 50, ref="jarvis"), NOW + 5.3)  # filled before the cancel landed
    assert len(places(late)) == 5


def test_i2_cancelled_entry_clears_on_ibkr_confirmation():
    t = trader()
    acts, _ = t.enter({"contract": dict(CON, con_id=None), "qty": 3, "stop_pct": 0.15, "req": "r1"}, NOW)
    t.on_event({"kind": "placed", "key": acts[0]["key"], "order_id": 50, "con_id": 111}, NOW)
    t.tick(NOW + 5.1)
    _, evs = t.on_event(order(50, "BUY", "MKT", 3, "Cancelled", ref="jarvis"), NOW + 5.4)
    assert not t.active() and any("didn't fill" in e["text"] for e in evs)


def test_i2_restart_with_unacked_buy_matches_its_exec_by_contract():
    store = Store()
    t = trader(store)
    t.enter({"contract": dict(CON, con_id=None), "qty": 3, "stop_pct": 0.15, "req": "r1"}, NOW)  # no "placed" yet
    again = IbkrTrader(cfg(), Store(json.loads(json.dumps(store.data))))
    acts, _ = again.reconcile(snapshot([], [{"kind": "position", "contract": CON, "qty": 3, "avg_cost": 2.64}],
                                       [ex("BOT", 3, 2.64, 50, ref="jarvis", exec_id="x-b")]), NOW + 30)
    assert len(places(acts)) == 5


def test_i4_his_orders_are_kept_apart():
    t = trader()
    t.on_event(order(0, "SELL", "STP", 3, "PreSubmitted", price=0.45, perm_id=9001), NOW)  # his bracket stop
    t.on_event(order(0, "BUY", "MKT", 3, "Filled", filled=3, perm_id=9000), NOW)            # his buy, same order id 0
    acts, _ = t.on_event(ex("BOT", 3, 0.56, 0), NOW)
    assert places(acts) == []  # his own stop is there: his trade


def test_i4_his_order_with_a_jarvis_id_is_not_a_jarvis_order():
    t, ids = managed()
    acts, evs = t.on_event(order(ids["stopA"], "SELL", "STP", 1, "PreSubmitted", ref="", price=1.00, perm_id=5555), NOW + 9)
    assert evs == [] and t.trade["exits"]["stopA"].get("his") is None


def test_i5_rejected_then_retried_exit_is_not_a_missing_stop():
    t, ids = managed()
    t.on_event(order(ids["stopA"], "SELL", "STP", 1, "Cancelled", ref="jarvis"), NOW + 1)
    acts, _ = t.on_event({"kind": "error", "order_id": ids["stopA"], "code": 201, "text": "Order rejected"}, NOW + 1)
    assert [a["role"] for a in places(acts)] == ["stopA"]
    assert t.tick(NOW + 5)[1] == []


def test_i6_a_trade_from_an_earlier_day_is_dropped():
    old = dict(CON, expiry="20261130")
    t = trader(Store())
    t.on_event(ex("BOT", 3, 0.56, 900, con=old), NOW - 86400)
    data = json.loads(json.dumps(t.store.data))
    again = IbkrTrader(cfg(), Store(data))
    acts, _ = again.reconcile(snapshot(), NOW)
    assert not again.active() and places(acts) == []


def test_i7_his_extra_buy_counts_in_held():
    t, ids = managed()
    acts, evs = t.on_event(ex("BOT", 1, 2.70, 0), NOW + 30)
    assert places(acts) == [] and t.trade["held"] == 4 and evs


def test_pt1_announcement_says_the_stops_actually_left():
    t, ids = managed()
    for r in ("stopB", "runner"):
        t.trade["exits"][r]["price"] = 3.00  # already above break-even: they stay
    _, evs = t.on_event(ex("SLD", 1, 2.91, ids["PT1"], ref="jarvis"), NOW + 60)
    assert any("PT1 sold 1 at 2.91" in e["text"] and "3.00" in e["text"] and "2.67" not in e["text"] for e in evs)



# ---------- 2 Dec paper: his TWS / TradingView buys only show as a position change in Jarvis's API session ----------

def pos(qty, avg, con=CON):
    return {"kind": "position", "contract": con, "qty": qty, "avg_cost": avg}


def his_stop(price=0.40, qty=3):
    return order(0, "SELL", "STP", qty, "PreSubmitted", price=price, perm_id=8001)


def test_position_increase_asks_for_all_open_orders():
    t = trader()
    acts, _ = t.on_event(pos(3, 0.5367), NOW)
    assert [(a["act"], a["con_id"]) for a in acts] == [("need_orders", 111)]


def test_position_protected_from_ibkr_average_cost():
    t = trader()
    t.on_event(pos(3, 0.5367), NOW)
    acts, evs = t.protect_position(111, snapshot([], [pos(3, 0.5367)]), NOW + 0.2)
    assert [a["role"] for a in places(acts)] == ["PT1", "stopA", "PT2", "stopB", "runner"]
    assert {a["role"]: a["price"] for a in places(acts)}["runner"] == 0.46  # 0.54 x 0.85, rounded up
    assert any("protected your 3 at 0.54" in e["text"] for e in evs)


def test_position_with_his_own_stop_is_left_to_him():
    t = trader()
    t.on_event(pos(3, 0.53), NOW)
    acts, _ = t.protect_position(111, snapshot([his_stop()], [pos(3, 0.53)]), NOW + 0.2)
    assert places(acts) == [] and not t.active()


def test_position_waits_while_his_buy_is_still_filling():
    t = trader()
    t.on_event(pos(1, 0.53), NOW)
    working = order(0, "BUY", "MKT", 3, "Submitted", filled=1, remaining=2, perm_id=8002)
    acts, _ = t.protect_position(111, snapshot([working], [pos(1, 0.53)]), NOW + 0.1)
    assert places(acts) == []
    acts, _ = t.on_event(pos(3, 0.53), NOW + 0.3)
    assert [a["act"] for a in acts] == ["need_orders"]
    acts, _ = t.protect_position(111, snapshot([], [pos(3, 0.53)]), NOW + 0.4)
    assert len(places(acts)) == 5


def test_fill_seen_first_then_position_does_nothing_more():
    t = trader()
    t.on_event(ex("BOT", 3, 0.53, 900), NOW)            # client 0: his TWS fill arrives first
    acts, _ = t.on_event(pos(3, 0.53), NOW + 0.05)
    assert acts == []
    acts, _ = t.protect_position(111, snapshot([], [pos(3, 0.53)]), NOW + 0.1)  # a check already in flight
    assert places(acts) == []


def test_ticket_buy_position_is_not_his_buy():
    t = trader()
    acts, _ = t.enter({"contract": dict(CON, con_id=None), "qty": 3, "stop_pct": 0.15, "req": "r1"}, NOW)
    t.on_event({"kind": "placed", "key": acts[0]["key"], "order_id": 50, "con_id": 111}, NOW)
    acts, _ = t.on_event(pos(3, 2.64), NOW + 0.1)
    assert acts == []


def test_position_decrease_never_asks():
    t = trader()
    t.on_event(pos(3, 0.53), NOW)
    t.protect_position(111, snapshot([], [pos(3, 0.53)]), NOW)
    acts, _ = t.on_event(pos(2, 0.53), NOW + 5)
    assert [a for a in acts if a["act"] == "need_orders"] == []


def test_position_only_todays_expiry_and_up_to_3():
    t = trader()
    assert t.on_event(pos(3, 0.5, con=dict(CON, con_id=222, expiry="20261130")), NOW)[0] == []
    assert t.on_event(pos(4, 0.5, con=dict(CON, con_id=333)), NOW)[0] == []


def test_his_fills_cross_checked_with_ibkr_average_cost():
    """2 Dec 15:38: an earlier, closed position's fill got counted: avg 1.17 against IBKR's 0.53."""
    t = trader()
    t.on_event(pos(3, 0.5367), NOW)
    t.his[111] = [(3, 1.81, 1, "old"), ]  # stale: from a position already closed
    acts, evs = t.on_event(ex("BOT", 3, 0.53, 900), NOW + 0.1)
    assert {a["role"]: a["price"] for a in places(acts)}["runner"] == 0.46
    assert any(e["level"] == "warn" and "IBKR" in e["text"] for e in evs)


def test_never_a_starting_stop_at_or_above_the_bid():
    t = trader()
    t.on_event({"kind": "quote", "con_id": 111, "bid": 0.40, "ask": 0.41}, NOW)  # the market is at 0.40
    t.on_event(pos(3, 0.53), NOW)
    acts, evs = t.protect_position(111, snapshot([], [pos(3, 0.53)]), NOW + 0.1)  # stop 0.46 > bid 0.40
    assert stops_sent(acts) == [] and any(e["level"] == "warn" and "above the market" in e["text"] for e in evs)
