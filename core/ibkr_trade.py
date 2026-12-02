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

from core.ibkr_plan import exit_orders, protect_decision
from core.scheduler import ET
from core.trade_rules import event

log = logging.getLogger("core.trades")

LIVE = ("PendingSubmit", "PreSubmitted", "Submitted", "ApiPending")
DONE = ("Filled", "Cancelled", "ApiCancelled", "Inactive")
REJECT_CODES = (201, 202, 203, 110, 135, 161, 163, 200, 321, 399, 404, 434, 10006)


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
        self.orders: dict[int, dict] = {}       # every order IBKR told us about (his and Jarvis's), by id
        self.positions: dict[int, float] = {}   # con_id -> qty held
        self.his: dict[int, list] = {}          # con_id -> his BUY fills [(qty, price)] since flat
        self.seen: set[str] = set()             # exec ids already counted
        self._seq = itertools.count(1)
        if store is not None:
            saved = store.load()
            if saved:
                self.trade = saved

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

    def on_event(self, ev: dict, now: float) -> tuple[list[dict], list[dict]]:
        k = ev.get("kind")
        if k == "link":
            return self._on_link(ev, now)
        if k == "placed":
            return self._on_placed(ev)
        if k == "order":
            self.orders[ev["order_id"]] = ev
            return self._on_order(ev, now)
        if k == "position":
            self.positions[ev["contract"]["con_id"]] = ev["qty"]
            if ev["qty"] <= 0:
                self.his.pop(ev["contract"]["con_id"], None)
            return [], []
        if k == "exec":
            if ev["exec_id"] in self.seen:
                return [], []
            self.seen.add(ev["exec_id"])
            return self._on_exec(ev, now)
        if k == "error":
            return self._on_error(ev, now)
        if k == "quote":
            return self.on_bid(ev["con_id"], ev["bid"], now)
        return [], []

    def on_bid(self, con_id: int, bid: float, now: float) -> tuple[list[dict], list[dict]]:
        return [], []

    def tick(self, now: float) -> tuple[list[dict], list[dict]]:
        t = self.trade
        if not t or t["phase"] != "entering" or not self._up():
            return [], []
        b = t["buy"]
        if b["cancelled"] or now - b["sent_at"] < self.ib["entry_fill_s"] or b["filled"] >= b["qty"]:
            return [], []
        acts, evs = [], []
        b["cancelled"] = True
        if b["order_id"] is not None and self._live(b["order_id"]):
            acts.append({"act": "cancel", "key": f"{t['id']}-buy-cancel", "order_id": b["order_id"]})
        if b["filled"] > 0:
            a, e = self._protect(now)
            acts += a
            evs += e
        else:
            evs.append(event("Entry not filled", "Sir, the entry didn't fill in time; I've cancelled it.", "warn"))
            if b["order_id"] is None:
                evs[-1] = event("Entry unclear", "Sir, IBKR hasn't answered the entry; I'm watching for its fills.", "warn")
                b["cancelled"] = False
                b["sent_at"] = now
            else:
                self.trade = None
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
        for e in t["exits"].values():
            if e["key"] == ev["key"]:
                e["order_id"] = ev["order_id"]
        self._save()
        return [], []

    def _on_order(self, ev: dict, now: float):
        t = self.trade
        if not t:
            return [], []
        if t["buy"] and ev["order_id"] == t["buy"]["order_id"]:
            t["buy"]["filled"] = max(t["buy"]["filled"], ev["filled"])
            return [], []
        role = self._role(ev["order_id"])
        if role:
            t["exits"][role]["status"] = ev["status"]
            self._save()
        return [], []

    def _on_exec(self, ev: dict, now: float):
        c, t = ev["contract"], self.trade
        if ev["side"] == "BOT":
            if t and t["buy"] and ev["order_id"] == t["buy"]["order_id"]:
                return self._ticket_fill(ev, now)
            return self._his_buy(ev, now)
        return [], []

    def _ticket_fill(self, ev: dict, now: float):
        t = self.trade
        t["contract"] = dict(ev["contract"])
        t["fills"].append((ev["qty"], ev["price"]))
        b = t["buy"]
        b["filled"] = sum(q for q, _ in t["fills"])
        if b["filled"] < b["qty"]:
            self._save()
            return [], []
        return self._protect(now)

    def _his_buy(self, ev: dict, now: float):
        c = ev["contract"]
        cid = c["con_id"]
        if self.trade and self.trade["contract"].get("con_id") == cid:
            return [], [event("Your buy", "Sir, you bought more of the contract I'm managing; I've left its exits as they "
                              "are.", "warn")]
        if not self.ib["auto_protect"] or not self._qqq_today(c, now):
            return [], []
        if self.trade:
            return [], [event("Not protected", f"Sir, I'm already managing a trade, so I haven't added exits to your "
                              f"{name_of(c)}.", "warn")]
        mine = self.his.setdefault(cid, [])
        mine.append((ev["qty"], ev["price"], ev["order_id"]))
        fills = [(q, p) for q, p, _ in mine]
        held = max(self.positions.get(cid, 0.0), sum(q for q, _ in fills))
        # what his BUY orders still have to fill, counted from their executions (the order's own status can lag
        # them by a few ms); an order IBKR never showed us counts as done
        remaining = sum(max(0.0, o["qty"] - sum(q for q, _, i in mine if i == o["order_id"]))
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
        tag = f"m{int(now)}"
        self.trade = {"id": tag, "source": "manual", "req": None, "contract": dict(c), "phase": "entering",
                      "buy": None, "stop_pct": self.cfg["entry_stop_pct"], "fills": list(fills), "n": 0, "avg": None,
                      "held": 0.0, "exits": {}, "high": 0.0, "sold": [], "be": False, "trail": None, "time_exit": None}
        self.his.pop(cid, None)
        return self._protect(now, avg=info["avg"], n=info["n"])

    def _protect(self, now: float, avg: float | None = None, n: int | None = None):
        """Place the exits for what was bought."""
        t = self.trade
        q = sum(x for x, _ in t["fills"])
        n = int(n if n is not None else q)
        avg = avg if avg is not None else round(sum(x * p for x, p in t["fills"]) / q + 1e-9, 2)
        t.update(n=n, avg=avg, held=float(n), phase="managing")
        acts = []
        for o in exit_orders(n, avg, t["stop_pct"], self.cfg, t["id"]):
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
                                 "status": "PendingSubmit", "retries": retries,
                                 "trail_pct": o.get("trail_pct"), "trail_stop": o.get("trail_stop")}
        return {**o, "key": key, "con_id": t["contract"]["con_id"]}

    def _on_error(self, ev: dict, now: float):
        t = self.trade
        if not t:
            return [], []
        text = (ev.get("text") or "").lower()
        if ev.get("code") in (104, 10148) or "already filled" in text:
            return [], []  # it filled first: the execution will say so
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

    def _live(self, order_id: int) -> bool:
        o = self.orders.get(order_id)
        return o is None or o["status"] not in DONE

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
        return None

    def _save(self) -> None:
        if self.store is not None:
            self.store.save(self.trade)
