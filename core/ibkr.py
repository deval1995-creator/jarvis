"""Jarvis's connection to IBKR (IB Gateway or TWS) through ib_async.

Turns IBKR's pushes into plain event dicts for the trade manager (core/ibkr_trade.py) and its plain action dicts
into orders. Only QQQ options are forwarded. Every order Jarvis places carries orderRef "jarvis"; it never changes
or cancels an order without it.

Guard: orders only when the connected login holds the configured account AND it is a paper account (DU...) unless
the config says live. Always the same client id: IBKR lets only the client that placed an order change it.
Callbacks never wait: they build a dict and hand it to on_event (which must not block either).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

log = logging.getLogger("core.trades")

UNSET = 1.7976931348623157e308
QUIET = {2100, 2104, 2106, 2107, 2108, 2119, 2150, 2158, 10091, 10167, 10168, 2176}  # farm/data notices, not errors


def _num(x):
    return None if x is None or x != x or x >= UNSET / 2 else float(x)  # x != x: NaN


REFUSED = {111, 1225, 10061}  # connection refused: Linux/macOS, Windows (ERROR_CONNECTION_REFUSED, WSAECONNREFUSED)


def plain_why(e: BaseException) -> str:
    """A failed connect, in words for the HUD and the ticket (the log keeps the raw error)."""
    if isinstance(e, ConnectionRefusedError) or (isinstance(e, OSError) and getattr(e, "errno", None) in REFUSED):
        return "IB Gateway isn't running"
    if isinstance(e, (TimeoutError, asyncio.TimeoutError)):
        return "IB Gateway didn't answer"
    return str(e) or type(e).__name__


class IbkrLink:
    def __init__(self, cfg: dict, on_event: Callable[[dict], None], ib_factory=None):
        self.cfg = cfg
        self.ib_cfg = cfg["ibkr"]
        self.on_event = on_event
        self.ib_factory = ib_factory or self._default_ib
        self.ib = None
        self._down = asyncio.Event()
        self._contracts: dict[int, object] = {}
        on = self.ib_cfg["enabled"]
        self._status = {"state": "down" if on else "off", "account_ok": False, "why": "" if on else "IBKR is off"}

    @staticmethod
    def _default_ib():
        from ib_async import IB
        return IB()

    # ---------- status ----------

    def status(self) -> dict:
        return dict(self._status)

    def _set(self, state: str, ok: bool, why: str) -> None:
        self._status = {"state": state, "account_ok": ok, "why": why}
        self.on_event({"kind": "link", **self._status})

    # ---------- connection ----------

    async def run(self) -> None:
        """Connect, stay connected, reconnect every reconnect_s. Returns at once when IBKR is off."""
        if not self.ib_cfg["enabled"]:
            return
        while True:
            try:
                await self.connect_once()
                await self._down.wait()
                why = "disconnected"
            except asyncio.CancelledError:
                self._close()
                raise
            except Exception as e:  # gateway closed, login elsewhere, disclaimer not accepted...
                log.warning("ibkr: connect failed: %s", str(e) or type(e).__name__)
                why = plain_why(e)
            self._close()
            self._set("down", False, why)
            await asyncio.sleep(self.ib_cfg["reconnect_s"])

    async def connect_once(self) -> None:
        c = self.ib_cfg
        ib = self.ib_factory()
        self._down = asyncio.Event()
        await ib.connectAsync(c["host"], c["port"], clientId=c["client_id"], timeout=10)
        accounts = list(ib.managedAccounts() or [])
        want = c.get("account")
        if not want or want not in accounts:
            ok, why = False, "the configured account isn't on this login"
        elif not want.startswith("DU") and not c["live"]:
            ok, why = False, "this is a live account but Jarvis is set to paper (live: false)"
        else:
            ok, why = True, ""
        ib.execDetailsEvent += self._on_exec
        ib.orderStatusEvent += self._on_order
        ib.openOrderEvent += self._on_order
        ib.positionEvent += self._on_position
        ib.errorEvent += self._on_error
        ib.disconnectedEvent += self._on_disconnected
        if c["client_id"] == 0:
            ib.reqAutoOpenOrders(True)  # client 0 also gets his orders and fills from TWS itself, the moment they happen
        self.ib = ib
        log.info("ibkr: connected to %s:%s (account ok: %s %s)", c["host"], c["port"], ok, why)
        self._set("up", ok, why)

    def _close(self) -> None:
        ib, self.ib = self.ib, None
        if ib is not None:
            try:
                ib.disconnectedEvent -= self._on_disconnected
                ib.disconnect()
            except Exception:
                log.debug("ibkr: disconnect failed", exc_info=True)

    def _on_disconnected(self, *a) -> None:
        self._down.set()

    # ---------- IBKR -> events (never wait in here) ----------

    @staticmethod
    def _qqq(c) -> bool:
        return getattr(c, "secType", "") == "OPT" and getattr(c, "symbol", "") == "QQQ"

    @staticmethod
    def _contract(c) -> dict:
        return {"con_id": c.conId, "expiry": c.lastTradeDateOrContractMonth, "right": c.right[:1], "strike": float(c.strike)}

    def _on_exec(self, trade, fill) -> None:
        c, x = fill.contract, fill.execution
        if not self._qqq(c):
            return
        self._contracts[c.conId] = c
        self.on_event({"kind": "exec", "exec_id": x.execId, "order_id": x.orderId, "perm_id": x.permId or None,
                       "ref": x.orderRef or "",
                       "side": x.side, "qty": float(x.shares), "price": float(x.price), "contract": self._contract(c)})

    def _on_order(self, trade) -> None:
        if not self._qqq(trade.contract):
            return
        self.on_event(self._order_dict(trade))

    def _order_dict(self, trade) -> dict:
        o, s = trade.order, trade.orderStatus
        price = o.lmtPrice if o.orderType == "LMT" else o.auxPrice if o.orderType == "STP" else None
        return {"kind": "order", "order_id": o.orderId, "perm_id": o.permId or s.permId or None, "client_id": o.clientId,
                "ref": o.orderRef or "", "con_id": trade.contract.conId,
                "action": o.action, "type": o.orderType, "qty": float(o.totalQuantity), "price": _num(price),
                "status": s.status, "filled": float(s.filled or 0), "remaining": float(s.remaining or 0),
                "oca": o.ocaGroup or ""}

    def _on_position(self, p) -> None:
        if not self._qqq(p.contract) or p.account != self.ib_cfg.get("account"):
            return
        self.on_event({"kind": "position", "contract": self._contract(p.contract), "qty": float(p.position),
                       "avg_cost": float(p.avgCost) / 100})

    def _on_error(self, req_id, code, text, *a) -> None:
        if code in QUIET or req_id is None or req_id <= 0:
            return
        self.on_event({"kind": "error", "order_id": req_id, "code": code, "text": str(text)})

    # ---------- actions -> IBKR ----------

    async def execute(self, action: dict) -> None:
        """Place / change / cancel one order. Raises RuntimeError when not allowed (not connected, wrong account,
        not Jarvis's order); the caller says so."""
        from ib_async import Option, Order

        ib, c = self.ib, self.ib_cfg
        if ib is None or self._status["state"] != "up":
            raise RuntimeError("IBKR isn't connected")
        if not self._status["account_ok"]:
            raise RuntimeError(f"IBKR orders are blocked: {self._status['why']}")
        act = action["act"]
        if act in ("modify", "cancel"):
            trade = next((t for t in ib.openTrades() if t.order.orderId == action["order_id"]
                          and t.order.orderRef == "jarvis"), None)
            if trade is None:  # filled or cancelled already (a race with IBKR): nothing to do, nothing to report
                log.info("ibkr: %s of order %s: already done", act, action["order_id"])
                return
            if act == "cancel":
                ib.cancelOrder(trade.order)
            else:
                trade.order.auxPrice = action["price"]
                ib.placeOrder(trade.contract, trade.order)
            return
        if act == "buy":
            k = action["contract"]
            con = self._contracts.get(k.get("con_id")) if k.get("con_id") else None  # known: no round trip to IBKR
            if con is None:
                con = Option("QQQ", k["expiry"], k["strike"], k["right"], "SMART", currency="USD", tradingClass="QQQ")
                await ib.qualifyContractsAsync(con)
            if not con.conId:
                raise RuntimeError("IBKR doesn't know that contract")
            o = Order(action="BUY", orderType="MKT", totalQuantity=action["qty"])
        else:
            con = await self._by_id(action["con_id"])
            if act == "sell_mkt":
                o = Order(action="SELL", orderType="MKT", totalQuantity=action["qty"])
            else:
                o = Order(action="SELL", orderType=action["type"], totalQuantity=action["qty"],
                          ocaGroup=action.get("oca") or "", ocaType=1 if action.get("oca") else 0)
                if action["type"] == "LMT":
                    o.lmtPrice = action["price"]
                elif action["type"] == "STP":
                    o.auxPrice = action["price"]
                elif action["type"] == "TRAIL":
                    o.trailingPercent = action["trail_pct"]
                    if action.get("trail_stop"):
                        o.trailStopPrice = action["trail_stop"]
        o.tif, o.orderRef, o.transmit, o.account = "DAY", "jarvis", True, c["account"]
        self._contracts[con.conId] = con
        trade = ib.placeOrder(con, o)
        self.on_event({"kind": "placed", "key": action["key"], "order_id": trade.order.orderId, "con_id": con.conId})

    async def _by_id(self, con_id: int):
        from ib_async import Option
        con = self._contracts.get(con_id)
        if con is None:
            con = Option(conId=con_id, exchange="SMART")
            await self.ib.qualifyContractsAsync(con)
            self._contracts[con_id] = con
        return con

    async def snapshot(self) -> dict:
        """IBKR's word on open orders, positions and today's executions (QQQ options), for reconcile."""
        ib = self.ib
        if ib is None:
            return {"orders": [], "positions": [], "execs": []}
        trades = await ib.reqAllOpenOrdersAsync()
        fills = await ib.reqExecutionsAsync()
        acct = self.ib_cfg.get("account")
        return {
            "orders": [self._order_dict(t) for t in trades if self._qqq(t.contract)],
            "positions": [{"kind": "position", "contract": self._contract(p.contract), "qty": float(p.position),
                           "avg_cost": float(p.avgCost) / 100} for p in ib.positions()
                          if self._qqq(p.contract) and p.account == acct],
            "execs": [{"kind": "exec", "exec_id": f.execution.execId, "order_id": f.execution.orderId,
                       "perm_id": f.execution.permId or None,
                       "ref": f.execution.orderRef or "", "side": f.execution.side, "qty": float(f.execution.shares),
                       "price": float(f.execution.price), "contract": self._contract(f.contract)}
                      for f in fills if self._qqq(f.contract)],
        }

    async def watch_quote(self, con_id: int) -> None:
        """Stream IBKR's own bid/ask for the contract as `quote` events (the fallback when TradingView is down)."""
        if self.ib is None:
            return
        con = await self._by_id(con_id)
        ticker = self.ib.reqMktData(con, "", False, False)

        def push(tk):
            bid, ask = _num(tk.bid), _num(tk.ask)
            if bid and bid > 0:
                self.on_event({"kind": "quote", "con_id": con_id, "bid": bid, "ask": ask})
        ticker.updateEvent += push

    async def watch_chain(self, expiry: str, strikes: list) -> None:
        """Stream bid/ask for today's QQQ options at these (right, strike)s as `chain_quote` events (the ticket picks
        from them); strikes no longer wanted stop streaming."""
        from ib_async import Option
        if self.ib is None:
            return
        chain = getattr(self, "_chain", {})
        # keyed by the expiry too: a Core left running overnight must swap yesterday's contracts for today's
        want = {(expiry, r, float(k)) for r, k in strikes}
        for key in [k for k in chain if k not in want]:
            try:
                self.ib.cancelMktData(chain.pop(key).contract)
            except Exception:
                log.debug("ibkr: cancelMktData failed", exc_info=True)
        new = [Option("QQQ", expiry, k, r, "SMART", currency="USD", tradingClass="QQQ") for _, r, k in sorted(want - set(chain))]
        if new:
            await self.ib.qualifyContractsAsync(*new)
        for con in new:
            if not con.conId:
                continue  # no such strike today
            tk = self.ib.reqMktData(con, "", False, False)
            chain[(expiry, con.right[:1], float(con.strike))] = tk
            self._contracts[con.conId] = con  # a ticket buy of it needs no second lookup

            def push(t, con=con):
                bid, ask = _num(t.bid), _num(t.ask)
                if ask and ask > 0:
                    self.on_event({"kind": "chain_quote", "con_id": con.conId, "expiry": expiry, "right": con.right[:1],
                                   "strike": float(con.strike), "bid": bid, "ask": ask})
            tk.updateEvent += push
        self._chain = chain

    @staticmethod
    def tv_symbol(contract: dict) -> str:
        s = contract["strike"]
        strike = f"{s:.1f}" if float(s).is_integer() else f"{s:g}"
        return f"OPRA:QQQ{contract['expiry'][2:]}{contract['right']}{strike}"
