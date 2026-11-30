# Split-Bracket Entry Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One HUD confirm enters 2 or 3 QQQ 0DTE ATM contracts as one-contract bracket orders, so PT1/PT2 rest at IBKR; Jarvis then manages the stops (sync, break-even, lock, trail, 15:30).

**Architecture:** A new `core/trade_entry.py` builds the ticket (ATM symbol, prices, single-use confirm token) and the `enter` command; `tv/trades.mjs` gains `watch` (live quotes for QQQ and the ATM call/put), `enter` (N market buys with brackets) and limit-price `modify`; a new `core/split_rules.py` manages a position made of per-contract brackets. Manual trades keep `core/trade_rules.py` unchanged.

**Tech Stack:** Python 3.12 / FastAPI / pytest; Node ESM evaluated in TradingView Desktop over CDP; HUD in `core/static/index.html`.

**Spec:** `docs/superpowers/specs/2026-11-30-split-bracket-entry-design.md`

## Global Constraints

- Entry only when ALL hold, checked in Python (`trade_entry`) and again in Node (`enter`): HUD confirm within **10 s**, token single-use; QQQ options, today's expiry, **2 or 3** contracts, long only; before the 15:30 exit time (`trade_rules._exit_dt`); no open position on that symbol family and no working entry; broker on the `brokers` allow-list.
- No Claude/MCP tool may place an entry. Only `POST /api/trade_ticket/confirm` (token-protected) does.
- Entry orders: **market**, one contract each, sent together. Brackets from the ask, corrected to the fill afterwards.
- Stop default **15%** (`DEFAULTS["entry_stop_pct"] = 0.15`); targets and trail as today (`pt1 0.10`, `pt2 0.20`, `be_offset 0.03`, `lock 0.10`, `trail_start 0.20`, `trail_wide 0.10`, `min_step 0.05`).
- Roles: 2 contracts → `pt1`, `runner`; 3 → `pt1`, `pt2`, `runner`. Partial fills re-plan: 1 → `runner` with time exit only; 2 → `pt1`, `runner`.
- Paper may allow one test symbol via `trade_rules.json` `"entry_test_symbol"`; Node and Python ignore it unless the broker id contains `paper`.
- Sell orders never exceed the position; a bracket's TP + stop count as one (linked).

## Review Focus

1. **Double click / replayed confirm:** a second confirm with the same token, or after 10 s, places nothing ("ticket expired"). Test in Task 2.
2. **Confirm while already in a QQQ option position or with a working entry:** refused in Python and in Node. Tests in Tasks 1 and 2.
3. **Only some entry orders fill:** re-plan to what filled; TPs re-roled (e.g. 3 ordered, 2 filled → `pt1` + `runner`, the PT2 TP cancelled or repriced). Test in Task 3.
4. **Deval drags a TP line:** that contract's TP keeps his price; Jarvis's post-fill correction must not overwrite a TP he already moved. Test in Task 3.
5. **Jarvis restarts mid-trade:** the split plan is saved and restored like today's plan. Test in Task 3.

---

### Task 1: Watcher commands — `watch`, `enter`, limit `modify`

**Files:**
- Modify: `tv/trades.mjs` (`SNAPSHOT`, `EXEC`)
- Create: `tests/js/entry.test.mjs` (fake broker in `node:vm`, like any JS test here)
- Create: `tests/test_trades_js.py` (runs `node tests/js/*.test.mjs`; skipped without `node`)

**Interfaces:**
- Produces: command `{cmd: "watch", symbols: [str]}` → snapshot gains `quotes: {symbol: {bid, ask, last}}` for those symbols plus `NASDAQ:QQQ`.
- Produces: command `{cmd: "enter", req, symbol, side: 1, legs: [{tp: float|null, stop: float}], test_symbol: str|null}` → result `{ok, ids: [str|null per leg], errors: [str|null per leg]}`; refuses if any position or working buy exists on `symbol`, `legs.length` not 2..3, symbol not `^OPRA:QQQ\d{6}[CP]\d+(\.\d+)?$` (or `test_symbol` on a paper broker), or the broker isn't allowed.
- Produces: `modify` accepts a working **sell limit** whose `parentId` is set (a bracket TP): `{cmd: "modify", id, symbol, qty, price, kind: "limit"}`.

- [ ] **Step 1: Probe on Paper (manual, recorded in the task notes):** with TradingView on Paper, evaluate `placeOrder({symbol, side: 1, qty: 1, type: 2, takeProfit: X, stopLoss: Y, duration: {type: "DAY"}})` on a test symbol; record how the two children appear in `orders()` (`parentId`, `parentType`, types 1/3) and that `modifyOrder` on each child changes its price. If the PreOrder fields differ, use what the probe shows.
- [ ] **Step 2: Write failing tests** in `tests/js/entry.test.mjs`: `enter_places_one_bracket_per_leg` (3 legs → 3 `placeOrder` calls, each qty 1, type 2, with that leg's `takeProfit`/`stopLoss`, runner without `takeProfit`); `enter_refuses_when_in_position`; `enter_refuses_bad_symbol`; `enter_refuses_four_legs`; `test_symbol_only_on_paper`; `modify_moves_a_bracket_tp`; `watch_adds_quotes_to_snapshot`.
- [ ] **Step 3:** `node tests/js/entry.test.mjs` → fails.
- [ ] **Step 4: Implement** in `tv/trades.mjs`: `enter` sends all `placeOrder` calls with `Promise.all`; `watch` stores the symbol set and subscribes via `subscribeRealtime` (as positions are today); limit `modify` only for sell limits with a `parentId`.
- [ ] **Step 5:** JS tests pass; `.venv/Scripts/python -m pytest -q tests/test_trades_js.py` passes.
- [ ] **Step 6: Commit** — "Watcher: watch quotes, enter split brackets, modify bracket TPs".

### Task 2: Ticket and confirm (`core/trade_entry.py`, API)

**Files:**
- Create: `core/trade_entry.py`
- Modify: `core/api.py` (two endpoints), `core/trades.py` (`TradeWatcher.send(cmd)` public; keep `watch` set to the current ATM pair)
- Test: `tests/test_trade_entry.py`

**Interfaces:**
- Consumes: Task 1 commands; `trade_rules.load_config`, `trade_rules.up`, `RuleBook._exit_dt` logic (move to a module function `exit_dt(cfg, now)` in `trade_rules.py` and use it from both).
- Produces: `atm_symbol(side: str, qqq_last: float, day: date) -> str` (`"call"|"put"`, strike = `round(qqq_last)`, e.g. `OPRA:QQQ261130C656.0`).
- Produces: `class TicketDesk(cfg)` with `preview(side, qty, stop_pct, snap, now) -> dict` returning `{token, symbol, name, qty, ask, stop, pt1, pt2|None, risk}` or `{error}`, and `confirm(token, snap, now) -> tuple[dict|None, str|None]` returning the `enter` command or an error.
- Produces: `POST /api/trade_ticket` body `{side, qty, stop_pct}` → preview; `POST /api/trade_ticket/confirm` body `{token}` → `{ok, error}`. Both token-protected like other `/api` routes.

- [ ] **Step 1: Write failing tests**: `test_atm_symbol` (`656.4 → OPRA:QQQ261130C656.0`, `655.5 → 656`); `test_preview_prices` (ask 2.64, 15% → stop `up(2.64*0.85)=2.25` (rounded up, the safe side for a long's stop, as today), PT1 `up(2.64*1.10)=2.91`, PT2 `up(2.64*1.20)=3.17`, risk `(2.64-2.25)*3*100=117.0`); `test_confirm_once_within_10s` (second confirm → `"ticket expired"`; confirm at +11 s → expired); `test_refused_in_position`; `test_refused_after_exit_time`; `test_refused_broker_not_allowed`; `test_qty_must_be_2_or_3`; `test_enter_command_roles` (3 → legs `[{tp: PT1}, {tp: PT2}, {tp: None}]`, all with the stop).
- [ ] **Step 2:** run → fail.
- [ ] **Step 3: Implement** `core/trade_entry.py` and the two endpoints; on confirm, `TradeWatcher` sends the `enter` command and hands `SplitRules.expect(entry)` the ticket (Task 3).
- [ ] **Step 4:** `.venv/Scripts/python -m pytest -q tests/test_trade_entry.py tests/test_api.py` passes.
- [ ] **Step 5: Commit** — "Trade ticket: ATM preview and single-use confirm".

### Task 3: Managing a split position (`core/split_rules.py`)

**Files:**
- Create: `core/split_rules.py`
- Modify: `core/trades.py` (`TradeWatcher.handle` routes snapshots/results to `SplitRules` while it has a plan, else to `RuleBook`; `status()["rules"]` shows whichever is active)
- Test: `tests/test_split_rules.py` (simulated broker with linked brackets: a TP fill cancels its own stop and vice versa)

**Interfaces:**
- Consumes: `trade_rules.DEFAULTS`, `up`, `p2`, `sell_price`, `exit_dt`, `SettingsStore` (key `split_rules_plan`).
- Produces: `class SplitRules(cfg, store)` with `expect(entry: dict)`, `step(snap, now) -> (acts, events)`, `result(res, now) -> (acts, events)`, `public() -> dict` (same shape as `RuleBook.public()` plus `"mode": "split"`).
- Leg record: `{role: "pt1"|"pt2"|"runner", entry_id, stop_id, tp_id, tp_moved_by_him: bool}`.

- [ ] **Step 1: Write failing tests**:
  - `test_fills_correct_prices_to_the_real_average` (asks 2.64, fill avg 2.66 → stops `up(2.66*0.85)=2.27`, PT1 `2.93`, PT2 `3.20`).
  - `test_drag_one_stop_before_pt1_moves_the_others`.
  - `test_pt1_fill_moves_remaining_stops_to_break_even` (avg 2.66 → `2.69` on the rest; event `"PT1 sold, sir. 1 at 2.93. Stop to break-even: 2.69."`).
  - `test_pt2_fill_locks_runner` (`+10%` → `2.93`) and `test_runner_trails_the_bid` (as today: 10% below the highest bid after +20%, never below +10%, steps ≥ 0.05).
  - `test_stop_dragged_after_pt1_is_takeover`.
  - `test_partial_fill_replans` (3 ordered, 2 filled: roles `pt1`, `runner`; the filled contract that had the PT2 TP gets it moved to PT1 or cancelled so exactly one TP remains).
  - `test_tp_dragged_by_him_is_kept` (Review Focus 4).
  - `test_time_exit_cancels_all_then_closes` (no step ever has sells > position).
  - `test_restart_restores_split_plan`.
  - `test_simulator_never_sees_uncovered` (assert the sim's `rejected == []` across a full 3-contract run).
- [ ] **Step 2:** run → fail.
- [ ] **Step 3: Implement** `SplitRules`: after `expect`, adopt legs when the entry orders fill (match `parentId` of stops/TPs to entry ids); send corrections; then each reading: TP fill → advance `k`, move remaining stops (`modify` each); before PT1 keep stops equal (the last one he moved wins); runner trail via `_stop_target` logic shared with `trade_rules` (extract to a function taking `(avg, n0, k, high, cfg)`); 15:30 → cancel every working child, then `close`.
- [ ] **Step 4:** full suite `.venv/Scripts/python -m pytest -q` passes.
- [ ] **Step 5: Commit** — "Split rules: manage per-contract brackets".

### Task 4: HUD ticket

**Files:**
- Modify: `core/static/index.html` (ticket in the Position panel area: CALL / PUT, 2 | 3, stop % input default 15; card with Confirm / Cancel; shows errors)

**Interfaces:**
- Consumes: Task 2 endpoints; `status()["rules"]` from Task 3.

- [ ] **Step 1:** Add the ticket and card (plain DOM, `textContent` only); Confirm posts the token once and disables itself; the card closes after 10 s.
- [ ] **Step 2:** Check in the HUD with TradingView on Paper: CALL opens a card with live prices within ~1 s; Cancel sends nothing; a second Confirm click does nothing.
- [ ] **Step 3: Commit** — "HUD: trade ticket for split-bracket entries".

### Task 5: Paper run, docs, ship

- [ ] **Step 1:** Paper: 2- and 3-contract runs end to end (entry, correction, drag sync, PT1, PT2, trail, 15:30 with `exit_at` set for the test, then removed). Remove any test settings from `trade_rules.json` afterwards.
- [ ] **Step 2:** README (Trade section: the ticket, the rule change and its fences), `jarvis_home/CLAUDE.md` (Jarvis can explain the ticket; it cannot enter trades), memory note.
- [ ] **Step 3:** Commit, push; restart the Core only when flat; tell Deval the live 2-contract test is next.
