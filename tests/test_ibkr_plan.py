from core import ibkr_plan as ip



def cfg(**ibkr):
    from core.trade_rules import DEFAULTS
    c = dict(DEFAULTS)
    c["ibkr"] = {**DEFAULTS["ibkr"], **ibkr}
    return c


def roles(orders):
    return [o["role"] for o in orders]


def test_exit_orders_3_2_1():
    three = ip.exit_orders(3, 3.23, 0.15, cfg(), "t")
    assert roles(three) == ["PT1", "stopA", "PT2", "stopB", "runner"]
    by = {o["role"]: o for o in three}
    assert (by["PT1"]["type"], by["PT1"]["price"], by["PT1"]["oca"]) == ("LMT", 3.56, "tA")
    assert (by["stopA"]["type"], by["stopA"]["price"], by["stopA"]["oca"]) == ("STP", 2.75, "tA")
    assert (by["PT2"]["price"], by["PT2"]["oca"], by["stopB"]["oca"]) == (3.88, "tB", "tB")
    assert (by["runner"]["type"], by["runner"]["price"], by["runner"]["oca"]) == ("STP", 2.75, "tC")
    assert all(o["act"] == "place" and o["qty"] == 1 for o in three)
    assert roles(ip.exit_orders(2, 1.0, 0.15, cfg(), "t")) == ["PT1", "stopA", "runner"]
    assert roles(ip.exit_orders(1, 1.0, 0.15, cfg(), "t")) == ["runner"]


J = lambda t, q=1: {"ref": "jarvis", "type": t, "qty": q}


def test_protect_his_buy_3():
    assert ip.protect_decision(3, 0, [], [(3, 3.23)]) == ("protect", {"n": 3, "avg": 3.23})


def test_protect_his_buy_2_and_1():
    assert ip.protect_decision(2, 0, [], [(2, 1.0)])[0] == "protect"
    assert ip.protect_decision(1, 0, [], [(1, 1.0)]) == ("protect", {"n": 1, "avg": 1.0})


def test_protect_ignores_a_sale_with_jarvis_exits_working():
    assert ip.protect_decision(2, 0, [J("LMT"), J("STP"), J("STP")], [(3, 3.23)])[0] == "leave"


def test_protect_leaves_his_own_sell():
    assert ip.protect_decision(3, 0, [{"ref": "", "type": "STP", "qty": 3}], [(3, 1)])[0] == "leave"


def test_protect_waits_for_his_order_and_fills():
    assert ip.protect_decision(1, 2, [], [(1, 1)])[0] == "wait"
    assert ip.protect_decision(3, 0, [], [])[0] == "wait"


def test_protect_over_3_and_flat_leave():
    assert ip.protect_decision(4, 0, [], [(4, 1)])[0] == "leave"
    assert ip.protect_decision(0, 0, [], [])[0] == "leave"


def test_protect_avg_is_weighted():
    assert ip.protect_decision(3, 0, [], [(2, 0.56), (1, 0.59)]) == ("protect", {"n": 3, "avg": 0.57})


def ex(*rs):
    t = {"PT1": "LMT", "PT2": "LMT"}
    return [{"role": r, "type": t.get(r, "STP")} for r in rs]


def test_shrink_to_drops_pt2_group_first():
    full = ex("PT1", "stopA", "PT2", "stopB", "runner")
    assert sorted(ip.shrink_to(2, full)) == ["PT2", "stopB"]
    assert sorted(ip.shrink_to(1, full)) == ["PT1", "PT2", "stopA", "stopB"]
    assert ip.shrink_to(3, full) == []


def test_shrink_to_flat_cancels_all():
    assert sorted(ip.shrink_to(0, ex("PT1", "stopA", "runner"))) == ["PT1", "runner", "stopA"]


def test_shrink_counts_a_trail_as_a_stop():
    assert ip.shrink_to(1, ex("trail")) == [] and ip.shrink_to(0, ex("trail")) == ["trail"]


def test_trail_switch_due_both_modes():
    on, off = cfg(trail_initial_ok=True), cfg(trail_initial_ok=False)
    assert ip.trail_switch_due(1.00, 1.20, on) and not ip.trail_switch_due(1.00, 1.19, on)
    assert not ip.trail_switch_due(1.00, 1.20, off)          # 1.20 x 0.90 = 1.08 < +10% lock
    assert ip.trail_switch_due(1.00, 1.223, off) and not ip.trail_switch_due(1.00, 1.22, off)
