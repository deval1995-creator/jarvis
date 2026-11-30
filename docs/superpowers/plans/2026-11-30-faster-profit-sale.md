# Faster Profit Sale Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Take a profit target with one combined command that overlaps the stop change and the sale, instead of waiting ~0.9 s for IBKR to confirm the stop change first.

**Architecture:** The rules engine (`core/trade_rules.py`) sends one `take_profit` action; the watcher (`tv/trades.mjs`) runs it inside TradingView: start `modifyOrder` on the stop, wait `overlap_ms`, place the sale, and if the sale is refused while the stop change is still pending, await the stop change and send the sale once more. The result reports each step separately so the engine's existing recovery paths apply.

**Tech Stack:** Python 3.12 (pytest), Node (ESM) code evaluated inside TradingView Desktop over CDP.

**Spec:** `docs/superpowers/specs/2026-11-30-faster-profit-sale-design.md`

## Global Constraints

- Sell orders never add up to more than the position (IBKR: "THIS ACCOUNT MAY NOT HOLD UNCOVERED OPTIONS POSITIONS"); Node's check counts the stop at its NEW size.
- The remaining contracts always have a stop; stops stay stop-market.
- `pt_overlap_ms` default **150**; `pt_floor` default **None** (market sale). Both overridable in `%LOCALAPPDATA%\Jarvis\trade_rules.json`.
- The sale is retried **once** at most.
- Keep the existing `PTn slippage:` log line; add `PTn timing: stop change X s, sale Y s, retried yes/no`.

## Review Focus

1. Sale accepted but stop change later refused (should be impossible on IBKR, but Paper may allow it): the position is q-1 under a stop for q. Expect the engine to shrink the stop to q-1 (a mandatory resize on the next reading). Test in Task 2.
2. Stop change succeeds, sale refused twice: expect "couldn't sell PT1 … Stop back on all q" and the stop widened back. Test in Task 2.
3. The stop changed by Deval between trigger and command (stop id gone): the command must refuse before sending anything ("stop order not working"). Covered by Node's existing check, exercised in Task 1.
4. `pt_floor` set: the sale is a limit at target − floor, rounded DOWN to the tick (a sell limit rounded up could miss). Test in Task 2.
5. A late result after the 8 s timeout: the engine's `_waiting` recovery already handles it; no new test.

---

### Task 1: `take_profit` command in the watcher

**Files:**
- Modify: `tv/trades.mjs` (the `EXEC` template)
- Create: `tests/js/take_profit.test.mjs` (fake `TradingViewApi` run in `node:vm`)
- Create: `tests/test_trades_js.py` (runs the Node test from pytest; skipped if `node` is missing)

**Interfaces:**
- Produces: command `{cmd: "take_profit", req, symbol, id, stop_qty, stop_price, kind: "market"|"limit", price?, overlap_ms}` → result `{type: "result", req, ok, stop_ok, sale_ok, id, stop_ms, sale_ms, retried, error}` where `id` is the sale's order id and `ok = stop_ok && sale_ok`.

- [ ] **Step 1: Write the failing Node tests** in `tests/js/take_profit.test.mjs`. Extract `EXEC` from `tv/trades.mjs` the way the existing syntax check does, run it in a `vm` context with a fake broker (`positions()`, `orders()`, `modifyOrder()` resolving after a configurable delay, `placeOrder()` that rejects when other working sells + qty > held), and assert:
  - `normal`: `ok && stop_ok && sale_ok && !retried`, stop qty 1 at the new price, one market sell placed.
  - `sale_seen_first` (fake applies the modify only after 300 ms; overlap 150): first sale refused, then `retried === true`, `ok === true`.
  - `stop_refused` (modifyOrder returns false): `stop_ok === false`, `sale_ok === false`, `ok === false`, no sale left working.
  - `stop_gone` (no working order with that id): `ok === false`, `error === "stop order not working"`, nothing placed.
- [ ] **Step 2:** `node tests/js/take_profit.test.mjs` → fails (unknown command).
- [ ] **Step 3: Implement `take_profit` in `EXEC`**: same broker/allow-list/position checks as other commands; check `covered(stop id) + stop_qty + 1 <= held`; start `modifyOrder({...o, qty: stop_qty, stopPrice: stop_price})` without awaiting; sleep `overlap_ms`; `placeOrder` the sale (market, or limit at `price`); on `false` await the modify, and if it succeeded place once more (`retried = true`); always await the modify before returning; time both with `Date.now()`.
- [ ] **Step 4:** Node tests pass; add `tests/test_trades_js.py::test_take_profit_js` running `node tests/js/take_profit.test.mjs` (skip if `shutil.which("node")` is None). `.venv/Scripts/python -m pytest -q tests/test_trades_js.py` → PASS.
- [ ] **Step 5: Commit** `tv/trades.mjs tests/js/take_profit.test.mjs tests/test_trades_js.py` — "Watcher: take_profit command overlaps the stop change and the sale".

### Task 2: Rules engine sends `take_profit`

**Files:**
- Modify: `core/trade_rules.py` (`DEFAULTS`, `_take_profit`, `result`, `_pt_failed`)
- Modify: `tests/test_trade_rules.py` (simulated `Broker.apply` handles `take_profit`; flag `sale_seen_first`)

**Interfaces:**
- Consumes: Task 1's command and result shape.
- Produces: `DEFAULTS["pt_overlap_ms"] = 150`, `DEFAULTS["pt_floor"] = None`.

- [ ] **Step 1: Write the failing tests**:
  - `test_pt_is_one_combined_command`: at PT1 on 2 contracts, `step` returns exactly one action `{cmd: "take_profit", stop_qty: 1, stop_price: 4.03, kind: "market", overlap_ms: 150}`; after running, `b.qty == 1`, stop `(1, 4.03)`, event `"PT1 sold, sir. 1 at 4.40. Stop to break-even: 4.03."`.
  - `test_pt_sale_seen_first_is_retried`: `b.sale_seen_first = True` → same end state, and the result's `retried` is logged (assert via `caplog` that `"PT1 timing:"` and `"retried yes"` appear).
  - `test_pt_sale_refused_twice_widens_the_stop_back`: sim refuses the sale twice → stop `(2, 4.03)`, `b.qty == 2`, text contains `"couldn't sell PT1"` and `"Stop back on all 2"`.
  - `test_pt_stop_change_refused_leaves_the_stop`: sim refuses the modify → stop unchanged `(2, 3.20)`, text contains `"Your stop is unchanged"`.
  - `test_pt_sale_ok_but_stop_refused_is_resized` (Review Focus 1): sim sells but refuses the modify → next readings resize the stop to 1.
  - `test_pt_floor_makes_a_limit_rounded_down`: `pt_floor: 0.05`, target 4.40 → action `kind "limit"`, `price 4.35`; with avg 3.84 (target 4.23) → `4.18`.
- [ ] **Step 2:** `.venv/Scripts/python -m pytest -q tests/test_trade_rules.py` → the new tests fail.
- [ ] **Step 3: Implement**: `_take_profit` with a stop sends one `take_profit` action (no stop: the existing plain market sale stays); `result` for `take_profit`: `stop_ok` → set `stop_id/stop_price`; `sale_ok` → `phase = "sell"`, `sold_id`, `sold_at`, log `PTn timing: …`; `stop_ok and not sale_ok` → the existing "sale failed" branch of `_pt_failed` (widen back); `not stop_ok` → "Your stop is unchanged" branch. Floor price: round DOWN to `tick`.
- [ ] **Step 4:** full suite `.venv/Scripts/python -m pytest -q` → all pass.
- [ ] **Step 5: Commit** `core/trade_rules.py tests/test_trade_rules.py` — "Trade rules: take a profit target with one overlapped command".

### Task 3: Ship

- [ ] **Step 1:** Update `README.md` (safety rules: the stop change and the sale are overlapped; `pt_overlap_ms`, `pt_floor` settings) and the memory note `jarvis-trade-rules.md`.
- [ ] **Step 2:** Commit, push; check `/api/position` shows no position, then restart the Core (kill the :8765 process; the supervisor restarts it) and confirm it's back with `rules.state == "off"`.
