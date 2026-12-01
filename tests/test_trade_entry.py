import asyncio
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
    t = TicketDesk(CFG).preview("call", 3, 15, snap(), NOW)
    assert "error" not in t, t
    assert t["symbol"] == CALL and t["qty"] == 3 and t["ask"] == 2.64
    assert t["stop"] == up(2.64 * 0.85, 0.01) == 2.25
    assert t["pt1"] == up(2.64 * 1.10, 0.01) == 2.91
    assert t["pt2"] == up(2.64 * 1.20, 0.01) == 3.17
    assert t["risk"] == 117.0
    assert t["name"] == "QQQ 656 Call (today)"
    assert len(t["token"]) >= 16
    two = TicketDesk(CFG).preview("call", 2, 15, snap(), NOW)
    assert two["pt2"] is None


def test_stop_pct_defaults_to_the_config():
    t = TicketDesk(CFG).preview("call", 3, None, snap(), NOW)
    assert t["stop"] == up(2.64 * 0.85, 0.01) == 2.25
    t = TicketDesk({**CFG, "entry_stop_pct": 0.12}).preview("call", 3, None, snap(), NOW)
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
    assert err is None and cmd["cmd"] == "enter"
    assert d.confirm(t["token"], snap(now=NOW + 6), NOW + 6) == (None, "ticket expired")
    t2 = d.preview("call", 2, 15, snap(), NOW)
    assert d.confirm(t2["token"], snap(now=NOW + 11), NOW + 11) == (None, "ticket expired")
    assert d.confirm("made-up", snap(), NOW) == (None, "ticket expired")


def test_new_preview_replaces_the_old_ticket():
    d = TicketDesk(CFG)
    old = d.preview("call", 2, 15, snap(), NOW)
    d.preview("put", 3, 15, snap(), NOW)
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


def test_refused_broker_not_allowed():
    d = TicketDesk({**DEFAULTS, "brokers": ["paper"]})
    assert "error" in d.preview("call", 2, 15, snap(broker_id="ibkr"), NOW)
    d = TicketDesk(CFG)
    t = d.preview("call", 2, 15, snap(), NOW)
    cmd, err = d.confirm(t["token"], snap(broker_id="other"), NOW + 1)
    assert cmd is None and "through" in err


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


def test_enter_command_roles():
    d = TicketDesk(CFG)
    t = d.preview("call", 3, 15, snap(), NOW)
    cmd, err = d.confirm(t["token"], snap(), NOW + 1)
    assert err is None
    assert cmd["symbol"] == CALL and cmd["side"] == 1 and cmd["test_symbol"] is None and cmd["req"]
    assert cmd["legs"] == [{"tp": 2.91, "stop": 2.25}, {"tp": 3.17, "stop": 2.25}, {"tp": None, "stop": 2.25}]
    assert cmd["exit_by"] == int(exit_dt(CFG, NOW).timestamp() * 1000) == int(at(15, 30) * 1000)
    e = d.entry
    assert e["symbol"] == CALL and e["qty"] == 3 and e["stop_pct"] == 15 and e["ask"] == 2.64 and e["req"] == cmd["req"]
    assert [leg["role"] for leg in e["legs"]] == ["pt1", "pt2", "runner"]
    t = d.preview("call", 2, 15, snap(), NOW)
    cmd, _ = d.confirm(t["token"], snap(), NOW + 1)
    assert cmd["legs"] == [{"tp": 2.91, "stop": 2.25}, {"tp": None, "stop": 2.25}]
    assert [leg["role"] for leg in d.entry["legs"]] == ["pt1", "runner"]


def test_confirm_refuses_when_the_atm_strike_moved():
    d = TicketDesk(CFG)
    t = d.preview("call", 2, 15, snap(), NOW)
    cmd, err = d.confirm(t["token"], snap(qqq=657.2), NOW + 1)
    assert cmd is None and "preview" in err.lower()


def test_confirm_refuses_when_the_ask_fell_to_the_stop():
    d = TicketDesk(CFG)
    t = d.preview("call", 2, 15, snap(), NOW)
    cmd, err = d.confirm(t["token"], snap(ask=2.20), NOW + 1)
    assert cmd is None and err


def test_confirm_rebuilds_the_legs_from_the_ask_now():
    """His choice was percentages: the stop and targets follow an ask that moved a little since the preview."""
    d = TicketDesk(CFG)
    t = d.preview("call", 3, 15, snap(), NOW)          # ask 2.64: stop 2.25, PT1 2.91, PT2 3.17
    cmd, err = d.confirm(t["token"], snap(ask=2.72), NOW + 1)  # +3%
    assert err is None
    assert cmd["legs"] == [{"tp": 3.00, "stop": 2.32}, {"tp": 3.27, "stop": 2.32}, {"tp": None, "stop": 2.32}]
    e = d.entry
    assert e["ask"] == 2.72 and e["stop_pct"] == 15
    assert e["legs"] == [{"role": "pt1", "tp": 3.00, "stop": 2.32}, {"role": "pt2", "tp": 3.27, "stop": 2.32},
                         {"role": "runner", "tp": None, "stop": 2.32}]
    t = d.preview("call", 2, 12, snap(), NOW)
    cmd, err = d.confirm(t["token"], snap(ask=2.6136), NOW + 1)  # -1%, the 12% stop he picked
    assert err is None and cmd["legs"] == [{"tp": up(2.6136 * 1.1, 0.01), "stop": up(2.6136 * 0.88, 0.01)},
                                           {"tp": None, "stop": up(2.6136 * 0.88, 0.01)}]


def test_confirm_refuses_when_the_ask_moved_more_than_5_percent():
    for ask in (2.80, 2.48):                              # +6%, -6%
        d = TicketDesk(CFG)
        t = d.preview("call", 3, 15, snap(), NOW)
        assert d.confirm(t["token"], snap(ask=ask), NOW + 1) == (None, "Price moved, preview again.")
        assert d.entry is None
    d = TicketDesk(CFG)
    t = d.preview("call", 2, 15, snap(), NOW)
    cmd, err = d.confirm(t["token"], snap(ask=2.772), NOW + 1)  # exactly +5%: still his card
    assert err is None and cmd["legs"][0] == {"tp": 3.05, "stop": 2.36}


def test_paper_test_symbol_only_on_paper():
    # the test-symbol logic itself (Paper is refused by default since 1 Dec 2026: it merges brackets)
    cfg = {**CFG, "entry_test_symbol": "COINBASE:SOLUSD", "entry_merging_brokers": []}
    quotes = {"NASDAQ:QQQ": {"last": 656.4}, "COINBASE:SOLUSD": {"bid": 199.0, "ask": 200.0, "last": 199.5},
              CALL: {"bid": 2.60, "ask": 2.64, "last": 2.62}}
    d = TicketDesk(cfg)
    t = d.preview("call", 2, 15, snap(broker_id="paper", quotes=quotes), NOW)
    assert t["symbol"] == "COINBASE:SOLUSD" and t["stop"] == 170.0 and t["pt1"] == 220.0
    cmd, err = d.confirm(t["token"], snap(broker_id="paper", quotes=quotes), NOW + 1)
    assert err is None and cmd["symbol"] == "COINBASE:SOLUSD" and cmd["test_symbol"] == "COINBASE:SOLUSD"
    assert "error" in d.preview("call", 2, 15, snap(broker_id="paper", quotes=quotes, positions=[held("COINBASE:SOLUSD")]), NOW)
    t = d.preview("call", 2, 15, snap(broker_id="ibkr", quotes=quotes), NOW)  # never on IBKR
    assert t["symbol"] == CALL


# ---------- the watcher ----------

def watcher(cfg=CFG):
    w = tr.TradeWatcher(rules=RuleBook(cfg))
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


def test_watcher_ticket_and_confirm_send_enter_once():
    w, sent = watcher()
    s = snap()
    asyncio.run(w.handle(s))
    t = asyncio.run(w.ticket("call", 3, 15, now=NOW))
    assert t["symbol"] == CALL
    r = asyncio.run(w.confirm_ticket(t["token"], now=NOW + 2))
    assert r == {"ok": True, "error": None}
    enters = [c for c in sent if c["cmd"] == "enter"]
    assert len(enters) == 1 and enters[0]["legs"][0] == {"tp": 2.91, "stop": 2.25}
    assert w.pending_entry["req"] == enters[0]["req"] and w.pending_entry["qty"] == 3
    assert asyncio.run(w.confirm_ticket(t["token"], now=NOW + 3)) == {"ok": False, "error": "ticket expired"}
    t2 = asyncio.run(w.ticket("call", 2, 15, now=NOW + 3))
    assert "error" in t2  # an entry is still working


def test_watcher_failed_entry_clears_the_pending_entry():
    w, sent = watcher()
    asyncio.run(w.handle(snap()))
    t = asyncio.run(w.ticket("call", 2, 15, now=NOW))
    asyncio.run(w.confirm_ticket(t["token"], now=NOW + 1))
    req = w.pending_entry["req"]
    asyncio.run(w.handle({"type": "result", "req": req, "ok": False, "error": "already in a QQQ option position"}))
    assert w.pending_entry is None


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
        assert c.get("/api/position", headers=h).json()["ticket"] == {"stop_pct_default": 15.0, "quotes": []}
        r = c.post("/api/trade_ticket/confirm", json={"token": "x"}, headers=h)
        assert r.status_code == 200 and r.json() == {"ok": False, "error": "ticket expired"}
    conn.close()


# ---------- the quotes the mini ticket window shows ----------

def test_quotes_are_the_atm_pair():
    assert TicketDesk(CFG).quotes(snap(), NOW) == [
        {"side": "call", "name": "QQQ 656 Call (today)", "bid": 2.60, "ask": 2.64},
        {"side": "put", "name": "QQQ 656 Put (today)", "bid": 2.50, "ask": 2.55}]
    assert TicketDesk(CFG).quotes(snap(quotes={}), NOW) == []          # no QQQ price yet
    assert TicketDesk(CFG).quotes({"status": "error"}, NOW) == []
    half = {"NASDAQ:QQQ": {"last": 656.4}, CALL: {"bid": None, "ask": 2.64}}
    assert TicketDesk(CFG).quotes(snap(quotes=half), NOW)[1] == {"side": "put", "name": "QQQ 656 Put (today)",
                                                                  "bid": None, "ask": None}


def test_quotes_show_the_paper_test_symbol_only_on_paper():
    cfg = {**CFG, "entry_test_symbol": "COINBASE:SOLUSD"}
    q = {"NASDAQ:QQQ": {"last": 656.4}, "COINBASE:SOLUSD": {"bid": 199.0, "ask": 200.0}}
    assert TicketDesk(cfg).quotes(snap(broker_id="paper", quotes=q), NOW)[-1] ==         {"side": "test", "name": "COINBASE:SOLUSD", "bid": 199.0, "ask": 200.0}
    assert all(x["side"] != "test" for x in TicketDesk(cfg).quotes(snap(quotes=q), NOW))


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


def test_paper_is_refused_it_merges_brackets():
    """TradingView Paper keeps one bracket per position (seen 1 Dec 2026): the ticket refuses it, before any order."""
    t = TicketDesk(CFG).preview("call", 2, 15, snap(broker_id="paper"), NOW)
    assert "error" in t and "one bracket for the whole position" in t["error"]
    assert "error" not in TicketDesk(CFG).preview("call", 2, 15, snap(broker_id="ibkr"), NOW)
