"""IbkrLink against a fake ib_async IB (same method and event names, real ib_async data objects)."""
import asyncio

import pytest
from ib_async import Execution, Fill, Option, Order, OrderStatus, Trade

from core.ibkr import IbkrLink
from core.trade_rules import DEFAULTS


class Ev:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, f):
        self.handlers.append(f)
        return self

    def __isub__(self, f):
        self.handlers.remove(f)
        return self

    def emit(self, *a):
        for f in list(self.handlers):
            f(*a)


class FakeIB:
    def __init__(self, accounts=("DU111",)):
        for n in ("execDetailsEvent", "orderStatusEvent", "openOrderEvent", "positionEvent", "errorEvent",
                  "disconnectedEvent"):
            setattr(self, n, Ev())
        self.accounts = list(accounts)
        self.placed, self.cancelled, self.trades = [], [], []
        self.next_id = 10
        self.connected_with = None
        self.auto_open = None

    def reqAutoOpenOrders(self, on):
        self.auto_open = on

    def reqMktData(self, c, *a):
        t = type("Ticker", (), {})()
        t.contract, t.bid, t.ask, t.updateEvent = c, float("nan"), float("nan"), Ev()
        self.tickers = getattr(self, "tickers", []) + [t]
        return t

    def cancelMktData(self, c):
        self.cancelled_md = getattr(self, "cancelled_md", []) + [c.strike]

    async def connectAsync(self, host, port, clientId, timeout=4, **kw):
        self.connected_with = (host, port, clientId)

    def managedAccounts(self):
        return self.accounts

    async def qualifyContractsAsync(self, *cs):
        for c in cs:
            c.conId = c.conId or 111
        return list(cs)

    def placeOrder(self, c, o):
        if not o.orderId:
            o.orderId = self.next_id
            self.next_id += 1
        t = Trade(contract=c, order=o, orderStatus=OrderStatus(orderId=o.orderId, status="PendingSubmit"))
        self.placed.append((c, o))
        self.trades.append(t)
        return t

    def cancelOrder(self, o):
        self.cancelled.append(o.orderId)

    def openTrades(self):
        return self.trades

    def positions(self):
        return []

    async def reqAllOpenOrdersAsync(self):
        return self.trades

    async def reqExecutionsAsync(self, f=None):
        return []

    def isConnected(self):
        return True

    def disconnect(self):
        self.disconnectedEvent.emit()


def cfg(**ibkr):
    c = dict(DEFAULTS)
    c["ibkr"] = {**DEFAULTS["ibkr"], "enabled": True, "account": "DU111", "reconnect_s": 0.01, **ibkr}
    return c


def link_with(fake, **ibkr):
    events = []
    link = IbkrLink(cfg(**ibkr), events.append, ib_factory=lambda: fake)
    return link, events


def test_disabled_never_connects():
    made = []
    link = IbkrLink(cfg(enabled=False), lambda e: None, ib_factory=lambda: made.append(1) or FakeIB())
    asyncio.run(asyncio.wait_for(link.run(), 0.5))
    assert made == [] and link.status()["state"] == "off"


def test_guard_refuses_live_account_when_paper():
    fake = FakeIB(["U999"])
    link, events = link_with(fake, account="U999", live=False)
    asyncio.run(link.connect_once())
    st = link.status()
    assert st["state"] == "up" and st["account_ok"] is False and "live" in st["why"]
    with pytest.raises(RuntimeError):
        asyncio.run(link.execute({"act": "sell_mkt", "key": "k", "con_id": 111, "qty": 1}))
    assert fake.placed == []


def test_guard_refuses_other_account():
    link, _ = link_with(FakeIB(["DU222"]))
    asyncio.run(link.connect_once())
    assert link.status()["account_ok"] is False


def test_place_builds_oca_order():
    fake = FakeIB()
    link, events = link_with(fake)

    async def go():
        await link.connect_once()
        await link.execute({"act": "place", "key": "k1", "con_id": 111, "type": "LMT", "qty": 1, "price": 2.91,
                            "trail_pct": None, "trail_stop": None, "oca": "tA"})
        await link.execute({"act": "place", "key": "k2", "con_id": 111, "type": "STP", "qty": 1, "price": 2.25,
                            "trail_pct": None, "trail_stop": None, "oca": "tA"})
        await link.execute({"act": "place", "key": "k3", "con_id": 111, "type": "TRAIL", "qty": 1, "price": None,
                            "trail_pct": 10, "trail_stop": 2.91, "oca": "tD"})
    asyncio.run(go())
    (c1, lmt), (_, stp), (_, trl) = fake.placed
    assert c1.conId == 111
    assert (lmt.action, lmt.orderType, lmt.totalQuantity, lmt.lmtPrice) == ("SELL", "LMT", 1, 2.91)
    assert (stp.orderType, stp.auxPrice) == ("STP", 2.25)
    assert (trl.orderType, trl.trailingPercent, trl.trailStopPrice) == ("TRAIL", 10, 2.91)
    for o in (lmt, stp, trl):
        assert (o.orderRef, o.tif, o.transmit, o.ocaType, o.account) == ("jarvis", "DAY", True, 1, "DU111")
    assert (lmt.ocaGroup, trl.ocaGroup) == ("tA", "tD")
    placed = [e for e in events if e["kind"] == "placed"]
    assert [(e["key"], e["order_id"]) for e in placed] == [("k1", 10), ("k2", 11), ("k3", 12)]


def test_buy_qualifies_the_contract_and_reports_its_id():
    fake = FakeIB()
    link, events = link_with(fake)

    async def go():
        await link.connect_once()
        await link.execute({"act": "buy", "key": "b", "qty": 3,
                            "contract": {"con_id": None, "expiry": "20261201", "right": "C", "strike": 664.0}})
    asyncio.run(go())
    c, o = fake.placed[0]
    assert (c.symbol, c.lastTradeDateOrContractMonth, c.right, c.strike) == ("QQQ", "20261201", "C", 664.0)
    assert (o.action, o.orderType, o.totalQuantity, o.orderRef) == ("BUY", "MKT", 3, "jarvis")
    assert [e for e in events if e["kind"] == "placed"][0]["con_id"] == 111


def qqq(con_id=111):
    return Option("QQQ", "20261201", 664.0, "C", "SMART", conId=con_id, tradingClass="QQQ")


def test_callbacks_only_enqueue():
    fake = FakeIB()
    link, events = link_with(fake)
    asyncio.run(link.connect_once())
    events.clear()
    fill = Fill(contract=qqq(), execution=Execution(execId="x1", orderId=5, side="BOT", shares=3, price=2.64,
                                                    orderRef="", acctNumber="DU111"), commissionReport=None, time=None)
    fake.execDetailsEvent.emit(None, fill)  # synchronous: the dict is there the moment the callback returns
    assert events == [{"kind": "exec", "exec_id": "x1", "order_id": 5, "perm_id": None, "ref": "", "side": "BOT", "qty": 3.0,
                       "price": 2.64, "contract": {"con_id": 111, "expiry": "20261201", "right": "C", "strike": 664.0}}]
    spy = Option("SPY", "20261201", 600.0, "C", "SMART", conId=9)
    fake.execDetailsEvent.emit(None, Fill(contract=spy, execution=Execution(execId="x2", side="BOT", shares=1, price=1,
                                                                            acctNumber="DU111"), commissionReport=None, time=None))
    assert len(events) == 1  # only QQQ options are forwarded


def test_cancel_refuses_orders_not_ours():
    fake = FakeIB()
    link, _ = link_with(fake)

    async def go():
        await link.connect_once()
        his = Order(orderId=77, action="SELL", orderType="STP", totalQuantity=3, auxPrice=2.0, orderRef="")
        fake.trades.append(Trade(contract=qqq(), order=his, orderStatus=OrderStatus(orderId=77, status="PreSubmitted")))
        await link.execute({"act": "cancel", "key": "c", "order_id": 77})  # his: skipped (quietly)
        await link.execute({"act": "cancel", "key": "d", "order_id": 999})  # already done: nothing to do, no alarm
        await link.execute({"act": "modify", "key": "e", "order_id": 999, "price": 2.0})
    asyncio.run(go())
    assert fake.cancelled == [] and fake.placed == []


def test_reconnect_emits_link_down_then_up():
    fakes = [FakeIB(), FakeIB()]
    made = []
    events = []

    def factory():
        made.append(1)
        return fakes[len(made) - 1]
    link = IbkrLink(cfg(), events.append, ib_factory=factory)

    async def go():
        task = asyncio.create_task(link.run())
        while not [e for e in events if e["kind"] == "link" and e["state"] == "up"]:
            await asyncio.sleep(0.005)
        fakes[0].disconnect()
        while len([e for e in events if e["kind"] == "link" and e["state"] == "up"]) < 2:
            await asyncio.sleep(0.005)
        task.cancel()
    asyncio.run(asyncio.wait_for(go(), 2))
    states = [e["state"] for e in events if e["kind"] == "link"]
    assert states[:3] == ["up", "down", "up"] and len(made) == 2


def test_tv_symbol():
    link, _ = link_with(FakeIB())
    assert link.tv_symbol({"con_id": 1, "expiry": "20261201", "right": "C", "strike": 664.0}) == "OPRA:QQQ261201C664.0"
    assert link.tv_symbol({"con_id": 1, "expiry": "20261201", "right": "P", "strike": 664.5}) == "OPRA:QQQ261201P664.5"



def test_client_0_binds_his_tws_orders():
    fake = FakeIB()
    link, _ = link_with(fake, client_id=0)
    asyncio.run(link.connect_once())
    assert fake.connected_with[2] == 0 and fake.auto_open is True



def test_watch_chain_streams_quotes_and_drops_old_strikes():
    fake = FakeIB()
    link, events = link_with(fake)

    async def go():
        await link.connect_once()
        await link.watch_chain("20261203", [("C", 672.0), ("C", 673.0)])
        t = fake.tickers[0]
        t.bid, t.ask = 3.05, 3.08
        t.updateEvent.emit(t)
        await link.watch_chain("20261203", [("C", 673.0), ("C", 674.0)])  # 672 no longer wanted
    asyncio.run(go())
    q = [e for e in events if e["kind"] == "chain_quote"]
    assert q == [{"kind": "chain_quote", "con_id": 111, "expiry": "20261203", "right": "C", "strike": 672.0,
                  "bid": 3.05, "ask": 3.08}]
    assert fake.cancelled_md == [672.0] and len(fake.tickers) == 3



def test_buy_with_a_known_contract_id_skips_the_lookup():
    fake = FakeIB()
    link, events = link_with(fake)
    looked = []

    async def go():
        await link.connect_once()
        await link.watch_chain("20261204", [("P", 659.0)])  # the ticket's quotes already know this contract
        real = fake.qualifyContractsAsync

        async def counting(*cs):
            looked.append(cs)
            return await real(*cs)
        fake.qualifyContractsAsync = counting
        await link.execute({"act": "buy", "key": "b", "qty": 2,
                            "contract": {"con_id": 111, "expiry": "20261204", "right": "P", "strike": 659.0}})
    asyncio.run(go())
    assert looked == [] and fake.placed[-1][1].action == "BUY" and fake.placed[-1][0].conId == 111


@pytest.mark.parametrize("err, said", [
    (ConnectionRefusedError(1225, "The remote computer refused the network connection"), "IB Gateway isn't running"),
    (OSError(10061, "No connection could be made because the target machine actively refused it"), "IB Gateway isn't running"),
    (asyncio.TimeoutError(), "IB Gateway didn't answer"),
    (TimeoutError(), "IB Gateway didn't answer"),
    (RuntimeError("API connection failed: something new"), "API connection failed: something new"),
    (RuntimeError(), "RuntimeError"),
])
def test_connect_failures_are_said_plainly(err, said):
    from core.ibkr import plain_why
    assert plain_why(err) == said


def test_watch_chain_moves_to_the_new_day_at_the_same_strikes():
    """A Core left running overnight: today's 651 call is a new contract, not yesterday's (which no longer trades)."""
    fake = FakeIB()
    link, events = link_with(fake)

    async def go():
        await link.connect_once()
        await link.watch_chain("20261209", [("C", 651.0), ("P", 648.0)])
        await link.watch_chain("20261210", [("C", 651.0), ("P", 648.0)])  # the next morning, same strikes
        for t in fake.tickers[2:]:
            t.bid, t.ask = 2.95, 3.00
            t.updateEvent.emit(t)
    asyncio.run(go())
    assert sorted(fake.cancelled_md) == [648.0, 651.0]  # yesterday's stopped
    assert [t.contract.lastTradeDateOrContractMonth for t in fake.tickers] == ["20261209"] * 2 + ["20261210"] * 2
    assert {e["expiry"] for e in events if e["kind"] == "chain_quote"} == {"20261210"}
