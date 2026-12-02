"""The IBKR trade manager: a ticket entry or Deval's own unprotected buy, from fill to flat.

Pure state machine, like the RuleBook: IBKR events in (core/ibkr.py turns ib_async's pushes into plain dicts),
`(actions, announcements)` out. No IBKR calls, no clock: `now` is passed in.

    ticket Confirm -> BUY n at market (one order, never re-sent)
    fills          -> per-contract exits (core/ibkr_plan.py): PT1 / PT2 limits and stops, linked in OCA groups
    his own buy    -> the same exits, when it has none (auto-protect), the moment its fills arrive
    PT1 fills      -> the other stops to break-even         (Task 4)
    PT2 / +20%     -> the runner becomes an IBKR 10% trail  (Task 4)
    15:30 ET       -> cancel the exits, sell what's left    (Task 4)

Never: a second BUY for one confirm; more Jarvis stops than contracts held; touching an order that isn't Jarvis's.
"""

from __future__ import annotations

import itertools
import logging
from datetime import datetime

from core.ibkr_plan import STOPS, exit_orders, protect_decision, shrink_to, trail_switch_due
from core.scheduler import ET
from core.trade_rules import event, exit_dt, up

log = logging.getLogger("core.trades")

LIVE = ("PendingSubmit", "PreSubmitted", "Submitted", "ApiPending")
DONE = ("Filled", "Cancelled", "ApiCancelled", "Inactive")
GONE = DONE + ("gone",)
REJECT_CODES = (201, 203, 135, 163, 200, 10006)  # real rejections; 202 = a cancel confirmed, 110/321/399/404/434 =
# warnings on a live order, 161 = cancel lost a race: none of them means the order is gone and should be re-placed


def name_of(c: dict) -> str:
    strike = c["strike"]
    s = f"{strike:g}"
    return f"QQQ {s} {'Call' if c['right'] == 'C' else 'Put'}"


class IbkrTrader:
    KEY = "ibkr_trade"

    def __init__(self, cfg: dict, store=None):
        self.cfg = cfg
        self.ib = cfg["ibkr"]
        self.store = store
        self.link = {"state": "down", "account_ok": False, "why": "not connected yet"}
        self.trade: dict | None = None
        self.orders: dict[str, dict] = {}       # every order IBKR told us about (his and Jarvis's), by _okey
        self.positions: dict[int, float] = {}   # con_id -> qty held
        self.pos_avg: dict[int, float] = {}     # con_id -> IBKR's average cost (per share)
        self.bids: dict[int, float] = {}        # con_id -> the last bid seen (IBKR or TradingView)
        self.his: dict[int, list] = {}          # con_id -> his BUY fills [(qty, price)] since flat
        self.seen: set[str] = set()             # exec ids already counted
        self._seq = itertools.count(1)
        if store is not None:
            saved = store.load()
            if saved:
                self.trade = saved
                self._seq = itertools.count(1000)  # keys made before the restart stay unique

    # ---------- public ----------

    def active(self) -> bool:
        return self.trade is not None

    def public(self) -> dict:
        t = self.trade
        if not t:
            return {"state": "off", "link": dict(self.link)}
        orders = [{"role": r, "type": e["type"], "price": e.get("price"), "status": e.get("status")}
                  for r, e in t["exits"].items() if e.get("status") not in ("Cancelled", "gone")]
        return {"state": t["phase"], "link": dict(self.link), "symbol": name_of(t["contract"]), "qty": t["held"],
                "avg": t.get("avg"), "orders": orders, "trail_est": self._trail_est()}

    def enter(self, entry: dict, now: float) -> tuple[list[dict], list[dict]]:
        """A confirmed ticket: one BUY at market. entry = {"contract", "qty", "stop_pct" (fraction), "req"}."""
        if self.trade:
            return [], [event("Entry refused", "Sir, an entry is already working.", "warn")]
        if not self._up():
            return [], [event("Entry refused", f"Sir, IBKR isn't connected ({self.link['why']}).", "warn")]
        tag = f"j{int(now)}"
        key = f"{tag}-buy"
        self.trade = {"id": tag, "source": "ticket", "req": entry.get("req"), "contract": dict(entry["contract"]),
                      "phase": "entering", "buy": {"key": key, "order_id": None, "qty": int(entry["qty"]), "sent_at": now,
                                                  "filled": 0.0, "cancelled": False},
                      "stop_pct": float(entry["stop_pct"]), "fills": [], "n": 0, "avg": None, "held": 0.0,
                      "exits": {}, "high": 0.0, "sold": [], "be": False, "trail": None, "time_exit": None}
        self._save()
        return [{"act": "buy", "key": key, "contract": dict(entry["contract"]), "qty": int(entry["qty"])}], []

    def abandon(self, why: str) -> list[dict]:
        """The BUY never reached IBKR (refused before sending: unknown contract, not connected): nothing was bought."""
        t = self.trade
        if not t or t["phase"] != "entering" or not t["buy"] or t["buy"]["order_id"] is not None:
            return []
        self.trade = None
        self._save()
        return [event("Entry refused", f"Sir, IBKR refused the entry: {why}", "warn")]

    def holding(self) -> bool:
        """A QQQ option position or a working QQQ option order at IBKR (any of his or Jarvis's)."""
        return any(q > 0 for q in self.positions.values()) or any(o["status"] in LIVE for o in self.orders.values())

    def on_event(self, ev: dict, now: float) -> tuple[list[dict], list[dict]]:
        k = ev.get("kind")
        if k == "link":
            return self._on_link(ev, now)
        if k == "placed":
            return self._on_placed(ev)
        if k == "order":
            self.orders[self._okey(ev)] = ev
            return self._on_order(ev, now)
        if k == "position":
            cid = ev["contract"]["con_id"]
            prev = self.positions.get(cid, 0.0)
            self.positions[cid] = ev["qty"]
            if ev.get("avg_cost"):
                self.pos_avg[cid] = ev["avg_cost"]
            if ev["qty"] <= 0:
                self.his.pop(cid, None)
            t = self.trade
            if t and t["phase"] == "managing" and t["contract"].get("con_id") == cid and ev["qty"] < t["held"] - 1e-9:
                t["pos_drop"] = {"qty": ev["qty"], "at": now}  # a sale; its execution should follow (C3)
            return self._position_up(ev, prev, now)
        if k == "exec":
            t = self.trade
            if ev["exec_id"] in self.seen or (t and ev["exec_id"] in t.get("execs", [])):
                return [], []  # counted already (also after a restart: the trade keeps its exec ids)
            self.seen.add(ev["exec_id"])
            out = self._on_exec(ev, now)
            if self.trade:
                self.trade.setdefault("execs", []).append(ev["exec_id"])
                self._save()
            return out
        if k == "error":
            return self._on_error(ev, now)
        if k == "quote":
            if ev.get("bid"):
                self.bids[ev["con_id"]] = ev["bid"]
            return self.on_bid(ev["con_id"], ev["bid"], now)
        return [], []

    def on_bid(self, con_id: int, bid: float, now: float) -> tuple[list[dict], list[dict]]:
        """The option's bid (TradingView, or IBKR's own quote): tracks the high and starts the trail when due."""
        t = self.trade
        if not t or t["phase"] != "managing" or t["contract"].get("con_id") != con_id or not bid or bid <= 0:
            return [], []
        t["high"] = max(t["high"], bid)
        sold = {r for r, e in t["exits"].items() if e["status"] == "Filled"}
        eligible = (t["n"] == 2 and "PT1" in sold) or (t["n"] == 3 and "PT2" in sold)
        if t["trail"] is None and eligible and trail_switch_due(t["avg"], t["high"], self.cfg):
            return self._start_trail()
        return [], []

    def _position_up(self, ev: dict, prev: float, now: float):
        """His position in today's QQQ option went up and Jarvis isn't managing it: a buy of his, from TWS or
        TradingView (their fills don't reach Jarvis's API session; positions do). Ask for ALL open orders first, to
        see whether he attached his own stop (then it's his)."""
        c, q = ev["contract"], ev["qty"]
        if not self.ib["auto_protect"] or q <= prev or not 0 < q <= 3 or not self._qqq_today(c, now):
            return [], []
        if self.trade:  # the ticket's own buy, a trade already protected, or another trade under way
            return [], []
        return [{"act": "need_orders", "key": f"need-{c['con_id']}-{next(self._seq)}", "con_id": c["con_id"]}], []

    def protect_position(self, con_id: int, snap: dict, now: float) -> tuple[list[dict], list[dict]]:
        """With IBKR's list of all open orders and positions: protect his position at IBKR's average cost, unless he
        has his own sell order on it, his buy is still filling, or Jarvis already protected it (from his fill)."""
        for o in snap.get("orders", []):
            self.orders[self._okey(o)] = o
        pos = next((p for p in snap.get("positions", []) if p["contract"]["con_id"] == con_id), None)
        if self.trade or not pos or pos["qty"] <= 0:
            return [], []
        self.positions[con_id], self.pos_avg[con_id] = pos["qty"], pos["avg_cost"]
        live = [o for o in snap.get("orders", []) if o["con_id"] == con_id and o["status"] in LIVE]
        remaining = sum(o["remaining"] for o in live if o["action"] == "BUY" and o.get("ref") != "jarvis")
        sells = [{"ref": o.get("ref") or "", "type": o["type"], "qty": o["remaining"]} for o in live if o["action"] == "SELL"]
        avg = round(pos["avg_cost"] + 1e-9, 2)
        verdict, info = protect_decision(pos["qty"], remaining, sells, [(pos["qty"], avg)])
        log.info("ibkr: his position %s x%g -> %s %s", name_of(pos["contract"]), pos["qty"], verdict, info)
        if verdict != "protect":
            return [], []
        self.trade = self._new_manual(pos["contract"], now, [(pos["qty"], avg)], [])
        self.his.pop(con_id, None)
        return self._protect(now, avg=info["avg"], n=info["n"])

    def _new_manual(self, c: dict, now: float, fills: list, execs: list) -> dict:
        return {"id": f"m{int(now)}", "source": "manual", "req": None, "contract": dict(c), "phase": "entering",
                "buy": None, "stop_pct": self.cfg["entry_stop_pct"], "fills": list(fills), "n": 0, "avg": None,
                "held": 0.0, "exits": {}, "high": 0.0, "sold": [], "be": False, "trail": None, "time_exit": None,
                "execs": list(execs)}

    def tick(self, now: float) -> tuple[list[dict], list[dict]]:
        t = self.trade
        if t and self._stale(now):
            return [], []
        if t and t["phase"] == "managing":
            a0, e0 = self._position_drop(now)
            if not self.trade:
                return a0, e0
            a, e = self._his_cancels(now)
            a2, e2 = self._time_exit(now)
            return a0 + a + a2, e0 + e + e2
        if not t or t["phase"] != "entering" or not self._up():
            return [], []
        b = t["buy"]
        if b["cancelled"] or now - b["sent_at"] < self.ib["entry_fill_s"] or b["filled"] >= b["qty"]:
            return [], []
        acts, evs = [], []
        if b["order_id"] is None:  # never acknowledged: never re-sent either; keep watching for its fills
            b["sent_at"] = now
            return [], [event("Entry unclear", "Sir, IBKR hasn't answered the entry; I'm watching for its fills.", "warn")]
        b["cancelled"] = True
        if self._live(b["order_id"]):
            acts.append(self._cancel(b["order_id"], "buy-cancel"))
        if b["filled"] > 0:
            a, e = self._protect(now)
            acts += a
            evs += e
        else:  # the trade stays until IBKR confirms the cancel: a fill racing it still gets its exits
            evs.append(event("Entry not filled", "Sir, the entry hasn't filled in 5 seconds; cancelling it.", "warn"))
        self._save()
        return acts, evs

    def _stale(self, now: float) -> bool:
        """A trade saved on an earlier day (its contract has expired): drop it (I6)."""
        t = self.trade
        if t and t["contract"].get("expiry") and t["contract"]["expiry"] < datetime.fromtimestamp(now, ET).strftime("%Y%m%d"):
            log.warning("ibkr: dropping a trade from an earlier day: %s", t["contract"])
            self.trade = None
            self._save()
            return True
        return False

    def _position_drop(self, now: float):
        """IBKR says he holds fewer than Jarvis counted and no execution explained it within 1.5 s (a sale made
        where this session doesn't get its executions): treat it as his sale (C3)."""
        t = self.trade
        d = t.get("pos_drop")
        if not d or now - d["at"] < 1.5:
            return [], []
        t.pop("pos_drop", None)
        if d["qty"] >= t["held"] - 1e-9:
            return [], []
        return self._sold({"qty": t["held"] - d["qty"], "price": None, "ref": "", "order_id": None}, now)

    def reconcile(self, snap: dict, now: float) -> tuple[list[dict], list[dict]]:
        """After a (re)connect or a restart: take IBKR's word for orders, positions and today's executions.
        Never buys. Fills missed while away are applied; missing stops are put back (never more than held)."""
        for o in snap.get("orders", []):
            self.orders[self._okey(o)] = o
        self.positions = {p["contract"]["con_id"]: p["qty"] for p in snap.get("positions", [])}  # absent = flat
        acts, evs = [], []
        if self._stale(now):
            return [], []
        t = self.trade
        for x in snap.get("execs", []):
            if not t or x["exec_id"] in self.seen:
                self.seen.add(x["exec_id"])
                continue
            if t["phase"] == "entering" and t["buy"] and x["side"] == "BOT" and not self._is_buy(x):
                self.seen.add(x["exec_id"])
                continue
            a, e = self.on_event(x, now)
            acts += a
            evs += e
            t = self.trade
        t = self.trade
        if not t:
            self._save()
            return acts, evs
        open_ids = {o["order_id"] for o in snap.get("orders", []) if o["status"] in LIVE and o.get("ref") == "jarvis"}
        if t["phase"] == "entering":
            b = t["buy"]
            if b and b["order_id"] not in open_ids:
                if b["filled"] > 0:
                    a, e = self._protect(now)
                    acts += a
                    evs += e
                else:
                    self.trade = None
                    evs.append(event("Entry", "Sir, the entry never filled at IBKR; nothing was bought.", "warn"))
            self._save()
            return acts, evs
        cid = t["contract"].get("con_id")
        t["held"] = float(self.positions.get(cid, 0.0))  # IBKR's word; a flat contract isn't listed at all
        t.pop("pos_drop", None)
        if t["held"] <= 0:
            a, e = self._closed()
            return acts + a, evs + e
        for r, e in t["exits"].items():
            if e["order_id"] is not None and e["status"] not in GONE and e["order_id"] not in open_ids:
                e["status"] = "gone"  # filled (its execution came above) or cancelled while Jarvis was away
        live = [{"role": r, "type": e["type"]} for r, e in t["exits"].items() if e["status"] not in GONE]
        for r in shrink_to(t["held"], live):
            acts.append(self._cancel(t["exits"][r]["order_id"], f"shrink-{r}"))
            t["exits"][r]["status"] = "gone"
        stops = sum(1 for e in t["exits"].values() if e["status"] not in GONE and e["type"] in STOPS)
        for r in ("trail", "runner", "stopA", "stopB"):
            e = t["exits"].get(r)
            if stops >= t["held"] or not e or e["status"] != "gone" or (r == "runner" and t.get("trail") == "on"):
                continue
            o = {"act": "place", "role": r, "type": e["type"], "qty": 1, "price": e["price"],
                 "trail_pct": e.get("trail_pct"), "trail_stop": e.get("trail_stop"), "oca": e["oca"]}
            acts.append(self._exit_action(o))
            stops += 1
        if acts:
            evs.append(event("Reconciled", "Sir, I've put back the stops that were missing after the reconnect.", "warn"))
        self._save()
        return acts, evs

    # ---------- events ----------

    def _on_link(self, ev: dict, now: float):
        was = self._up()
        self.link = {"state": ev["state"], "account_ok": ev.get("account_ok", False), "why": ev.get("why", "")}
        if self.trade and was and not self._up():
            return [], [event("IBKR disconnected", "Sir, IBKR disconnected. Your exits are still working at IBKR.", "warn")]
        if self.trade and not was and self._up():
            return [], [event("IBKR back", "IBKR is back, sir.", speak=False)]
        return [], []

    def _on_placed(self, ev: dict):
        t = self.trade
        if not t:
            return [], []
        if t["buy"] and ev["key"] == t["buy"]["key"]:
            t["buy"]["order_id"] = ev["order_id"]
            if ev.get("con_id"):
                t["contract"]["con_id"] = ev["con_id"]
        acts = []
        for e in t["exits"].values():
            if e["key"] == ev["key"]:
                e["order_id"] = ev["order_id"]
                if t.get("time_exit") and e["type"] != "MKT" and e["status"] not in GONE:
                    acts.append(self._cancel(ev["order_id"], "tx-late"))
        self._save()
        return acts, []

    def _on_order(self, ev: dict, now: float):
        t = self.trade
        if not t:
            return [], []
        if ev.get("ref") != "jarvis":
            return [], []  # his order (another session may reuse Jarvis's order ids)
        b = t["buy"]
        if b and ev["order_id"] == b["order_id"]:
            b["filled"] = max(b["filled"], ev["filled"])
            if ev["status"] in DONE and ev["status"] != "Filled" and t["phase"] == "entering":
                if b["filled"] <= 0:
                    self.trade = None
                    self._save()
                    return [], [event("Entry not filled", "Sir, the entry didn't fill; IBKR has cancelled it. Nothing "
                                      "was bought.", "warn")]
                return self._protect(now)
            return [], []
        role = self._role(ev["order_id"])
        if not role:
            return [], []
        e = t["exits"][role]
        e["status"] = ev["status"]
        acts, evs = [], []
        price = ev.get("price")
        if (ev["status"] in LIVE and price and e["price"] and not e.get("his") and e["type"] in ("STP", "LMT")
                and all(abs(price - x) > 0.004 for x in [e["price"]] + e.get("mine", []) + e.get("was", []))):
            e["his"] = True  # he moved it: his from now on
            evs.append(event("Your change", f"You moved the {role} to {price:.2f}, sir; I'll leave that order to you."))
        if ev["status"] in DONE and ev["status"] != "Filled" and ev["order_id"] not in t.get("cancelling", []) \
                and e["type"] in STOPS:
            t.setdefault("his_cancel", {})[role] = now
        if ev["status"] in DONE and ev["status"] != "Filled":
            if role == "runner" and t["trail"] == "switching":
                if t.get("time_exit"):
                    t["trail"] = None  # closing anyway: no trail (I1)
                else:
                    a, e = self._place_trail()
                    acts += a
                    evs += e
            a, e = self._time_exit(now)
            acts += a
            evs += e
        self._save()
        return acts, evs

    def _on_exec(self, ev: dict, now: float):
        c, t = ev["contract"], self.trade
        if ev["side"] == "BOT":
            if t and t["buy"] and self._is_buy(ev):
                return self._ticket_fill(ev, now)
            return self._his_buy(ev, now)
        if t and t["phase"] in ("managing", "entering") and ev["contract"]["con_id"] == t["contract"].get("con_id"):
            return self._sold(ev, now)
        return [], []

    def _sold(self, ev: dict, now: float):
        t = self.trade
        qty, price = ev["qty"], ev["price"]
        t["held"] = max(0.0, t["held"] - qty)
        t["sold"].append((qty, price))
        role = self._role(ev["order_id"]) if ev["ref"] == "jarvis" else None
        if role:
            t["exits"][role]["status"] = "Filled"
        if t["held"] <= 0:
            return self._closed()
        acts, evs = [], []
        if role is None:  # his own sale (not a Jarvis exit), or one seen only as a smaller position
            live = [{"role": r, "type": e["type"]} for r, e in t["exits"].items() if e["status"] not in GONE
                    and e["order_id"] is not None]
            drop = shrink_to(t["held"], live)
            for r in drop:
                acts.append(self._cancel(t["exits"][r]["order_id"], f"shrink-{r}"))
                t["exits"][r]["status"] = "gone"
            if drop:
                evs.append(event("Exits trimmed", f"You sold {qty:g}, sir; I've cancelled {' and '.join(drop)} so the "
                                 f"stops match your {t['held']:g}."))
            self._save()
            return acts, evs
        if role == "PT1":
            be = up(t["avg"] + self.cfg["be_offset"], self.cfg["tick"])
            for r in ("stopB", "runner"):
                acts += self._raise(r, be)
            t["be"] = True
            # say what the stops are now (a stop already above break-even stays where it is)
            left = sorted({e["price"] for r, e in t["exits"].items() if r in ("stopB", "runner") and e["status"] not in GONE
                           and e["price"]})
            where = ", ".join(f"{x:.2f}" for x in left) or f"{be:.2f}"
            verb = "to" if not left or left == [be] else "at"
            evs.append(event("PT1", f"PT1 sold 1 at {price:.2f}; stops {verb} {where}."))
        elif role == "PT2":
            t["high"] = max(t["high"], price)
            if self.ib["trail_initial_ok"]:
                a, _ = self._start_trail()
                acts += a
                evs.append(event("PT2", f"PT2 sold 1 at {price:.2f}; handing the runner to an IBKR trail."))
            else:
                lock = up(t["avg"] * (1 + self.cfg["lock"]), self.cfg["tick"])
                acts += self._raise("runner", lock)
                evs.append(event("PT2", f"PT2 sold 1 at {price:.2f}; runner's stop to {lock:.2f}."))
        self._save()
        return acts, evs

    def _closed(self):
        t = self.trade
        known = [(q, p) for q, p in t["sold"] if p is not None]
        pnl = sum((p - t["avg"]) * q for q, p in known) * 100 if t["avg"] else 0.0
        q = sum(q for q, _ in t["sold"])
        sign = "+" if pnl >= 0 else "-"
        text = f"Closed: {q:g} {name_of(t['contract'])}, {sign}${abs(pnl):.0f}."
        if len(known) < len(t["sold"]):
            text = f"Closed: {q:g} {name_of(t['contract'])} (part sold where I couldn't see the price; check IBKR)."
        live = [e for e in t["exits"].values() if e["status"] not in GONE and e["order_id"] is not None]
        acts = [self._cancel(e["order_id"], "left") for e in live]
        self.trade = None
        self._save()
        return acts, [event("Closed", text)]

    def _cancel(self, order_id: int, why: str) -> dict:
        t = self.trade
        t.setdefault("cancelling", []).append(order_id)
        return {"act": "cancel", "key": f"{t['id']}-{why}-{next(self._seq)}", "order_id": order_id}

    def _raise(self, role: str, price: float) -> list[dict]:
        """Move a live Jarvis stop up to price (never down)."""
        e = self._x(role)
        if not e or e["type"] != "STP" or e["status"] in GONE or e["order_id"] is None or e.get("his"):
            return []
        if price <= (e["price"] or 0) + 1e-9:
            return []
        e["price"] = price
        e.setdefault("mine", []).append(price)
        return [{"act": "modify", "key": f"{self.trade['id']}-{role}-mod-{next(self._seq)}", "order_id": e["order_id"],
                 "price": price}]

    def _start_trail(self):
        """Cancel the runner's stop; the trail is placed once IBKR confirms it's gone (a TRAIL in the same OCA group
        would be cancelled with it, and IBKR won't turn a STP into a TRAIL)."""
        t = self.trade
        e = self._x("runner")
        if not e or e["status"] in GONE or e["order_id"] is None or t["trail"] is not None:
            return [], []
        t["trail"] = "switching"
        return [self._cancel(e["order_id"], "runner-cancel")], []

    def _place_trail(self):
        t = self.trade
        floor = up(t["avg"] * (1 + self.cfg["lock"]), self.cfg["tick"])
        o = {"act": "place", "role": "trail", "type": "TRAIL", "qty": 1, "price": None,
             "trail_pct": round(self.cfg["trail_wide"] * 100, 4),
             "trail_stop": floor if self.ib["trail_initial_ok"] else None, "oca": t["id"] + "D"}
        t["trail"] = "on"
        return [self._exit_action(o)], [event("Trailing", f"Runner trailing at IBKR, 10% under the high (floor {floor:.2f}).")]

    def _his_cancels(self, now: float):
        """A Jarvis stop cancelled, not by Jarvis: an OCA partner's fill explains it; otherwise he cancelled it."""
        t = self.trade
        evs = []
        for role, at in list((t.get("his_cancel") or {}).items()):
            if now - at < 2.0:
                continue
            del t["his_cancel"][role]
            oca = t["exits"][role]["oca"]
            if t["time_exit"] or any(e["oca"] == oca and e["status"] == "Filled" for e in t["exits"].values()):
                continue
            evs.append(event("No stop", f"Sir, the {role} was cancelled outside Jarvis; one contract has no stop.", "warn"))
        if evs:
            self._save()
        return [], evs

    def _time_exit(self, now: float):
        """At the time exit: cancel every live exit, then (once they're all gone) sell what's held at market, once."""
        t = self.trade
        x = exit_dt(self.cfg, now)
        if not t or t["phase"] != "managing" or (t["time_exit"] is None and (x is None or now < x.timestamp())):
            return [], []
        live = [e for e in t["exits"].values() if e["status"] not in GONE and e["type"] != "MKT"]  # incl. not yet placed
        if t["time_exit"] is None:
            t["time_exit"] = "cancelling"
            self._save()
            acts = [self._cancel(e["order_id"], "tx") for e in live if e["order_id"] is not None]
            return acts, [event("Time exit", f"Sir, it's {x:%H:%M}: closing your {t['held']:g} {name_of(t['contract'])}.")]
        if t["time_exit"] == "cancelling" and not live and t["held"] > 0:
            t["time_exit"] = "selling"
            o = {"act": "sell_mkt", "role": "exit", "type": "MKT", "qty": int(t["held"]), "price": None, "oca": ""}
            a = self._exit_action(o)
            self._save()
            return [{"act": "sell_mkt", "key": a["key"], "con_id": a["con_id"], "qty": a["qty"]}], []
        return [], []

    def _ticket_fill(self, ev: dict, now: float):
        t = self.trade
        t["contract"] = dict(ev["contract"])
        t["fills"].append((ev["qty"], ev["price"]))
        b = t["buy"]
        b["filled"] = sum(q for q, _ in t["fills"])
        if t["phase"] != "entering":  # filled after its exits went in: cover just the extra contracts
            t["held"] += ev["qty"]
            return self._cover(ev["qty"])
        if b["filled"] < b["qty"]:
            self._save()
            return [], []
        return self._protect(now)

    def _cover(self, n: float):
        """Stops for contracts that joined a managed trade (a late entry fill): never more stops than held."""
        t = self.trade
        stops = sum(1 for e in t["exits"].values() if e["status"] not in GONE and e["type"] in STOPS)
        price = next((e["price"] for r, e in t["exits"].items() if r in ("runner", "stopA") and e["price"]), None)
        price = price or up(t["avg"] * (1 - t["stop_pct"]), self.cfg["tick"])
        acts = []
        k = sum(1 for r in t["exits"] if r.startswith("extra"))
        while stops < t["held"] and len(acts) < n:
            k += 1
            acts.append(self._exit_action({"act": "place", "role": f"extra{k}", "type": "STP", "qty": 1, "price": price,
                                           "trail_pct": None, "trail_stop": None, "oca": f"{t['id']}E{k}"}))
            stops += 1
        self._save()
        return acts, [event("Late fill", f"Sir, {n:g} more filled late; I've put a stop at {price:.2f} on it.", "warn")]

    def _his_buy(self, ev: dict, now: float):
        c = ev["contract"]
        cid = c["con_id"]
        if self.trade and self.trade["contract"].get("con_id") == cid:
            self.trade["held"] += ev["qty"]  # his: counted, so a later sale of his shrinks the right amount (I7)
            self._save()
            return [], [event("Your buy", "Sir, you bought more of the contract I'm managing; I've left its exits as they "
                              "are, so the extra has no stop from me.", "warn")]
        if not self.ib["auto_protect"] or not self._qqq_today(c, now):
            return [], []
        if self.trade:
            return [], [event("Not protected", f"Sir, I'm already managing a trade, so I haven't added exits to your "
                              f"{name_of(c)}.", "warn")]
        mine = self.his.setdefault(cid, [])
        mine.append((ev["qty"], ev["price"], ev.get("perm_id") or ev["order_id"], ev["exec_id"]))
        fills = [(q, p) for q, p, _, _ in mine]
        held = self.positions.get(cid) or sum(q for q, _ in fills)  # IBKR's position when known
        # what his BUY orders still have to fill, counted from their executions (the order's own status can lag
        # them by a few ms); an order IBKR never showed us counts as done
        remaining = sum(max(0.0, o["qty"] - sum(q for q, _, i, _ in mine if i == (o.get("perm_id") or o["order_id"])))
                        for o in self.orders.values() if o["con_id"] == cid and o["action"] == "BUY"
                        and o["ref"] != "jarvis" and o["status"] in LIVE)
        sells = [{"ref": o["ref"], "type": o["type"], "qty": o["remaining"]} for o in self.orders.values()
                 if o["con_id"] == cid and o["action"] == "SELL" and o["status"] in LIVE]
        verdict, info = protect_decision(held, remaining, sells, fills)
        log.info("ibkr: his buy %s x%g -> %s %s", name_of(c), held, verdict, info)
        if verdict == "leave" and held > 3:
            return [], [event("Not protected", f"Sir, {held:g} contracts is more than I manage; your {name_of(c)} is "
                              "yours to protect.", "warn")]
        if verdict != "protect":
            return [], []
        avg, note = info["avg"], []
        ibkr_avg = self.pos_avg.get(cid)
        if ibkr_avg and abs(avg - ibkr_avg) > 0.05 * ibkr_avg:  # 2 Dec 15:38: a closed position's fill got counted
            note = [event("Entry price", f"Sir, the fills I counted average {avg:.2f} but IBKR says {ibkr_avg:.2f}; "
                          "I'm using IBKR's.", "warn")]
            avg = round(ibkr_avg + 1e-9, 2)
        self.trade = self._new_manual(c, now, fills, [x for _, _, _, x in mine])
        self.his.pop(cid, None)
        acts, evs = self._protect(now, avg=avg, n=info["n"])
        return acts, note + evs

    def _protect(self, now: float, avg: float | None = None, n: int | None = None):
        """Place the exits for what was bought."""
        t = self.trade
        q = sum(x for x, _ in t["fills"])
        n = int(n if n is not None else q)
        avg = avg if avg is not None else round(sum(x * p for x, p in t["fills"]) / q + 1e-9, 2)
        orders = exit_orders(n, avg, t["stop_pct"], self.cfg, t["id"])
        bid = self.bids.get(t["contract"].get("con_id"))
        stop0 = next(o["price"] for o in orders if o["role"] == "runner")
        if bid and stop0 >= bid:  # a sell stop at or above the bid sells at once (2 Dec 15:38): something is off
            self.trade = None
            self._save()
            return [], [event("Not protected", f"Sir, the stop I'd place ({stop0:.2f}) is above the market (bid "
                              f"{bid:.2f}), so something's off with the entry price ({avg:.2f}). I haven't protected your "
                              f"{n} {name_of(t['contract'])}; please check it.", "warn")]
        t.update(n=n, avg=avg, held=float(n), phase="managing")
        acts = []
        for o in orders:
            acts.append(self._exit_action(o))
        stop = next(o["price"] for o in acts if o["role"] == "runner")
        pts = [f"PT{i} {o['price']:.2f}" for i, o in ((1, self._x("PT1")), (2, self._x("PT2"))) if o]
        lead = (f"You're in, sir: {n} at {avg:.2f}." if t["source"] == "ticket"
                else f"Sir, I've protected your {n} at {avg:.2f}:")
        text = f"{lead} Stop {stop:.2f}" + (", " + ", ".join(pts) if pts else "") + "."
        self._save()
        return acts, [event("Entered" if t["source"] == "ticket" else "Protected", text)]

    def _exit_action(self, o: dict, retries: int = 0) -> dict:
        t = self.trade
        key = f"{t['id']}-{o['role']}-{next(self._seq)}"
        t["exits"][o["role"]] = {"key": key, "order_id": None, "type": o["type"], "price": o["price"], "oca": o["oca"],
                                 "status": "PendingSubmit", "retries": retries, "mine": [o["price"]] if o["price"] else [],
                                 "trail_pct": o.get("trail_pct"), "trail_stop": o.get("trail_stop")}
        return {**o, "key": key, "con_id": t["contract"]["con_id"]}

    def _on_error(self, ev: dict, now: float):
        t = self.trade
        if not t:
            return [], []
        text = (ev.get("text") or "").lower()
        if ev.get("code") in (104, 10148) or "already filled" in text:
            return [], []  # it filled first: the execution will say so
        if ev["order_id"] in t.get("cancelling", []):
            return [], []  # Jarvis cancelled it: whatever IBKR says about it now is the cancel
        if t["buy"] and ev["order_id"] == t["buy"]["order_id"] and ev.get("code") in REJECT_CODES:
            if t["buy"]["filled"] <= 0:
                self.trade = None
                self._save()
                return [], [event("Entry refused", f"Sir, IBKR refused the entry: {ev.get('text')}", "warn")]
            return [], []
        role = self._role(ev["order_id"])
        if not role or ev.get("code") not in REJECT_CODES:
            return [], []
        e = t["exits"][role]
        e["status"] = "gone"
        (t.get("his_cancel") or {}).pop(role, None)  # IBKR refused it: not his cancel
        if e["retries"] < 1:
            o = {"act": "place", "role": role, "type": e["type"], "qty": 1, "price": e["price"],
                 "trail_pct": e.get("trail_pct"), "trail_stop": e.get("trail_stop"), "oca": e["oca"]}
            return [self._exit_action(o, retries=e["retries"] + 1)], []
        self._save()
        stopless = role in ("stopA", "stopB", "runner", "trail")
        what = "has no stop" if stopless else f"has no {role}"
        return [], [event("Exit refused", f"Sir, IBKR refused the {role} twice ({ev.get('text')}); one contract {what}.",
                          "warn")]

    # ---------- helpers ----------

    def _up(self) -> bool:
        return self.link["state"] == "up" and self.link["account_ok"]

    @staticmethod
    def _okey(o: dict) -> str:
        """IBKR's permanent id, else (client, order id): his orders from other sessions all come as order id 0."""
        return str(o.get("perm_id") or f"{o.get('client_id')}-{o['order_id']}")

    def _live(self, order_id: int) -> bool:
        o = next((x for x in self.orders.values() if x["order_id"] == order_id and x.get("ref") == "jarvis"), None)
        return o is None or o["status"] not in DONE

    def _is_buy(self, ev: dict) -> bool:
        """Is this execution the ticket's BUY? By its order id, or before IBKR's ack, by "jarvis" + the contract."""
        b, c = self.trade["buy"], self.trade["contract"]
        if b["order_id"] is not None:
            return ev["order_id"] == b["order_id"] and ev.get("ref") == "jarvis"
        x = ev["contract"]
        return ev.get("ref") == "jarvis" and (x["expiry"], x["right"], float(x["strike"])) == \
            (c["expiry"], c["right"], float(c["strike"]))

    def _role(self, order_id) -> str | None:
        t = self.trade
        for r, e in (t["exits"].items() if t else ()):
            if e["order_id"] == order_id:
                return r
        return None

    def _x(self, role: str) -> dict | None:
        return self.trade["exits"].get(role) if self.trade else None

    @staticmethod
    def _qqq_today(c: dict, now: float) -> bool:
        """Today's expiry (the link only forwards QQQ option events)."""
        return c.get("expiry") == datetime.fromtimestamp(now, ET).strftime("%Y%m%d")

    def _trail_est(self):
        t = self.trade
        if not t or t.get("trail") != "on" or not t.get("avg"):
            return None
        floor = up(t["avg"] * (1 + self.cfg["lock"]), self.cfg["tick"])
        return round(max(floor, t["high"] * (1 - self.cfg["trail_wide"])), 2)

    def _save(self) -> None:
        if self.store is not None:
            self.store.save(self.trade)
