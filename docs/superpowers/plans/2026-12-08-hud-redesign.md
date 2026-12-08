# HUD Redesign Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the three-column HUD with Swarm v2 as a full-page background, frosted-glass panels that switch between a day layout and a market layout, a history drawer and a settings drawer. The old page is kept at `/classic`.

**Architecture:**
- Plain static files served by the Core, with no build step.
- `hudlogic.js` holds every rule that needs no DOM (layout switching, clamping, the morning check, the systems summary, the nearest zones). It's a browser global that Node can also load, so it's tested under Node.
- `panels.js` holds the DOM behaviour of the panels.
- `drawer.js` holds the drawers.
- `hud.js` is the existing page logic (websocket, chat, approvals, memory, routines, position, windows), ported to the new markup.
- Two small read-only endpoints feed the Today and Zones panels.

**Tech stack:**
- FastAPI (`core/api.py`).
- Vanilla JavaScript, with WebGL2 for the swarm.
- pytest, plus Node `.mjs` tests run through `tests/test_trades_js.py`.

**Spec:** `docs/superpowers/specs/2026-12-08-hud-redesign-design.md`

## Global Constraints

- **Public repo.** No account ids, personal names or home location in code, tests, docs or commits. Weather uses `weather.get_weather()`'s home default without naming it.
- **The LLM never places orders.** `ticket.js` and the `/api/trade_ticket*` endpoints are not changed.
- **No framework and no build step.** Every new static file goes in the `SCRIPTS` allowlist in `core/api.py`.
- **Theme "Midnight Arc":**
  - Swarm: `c1 [92,200,255]`, `c2 [30,70,210]`, `hot [225,248,255]`, `think [185,160,255]`.
  - CSS colours: `--good #3ddc97`, `--bad #ff6b6b`, `--warn #ffb547`, `--accent #5cc8ff`, `--bg1 #06182a`, `--bg2 #01060c`, `--text #e4f2ff`, `--dim #6f8fa8`.
- **Fonts:** `"Segoe UI Variable", "Segoe UI", system-ui` for text, and `"Cascadia Mono", Consolas, monospace` for every number.
- **Layout times are ET:** the market layout starts at 09:20 and switches back after 10:45 when flat.
- **WebGL fallback:** if `SwarmV2` reports `failed`, use `orb.js`.
- **Branch:** work on a branch in a worktree, never on master. Restarting the live Core, merging and pushing all need Deval's OK, and before any Core restart, check read-only that he's flat.
- **Visual reference:** the reviewed prototype is `docs/superpowers/specs/hud-redesign/hud-c-prototype.html`. Open it in Chrome; it loads `swarm2.js` from the same folder. That `swarm2.js` is the finished Swarm v2, and Task 3 copies it verbatim to `core/static/swarm.js`.

## Review Focus

1. **Core or websocket drops at 09:25.** Every panel shows a dim reason and never shows stale numbers as live. The ticket must not offer BUY while `/api/position` reports a status other than `ok`. This is `ticket.js`'s existing rule; check it survives the port. Covered by the Task 5 visual check with the Core stopped.
2. **Manual toggle while holding a position.** Deval switches to DAY while in a trade, and the override must hold until the next boundary. Covered by a Task 2 test.
3. **Window resized smaller than the saved panel positions.** Panels are clamped back into view. Covered by Task 2 `clampPos` tests.
4. **No WebGL2 or float buffers.** The orb fallback renders and nothing throws. Covered by a Task 3 step that forces `?face=orb`.
5. **A routine fails or is missed while its panel is hidden.** The panel comes back. Covered by Task 4 (`forwardFor` test in Task 2, wiring in Task 4).

---

### Task 1: Backend: `/api/today`, `/api/zones`, `/classic`, CSS serving

**Files:**
- Modify: `core/api.py` (routes near `index()` ~line 366 and `SCRIPTS` ~line 374).
- Create: `core/static/classic.html`, a byte-for-byte copy of the current `core/static/index.html` (`git cp` is not a command, so use `cp` then `git add`).
- Test: `tests/test_api.py`.

**Interfaces:**
- Produces:
  - `GET /api/today` (token) returns `{"date": "YYYY-MM-DD", "market_day": bool, "market_close": "16:00"|"13:00"|null, "weather": {"now": {...}, "today": {...}} | null, "weather_error": str|null, "events": [red_folder event dicts], "next_event": event dict|null, "news_error": str|null}`.
    - `weather.now` is `forecast()["now"]` and `weather.today` is `forecast()["days"][0]`.
    - `events` is `news.today()["events"]`.
    - `next_event` is the first non-holiday event later than now, from the news week feed. Today's `events` first; if none are left, use `news.week_feed()` for the rest of the week (the first upcoming high-impact USD event).
    - Weather and news each fail independently: their errors go in `*_error`, and the endpoint never returns 500 because of them.
  - `GET /api/zones` (token) returns `tradingview.last_zones()`, or `{}` when there's none.
  - `GET /classic` returns `page("classic.html")`, with the token injected like `/`.
  - `GET /static/hud.css` returns the file with `text/css`. JS files keep `text/javascript`.
  - `SCRIPTS` gains `"swarm.js", "hudlogic.js", "panels.js", "drawer.js", "hud.js", "hud.css"`.

- [ ] **Step 1: Write the failing tests** in `tests/test_api.py`:
  - **Today endpoint:** `test_today_combines_weather_news_and_market_close(client, monkeypatch)`. It patches `core.weather.get_weather` with an async fake returning `{"now": {"temperature": 4, "conditions": "Overcast"}, "days": [{"high": 7, "precip_chance_pct": 80}]}` and `core.news.today` with an async fake returning `{"events": [{"title": "CPI m/m", "hm": "08:30", "at": "2026-12-08T08:30:00-05:00", "holiday": False}]}`. It asserts the 200 response has `weather.now.temperature == 4`, `weather.today.high == 7`, `events[0].title == "CPI m/m"`, and the keys `market_day` and `market_close`.
  - **Weather failure:** `test_today_survives_a_weather_failure` makes `get_weather` raise `RuntimeError("down")`. It asserts 200, `weather is None` and `"down" in weather_error`, with events still present.
  - **Zones endpoint:** `test_zones_returns_last_zones_or_empty`. It patches `core.tradingview.last_zones` to return `None` and asserts `{}`. It then patches it to return `{"price": 647.6, "resistance": [], "support": []}` and asserts it's passed through.
  - **Classic page:** `test_classic_page_carries_token`. `GET /classic` is 200 and contains `TOKEN`.
  - **CSS serving:** `test_hud_css_is_served_as_css`. `GET /static/hud.css` is 200 and its `content-type` starts with `text/css`. Step 3 creates `core/static/hud.css` as an empty file.
- [ ] **Step 2: Run** `pytest tests/test_api.py -k "today or zones or classic or css" -v`. Expected: FAIL (404s).
- [ ] **Step 3: Implement** the routes in `core/api.py`.
  - Call `weather.get_weather()`, `news.today()`, `news.week_feed` and `tradingview.last_zones()` through their modules, so `monkeypatch` reaches them.
  - Use `scheduler.is_market_day` and `scheduler.market_close` with today's ET date.
  - Serve by suffix: `.css` gets `text/css`, anything else `text/javascript`.
  - Create `core/static/classic.html` as a copy and an empty `core/static/hud.css`.
- [ ] **Step 4: Run** `pytest tests/test_api.py -v`. Expected: all PASS.
- [ ] **Step 5: Commit:** `git add core/api.py core/static/classic.html core/static/hud.css tests/test_api.py`, then `git commit -m "HUD redesign: /api/today, /api/zones, /classic (old page kept), CSS served"`.

---

### Task 2: `hudlogic.js`, the pure rules, tested under Node

**Files:**
- Create: `core/static/hudlogic.js`.
- Test: `tests/js/hudlogic.test.mjs`. `tests/test_trades_js.py` picks it up automatically through its glob.

**Interfaces:**
- **Produces:** `globalThis.JarvisLogic`, an object with these functions. Times are `{date: "YYYY-MM-DD", hm: "HH:MM"}` in ET.
  - **`etNow(d: Date) -> {date, hm}`:** uses `Intl.DateTimeFormat("en-CA", {timeZone: "America/New_York", ...})`.
  - **`layoutFor(now, marketDay: bool, holding: bool, override: {layout, date, hm}|null) -> "day"|"market"`:**
    - The override wins if `override.date === now.date` and no boundary in `["09:20", "10:45"]` satisfies `override.hm < b <= now.hm`.
    - Otherwise, if `holding`, the result is `"market"`.
    - Otherwise, if `marketDay && now.hm >= "09:20" && now.hm < "10:45"`, it's `"market"`.
    - Otherwise it's `"day"`.
  - **`clampPos({x, y}, {w, h}, {W, H}) -> {x, y}`:**
    - `x` is clamped to `[0, max(0, W - w)]`.
    - `y` is clamped to `[56, max(56, H - 40)]`, where 56 is the top bar height and 40 keeps the header grabbable.
  - **`isHidden(hidden: {[id]: date}, id, today) -> bool`:** true only when `hidden[id] === today`.
  - **`morningCheck(routines: list, position: object, now) -> [{key, label, mark: "ok"|"bad"|"wait"|"run", detail}]`:** returns exactly four items, in this order.
    1. **`news` and `zones`:** found by routine `name`, `premarket_news` and `premarket_zones`, with the routine's `title` as the label.
       - Running gives `run`.
       - `last.run_date === now.date` with `last.status === "done"` gives `ok`, with `detail` = HH:MM of `last.finished_at`.
       - `failed` or `missed` today gives `bad`, with `detail` = `last.error` or `"missed"`.
       - Not run today and `now.hm < r.at` gives `wait`, with `detail` = `r.at`.
       - Not run today and `now.hm >= r.at` gives `bad`, with `detail` = `"didn't run"`.
    2. **`tws`** ("TWS connected"):
       - `ok`, with `detail` `"connected"`, if `position.ibkr.link.state === "up" && position.ibkr.link.account_ok`.
       - Otherwise `bad`, with `detail` = `position.ibkr.link.why` or `"not connected"`.
    3. **`rules`** ("Trade rules"):
       - `armed` gives `ok` "armed".
       - `offered` gives `wait` "offered: arm it".
       - `off` or missing gives `wait` "arms with a position".
       - Ruling: the rules are only armed while a position is open, so "not armed" when flat is not a failure.
  - **`systemsSummary(status, coreUp: bool, memCount: number, micState: string) -> {ok: bool, problems: [string], rows: [[name, value, cls]]}`:**
    - `rows` matches today's `renderSystems` in `classic.html` (CORE, CLAUDE, GMAIL, CALENDAR, IBKR, MEMORY, VOICE, CONVERSATION), with the same connector keys.
    - `problems` holds the `name: value` of every row whose class is `bad` or `warn`, except CLAUDE WORKING.
    - `ok` is `problems.length === 0`.
  - **`nearestZones(zones) -> {above: zone|null, below: zone|null}`:**
    - `above` is the resistance zone with the smallest `lo`.
    - `below` is the support zone with the largest `hi`.
    - `{}` or a missing input gives two nulls.
  - **`forwardFor(event) -> panelId|null`:**
    - A routine event with status `failed` or `missed` gives `"routines"`.
    - `{type: "position"}` with `status === "ok"` and at least one position gives `"position"`.
    - `{type: "position"}` whose `ibkr.link.state !== "up"` gives `"position"`.
    - `memory_proposal` gives `"inbox"`.
    - Anything else gives `null`.

- [ ] **Step 1: Write the failing tests** in `tests/js/hudlogic.test.mjs`.
  - Load the file with `vm.runInNewContext(readFileSync(new URL('../../core/static/hudlogic.js', import.meta.url), 'utf8'), ctx)` and read `ctx.JarvisLogic`. Use `node:assert/strict`, in the style of `trades.test.mjs`.
  - **`layoutFor`:**
    - Market day at `09:19` gives day, and at `09:20` gives market.
    - Market day, flat, at `10:45` gives day.
    - Market day, holding, at `11:30` gives market.
    - A non-market day at `09:30` gives day.
    - Override `{layout: "day", date: D, hm: "09:22"}` while holding at `09:40` gives day, because it holds.
    - The same override at `10:46`, flat, gives day. The same override at `10:46` while holding gives market, because it expired at 10:45.
    - An override from yesterday is ignored.
  - **`clampPos`:**
    - `({x: 1500, y: 900}, {w: 300, h: 200}, {W: 1280, H: 720})` gives `{x: 980, y: 680}`.
    - `({x: -20, y: 0}, ...)` gives `{x: 0, y: 56}`.
    - A panel wider than the window gives `x: 0`.
  - **`isHidden`:** hidden today gives true, and hidden yesterday gives false.
  - **`morningCheck`:**
    - Both routines `done` today, the link up and rules `off` give marks `["ok", "ok", "ok", "wait"]`.
    - Zones not run at `09:28` (with `at: "09:27"`) gives `bad` "didn't run".
    - News `failed` gives `bad` with the error text.
    - A routine currently `running` gives `run`.
    - Link `state: "down", why: "refused"` gives `bad` "refused".
  - **`systemsSummary`:**
    - All connectors `"connected"`, core up and mic `ptt` give `ok: true`.
    - Gmail `"failed"` gives `ok: false` and `problems` containing `"GMAIL: FAILED"`.
  - **`nearestZones`:** two resistances (lo 650.37 and 652.1) and two supports (hi 646.16 and 644.0) give `above.lo === 650.37` and `below.hi === 646.16`.
  - **`forwardFor`:** cover each mapping listed above, plus `null` for `{type: "delta"}`.
- [ ] **Step 2: Run** `node tests/js/hudlogic.test.mjs`. Expected: it fails because the file doesn't exist (ENOENT).
- [ ] **Step 3: Implement** `core/static/hudlogic.js` as an IIFE that assigns `globalThis.JarvisLogic`. It uses no DOM.
- [ ] **Step 4: Run** `node tests/js/hudlogic.test.mjs` and then `pytest tests/test_trades_js.py -v`. Expected: PASS.
- [ ] **Step 5: Commit:** `git add core/static/hudlogic.js tests/js/hudlogic.test.mjs`, then `git commit -m "HUD redesign: layout/morning-check/systems rules as pure functions, tested under Node"`.

---

### Task 3: The new shell: swarm, top bar, subtitles, input, chat and voice

**Files:**
- Create:
  - `core/static/swarm.js`: copied verbatim from `docs/superpowers/specs/hud-redesign/swarm2.js`. It exposes `window.SwarmV2(canvas, input, theme)` and sets `this.failed`.
  - `core/static/hud.js`.
- Rewrite:
  - `core/static/index.html`: markup plus boot glue only.
  - `core/static/hud.css`.
- Test: `tests/test_api.py`.

**Interfaces:**
- **Consumes:** Task 1's static serving and Task 2's `JarvisLogic`.
- **Produces, as DOM ids that later tasks rely on:**
  - Background and face: `#swarm` (canvas) and `#orb` (fallback canvas, hidden unless the swarm failed).
  - Top bar:
    - `#modeName` and `#statePill` (with `#stateTxt`);
    - `#chips`, which holds the untrusted, core-down and mic chips;
    - `#clock` and `#date`;
    - `#layoutToggle`, a two-button DAY/MARKET toggle;
    - `#btnHistory` and `#btnSettings`.
  - Conversation: `#subYou`, `#subReply`, and `#input` (a textarea inside the pill), plus `#mic` and `#stop`.
  - Containers: `#panels`, an absolutely positioned layer for glass panels; `#modal`, for approval cards, as today; `#drawerHistory` and `#drawerSettings`, which are empty containers for now.
- **`hud.js` exposes `window.Hud`:**
  - `api(path, opts)`;
  - `on(type, fn)`, which subscribes to websocket events (every `/ws` message is dispatched by `ev.type`);
  - `status`, the last `/api/status`;
  - `subtitle(you, reply)`.
- **Ported from `classic.html` with the same behaviour:**
  - the websocket connection and token handshake, and reconnect;
  - chat send, with Enter / Shift+Enter / Esc;
  - Space push-to-talk;
  - streaming `delta`s into `#subReply` and keeping each turn for the history drawer (Task 6) in `Hud.turns`;
  - `voice.js` wiring;
  - the approval modal (`approvalCard`, `showApproval`, `settleCard`, `loadApprovals`);
  - the untrusted chip;
  - `announce`, `new_conversation` and `error` events.
- **Swarm input contract:** `() => ({state, mic, out, spectrum})`, taken from `window.jarvisVoice` (`levels()`, `spectrum()` and `state`) and `Hud.status.busy`, which means thinking. These are the same feeds the prototype used (classic.html ~601-616).

- [ ] **Step 1: Write the failing test:**
  - `test_new_page_has_swarm_and_classic_keeps_old`:
    - `GET /` contains `id="swarm"`, `swarm.js` and `hud.js`;
    - `GET /classic` contains `id="transcript"`;
    - each `/static/{swarm,hudlogic,hud}.js` returns 200.
- [ ] **Step 2: Run** `pytest tests/test_api.py -k new_page -v`. Expected: FAIL.
- [ ] **Step 3: Implement** the shell.
  - Copy the prototype's CSS for the top bar, the glass `.w` panels, the subtitles and the input pill into `hud.css`, with the theme variables from Global Constraints.
  - Add `body.market` (swarm scaled to about 0.55 and shifted up), as in the prototype.
  - The face is chosen by `?face=orb`, or automatically when `swarm.failed`.
  - Keep `classic.html` unchanged.
- [ ] **Step 4: Run** `pytest -q`. Expected: all PASS.
- [ ] **Step 5: Visual check, in a visible Chrome window, not headless.**
  - Open the page on a test Core: `python -m core` on a spare port with a temporary data dir, never the live one.
  - Check: idle, typing a message streams into the subtitles, the THINKING pill turns violet, and `?face=orb` shows the orb.
  - Screenshot each state into the workspace.
- [ ] **Step 6: Commit:** `git commit -m "HUD redesign: new shell, Swarm v2 face (orb fallback), subtitles, input pill; chat, voice and approvals ported"`.

---

### Task 4: Panels framework and the day panels

**Files:**
- Create: `core/static/panels.js`.
- Modify: `core/static/hud.js` and `core/static/hud.css`.

**Interfaces:**
- **Consumes:** `window.Hud` (Task 3) and `JarvisLogic.clampPos`, `isHidden`, `etNow` and `forwardFor` (Task 2).
- **Produces `window.Panels`:**
  - **`Panels.add(id, {title, layout: "day"|"market"|"any", defaultPos: {x, y}, width}) -> bodyElement`:** builds a `.w` glass panel with a header (title plus ✕) inside `#panels`.
  - **`Panels.show(id)` / `Panels.hide(id)`.** Hiding records `localStorage["jarvis.hidden"][id] = today`.
  - **`Panels.forward(id)`:** un-hides the panel and pulses it.
  - **`Panels.setLayout("day"|"market")`:** shows the panels for that layout (or `any`) that aren't hidden today, and toggles `body.market`.
  - **`Panels.list()`:** returns `[{id, title, hidden}]`, for the settings drawer.
  - **`Panels.reset()`:** clears the saved positions and hidden state.
  - **Positions:** `localStorage["jarvis.pos.<layout>.<id>"]` stores `{x, y}`, clamped on load and on `resize`.
  - **No jumping:** a panel never moves programmatically while `:hover` or while it's being dragged.

- **Day panels in `hud.js`:**
  - **Today** (`today`): from `/api/today`, refreshed every 10 min. It shows:
    - the temperature, conditions, high, and precipitation chance;
    - each event `hm title`, with ✓ when past;
    - "Market closes HH:MM", or "Market closed today".
    - If the weather is missing it shows "Weather unavailable"; with no events, "No red-folder events today".
  - **Routines** (`routines`): from `/api/routines`, refreshed on `routine` events.
    - Each routine shows a ✓ / ✗ / ◌ (running) / ○ (not yet) mark, its title and `at`, plus a Run-now button that POSTs `/api/routines/{name}/run`.
    - A "Next run" line shows the earliest `next_run`.
  - **Systems** (`systems`): `JarvisLogic.systemsSummary`.
    - Collapsed, it shows "All systems online" with a green dot, or the list of problems in amber.
    - Clicking expands it to show all the rows, the response gauge and the latency rows, plus turns, tokens, Claude first text and first audio. All of these are ported from `renderNumbers` and `drawGauge`.
  - **Markets** (`markets`):
    - "QQQ" with `/api/zones` `price` and "at HH:MM", from `at`.
    - Ruling: there's no live QQQ quote in the Core today. Showing the 09:27 zones price with its time is honest; a live price is a follow-up.
    - "Next red folder", from `/api/today.next_event`.
- **Bring forward:** every websocket event is passed through `JarvisLogic.forwardFor`, and a non-null result calls `Panels.forward`.

- [ ] **Step 1: Write the failing test.** In `tests/js/hudlogic.test.mjs`, add a `forwardFor` case for a `missed` routine event if it isn't already covered. The DOM code itself is verified visually.
- [ ] **Step 2: Implement** `panels.js` and the four day panels.
- [ ] **Step 3: Run** `pytest -q`. Expected: all PASS.
- [ ] **Step 4: Visual check (real window).**
  - Drag a panel, reload, and check it stays where you put it.
  - ✕ a panel, reload, and check it's still hidden. Change `localStorage` so the hidden date is yesterday, reload, and check it's back.
  - Resize the window to 900×600 and check every panel is in view.
  - Hide Routines, trigger a `missed` event on the test Core, and check it comes back.
- [ ] **Step 5: Commit:** `git commit -m "HUD redesign: glass panels (drag, remember, hide for the day, bring forward); Today, Routines, Systems, Markets"`.

---

### Task 5: Market panels, layout switching, Jarvis's windows and the approval inbox

**Files:**
- Modify: `core/static/hud.js` and `core/static/hud.css`.

**Interfaces:**
- **Consumes:** `Panels` (Task 4), `JarvisLogic.layoutFor`, `morningCheck` and `nearestZones` (Task 2), `window.JarvisTicket(api, box)` (unchanged), and the chart, graph and diagram renderers (unchanged).
- **Produces these panels** (all `layout: "market"` except the last two):
  - **Position** (`position`):
    - Port `renderPosition` and `renderRules` from `classic.html` unchanged in logic: the progress bar, the grid, the P&L colours, and arm / disarm / decline.
    - Restyle it to the prototype: a big contracts × name line and a big P&L.
    - The header shows "● LIVE" in green, or "NO DATA" when `status !== "ok"`.
  - **Ticket** (`ticket`):
    - A box passed to `JarvisTicket(Hud.api, box)`.
    - It's called with `renderTicket(st, ok && !positions.length)` exactly as `classic.html` does, and `ticket` websocket events go to `renderTicket.prices`.
  - **Morning check** (`morning`): `JarvisLogic.morningCheck(routines, position, etNow())`, re-rendered on `routine` and `position` events and every 30 s.
  - **QQQ · Zones** (`zones`):
    - From `/api/zones`, with `nearestZones`.
    - It shows R (above) and S (below) with their prices, plus a small SVG band diagram like the prototype's, without the fake price line.
    - It shows the price and its time.
    - With no zones today, it shows "Zones not drawn yet (09:27)".
  - **Jarvis's windows** (`layout: "any"`):
    - Port `renderWindow`, `renderPanel`, `dropWindow` and `loadWindows` so each window is a glass panel styled like `.w`. Keep `size-*`, full-size and the cascade.
    - ✕ still calls `DELETE /api/windows/{id}`.
  - **Needs your approval** (`inbox`, `layout: "any"`):
    - Port `loadInbox`, the proposal cards and `memory_review`.
    - It shows only while there are pending proposals, and ✕ is disabled while any are pending.
- **Layout switching:**
  - A 15 s timer, plus every `position` event, computes `layoutFor(etNow(), today.market_day, holding, override)`.
  - `holding` means `status === "ok" && positions.length > 0`.
  - The `#layoutToggle` buttons set `override = {layout, ...etNow()}` in `localStorage["jarvis.override"]`.
  - `#modeName` shows "PERSONAL ASSISTANT" or "MARKET OPEN · QQQ 0DTE", and the clock shows seconds in market mode.

- [ ] **Step 1: Write the failing test.** Add a `layoutFor` case to `tests/js/hudlogic.test.mjs`: a market day, flat, at `09:20` with a `day` override set at `09:21` gives day. Run it; it should already pass if Task 2's rules are right. If it does, note that in the ledger as coverage, not as RED.
- [ ] **Step 2: Implement** the panels and the switching.
- [ ] **Step 3: Run** `pytest -q`. Expected: all PASS.
- [ ] **Step 4: Visual check (real window, test Core).**
  - Force market mode with the toggle.
  - Check the Position panel shows "Flat" (or the IBKR reason when it's down).
  - Check the ticket renders its quotes or its existing "not connected" state, and that BUY is not offered while the position status isn't `ok`.
  - Check the morning check lists four items.
  - With `/api/zones` empty, check the zones panel shows "Zones not drawn yet (09:27)".
  - Stop the test Core and check every panel shows a dim reason rather than numbers.
  - Open a window via the test backend if possible (`board`), and check it's a glass panel.
- [ ] **Step 5: Commit:** `git commit -m "HUD redesign: market layout (Position, Ticket, Morning check, Zones), 09:20/10:45 switching, Jarvis's windows and approvals as glass panels"`.

---

### Task 6: History and settings drawers

**Files:**
- Create: `core/static/drawer.js`.
- Modify: `core/static/hud.js` and `core/static/hud.css`.

**Interfaces:**
- **Consumes:** `Hud.turns` and `Hud.on` (Task 3), `Panels.list`, `show`, `hide` and `reset` (Task 4), and `voice.js`'s device pickers and test as used in `classic.html`.
- **Produces `window.Drawer.open("history"|"settings")`, `Drawer.close()` and `Drawer.toggle(name)`:**
  - **History** (from the right):
    - the full conversation, from `/api/conversations/current` on load, then live;
    - tool notes, approval outcomes, routine failures and errors, as in `classic.html`'s `#log`;
    - a "New conversation" button that POSTs `/api/conversations/new`.
  - **Settings** (from the left):
    - the microphone and speaker selects and "Test speaker", ported;
    - the voice mode select (off / push-to-talk / hands-free), kept in sync with the `#mic` button;
    - the panel list with show/hide checkboxes;
    - a "Reset layout" button.
  - Esc, or a click outside, closes the drawer. Esc while a reply is streaming still stops the reply first, as today.

- [ ] **Step 1: Implement** the drawers. This is DOM-only; there's no pure logic to unit-test, so verify visually.
- [ ] **Step 2: Run** `pytest -q`. Expected: all PASS.
- [ ] **Step 3: Visual check.**
  - Open History after a few turns and check everything is listed, including an error note.
  - Click New conversation and check the history clears.
  - Switch the mic device and check it persists across reload, as it does in classic.
  - Hide and show a panel from settings.
  - Reset the layout and check the default positions come back.
- [ ] **Step 4: Commit:** `git commit -m "HUD redesign: history drawer (full transcript, New) and settings drawer (audio, voice mode, panels, reset)"`.

---

### Task 7: Real-window verification and performance

**Files:** none, unless a fix is needed.

- [ ] **Step 1:** In a visible Chrome window on the test Core, with the day layout and then the market layout, cycle every swarm state. Record frame times with `requestAnimationFrame` deltas over 10 s, using the same method as the prototype's `swtest.html`. Expected: the median stays under 8 ms with all panels open. If it doesn't, reduce `backdrop-filter` blur on the panels before anything else.
- [ ] **Step 2:** Compare screenshots of both layouts against `docs/superpowers/specs/hud-redesign/hud-c-prototype.html` (spacing, type, colours), and fix any visible drift.
- [ ] **Step 3:** Run `pytest -q`. Expected: all PASS, including `tests/test_trades_js.py`. Record the count.
- [ ] **Step 4:** Commit any fixes with `git commit -m "HUD redesign: verification fixes"`.
- [ ] **Step 5: Stop.** Report to Deval with the screenshots. He decides the merge and when the live Core is restarted, after the read-only check that he's flat. `/classic` stays until he says to remove it (around two weeks).
