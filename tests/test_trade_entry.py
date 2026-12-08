import asyncio
import time
from datetime import date, datetime

from fastapi.testclient import TestClient

from core import db
from core import trades as tr
from core.api import create_app
from core.scheduler import ET
from core.trade_entry import TicketDesk, atm_symbol
from core.trade_rules import DEFAULTS, RuleBook, exit_dt, up
from tests.fakes import FakeBackend

DAY = date(2026, 11, 30)  # a Monday
CALL = "OPRA:QQQ261130C656.0"
PUT = "OPRA:QQQ261130P656.0"
CFG = {**DEFAULTS, "brokers": ["paper", "ibkr"]}


def at(hh, mm, ss=0):
    return datetime(2026, 11, 30, hh, mm, ss, tzinfo=ET).timestamp()


NOW = at(10, 0)


def snap(positions=(), working=(), broker_id="ibkr", ask=2.64, qqq=656.4, now=NOW, quotes=None):
    q = {"NASDAQ:QQQ": {"bid": None, "ask": None, "last": qqq},
         CALL: {"bid": 2.60, "ask": ask, "last": 2.62}, PUT: {"bid": 2.50, "ask": 2.55, "last": 2.52}}
    return {"status": "ok", "at": now * 1000, "broker": "Interactive Brokers", "broker_id": broker_id, "account": "U1",
            "positions": list(positions), "working": list(working), "fills": [], "quotes": q if quotes is None else quotes}


def test_atm_symbol():
    assert atm_symbol("call", 656.4, DAY) == CALL
    assert atm_symbol("put", 656.4, DAY) == PUT
    assert atm_symbol("call", 655.5, DAY) == CALL  # half rounds up, not to even
    assert atm_symbol("call", 656.5, DAY) == "OPRA:QQQ261130C657.0"


def test_preview_prices():
    t = TicketDesk(CFG).preview("call", 2, 15, snap(), NOW)
    assert "error" not in t, t
    assert t["symbol"] == CALL and t["qty"] == 2 and t["ask"] == 2.64
    assert t["stop"] == up(2.64 * 0.85, 0.01) == 2.25
    assert t["pt1"] == up(2.64 * 1.20, 0.01) == 3.17   # target A +20%
    assert t["pt2"] == up(2.64 * 1.40, 0.01) == 3.70   # target B +40%
    assert t["risk"] == 78.0                           # (2.64 - 2.25) x 2 x 100
    assert t["name"] == "QQQ 656 Call (today)"
    assert len(t["token"]) >= 16
    assert "error" in TicketDesk(CFG).preview("call", 3, 15, snap(), NOW)  # always 2 contracts


def test_stop_pct_defaults_to_the_config():
    t = TicketDesk(CFG).preview("call", 2, None, snap(), NOW)
    assert t["stop"] == up(2.64 * 0.85, 0.01) == 2.25
    t = TicketDesk({**CFG, "entry_stop_pct": 0.12}).preview("call", 2, None, snap(), NOW)
    assert t["stop"] == up(2.64 * 0.88, 0.01) == 2.33
    w, _ = watcher({**CFG, "entry_stop_pct": 0.12})
    assert w.status()["ticket"]["stop_pct_default"] == 12.0
    asyncio.run(w.handle(snap()))
    assert asyncio.run(w.ticket("call", 2, None, now=NOW))["stop"] == 2.33


def test_preview_put_uses_the_put():
    t = TicketDesk(CFG).preview("put", 2, 15, snap(), NOW)
    assert t["symbol"] == PUT and t["ask"] == 2.55


def test_confirm_once_within_10s():
    d = TicketDesk(CFG)
    t = d.preview("call", 2, 15, snap(), NOW)
    cmd, err = d.confirm(t["token"], snap(now=NOW + 5), NOW + 5)
    assert err is None and cmd["qty"] == 2
    assert d.confirm(t["token"], snap(now=NOW + 6), NOW + 6) == (None, "ticket expired")
    t2 = d.preview("call", 2, 15, snap(), NOW)
    assert d.confirm(t2["token"], snap(now=NOW + 11), NOW + 11) == (None, "ticket expired")
    assert d.confirm("made-up", snap(), NOW) == (None, "ticket expired")


def test_new_preview_replaces_the_old_ticket():
    d = TicketDesk(CFG)
    old = d.preview("call", 2, 15, snap(), NOW)
    d.preview("put", 2, 15, snap(), NOW)
    assert d.confirm(old["token"], snap(), NOW + 1) == (None, "ticket expired")


def held(symbol="OPRA:QQQ261205C650.0"):
    return {"id": "1", "symbol": symbol, "name": symbol, "qty": 1, "side": "long", "avg": 2.0, "pl": 0, "last": 2.0}


def test_refused_in_position():
    d = TicketDesk(CFG)
    assert "error" in d.preview("call", 2, 15, snap([held()]), NOW)  # any QQQ option, any expiry
    t = d.preview("call", 2, 15, snap(), NOW)
    cmd, err = d.confirm(t["token"], snap([held()]), NOW + 1)  # re-checked at confirm time
    assert cmd is None and "position" in err


def test_refused_with_a_working_entry():
    d = TicketDesk(CFG)
    buy = {"id": "b", "symbol": CALL, "type": "market", "side": "buy", "qty": 1, "status": 6}
    assert "error" in d.preview("call", 2, 15, snap(working=[buy]), NOW)
    assert "error" in d.preview("call", 2, 15, snap(), NOW, pending={"symbol": CALL})
    t = d.preview("call", 2, 15, snap(), NOW)
    cmd, err = d.confirm(t["token"], snap(), NOW + 1, pending={"symbol": CALL})
    assert cmd is None and err


def test_refused_after_exit_time():
    d = TicketDesk(CFG)
    late = at(15, 30)
    assert "error" in d.preview("call", 2, 15, snap(now=late), late)
    assert "error" in d.preview("call", 2, 15, snap(now=at(9, 29)), at(9, 29))  # before the open
    t = d.preview("call", 2, 15, snap(now=at(15, 29, 55)), at(15, 29, 55))
    assert "error" not in t
    cmd, err = d.confirm(t["token"], snap(now=late), late)
    assert cmd is None and "15:30" in err


def test_refused_on_a_closed_day():
    sat = datetime(2026, 11, 28, 11, 0, tzinfo=ET).timestamp()
    assert "error" in TicketDesk(CFG).preview("call", 2, 15, snap(now=sat), sat)


def test_tradingview_broker_doesnt_matter_for_entries():
    d = TicketDesk({**DEFAULTS, "brokers": ["paper"]})
    assert "error" not in d.preview("call", 2, 15, snap(broker_id="ibkr"), NOW)


def test_refused_when_blind_or_stale():
    d = TicketDesk(CFG)
    assert "error" in d.preview("call", 2, 15, {"status": "no_tv"}, NOW)
    assert "error" in d.preview("call", 2, 15, snap(now=NOW - 60), NOW)
    assert "error" in d.preview("call", 2, 15, snap(quotes={"NASDAQ:QQQ": {"last": 656.4}}), NOW)  # no option quote


def test_qty_must_be_2_or_3():
    d = TicketDesk(CFG)
    for q in (0, 1, 4, 2.5, True):
        assert "error" in d.preview("call", q, 15, snap(), NOW)
    assert "error" in d.preview("straddle", 2, 15, snap(), NOW)
    for pct in (0, -5, 60):
        assert "error" in d.preview("call", 2, pct, snap(), NOW)


def test_confirm_builds_the_ibkr_entry():
    d = TicketDesk(CFG)
    t = d.preview("call", 2, 15, snap(), NOW)
    entry, err = d.confirm(t["token"], snap(), NOW + 1)
    assert err is None and entry["req"]
    assert entry["contract"] == {"con_id": None, "expiry": "20261130", "right": "C", "strike": 656.0}
    assert (entry["qty"], entry["stop_pct"]) == (2, 0.15)
    t = d.preview("put", 2, 12, snap(), NOW)
    entry, _ = d.confirm(t["token"], snap(), NOW + 1)
    assert entry["contract"]["right"] == "P" and entry["qty"] == 2 and entry["stop_pct"] == 0.12


def test_confirm_refuses_when_the_ask_left_the_band():
    d = TicketDesk(CFG)
    q = {"NASDAQ:QQQ": {"last": 656.4}, C(656): {"bid": 3.18, "ask": 3.20}}
    t = d.preview("call", 2, 15, snap(quotes=q), NOW)
    assert t["symbol"] == C(656)
    q2 = {"NASDAQ:QQQ": {"last": 656.4}, C(656): {"bid": 3.33, "ask": 3.34}}  # +4%: inside 5%, but above $3.30
    cmd, err = d.confirm(t["token"], snap(quotes=q2), NOW + 1)
    assert cmd is None and "3.30" in err


def test_confirm_refuses_when_the_ask_fell_to_the_stop():
    d = TicketDesk(CFG)
    t = d.preview("call", 2, 15, snap(), NOW)
    cmd, err = d.confirm(t["token"], snap(ask=2.20), NOW + 1)
    assert cmd is None and err


def test_confirm_refuses_when_the_ask_moved_more_than_5_percent():
    for ask in (2.80, 2.48):                              # +6%, -6%
        d = TicketDesk(CFG)
        t = d.preview("call", 2, 15, snap(), NOW)
        assert d.confirm(t["token"], snap(ask=ask), NOW + 1) == (None, "Price moved, preview again.")
        assert d.entry is None
    d = TicketDesk(CFG)
    t = d.preview("call", 2, 15, snap(), NOW)
    cmd, err = d.confirm(t["token"], snap(ask=2.772), NOW + 1)  # exactly +5%: still his card
    assert err is None and cmd["qty"] == 2


# ---------- the watcher ----------

class FakeLink:
    """IbkrLink's surface, connected to a paper account; records what it was asked to do."""

    def __init__(self, state="up", ok=True, why=""):
        self.st = {"state": state, "account_ok": ok, "why": why}
        self.done, self.fail = [], None

    def status(self):
        return dict(self.st)

    async def execute(self, action):
        if self.fail:
            raise RuntimeError(self.fail)
        self.done.append(action)

    async def snapshot(self):
        return {"orders": [], "positions": [], "execs": []}

    async def watch_quote(self, con_id):
        self.done.append({"act": "watch_quote", "con_id": con_id})

    async def watch_chain(self, expiry, strikes):
        self.done.append({"act": "watch_chain", "expiry": expiry, "strikes": list(strikes)})

    async def run(self):
        return None

    tv_symbol = staticmethod(tr.IbkrLink.tv_symbol)


def watcher(cfg=CFG, link=None):
    link = link or FakeLink()
    w = tr.TradeWatcher(rules=RuleBook(cfg), link=link)
    w.ibkr.on_event({"kind": "link", **link.status()}, NOW)
    sent = []

    async def send(cmd):
        sent.append(cmd)

    w.send = send
    return w, sent


def test_watcher_keeps_the_atm_pair_watched():
    w, sent = watcher()
    asyncio.run(w.handle(snap(quotes={})))
    assert sent[-1]["cmd"] == "watch" and sent[-1]["symbols"] == [] and sent[-1]["req"]
    n = len(sent)
    asyncio.run(w.handle(snap(quotes={"NASDAQ:QQQ": {"last": 656.4}})))
    assert sent[-1]["symbols"] == [CALL, PUT] and len(sent) == n + 1
    asyncio.run(w.handle(snap(qqq=656.3)))
    assert len(sent) == n + 1  # same strike: nothing re-sent
    asyncio.run(w.handle(snap(qqq=657.6)))
    assert sent[-1]["symbols"] == ["OPRA:QQQ261130C658.0", "OPRA:QQQ261130P658.0"]


def test_confirm_sends_one_ibkr_buy():
    w, sent = watcher()
    asyncio.run(w.handle(snap()))
    t = asyncio.run(w.ticket("call", 2, 15, now=NOW))
    assert t["symbol"] == CALL
    assert asyncio.run(w.confirm_ticket(t["token"], now=NOW + 2)) == {"ok": True, "error": None}
    buys = [a for a in w.link.done if a["act"] == "buy"]
    assert len(buys) == 1 and buys[0]["qty"] == 2 and buys[0]["contract"]["strike"] == 656.0
    assert not [c for c in sent if c.get("cmd") == "enter"]  # nothing through TradingView any more
    assert asyncio.run(w.confirm_ticket(t["token"], now=NOW + 3)) == {"ok": False, "error": "ticket expired"}
    t2 = asyncio.run(w.ticket("call", 2, 15, now=NOW + 3))
    assert "error" in t2  # an entry is still working


def test_ticket_refused_when_ibkr_down():
    w, _ = watcher(link=FakeLink("down", False, "IB Gateway isn't running"))
    asyncio.run(w.handle(snap()))
    t = asyncio.run(w.ticket("call", 2, 15, now=NOW))
    assert "error" in t and "IBKR" in t["error"] and "IB Gateway" in t["error"]


def test_ibkr_disabled_ticket_says_so():
    w, _ = watcher(link=FakeLink("off", False, "IBKR is off"))
    asyncio.run(w.handle(snap()))
    assert "trade_rules.json" in asyncio.run(w.ticket("call", 2, 15, now=NOW))["error"]


def test_ticket_refused_with_a_qqq_option_at_ibkr():
    w, _ = watcher()
    asyncio.run(w.handle(snap()))
    w.ibkr.on_event({"kind": "position", "contract": {"con_id": 5, "expiry": "20261130", "right": "C", "strike": 650.0},
                     "qty": 1, "avg_cost": 2.0}, NOW)
    assert "position" in asyncio.run(w.ticket("call", 2, 15, now=NOW))["error"]


def test_refused_buy_clears_the_entry():
    link = FakeLink()
    w, _ = watcher(link=link)
    asyncio.run(w.handle(snap()))
    t = asyncio.run(w.ticket("call", 2, 15, now=NOW))
    link.fail = "IBKR doesn't know that contract"
    r = asyncio.run(w.confirm_ticket(t["token"], now=NOW + 1))
    assert r["ok"] is False and "contract" in r["error"] and not w.ibkr.active()


OPT = {"con_id": 111, "expiry": "20261130", "right": "C", "strike": 656.0}


def protected(w):
    """His own buy of 2 of the ATM call at 2.64: Jarvis protects it."""
    w.ibkr.on_event({"kind": "position", "contract": OPT, "qty": 2, "avg_cost": 2.64}, NOW)
    asyncio.run(w.ibkr_step({"kind": "exec", "exec_id": "e1", "order_id": 900, "ref": "", "contract": OPT,
                             "side": "BOT", "qty": 2, "price": 2.64}, now=NOW))


def test_rulebook_ignores_ibkr_managed_contract():
    w, sent = watcher()
    protected(w)
    pos = {"id": "p", "symbol": CALL, "name": CALL, "qty": 2, "side": "long", "avg": 2.64, "pl": 0, "last": 2.64}
    asyncio.run(w.handle(snap([pos])))
    assert w.rules.offer is None  # no "arm the rules?" for a trade the IBKR manager already runs
    assert w.status()["rules"]["state"] == "off"


def test_tradingview_bid_reaches_trader():
    w, _ = watcher()
    protected(w)
    w.ibkr.on_event({"kind": "exec", "exec_id": "e2", "order_id": 0, "ref": "jarvis", "contract": OPT, "side": "SLD",
                     "qty": 1, "price": 2.91}, NOW)
    asyncio.run(w.handle(snap()))  # TradingView's CALL bid is 2.60
    assert w.ibkr.trade["high"] == 2.60
    assert CALL in (w.watching or [])


def test_ibkr_quote_used_when_tradingview_is_down():
    w, _ = watcher()
    protected(w)
    asyncio.run(w.ibkr_step({"kind": "quote", "con_id": 111, "bid": 2.70, "ask": 2.72}, now=NOW + 1))
    assert w.ibkr.trade["high"] == 2.70
    assert {"act": "watch_quote", "con_id": 111} in w.link.done


def test_status_includes_ibkr():
    w, _ = watcher()
    protected(w)
    s = w.status()["ibkr"]
    assert s["state"] == "managing" and s["qty"] == 2 and s["link"]["state"] == "up"
    assert {o["role"] for o in s["orders"]} == {"PT1", "stopA", "PT2", "runner"}


def test_api_ticket_routes_need_the_token(tmp_path):
    conn = db.connect(tmp_path / "jarvis.db")
    app = create_app(conn=conn, backend_factory=FakeBackend, token="tk", connectors=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        assert c.post("/api/trade_ticket", json={"side": "call", "qty": 2, "stop_pct": 15}).status_code == 401
        assert c.post("/api/trade_ticket/confirm", json={"token": "x"}).status_code == 401
        h = {"X-Jarvis-Token": "tk"}
        r = c.post("/api/trade_ticket", json={"side": "call", "qty": 2, "stop_pct": 15}, headers=h)
        assert r.status_code == 200 and "error" in r.json()  # no account reading yet
        r = c.post("/api/trade_ticket", json={"side": "call", "qty": 2}, headers=h)  # stop % optional
        assert r.status_code == 200 and "error" in r.json()
        tk = c.get("/api/position", headers=h).json()["ticket"]
        assert {k: tk[k] for k in ("stop_pct_default", "quotes", "card")} == {"stop_pct_default": 15.0, "quotes": [], "card": None}
        assert tk["blocked"]  # no IBKR, no reading: says why
        r = c.post("/api/trade_ticket/confirm", json={"token": "x"}, headers=h)
        assert r.status_code == 200 and r.json() == {"ok": False, "error": "ticket expired"}
    conn.close()


# ---------- the quotes the mini ticket window shows ----------

def test_quotes_show_the_contracts_the_ticket_would_pick():
    assert TicketDesk(CFG).quotes(snap(), NOW) == [
        {"side": "call", "name": "QQQ 656 Call (today)", "bid": 2.60, "ask": 2.64},
        {"side": "put", "name": "QQQ 656 Put (today)", "bid": 2.50, "ask": 2.55}]
    assert TicketDesk(CFG).quotes(snap(quotes={}), NOW) == []          # no QQQ price yet
    assert TicketDesk(CFG).quotes({"status": "error"}, NOW) == []
    half = {"NASDAQ:QQQ": {"last": 656.4}, CALL: {"bid": None, "ask": 2.64}}
    assert TicketDesk(CFG).quotes(snap(quotes=half), NOW)[1] == {"side": "put", "name": "no put at $2.50-$3.30",
                                                                  "bid": None, "ask": None}  # no put priced: none to pick


def test_a_quote_change_is_broadcast():
    w, _ = watcher()
    seen = []

    async def broadcast(ev):
        seen.append(ev)

    w.broadcast = broadcast
    asyncio.run(w.handle(snap()))
    asyncio.run(w.handle(snap(ask=2.70)))
    assert seen[-1]["type"] == "position" and seen[-1]["ticket"]["quotes"][0]["ask"] == 2.70


def test_ticket_page_is_served_with_the_token(tmp_path):
    conn = db.connect(tmp_path / "jarvis.db")
    app = create_app(conn=conn, backend_factory=FakeBackend, token="tk", connectors=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        r = c.get("/ticket")
        assert r.status_code == 200 and '"tk"' in r.text and "__JARVIS_TOKEN__" not in r.text
        assert c.get("/static/ticket.js").status_code == 200
    conn.close()


def test_hud_still_shows_the_ibkr_managed_position():
    w, _ = watcher()
    protected(w)
    pos = {"id": "p", "symbol": CALL, "name": CALL, "qty": 2, "side": "long", "avg": 2.64, "pl": 0, "last": 2.64}
    asyncio.run(w.handle(snap([pos])))
    assert [p["symbol"] for p in w.status()["positions"]] == [CALL]  # only the RuleBook is kept off it



def test_watcher_reads_all_orders_then_protects_a_position():
    link = FakeLink()
    w, _ = watcher(link=link)
    snaps = []

    async def snapshot():
        snaps.append(1)
        return {"orders": [], "positions": [{"kind": "position", "contract": OPT, "qty": 2, "avg_cost": 2.64}], "execs": []}
    link.snapshot = snapshot
    asyncio.run(w.ibkr_step({"kind": "position", "contract": OPT, "qty": 2, "avg_cost": 2.64}, now=NOW))
    assert snaps and len([a for a in link.done if a["act"] == "place"]) == 4



# ---------- the contract: the highest ask from $2.50 to $3.30, never above (his rule, 3 Dec 2026) ----------

def C(k):
    return f"OPRA:QQQ261130C{k}.0"


def P(k):
    return f"OPRA:QQQ261130P{k}.0"


def chain_quotes(**asks):
    """{"C655": 3.55, ...} -> TradingView-style quotes plus QQQ."""
    q = {"NASDAQ:QQQ": {"bid": None, "ask": None, "last": 656.4}}
    for k, a in asks.items():
        sym = (C if k[0] == "C" else P)(int(k[1:]))
        q[sym] = {"bid": round(a - 0.02, 2), "ask": a, "last": a}
    return q


def test_ticket_picks_the_highest_ask_within_the_band():
    q = chain_quotes(C654=4.10, C655=3.55, C656=3.20, C657=2.90, C658=2.45)
    t = TicketDesk(CFG).preview("call", 2, 15, snap(quotes=q), NOW)
    assert t["symbol"] == C(656) and t["ask"] == 3.20 and t["name"] == "QQQ 656 Call (today)"


def test_ticket_never_above_3_30():
    q = chain_quotes(C655=3.31, C654=3.60, C660=2.20)
    t = TicketDesk(CFG).preview("call", 2, 15, snap(quotes=q), NOW)
    assert "error" in t and "$2.50" in t["error"] and "$3.30" in t["error"] and "3.31" in t["error"]


def test_ticket_takes_exactly_3_30_and_2_50():
    assert TicketDesk(CFG).preview("call", 2, 15, snap(quotes=chain_quotes(C656=3.30, C657=3.31)), NOW)["ask"] == 3.30
    assert TicketDesk(CFG).preview("call", 2, 15, snap(quotes=chain_quotes(C660=2.50, C661=2.49)), NOW)["ask"] == 2.50


def test_ticket_put_side_same_rule():
    q = chain_quotes(P658=3.70, P657=3.25, P656=2.95, C656=3.10)
    t = TicketDesk(CFG).preview("put", 2, 15, snap(quotes=q), NOW)
    assert t["symbol"] == P(657) and t["ask"] == 3.25


def test_ticket_ignores_other_expiries():
    q = chain_quotes(C656=3.20)
    q["OPRA:QQQ261201C656.0"] = {"bid": 3.28, "ask": 3.29}  # tomorrow's: not today's 0DTE
    assert TicketDesk(CFG).preview("call", 2, 15, snap(quotes=q), NOW)["symbol"] == C(656)


def test_ibkr_chain_quotes_are_used_and_must_be_fresh():
    q = {"NASDAQ:QQQ": {"last": 656.4}}  # TradingView: no option bid/ask (his second user has no IBKR data)
    chain = {C(657): {"bid": 3.05, "ask": 3.08, "at": NOW - 1}, C(656): {"bid": 3.26, "ask": 3.29, "at": NOW - 9}}
    t = TicketDesk(CFG).preview("call", 2, 15, snap(quotes=q), NOW, chain=chain)
    assert t["symbol"] == C(657) and t["ask"] == 3.08  # 656's quote is 9 s old: not used


def test_ticket_quotes_show_the_picked_call_and_put():
    q = chain_quotes(C656=3.20, C657=2.90, P656=3.40, P655=3.10)
    rows = TicketDesk(CFG).quotes(snap(quotes=q), NOW)
    assert [(r["side"], r["name"], r["ask"]) for r in rows] == [("call", "QQQ 656 Call (today)", 3.20),
                                                                ("put", "QQQ 655 Put (today)", 3.10)]


def test_watcher_streams_a_strike_window_from_ibkr():
    w, _ = watcher()
    asyncio.run(w.handle(snap()))  # QQQ 656.4
    chains = [a for a in w.link.done if a["act"] == "watch_chain"]
    assert chains and chains[-1]["expiry"] == "20261130"
    calls = sorted(k for r, k in chains[-1]["strikes"] if r == "C")
    puts = sorted(k for r, k in chains[-1]["strikes"] if r == "P")
    assert calls[0] <= 653 and calls[-1] >= 666 and puts[0] <= 646 and puts[-1] >= 659
    n = len(chains)
    asyncio.run(w.handle(snap(qqq=656.3)))
    assert len([a for a in w.link.done if a["act"] == "watch_chain"]) == n  # same centre: not re-sent


def test_chain_quotes_reach_the_ticket():
    w, _ = watcher()
    asyncio.run(w.handle(snap(quotes={"NASDAQ:QQQ": {"last": 656.4}})))
    for k, a in ((657, 3.40), (658, 3.10), (659, 2.80)):
        asyncio.run(w.ibkr_step({"kind": "chain_quote", "con_id": 900 + k, "expiry": "20261130", "right": "C",
                                 "strike": float(k), "bid": round(a - 0.02, 2), "ask": a}, now=NOW))
    t = asyncio.run(w.ticket("call", 2, 15, now=NOW + 1))
    assert t["symbol"] == C(658) and t["ask"] == 3.10



# ---------- 4 Dec live trade: a duplicate "Closed" from the TradingView tracker; a slow entry ----------

def test_no_second_closed_announcement_after_an_ibkr_trade():
    w, _ = watcher()
    said = []

    async def announce(title, text, level="info", speak=None):
        said.append(text)
    w.announce = announce
    protected(w)  # his 2 x QQQ 656 Call, managed by the IBKR trade manager
    pos = {"id": "p", "symbol": CALL, "name": CALL, "qty": 2, "side": "long", "avg": 2.64, "pl": 0, "last": 2.64}
    asyncio.run(w.handle(snap([pos])))
    ids = {r: i for i, r in enumerate(["PT1", "stopA", "PT2", "runner"], start=500)}
    for r, oid in ids.items():
        w.ibkr.on_event({"kind": "placed", "key": w.ibkr.trade["exits"][r]["key"], "order_id": oid, "con_id": 111}, NOW)
    for r, px in (("PT1", 3.17), ("PT2", 3.70)):
        asyncio.run(w.ibkr_step({"kind": "exec", "exec_id": f"x{r}", "order_id": ids[r], "ref": "jarvis", "contract": OPT,
                                 "side": "SLD", "qty": 1, "price": px}, now=NOW + 5))
    assert not w.ibkr.active()
    said.clear()
    asyncio.run(w.handle(snap([], now=NOW + 11)))  # TradingView sees the position gone, its fill not yet...
    assert CALL in w.tracker.pending_exits
    w.tracker.pending_exits[CALL]["until"] = 0     # (its wait runs on the real clock: end it)
    asyncio.run(w.handle(snap([], now=NOW + 12)))  # ...and it announces when it stops waiting
    assert said == []  # the IBKR manager already said "Closed"


def test_ticket_entry_carries_the_contract_id_from_ibkr_quotes():
    q = {"NASDAQ:QQQ": {"last": 656.4}}
    chain = {C(657): {"bid": 3.05, "ask": 3.08, "at": NOW - 1, "con_id": 7657}}
    d = TicketDesk(CFG)
    t = d.preview("call", 2, 15, snap(quotes=q), NOW, chain=chain)
    entry, err = d.confirm(t["token"], snap(quotes=q), NOW + 1, chain=chain)
    assert err is None and entry["contract"]["con_id"] == 7657  # no second lookup at IBKR before the buy


# ---------- 7 Dec: the confirm card follows the live price; the strike window follows IBKR, not a stale QQQ ----------

def test_open_card_follows_the_live_ask():
    q = {"NASDAQ:QQQ": {"last": 656.4}}
    d = TicketDesk(CFG)
    t = d.preview("call", 2, 15, snap(quotes=q), NOW, chain={C(657): {"bid": 3.05, "ask": 3.08, "at": NOW}})
    live = {C(657): {"bid": 3.10, "ask": 3.12, "at": NOW + 2}}
    c = d.card(snap(quotes=q), NOW + 2, chain=live)
    stop, a, b = d._prices(3.12, 2, 15)
    assert c["token"] == t["token"] and (c["bid"], c["ask"]) == (3.10, 3.12)
    assert (c["stop"], c["pt1"], c["pt2"]) == (stop, a, b) and c["risk"] == round((3.12 - stop) * 200, 2)
    assert c["warn"] is None


def test_open_card_warns_when_confirm_would_refuse():
    q = {"NASDAQ:QQQ": {"last": 656.4}}
    d = TicketDesk(CFG)
    d.preview("call", 2, 15, snap(quotes=q), NOW, chain={C(657): {"bid": 2.95, "ask": 3.00, "at": NOW}})
    moved = d.card(snap(quotes=q), NOW + 1, chain={C(657): {"bid": 3.18, "ask": 3.20, "at": NOW + 1}})
    assert "preview again" in moved["warn"].lower()
    gone = d.card(snap(quotes=q), NOW + 1, chain={})
    assert gone["ask"] is None and gone["warn"]
    assert d.card(snap(quotes=q), NOW + 11, chain={}) is None  # the token died


def test_status_carries_the_open_card(monkeypatch):
    monkeypatch.setattr(tr.time, "time", lambda: NOW + 1)  # status() reads the wall clock
    w, _ = watcher()
    asyncio.run(w.handle(snap(quotes={"NASDAQ:QQQ": {"last": 656.4}})))
    asyncio.run(w.ibkr_step({"kind": "chain_quote", "con_id": 958, "expiry": "20261130", "right": "C",
                             "strike": 658.0, "bid": 3.08, "ask": 3.10}, now=NOW))
    assert w.status()["ticket"]["card"] is None
    t = asyncio.run(w.ticket("call", 2, 15, now=NOW))
    asyncio.run(w.ibkr_step({"kind": "chain_quote", "con_id": 958, "expiry": "20261130", "right": "C",
                             "strike": 658.0, "bid": 3.11, "ask": 3.13}, now=NOW + 1))
    card = w.status()["ticket"]["card"]
    assert card["token"] == t["token"] and card["ask"] == 3.13


def test_strike_window_recentres_on_ibkr_prices_when_qqq_is_stale():
    w, _ = watcher()
    asyncio.run(w.handle(snap(quotes={"NASDAQ:QQQ": {"last": 654.2}})))  # TradingView: yesterday's price
    first = [a for a in w.link.done if a["act"] == "watch_chain"][-1]
    assert min(k for r, k in first["strikes"] if r == "C") == 651
    # IBKR: at 651 the call is 2.50 and the put 5.47, so QQQ is really about 651 + 2.50 - 5.47 = 648.0
    for r, a in (("C", 2.50), ("P", 5.47)):
        asyncio.run(w.ibkr_step({"kind": "chain_quote", "con_id": 1 if r == "C" else 2, "expiry": "20261130",
                                 "right": r, "strike": 651.0, "bid": round(a - 0.04, 2), "ask": a}, now=NOW))
    asyncio.run(w.handle(snap(quotes={"NASDAQ:QQQ": {"last": 654.2}})))
    last = [a for a in w.link.done if a["act"] == "watch_chain"][-1]
    assert min(k for r, k in last["strikes"] if r == "C") == 645  # centred on 648


def test_ticket_prices_stream_at_ibkr_speed_only_when_they_change():
    w, _ = watcher()
    sent = []

    async def broadcast(msg):
        sent.append(msg)
    w.broadcast = broadcast
    asyncio.run(w.handle(snap(quotes={"NASDAQ:QQQ": {"last": 656.4}})))

    def tick(ask, dt):
        asyncio.run(w.ibkr_step({"kind": "chain_quote", "con_id": 958, "expiry": "20261130", "right": "C",
                                 "strike": 658.0, "bid": round(ask - 0.03, 2), "ask": ask}, now=NOW + dt))
        return [m["ticket"]["quotes"][0]["ask"] for m in sent if m.get("type") == "ticket"]
    assert tick(3.10, 0.0) == [3.10]
    assert tick(3.11, 0.1) == [3.10]              # 100 ms later: held back
    assert tick(3.12, 0.3) == [3.10, 3.12]        # 250 ms passed: the latest price goes out
    assert tick(3.12, 0.6) == [3.10, 3.12]        # nothing on the ticket changed: nothing sent
    assert tick(3.13, 0.9) == [3.10, 3.12, 3.13]


def test_status_says_why_the_ticket_is_off():
    w, _ = watcher()
    asyncio.run(w.handle(snap()))
    assert w.status(now=NOW)["ticket"]["blocked"] is None
    assert "isn't open yet" in w.status(now=at(9, 29))["ticket"]["blocked"]
    assert "out of date" in w.status(now=at(15, 31))["ticket"]["blocked"]  # a 10:00 reading, at 15:31
    asyncio.run(w.handle(snap(now=at(15, 31))))
    assert "15:30" in w.status(now=at(15, 31))["ticket"]["blocked"]
    asyncio.run(w.handle(snap([held()])))
    assert "position" in w.status(now=NOW)["ticket"]["blocked"]


def test_status_blocked_when_ibkr_is_down():
    w, _ = watcher(link=FakeLink("down", False, "IB Gateway isn't running"))
    asyncio.run(w.handle(snap()))
    assert "IB Gateway isn't running" in w.status(now=NOW)["ticket"]["blocked"]


def test_blocked_matches_what_preview_refuses():
    d = TicketDesk(CFG)
    for s, now in [(snap(), at(9, 29)), (snap([held()]), NOW), (None, NOW), (snap(now=NOW - 60), NOW)]:
        why = d.blocked(s, now)
        assert why and d.preview("call", 2, 15, s, now)["error"] == why
    assert d.blocked(snap(), NOW) is None


def test_the_tick_broadcasts_when_the_reason_changes_with_time():
    w, _ = watcher()
    out = []

    async def bc(m):
        out.append(m)

    asyncio.run(w.handle(snap(now=at(9, 29, 50))))
    w.broadcast = bc
    asyncio.run(w.ibkr_step(None, now=at(9, 29, 55)))
    asyncio.run(w.ibkr_step(None, now=at(9, 29, 56)))  # nothing changed: nothing sent
    n = len(out)
    asyncio.run(w.ibkr_step(None, now=at(9, 30, 1)))   # the open: the ticket comes on by itself
    assert len(out) == n + 1 and out[-1]["type"] == "position" and out[-1]["ticket"]["blocked"] is None
    assert any("isn't open yet" in (m.get("ticket") or {}).get("blocked") or "" for m in out[:n])
