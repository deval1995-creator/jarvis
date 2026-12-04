from core import ibkr_plan as ip



def cfg(**ibkr):
    from core.trade_rules import DEFAULTS
    c = dict(DEFAULTS)
    c["ibkr"] = {**DEFAULTS["ibkr"], **ibkr}
    return c


def roles(orders):
    return [o["role"] for o in orders]


def test_exit_orders_2_contracts():
    two = ip.exit_orders(2, 3.00, 0.15, cfg(), "t")
    assert roles(two) == ["PT1", "stopA", "PT2", "runner"]
    by = {o["role"]: o for o in two}
    assert (by["PT1"]["type"], by["PT1"]["price"], by["PT1"]["oca"]) == ("LMT", 3.60, "tA")   # A: +20%
    assert (by["stopA"]["type"], by["stopA"]["price"], by["stopA"]["oca"]) == ("STP", 2.55, "tA")  # -15%
    assert (by["PT2"]["type"], by["PT2"]["price"], by["PT2"]["oca"]) == ("LMT", 4.20, "tB")   # B: +40%
    assert (by["runner"]["type"], by["runner"]["price"], by["runner"]["oca"]) == ("STP", 2.55, "tB")
    assert all(o["act"] == "place" and o["qty"] == 1 for o in two)


def test_exit_orders_plan_examples():
    """The rule sheet's table: entry -> stop / A / B."""
    for entry, stop, a, b in ((2.50, 2.13, 3.00, 3.50), (3.00, 2.55, 3.60, 4.20), (3.30, 2.81, 3.96, 4.62)):
        by = {o["role"]: o["price"] for o in ip.exit_orders(2, entry, 0.15, cfg(), "t")}
        assert (by["stopA"], by["runner"], by["PT1"], by["PT2"]) == (stop, stop, a, b)


def test_other_sizes_get_a_stop_on_each_contract_only():
    assert [(o["role"], o["type"]) for o in ip.exit_orders(1, 1.0, 0.15, cfg(), "t")] == [("runner", "STP")]
    three = ip.exit_orders(3, 1.0, 0.15, cfg(), "t")
    assert [o["type"] for o in three] == ["STP"] * 3 and len({o["oca"] for o in three}) == 3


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


def test_shrink_to_drops_group_a_first_and_keeps_the_runner():
    full = ex("PT1", "stopA", "PT2", "runner")
    assert sorted(ip.shrink_to(1, full)) == ["PT1", "stopA"]
    assert ip.shrink_to(2, full) == []


def test_shrink_to_flat_cancels_all():
    assert sorted(ip.shrink_to(0, ex("PT1", "stopA", "PT2", "runner"))) == ["PT1", "PT2", "runner", "stopA"]


def test_shrink_drops_extra_stops_first():
    assert ip.shrink_to(1, ex("runner", "extra1")) == ["extra1"]
