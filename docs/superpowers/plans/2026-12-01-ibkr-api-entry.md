# IBKR API Entry Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ticket entries and Deval's own unprotected QQQ option buys get per-contract linked exits placed through the IBKR API (IB Gateway), managed by Jarvis (break-even, IBKR trail switch, 15:30 exit).

**Architecture:** `core/ibkr.py` (IbkrLink) owns the ib_async connection and turns IBKR's pushes into plain event dicts and plain action dicts into orders. `core/ibkr_trade.py` (IbkrTrader) is a pure state machine: events in, `(actions, announcements)` out, like the existing RuleBook/SplitRules. `core/trades.py` (TradeWatcher) wires them: link events -> trader -> link actions + announcements; TradingView keeps feeding the HUD and option bids.

**Tech Stack:** Python 3.12 (`.venv`), asyncio, `ib_async==2.1.0`, FastAPI Core, pytest; vanilla JS for the Ticket window.

**Spec:** `docs/superpowers/specs/2026-12-01-ibkr-api-entry-design.md`

## Global Constraints

- Work on branch `ibkr-api-entry` in worktree `C:\Jarvis-ibkr`; merge to master only with Deval's OK.
- Public repo: no account ids, usernames or personal data in code, tests, docs or commits. The account id lives only in `%LOCALAPPDATA%\Jarvis\trade_rules.json`.
- Repo default `"ibkr": {"enabled": false, ...}`. Never leave test settings (`exit_at`, ports, `live: true`) in `trade_rules.json` after a test.
- Paper guard: orders only if the connected account equals `cfg["ibkr"]["account"]` AND (it starts with `DU` OR `cfg["ibkr"]["live"] is True`).
- Jarvis BUYS only on a confirmed ticket (one BUY per confirm, never re-sent). No Claude tool can reach any order path.
- Jarvis's working stops on a contract never exceed the contracts held. Stops only move up; PT limits are never modified.
- One fixed `client_id` (config) for every connection; Jarvis never modifies or cancels an order whose `orderRef` isn't `"jarvis"`.
- Never `await`/sleep inside an ib_async event callback; callbacks only enqueue.
- Prices: `up(x, 0.01)` from `core/trade_rules.py` for stop, PT1, PT2. Stop % from the ticket (default `entry_stop_pct` 0.15), PT1 `pt1` 0.10, PT2 `pt2` 0.20, break-even `avg + be_offset` (0.03), lock `avg * (1 + lock)` (+10%), trail 10% (`trail_wide`).
- Tests: `.venv/Scripts/python.exe -m pytest -q`; Node: `node --test tests/js/*.test.mjs`. All must pass at every commit.
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. His manual SALE of part/all of a protected position: exits must shrink/cancel so stops never exceed holdings, and nothing new is placed (the 1 Dec 15:07 and 15:15 failures).
2. Disconnect or Core restart in the middle of an entry (BUY sent, no answer): must never buy again; reconcile from IBKR executions/orders and protect what filled.
3. A PT fill racing a Jarvis stop modify ("Order is already filled" / "Cannot modify a filled order"): treated as the fill, no error loop.
4. Two buys of his in a row while exits work (IBKR rejects the second, "both sides"): Jarvis explains, doesn't add exits.
5. Time exit while a trail switch is in flight (stop cancelled, trail not yet acknowledged): exactly one market sale for what's held.

---

## Shared shapes (all tasks use these exactly)

Contract dict: `{"con_id": int, "expiry": "YYYYMMDD", "right": "C"|"P", "strike": float}`.

Events (IbkrLink -> IbkrTrader), every dict has `"kind"`:
- `{"kind":"link","state":"up"|"down","account_ok":bool,"why":str}`
- `{"kind":"placed","key":str,"order_id":int}` (emitted right after `placeOrder`)
- `{"kind":"order","order_id":int,"ref":str,"con_id":int,"action":"BUY"|"SELL","type":str,"qty":float,"price":float|None,"status":str,"filled":float,"remaining":float,"oca":str}`
- `{"kind":"exec","exec_id":str,"order_id":int,"ref":str,"contract":Contract,"side":"BOT"|"SLD","qty":float,"price":float}`
- `{"kind":"position","contract":Contract,"qty":float,"avg_cost":float}` (avg_cost per share, i.e. IBKR avgCost / 100)
- `{"kind":"error","order_id":int,"code":int,"text":str}`
- `{"kind":"quote","con_id":int,"bid":float,"ask":float}` (IBKR's own option quote: the fallback when TradingView is down)

Actions (IbkrTrader -> IbkrLink), every dict has `"act"` and `"key"` (unique per order Jarvis sends):
- `{"act":"buy","key":k,"contract":Contract,"qty":int}` (MKT, DAY)
- `{"act":"place","key":k,"con_id":int,"type":"LMT"|"STP"|"TRAIL","qty":1,"price":float|None,"trail_pct":float|None,"trail_stop":float|None,"oca":str}`
- `{"act":"modify","key":k,"order_id":int,"price":float}` (STP aux price)
- `{"act":"cancel","key":k,"order_id":int}`
- `{"act":"sell_mkt","key":k,"con_id":int,"qty":int}`

Announcements: `{"title":str,"text":str,"say":str,"level":"info"|"warn"}` (same as RuleBook events).

---

### Task 1: Config and dependency

**Files:**
- Modify: `pyproject.toml` (add `"ib_async==2.1.0"` to `dependencies`)
- Modify: `core/trade_rules.py` (`DEFAULTS["ibkr"]`, `load_config` deep-merges `"ibkr"`)
- Test: `tests/test_trade_rules.py`

**Interfaces:** Produces `cfg["ibkr"]` with keys `enabled` (False), `host` ("127.0.0.1"), `port` (4001), `client_id` (7), `account` (None), `live` (False), `auto_protect` (True), `entry_fill_s` (5.0), `reconnect_s` (5.0), `trail_initial_ok` (False).

- [ ] Write `test_ibkr_defaults_are_off_and_paper` (asserts the values above) and `test_ibkr_override_merges_not_replaces` (override file `{"ibkr":{"port":7497}}` keeps `enabled False`, `client_id 7`).
- [ ] Run them: FAIL (no `ibkr` key).
- [ ] Implement; `uv`/pip install into `.venv` (`.venv/Scripts/python.exe -m pip install ib_async==2.1.0`).
- [ ] Full suite passes. Commit "IBKR: config block (off, paper) and ib_async 2.1.0".

### Task 2: Exit planning (pure functions)

**Files:**
- Create: `core/ibkr_plan.py`
- Test: `tests/test_ibkr_plan.py`

**Interfaces (Produces):**
- `exit_orders(n: int, avg: float, stop_pct: float, cfg: dict, tag: str) -> list[dict]` -> `place` actions without `key` (caller adds), roles in `"role"`: n=3 -> PT1 (LMT, oca tag+"A"), stopA, PT2 (tag+"B"), stopB, runner (STP, tag+"C"); n=2 -> PT1, stopA, runner; n=1 -> runner only.
- `protect_decision(held: float, his_buy_remaining: float, sells: list[dict], fills: list[tuple[float,float]]) -> tuple[str, str|dict]` ported from the paper prototype (`'protect'|'wait'|'leave'`), sells as `{"ref","type","qty"}`.
- `shrink_to(held: int, exits: list[dict]) -> list[str]` -> roles to cancel so stops <= held: drop group B (PT2+stopB) first, then group A, never the runner.
- `trail_switch_due(avg, bid_high, cfg) -> bool`: `trail_initial_ok` True -> `bid_high >= avg*(1+trail_start)`; False -> `bid_high*(1-trail_wide) >= avg*(1+lock)` (i.e. +22.3%).

- [ ] Tests: `test_exit_orders_3_2_1` (counts, OCA letters, prices for avg 3.23 stop 15%: stop 2.75, PT1 3.56, PT2 3.88), `test_protect_*` (the 10 prototype cases, incl. `test_protect_ignores_a_sale_with_jarvis_exits_working`), `test_shrink_to_drops_pt2_group_first`, `test_shrink_to_flat_cancels_all`, `test_trail_switch_due_both_modes`.
- [ ] Run: FAIL. Implement. Run: PASS. Commit "IBKR: exit planning, auto-protect decision, shrink rule".

### Task 3: IbkrTrader — entry and auto-protect

**Files:**
- Create: `core/ibkr_trade.py`
- Test: `tests/test_ibkr_trade.py` (pure: feed event dicts, assert actions/announcements)

**Interfaces (Produces):**
```python
class IbkrTrader:
    KEY = "ibkr_trade"
    def __init__(self, cfg: dict, store=None): ...
    def active(self) -> bool                     # an entry or a managed trade exists
    def public(self) -> dict                     # {"state","link","symbol","qty","avg","orders":[{role,type,price,status}],"trail_est"}
    def enter(self, entry: dict, now: float) -> tuple[list[dict], list[dict]]   # entry = {"contract","qty","stop_pct","req"}
    def on_event(self, ev: dict, now: float) -> tuple[list[dict], list[dict]]
    def on_bid(self, con_id: int, bid: float, now: float) -> tuple[list[dict], list[dict]]
    def tick(self, now: float) -> tuple[list[dict], list[dict]]
```
Consumes Task 2 functions.

Behaviour to test (one test each):
- `test_enter_sends_one_buy` (one `buy` action; a second `enter` while active returns no actions and an announcement "An entry is already working").
- `test_fills_then_exits_from_exec_avg` (exec 3 @ 2.64 -> 5 `place` actions priced from 2.64; announcement "You're in, sir: 3 at 2.64. Stop 2.25, PT1 2.91, PT2 3.17.").
- `test_partial_fill_timeout_cancels_rest_and_protects_filled` (exec 2, `tick` at +5 s -> `cancel` buy + exits for 2).
- `test_buy_result_unclear_never_rebuys` (link down after buy; `tick`s and link up -> no `buy` action ever).
- `test_auto_protect_his_buy` (exec BOT ref "" 3 @ 0.56, no sells -> exits; `auto_protect False` -> none).
- `test_auto_protect_ignores_sales` (after exits, position events 3->2->1 and SLD execs -> no new `place`).
- `test_auto_protect_waits_for_his_order` (order event BUY remaining 2 + exec 1 -> nothing; exec 2 more -> exits for 3).
- `test_auto_protect_leaves_his_own_stop` and `test_auto_protect_over_3_leaves_it`.
- `test_exit_rejected_retried_once_then_warns` (error event on stopA -> one re-`place`; second error -> warn naming the contract without a stop).

- [ ] Write tests, FAIL, implement, PASS, commit "IBKR trader: entry and auto-protect".

### Task 4: IbkrTrader — management

**Files:** Modify `core/ibkr_trade.py`; Test `tests/test_ibkr_trade.py`

Behaviour (one test each):
- `test_pt1_fill_raises_other_stops_to_break_even` (exec SLD ref jarvis on PT1 -> `modify` stopB and runner to `up(avg+0.03)`; announcement "PT1 sold 1 at …, stops to …").
- `test_pt2_fill_switches_runner_to_trail` (`trail_initial_ok` True: `cancel` runner stop, then on its Cancelled order event a `place` TRAIL 10% with `trail_stop=up(avg*1.10)`, oca tag+"D"; False: no switch until `on_bid` high reaches +22.3%).
- `test_two_contracts_switch_on_bid` (after PT1, `on_bid` rising to the threshold -> same cancel-then-place).
- `test_trail_estimate` (`public()["trail_est"]` = max(lock, high*0.90), labelled estimate).
- `test_stop_out_all_then_flat_announces_result` (3 SLD execs on stops -> no actions; "Closed: 3 at …, −$…").
- `test_time_exit_cancels_then_sells_once` (tick at 15:30 ET -> cancel every live exit; after cancels confirmed, one `sell_mkt` for held; a fill racing the cancel reduces the sale qty).
- `test_already_filled_error_is_a_fill` (error code 104/"already filled" on a modify -> no retry, waits for the exec).
- `test_stops_only_move_up` (a computed lower stop never produces a `modify`).

- [ ] Tests FAIL, implement, PASS, commit "IBKR trader: break-even, trail switch, time exit".

### Task 5: IbkrTrader — his changes, leftovers, persistence, reconcile

**Files:** Modify `core/ibkr_trade.py`; Test `tests/test_ibkr_trade.py`

**Interfaces (Produces):** `reconcile(self, snap: dict, now: float) -> tuple[list[dict], list[dict]]` with `snap = {"orders":[order ev], "positions":[position ev], "execs":[exec ev]}`; the plan saved via `store.save(dict)` after every change and loaded in `__init__`.

Behaviour (one test each):
- `test_his_full_sale_cancels_leftover_exits` (position -> 0 by SLD ref "" -> `cancel` every live Jarvis exit; announcement).
- `test_his_partial_sale_shrinks_exits` (3 held, he sells 1 -> cancel group B (PT2+stopB); stops == held).
- `test_his_change_to_a_jarvis_order_steps_back` (order event with a price Jarvis didn't send -> that order unmanaged, announcement; still never over-covers).
- `test_restart_restores_and_reconciles` (new IbkrTrader with the same store + reconcile snapshot -> same orders known, no duplicate `place`; an exit missing from IBKR is re-placed only if stops < held).
- `test_reconcile_after_lost_buy_protects_what_filled` (saved state "buy sent", snapshot shows exec 3 -> exits, no buy).
- `test_link_down_mid_trade_warns` (link down while managing -> one warn announcement "IBKR disconnected; your exits are still working at IBKR"; link up -> "IBKR back").

- [ ] Tests FAIL, implement, PASS, commit "IBKR trader: his changes, leftovers, restart".

### Task 6: IbkrLink (ib_async adapter)

**Files:**
- Create: `core/ibkr.py`
- Test: `tests/test_ibkr_link.py` with a fake IB object (attributes/events mimicking ib_async: `connectAsync`, `managedAccounts`, `placeOrder`, `cancelOrder`, `qualifyContractsAsync`, `reqAllOpenOrdersAsync`, `reqExecutionsAsync`, `positions`, `openTrades`, events `execDetailsEvent`, `orderStatusEvent`, `openOrderEvent`, `positionEvent`, `errorEvent`, `disconnectedEvent`).

**Interfaces (Produces):**
```python
class IbkrLink:
    def __init__(self, cfg: dict, on_event: Callable[[dict], None], ib_factory=None): ...
    async def run(self) -> None          # connect, guard, subscribe, reconnect every cfg["ibkr"]["reconnect_s"]
    def status(self) -> dict             # {"state":"up"|"down"|"off","account_ok":bool,"why":str}
    async def execute(self, action: dict) -> None
    async def snapshot(self) -> dict     # for reconcile
    def tv_symbol(self, contract: dict) -> str   # "OPRA:QQQ261201C664.0"
    async def watch_quote(self, con_id: int) -> None   # stream IBKR bid/ask as `quote` events
```

Tests (one each):
- `test_disabled_never_connects`.
- `test_guard_refuses_live_account_when_paper` (account "U…" with `live False` -> state up, account_ok False, `execute` raises/refuses and emits error event; no `placeOrder`).
- `test_guard_refuses_other_account`.
- `test_place_builds_oca_order` (LMT/STP/TRAIL fields: `orderRef "jarvis"`, `tif "DAY"`, `transmit True`, `ocaGroup`, `ocaType 1`, `trailingPercent`, `trailStopPrice`; emits `placed` with the id).
- `test_callbacks_only_enqueue` (an exec callback calls `on_event` synchronously with a plain dict and never awaits/sleeps).
- `test_cancel_refuses_orders_not_ours` (orderRef != "jarvis" -> no `cancelOrder`).
- `test_reconnect_emits_link_down_then_up`.

- [ ] Tests FAIL, implement, PASS, commit "IBKR link: connection, guard, orders, events".

### Task 7: Wiring into the Core and the ticket

**Files:**
- Modify: `core/trades.py` (TradeWatcher holds `ibkr_link`, `ibkr`; routes ticket confirm to `ibkr.enter`; executes actions via the link; feeds TradingView bids `on_bid`; runs `tick` every second; RuleBook never steps a contract the IBKR trader manages; `status()` adds `ibkr` = `ibkr.public()` + link status)
- Modify: `core/trade_entry.py` (refusals check the IBKR account via link status/trader: link up and account_ok, no QQQ option position/working order in IBKR; `confirm` returns an entry dict `{"contract","qty","stop_pct","req"}` instead of the `enter` command; contract from the ATM TradingView symbol)
- Modify: `core/api.py` (construct `IbkrLink(cfg)` + `IbkrTrader(cfg, SettingsStore(conn, IbkrTrader.KEY))`, start `link.run()` task when enabled)
- Test: `tests/test_trades.py`, `tests/test_trade_entry.py`, `tests/test_api.py`

Tests: `test_ibkr_quote_used_when_tradingview_is_down`, `test_confirm_sends_one_ibkr_buy`, `test_ticket_refused_when_ibkr_down`, `test_ruleBook_ignores_ibkr_managed_contract`, `test_tradingview_bid_reaches_trader`, `test_status_includes_ibkr`, `test_ibkr_disabled_ticket_says_so`. Update existing ticket tests to the new entry shape.

- [ ] Tests FAIL, implement, PASS (full suite), commit "Ticket and auto-protect go through IBKR".

### Task 8: Ticket window

**Files:** Modify `core/static/ticket.js`, `core/static/ticket.html`; Test `tests/test_trade_entry.py` (page serves; JS has no syntax errors via `node --check`).

Shows: "IBKR: connected / not connected (why)"; the trade's orders (role, price, status) from `status.ibkr.orders`; trail estimate labelled "≈". Busy state when `ibkr.state` is `entering` or `managing`.

- [ ] Implement, check in the browser on the live Core page, commit "Ticket window: IBKR status and orders".

### Task 9: Remove the TradingView entry path; docs

**Files:** Delete `core/split_rules.py`, `tests/test_split_rules.py`, `tests/js/entry.test.mjs` (replace with a test that `enter` is refused); remove `enter` from `tv/trades.mjs` (command returns `{ok:false,error:"entries go through IBKR"}`); README (IB Gateway setup: main username, API port 4001, trusted localhost, Read-Only off; second username for TradingView; `trade_rules.json` `ibkr` block; paper testing on 7497).

- [ ] Full suite + Node pass. Commit "Remove the TradingView split entry; README for IBKR".

### Task 10: Paper end-to-end through Jarvis (market hours, with Deval)

Not code. Local `trade_rules.json`: `"ibkr": {"enabled": true, "port": 7497, "account": "<paper id>"}`. Restart Core (his OK). Checklist, each logged in `core.log`:
1. Trail floor spike first: with a 1-lot paper position, place TRAIL 10% with `trailStopPrice` above the computed trail; confirm it holds and rises only past it. If yes, set `trail_initial_ok: true` in the repo default and the spec.
2. Ticket 2 contracts: fill, exits, PT1 (move it to the bid in TWS), break-even, runner trail switch, stop-out.
3. Ticket 3 contracts: PT1, PT2, trail switch, time exit (`exit_at` set 2 min ahead, then removed).
4. His own buy of 3 in TWS: protected < 1 s; his partial sale shrinks exits; his full sale cancels leftovers.
5. Core restart mid-trade: reconciles, nothing duplicated.
Then restore `trade_rules.json` (no test settings), update memory, and ask Deval about merge, the second username and the first live 2-contract trade.
