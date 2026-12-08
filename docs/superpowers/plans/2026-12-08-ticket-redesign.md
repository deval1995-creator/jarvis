# Ticket Redesign Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the entry ticket readable at a glance (price tiles, quick stops, countdown, price bar) and always say why it's off, with the reason worked out by the Core.

**Architecture:** The Core adds `ticket.blocked` to the trade status, computed by the same rule check Confirm runs. The page's arithmetic (stop choices, dollar legs, bar positions, countdown, spread) lives in a new pure file `ticketlogic.js`, tested under Node. `ticket.js` is rebuilt on top of it and keeps every call it makes to the Core unchanged. Both the HUD panel and the small window use it.

**Tech Stack:** Python 3.12 / FastAPI (Core), vanilla JS (no build step), Node `node:test`-style scripts run by `tests/test_trades_js.py`.

**Spec:** `docs/superpowers/specs/2026-12-08-ticket-redesign-design.md`

## Global Constraints

- Buying is unchanged: two clicks, 10 s single-use token, 5% move check, every rule re-checked on Confirm, always 2 contracts, $2.50–$3.30 band, exits priced from the fill. `ticket.js` posts exactly the same bodies to `/api/trade_ticket` and `/api/trade_ticket/confirm` as today.
- The reason shown is only ever the Core's `ticket.blocked`; the page never composes a reason of its own.
- Theme: green #3ddc97 (CALL), red #ff6b6b (PUT), amber #ffb547, accent #5cc8ff.
- Stop choices: 10 · 15 · 20, plus the config default if it isn't one of them; the default is selected.
- Dollar legs: stop = −risk (the Core's figure, both contracts); A = (pt1 − ask) × 100; B = (pt2 − ask) × 100 (one contract each).
- Both views: HUD Ticket panel (`hud.css`) and the `/ticket` window (`ticket.html`, 340 × 380; may grow).
- Tiles keep a fixed size when prices change (no moving click targets).
- Public repo: no personal details. Work in a worktree on branch `ticket-redesign`, never on master.
- Restarting the live Core, merging and pushing need Deval's OK; read-only flat check before any restart.
- Python: `/c/Jarvis/.venv/Scripts/python.exe`.

## Review Focus

1. `ticket.blocked` set while a preview card is open (e.g. 09:29:59 → exit time passes): the card closes and the reason shows, as today's busy path does.
2. A side with no contract in the band (`quotes` entry with `ask: null`): its tile shows the Core's text and can't be clicked; the other side still works.
3. A preview whose live re-pricing gets a `warn`: Confirm disabled, bar and dollars follow the new prices, countdown keeps running.
4. The config default stop isn't 10/15/20 (e.g. 12): four choices, 12 selected, and the POST sends 12.
5. Old Core (no `blocked` field) during the rollout: the ticket behaves as today (enabled by `flat`/IBKR), no crash.

---

### Task 1: The Core works out why the ticket is off

**Files:**
- Modify: `core/trade_entry.py` (add `TicketDesk.blocked`)
- Modify: `core/trades.py` (`status(self, now=None)` adds `ticket.blocked`)
- Test: `tests/test_trade_entry.py`

**Interfaces:**
- Produces: `TicketDesk.blocked(snap, now, pending=None, ibkr=None) -> str | None` (returns `_refusal(...)`); `TradeWatcher.status(now: float | None = None)` with `status()["ticket"]["blocked"]: str | None`, using `pending=self.ibkr.trade`, `ibkr=self.ibkr_view()`, and `now` (default `time.time()`) also for `desk.card`.

- [ ] **Step 1: Write the failing tests** (in `tests/test_trade_entry.py`, reusing `watcher`, `snap`, `FakeLink`, `at`, `NOW`)

```python
def test_status_says_why_the_ticket_is_off():
    w, _ = watcher()
    asyncio.run(w.handle(snap()))
    assert w.status(now=NOW)["ticket"]["blocked"] is None
    assert "isn't open yet" in w.status(now=at(9, 29))["ticket"]["blocked"]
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
```

- [ ] **Step 2: Run them to see them fail**

Run: `/c/Jarvis/.venv/Scripts/python.exe -m pytest tests/test_trade_entry.py -q -k "blocked or why_the_ticket"`
Expected: FAIL (`status() got an unexpected keyword argument 'now'`, `TicketDesk has no attribute 'blocked'`)

- [ ] **Step 3: Implement** `TicketDesk.blocked` and `status(now=None)` as in Interfaces. If the snap is `None`, `preview` must still return the same text as `blocked` (check `_refusal` handles `None`; it does via `if not snap`).

- [ ] **Step 4: Run the file and the suite**

Run: `/c/Jarvis/.venv/Scripts/python.exe -m pytest -q`
Expected: all pass (349 + 3)

- [ ] **Step 5: Commit** `git commit -m "Ticket: the Core says why the ticket is off (ticket.blocked, same check as Confirm)"`

### Task 2: The ticket's arithmetic as pure functions

**Files:**
- Create: `core/static/ticketlogic.js` (sets `globalThis.JarvisTicketLogic`)
- Create: `tests/js/ticketlogic.test.mjs` (loads the file with `vm.runInNewContext`, like `hudlogic.test.mjs`; prints `ticketlogic: N tests passed`)
- Modify: `core/api.py` SCRIPTS (+ `ticketlogic.js`), `core/static/index.html` and `core/static/ticket.html` (script tag before `ticket.js`), `tests/test_hud_api.py` (served and loaded on `/` and `/ticket`)

**Interfaces:**
- Produces `JarvisTicketLogic`:
  - `stopChoices(defaultPct) -> number[]` — `[10, 15, 20]` plus `defaultPct` if a number not in it, sorted ascending.
  - `legs(t) -> {stop:{px, usd}, entry:{px}, a:{px, usd}, b:{px, usd}}` from a preview/card `{ask, stop, pt1, pt2, risk}`; usd per Global Constraints, rounded to whole dollars; any missing price → that leg's `px`/`usd` null.
  - `barPos(t) -> {stop, entry, a, b}` fractions 0..1 along stop→B (stop 0, B 1); null if the prices are missing or B ≤ stop.
  - `countdown(startMs, nowMs, ttlMs = 10000) -> {left, frac}` — whole seconds left (ceil, ≥ 0) and fraction left 0..1.
  - `spread(q) -> number | null` — `ask − bid` rounded to 2 dp; null if either is missing.

- [ ] **Step 1: Write the failing tests**

```js
test('stop choices', () => {
  assert.deepEqual(plain(T.stopChoices(15)), [10, 15, 20]);
  assert.deepEqual(plain(T.stopChoices(12)), [10, 12, 15, 20]);
  assert.deepEqual(plain(T.stopChoices(null)), [10, 15, 20]);
});
test('dollar legs from a preview', () => {
  const l = T.legs({ ask: 3.16, stop: 2.69, pt1: 3.80, pt2: 4.43, risk: 94 });
  assert.equal(l.stop.usd, -94); assert.equal(l.a.usd, 64); assert.equal(l.b.usd, 127); assert.equal(l.entry.px, 3.16);
  assert.equal(T.legs({ ask: null, stop: null, pt1: null, pt2: null, risk: null }).a.usd, null);
});
test('bar positions', () => {
  const p = T.barPos({ ask: 3.16, stop: 2.69, pt1: 3.80, pt2: 4.43 });
  assert.equal(p.stop, 0); assert.equal(p.b, 1); assert.ok(p.entry > 0.26 && p.entry < 0.28);
  assert.equal(T.barPos({ ask: 3, stop: 3, pt1: 3, pt2: 3 }), null);
});
test('countdown', () => {
  assert.deepEqual(plain(T.countdown(0, 0)), { left: 10, frac: 1 });
  assert.deepEqual(plain(T.countdown(0, 2500)), { left: 8, frac: 0.75 });
  assert.deepEqual(plain(T.countdown(0, 12000)), { left: 0, frac: 0 });
});
test('spread', () => {
  assert.equal(T.spread({ bid: 3.12, ask: 3.16 }), 0.04);
  assert.equal(T.spread({ bid: null, ask: 3.16 }), null);
});
```

- [ ] **Step 2: Run to see it fail** — `node tests/js/ticketlogic.test.mjs` → Expected: error, file not found.
- [ ] **Step 3: Implement `ticketlogic.js`**, add it to SCRIPTS and both pages; extend `test_panel_scripts_are_served_and_loaded` (or add a test) so `/ticket` and `/` both include `/static/ticketlogic.js`. Watch that test fail before adding the tags.
- [ ] **Step 4: Run** `/c/Jarvis/.venv/Scripts/python.exe -m pytest -q` → Expected: all pass, `test_js[ticketlogic.test.mjs]` included.
- [ ] **Step 5: Commit** `git commit -m "Ticket: stop choices, dollar legs, bar, countdown and spread as tested pure functions"`

### Task 3: The new ticket (tiles, stop choices, countdown, price bar, reason)

**Files:**
- Modify: `core/static/ticket.js` (rebuild `build`, `show`, `track`, `quotes`, `render` on `JarvisTicketLogic`; `ibkr()`/orders view unchanged)
- Modify: `core/static/hud.css` (`.ticket …` styles), `core/static/ticket.html` (window styles; `scripts/open_ticket.py` `SIZE` only if the content doesn't fit)

**Interfaces:**
- Consumes: Task 1 `st.ticket.blocked`; Task 2 `JarvisTicketLogic`.
- `JarvisTicket(api, box)` keeps its signature and return (`render(st, flat)` with `.prices(tk)`), so `market.js` and `ticket.html` need no change beyond the script tag.

Behaviour (each line is checked in Step 2):
- Tiles: one per `quotes` entry (call, put), fixed size; shows side label, `name`, `bid / ask`, `spread`; green/red edge. Click = today's `go(side)`. A quote with `ask == null` shows its `name` text and is disabled.
- Stop row: buttons from `stopChoices(stop_pct_default)`, default `.sel`; click selects; the POST sends the selected value as `stop_pct`.
- Off state: `disabled = busy || !!blocked` where `busy` is today's rule. If `blocked`, the tiles grey out and one line `blocked` replaces the stop row; any open card closes (as `busy` does now). If `blocked` is absent (old Core) behave as today.
- Card: title `CALL · 2 × <name>`; countdown bar + `Ns` from `countdown(cardStart, Date.now())` every 100 ms, stopped on close; price bar from `barPos` with ticks and labels `stop/entry/A/B` and `legs` dollars (`−$94`, `+$64`, `+$127`); `warn` line; Confirm (`CONFIRM CALL`, side colour, large) and Cancel (small). `track()` updates bar, dollars and `warn` from the live card; Confirm disabled while `warn`.
- Managing/entering view: unchanged.

- [ ] **Step 1: Rebuild `ticket.js` and the two style sheets.**
- [ ] **Step 2: Visual check** with a harness page in the plan workspace (`ticket-harness.html`, loaded over `file://`) that loads `core/static/hud.css` (and a copy of `ticket.html`'s styles), `ticketlogic.js` and `ticket.js`, with a stub `api` returning a fixed preview, and calls `render(st, flat)` for: flat with both quotes; put out of band; `blocked: "The market isn't open yet."`; preview open (screenshot at ~3 s); preview with `warn`; default stop 12; no `blocked` field. Screenshot each at the HUD panel width (340 px) and the window size (340 × 380). Fix what looks wrong.
- [ ] **Step 3: Run** `/c/Jarvis/.venv/Scripts/python.exe -m pytest -q` → all pass.
- [ ] **Step 4: Commit** `git commit -m "Ticket: price tiles, quick stop choices, 10 s countdown, price bar with dollars, and the Core's reason when it's off"`
