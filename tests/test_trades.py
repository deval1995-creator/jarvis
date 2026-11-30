import asyncio
import json

from core import trades as tr

SYM = "OPRA:QQQ261127P640.0"
NAME = "QQQ Nov27'26 640 Put"


def snap(positions=(), working=(), fills=(), daily=-545.2, status="ok"):
    return {"status": status, "broker": "Interactive Brokers", "account": "U1", "positions": list(positions),
            "working": list(working), "fills": list(fills), "daily_pnl": daily}


def pos(qty=5, avg=4.12, pl=215.0, side="long", symbol=SYM):
    return {"id": "1", "symbol": symbol, "name": NAME, "qty": qty, "side": side, "avg": avg, "pl": pl, "last": None}


STOP = {"id": "s", "symbol": SYM, "type": "stop", "side": "sell", "qty": 5, "stop": 3.19, "limit": None, "status": 6}
TARGET = {"id": "t", "symbol": SYM, "type": "limit", "side": "sell", "qty": 5, "limit": 5.91, "stop": None, "status": 6}


def fill(t, side, qty, typ, avg, parent=None, symbol=SYM):
    return {"symbol": symbol, "side": side, "qty": qty, "filled": qty, "type": typ, "avg": avg, "time": t, "parent": parent}


def test_contracts_read_naturally():
    assert tr.spoken_contract(SYM, 5) == "5 QQQ 640 puts"
    assert tr.spoken_contract("OPRA:QQQ261127C650.0", 1) == "1 QQQ 650 call"
    assert tr.contract("CME_MINI:NQ1!")["mult"] == 20 and tr.contract("CME_MINI:MNQ1!")["mult"] == 2
    assert tr.spoken_contract("NASDAQ:QQQ", 100) == "100 QQQ shares"


def test_first_reading_is_a_baseline_not_an_entry():
    t = tr.Tracker()
    assert t.update(snap([pos()], [STOP, TARGET])) == []
    assert t.state["text"] == "In a trade" and t.state["positions"][0]["stop"] == 3.19


def test_entry_is_announced_with_stop_and_target():
    t = tr.Tracker()
    t.update(snap())
    [e] = t.update(snap([pos()], [STOP, TARGET], [fill(1_000, "buy", 5, "market", 4.12)]))
    assert e["kind"] == "entry"
    assert e["say"] == "You're in, sir: long 5 QQQ 640 puts at 4.12, stop 3.19, target 5.91."
    v = t.state["positions"][0]
    assert v["now"] == 4.55 and v["at_stop"] == -465.0 and round(v["at_target"]) == 895 and v["since"] == 1.0


def test_entry_without_a_stop_is_a_warning():
    t = tr.Tracker()
    t.update(snap())
    [e] = t.update(snap([pos()]))
    assert e["level"] == "warn" and "no stop" in e["say"].lower()


def test_stopped_out_with_pnl():
    t = tr.Tracker()
    t.update(snap())
    t.update(snap([pos()], [STOP, TARGET]))
    [e] = t.update(snap([], [], [fill(1_000, "buy", 5, "market", 4.12), fill(2_000, "sell", 5, "stop", 3.19, parent="x")]))
    assert e["kind"] == "exit" and e["text"] == "Stopped out: 5 QQQ 640 puts at 3.19, −$465."
    assert e["say"] == "Stopped out, sir: 5 QQQ 640 puts at 3.19, minus 465 dollars."
    assert t.state["text"] == "Flat"


def test_target_hit_and_resize():
    t = tr.Tracker()
    t.update(snap())
    t.update(snap([pos(qty=2)], [STOP, TARGET]))
    [r] = t.update(snap([pos(qty=5)], [STOP, TARGET]))
    assert r["kind"] == "resize" and "now long 5 QQQ 640 puts" in r["text"]
    [e] = t.update(snap([], [], [fill(3_000, "sell", 5, "limit", 5.91)]))
    assert e["text"].startswith("Target hit") and "+$895" in e["text"]


def test_blind_readings_never_announce_and_never_look_flat():
    t = tr.Tracker()
    t.update(snap())
    t.update(snap([pos()], [STOP]))
    assert t.update({"status": "no_tv", "error": "connect ECONNREFUSED"}) == []
    assert t.state["status"] == "no_tv" and t.state["text"].startswith("Can't see positions")
    # it closed while TradingView was shut: the next good reading reports the exit
    [e] = t.update(snap([], [], [fill(5_000, "sell", 5, "stop", 3.19)]))
    assert e["kind"] == "exit"


def test_todays_real_fills_are_four_trades():
    p643, p640 = "OPRA:QQQ261127P643.0", SYM
    fills = [fill(1, "buy", 1, "market", 4.75, symbol=p643), fill(2, "sell", 1, "market", 5.10, symbol=p643),
             fill(3, "buy", 1, "market", 6.18, symbol=p643), fill(4, "sell", 1, "stop", 4.95, "a", symbol=p643),
             fill(5, "buy", 2, "market", 4.18), fill(5, "sell", 2, "stop", 3.27, "b"),
             fill(6, "buy", 5, "market", 3.68), fill(6, "sell", 5, "stop", 3.16, "c")]
    assert tr.day_trades(fills) == 4


def test_watcher_broadcasts_and_announces(monkeypatch):
    sent, said = [], []

    async def broadcast(e):
        sent.append(e)

    async def announce(title, text, level="info", speak=None):
        said.append(speak)

    w = tr.TradeWatcher(broadcast=broadcast, announce=announce)
    asyncio.run(w.handle(snap()))
    asyncio.run(w.handle(snap([pos()], [STOP, TARGET])))
    assert said == ["You're in, sir: long 5 QQQ 640 puts at 4.12, stop 3.19, target 5.91."]
    assert sent[-1]["type"] == "position" and sent[-1]["positions"][0]["qty"] == 5
    assert tr.describe(w.status())["positions"][0]["since_et"]


def test_entry_asks_to_arm_and_arming_sends_no_orders():
    from core.trade_rules import DEFAULTS, RuleBook

    said, lines = [], []

    class Pipe:
        def write(self, b):
            lines.append(b.decode())

        async def drain(self):
            pass

    class Proc:
        stdin = Pipe()

    async def announce(title, text, level="info", speak=None):
        said.append(speak)

    w = tr.TradeWatcher(announce=announce, rules=RuleBook({**DEFAULTS, "time_exit": False}))
    w.proc = Proc()
    paper = lambda s: {**s, "broker_id": "paper", "broker": "Paper Trading"}  # noqa: E731
    asyncio.run(w.handle(paper(snap())))
    asyncio.run(w.handle(paper(snap([pos(qty=2)], [STOP]))))
    assert said[-1].endswith("Shall I arm the rules?")
    assert w.status()["rules"]["state"] == "offered"
    res = asyncio.run(w.rules_action("arm"))
    assert res["ok"] and w.status()["rules"]["state"] == "armed"
    orders = [x for x in lines if json.loads(x)["cmd"] != "watch"]  # `watch` only streams the ticket's quotes
    assert orders == []  # nothing rests beside his stop: IBKR would refuse it; PT1 is taken when the bid gets there


def test_live_broker_is_not_asked_to_arm():
    from core.trade_rules import DEFAULTS, RuleBook

    said = []

    async def announce(title, text, level="info", speak=None):
        said.append(speak)

    w = tr.TradeWatcher(announce=announce, rules=RuleBook(dict(DEFAULTS)))
    asyncio.run(w.handle({**snap(), "broker_id": "IBKR"}))
    asyncio.run(w.handle({**snap([pos(qty=2)], [STOP]), "broker_id": "IBKR"}))
    assert "arm" not in said[-1]


def test_crypto_reads_as_coins():
    assert tr.spoken_contract("COINBASE:SOLUSD", 3) == "3 SOL"
    assert tr.contract("BINANCE:ETHUSDT")["kind"] == "crypto"
    assert tr.spoken_contract("NASDAQ:QQQ", 100) == "100 QQQ shares"


def test_rules_sale_is_not_also_announced_as_a_trim():
    from core.trade_rules import DEFAULTS, RuleBook

    said = []

    class Pipe:
        def write(self, b): pass
        async def drain(self): pass

    class Proc:
        stdin = Pipe()

    async def announce(title, text, level="info", speak=None):
        said.append(text)

    w = tr.TradeWatcher(announce=announce, rules=RuleBook({**DEFAULTS, "time_exit": False}))
    w.proc = Proc()
    paper = lambda s: {**s, "broker_id": "paper"}  # noqa: E731
    asyncio.run(w.handle(paper(snap())))
    asyncio.run(w.handle(paper(snap([pos(qty=2)], [STOP]))))
    asyncio.run(w.rules_action("arm"))
    plan = w.rules.plan
    plan.pending, plan.phase, plan.sold_id, plan.stop_price = 1, "sell", "pt1", 4.15  # PT1 under way
    w.rules.inflight.clear()
    w.rules.settle_until = 0
    said.clear()
    asyncio.run(w.handle(paper(snap([pos(qty=1)], [STOP], [{**fill(9, "sell", 1, "market", 4.54), "id": "pt1"}]))))
    assert not any(t.startswith("Trimmed") for t in said) and any("PT1 sold" in t for t in said)


def test_exit_waits_for_the_stop_fill_instead_of_using_the_pt_sale():
    """30 Nov 10:15: the position vanished before the stop's fill showed, so the exit was priced off PT1's sale."""
    t = tr.Tracker()
    pt = {**fill(1, "sell", 1, "market", 3.22), "id": "pt"}
    t.update(snap([pos(qty=2, avg=2.95)], [STOP], [pt]), 100)
    assert t.update(snap([], [], [pt]), 101) == []          # gone, but no stop fill yet: wait
    stop = {**fill(2, "sell", 2, "stop", 2.91), "id": "st"}
    [ev] = t.update(snap([], [], [pt, stop]), 101.5)
    assert ev["text"].startswith("Stopped out: 2 ") and "at 2.91" in ev["text"] and "−$8" in ev["text"]


def test_exit_without_fills_is_announced_after_a_moment():
    t = tr.Tracker()
    t.update(snap([pos(qty=2, avg=2.95, pl=6.0)], [STOP]), 100)
    assert t.update(snap(), 101) == []
    [ev] = t.update(snap(), 106)
    assert ev["text"].startswith("Closed: 2 ") and " at " not in ev["text"] and "$6" in ev["text"]
