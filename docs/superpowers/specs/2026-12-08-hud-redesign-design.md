# HUD redesign: Swarm v2 with floating glass panels

Status: draft for approval · 2026-12-08

## Why

The current HUD (`core/static/index.html`) is a fixed three-column dashboard. Every
panel is on screen all the time: position, systems, audio pickers, routines, the
response gauge, token counters, the transcript. Most of the day Deval is simply
talking to Jarvis, and the page doesn't reflect that. He wants the whole UI to look
and feel much better, with no constraints on the direction.

How he uses it:
- **Most of the day:** talking to Jarvis.
- **09:25:** trading QQQ 0DTE.
- **09:27:** checking that the morning routines ran properly.

## Goals

- Jarvis's face is **Swarm v2**: a full-background WebGL particle cloud with no
  outline, reacting to idle, listening, thinking, speaking and off. It's already
  finished and tuned.
- Around it float a few **frosted-glass panels**. Each one can be dragged, closed
  and reopened.
- **The page changes with the time of day.** On market days it switches from the
  day layout to the market layout, and back again afterwards.
- **Everything shown is real.** Each panel is fed from data the Core already has,
  or from small new read-only endpoints. Nothing is invented.
- **Talking comes first:** the last exchange shows as large subtitles under the
  swarm, and the full history is in a drawer.

## Non-goals

- No calendar on the page. Deval decided that reading his calendar stays a Claude
  tool, which marks the session as having read outside content. The HUD never reads
  the calendar or Gmail on its own.
- No new trading behaviour. The ticket, the trade rules and the approval flow work
  exactly as they do today. Only how they look changes.
- No framework and no build step.
- The small always-on-top ticket window (`/ticket`, `ticket.html`) is not part of
  this redesign.
- No humanoid face. It was removed at Deval's request.

## Anti-goals (a failure even if it works)

- Anything that makes the 09:25 entry slower or less certain than today. For
  example, the ticket hidden behind a click, quotes not visible, or a layout that
  jumps while he's acting.
- Panels showing sample or placeholder data in normal use.
- A busy page: a wall of glass panels around the swarm.
- Colours that clash with the trading meanings: green for profit, calls, live and
  armed; red for loss and puts; amber for warnings.

## Constraints

- **Public repo.** No account ids, personal names or home location in code, tests,
  docs or commits. Weather uses the Core's existing home default without naming it.
- **The LLM never places orders.** The ticket stays the only way to buy, reached
  only from the HUD.
- **Static files** are served from the `SCRIPTS` allowlist in `core/api.py`.
  New files must be added there.
- **WebGL2 and float buffers.** The swarm needs WebGL2 and `EXT_color_buffer_float`.
  If they're missing, `SwarmV2` sets `failed`, and the HUD must fall back to the
  current `orb.js`.
- **Performance.** The swarm measured 238 fps (median frame 4.2 ms) on Deval's
  machine. The panels must not add noticeable frame cost. In particular,
  `backdrop-filter` blur is limited to the few visible panels.

## Approaches considered

1. **New page built from small files, no build step.** *Chosen.* A fresh
   `index.html` shell plus focused files, reusing `voice.js`, `ticket.js`,
   `chart.js`, `graph.js` and `diagram.js` unchanged. It matches how Jarvis is
   built (plain files served by the Core), adds no tooling, and keeps the
   real-money ticket code untouched.
2. **Framework rebuild (Svelte or Preact) with a build step.** Rejected. It adds
   Node tooling and dependencies to a project with neither, for about ten panels,
   and would mean rewrapping the tested ticket and voice code.
3. **Restyle the current page in place.** Rejected. The fixed grid fights floating
   panels and time-based layouts, and the result would mix old and new styles.

## What Deval decided

- **Face:** Swarm v2, finalized as is (`swarm2.js` from the prototype).
- **Layout:** concept C, the swarm as the full background with floating glass
  panels around it.
- **Colour theme: "Midnight Arc"** (recommended; Deval saw it on the live HUD).
  - Background: deep navy.
  - Swarm: `c1 [92,200,255]`, `c2 [30,70,210]`, `hot [225,248,255]`.
  - Thinking: violet-white `[185,160,255]`.
  - Semantic colours are unchanged: green `#3ddc97`, red `#ff6b6b`,
    amber `#ffb547`, frame cyan `#5cc8ff`.
- **Today panel:** weather, today's red-folder events and the market close.
  No calendar.
- **History:** lives in a drawer. He scrolls back "sometimes".
- **Rollout:** the new page replaces `/`. The old page stays at `/classic` as a
  fallback for about two weeks, then it's removed.

## The page

```
 J.A.R.V.I.S              [● IDLE]                        14:32
 PERSONAL ASSISTANT                                Monday · 7 December

 ┌ TODAY ─────────┐                              ┌ SYSTEMS ───────┐
 │ 4° cloudy …    │                              │ ● All online   │
 │ ● CPI 08:30 ✓  │        (Swarm v2 fills       └────────────────┘
 └────────────────┘         the background)      ┌ MARKETS ───────┐
 ┌ ROUTINES ──────┐                              │ QQQ 647.62     │
 │ ✓ News  08:00  │                              │ Next red folder│
 │ ✓ Zones 09:27  │                              └────────────────┘
 └────────────────┘
              you: anything I should know before the close?
        Quiet afternoon, sir. Rain from four, and FOMC is tomorrow…
          (  Message Jarvis…                      Space   ( ● ) )
```

The prototype is `reactors/hud-c.html` in the session scratchpad. Deval reviewed
it, and it's the visual reference for spacing, type and glass styling.

- **Top bar:**
  - On the left, the wordmark and the mode name: "PERSONAL ASSISTANT" or
    "MARKET OPEN · QQQ 0DTE".
  - In the centre, a state pill: IDLE, LISTENING, THINKING (in violet), SPEAKING
    or OFF.
  - On the right, a thin clock and date.
  - Icons open the history drawer and the settings drawer.
  - A small DAY / MARKET toggle switches the layout by hand.
  - Warnings that today are chips appear as amber chips next to the state pill:
    READ OUTSIDE CONTENT, Core disconnected, mic off.
- **Subtitles:** your last line, small and dim, with Jarvis's reply large beneath
  it. The reply streams in as it arrives, like today's `subReply`.
- **Input:** a pill at the bottom with "Message Jarvis…", a Space hint for
  push-to-talk, and a mic button.
  - The mic button shows the voice mode and cycles through off, push-to-talk and
    hands-free.
  - Stop and New conversation stay reachable: Stop shows while a reply is
    running, and New sits in the history drawer.
  - Keyboard behaviour stays as today: Enter sends, Shift+Enter adds a new line,
    Esc stops, and holding Space talks when not typing.
- **Fonts:** Segoe UI Variable for text, Cascadia Mono for every number.

## Panels and their real data

| Panel | Layout | Shows | Source |
|---|---|---|---|
| Today | Day | Current temperature, conditions and the day's high and rain timing; today's red-folder events (✓ once passed); market close time (or "Market closed today") | New `GET /api/today`: `weather.get_weather()` home default plus `news.today()` and `market_close` |
| Routines | Day | Each routine: ✓ / ✗ / running for its last run today, its time, a Run-now button, and the next run | `GET /api/routines` + `routine` ws events (exists) |
| Systems | Day | One line, "All systems online", or the problems only. Expanding it shows each connector, memory count, response-time gauge, turns/tokens/first-text/first-audio numbers | `GET /api/status`, `connectors` ws event, existing `done` timings (exists) |
| Markets | Day | QQQ last and change; next red-folder event | QQQ from the same source the ticket uses when IBKR is connected, else TradingView; event from `/api/today` |
| Position | Market | Position, P&L, entry/bid, stop → A → B progress bar, rules armed, arm/disarm/decline. "Flat" when no position | `GET /api/position` + `position` ws event (exists) |
| Ticket | Market | The existing CALL/PUT ticket with live IBKR quotes and the confirm card | `ticket.js` unchanged |
| Morning check | Market | ✓ / ✗ with times for: 08:00 news brief, 09:27 zones on chart, TWS connected, trade rules armed | Built client-side from `/api/routines`, `/api/status`, `/api/position` |
| QQQ · Zones | Market | The zones drawn at 09:27, nearest above and below, with a small price line | Zones from the `premarket_zones` routine's last result (endpoint detail left to the builder) |

**Panels that appear when needed and can't be dismissed until resolved:**
- **Needs your approval:** memory proposals, same as today's inbox.
- **Tool approval cards:** these stay a centred modal, as today.

**Windows Jarvis opens** (`/api/windows`: stats, tables, charts, graphs, diagrams):
these render as glass panels in the same style, draggable and closable as today.

### Empty and error states

- **Each panel has a real empty state.** Examples: "Flat", "No red-folder events
  today", "Market closed today", "IBKR not connected".
- A panel whose source fails shows a dim one-line reason. It never shows stale
  numbers styled as live.
- On a non-market day the market layout is never automatic. The toggle still
  works.

## Layout switching

- **Automatic switch to market:** on market days the page switches to the market
  layout at **09:20 ET**.
- **Automatic switch back to day:** after 10:45 ET, it switches back once Deval is
  flat.
- **Holding a position stops the switch-back:** while a position is open, the
  page stays in the market layout whatever the time.
- **The manual toggle always wins until the next automatic switch time.**
- **The swarm adapts:** in market mode it shrinks and moves so the panels have
  room, as `body.market` does in the prototype. The swarm never stops rendering.

## Panel behaviour

- **Drag** a panel by its header. Its position is remembered per layout in
  `localStorage`.
- **✕ hides a panel** for the rest of the day. It comes back the next day, or from
  the settings drawer's panel list.
- **Jarvis brings panels forward when something happens.** The relevant panel
  re-opens even if it was hidden, for:
  - a routine fails;
  - IBKR disconnects in market hours;
  - an approval is waiting;
  - a position opens.
- **Positions are clamped to the window,** so a resize never loses a panel.
  A "reset layout" action sits in settings.
- **Panels never move on their own while Deval is dragging or the pointer is
  over them.** This avoids a layout that jumps while he's acting.

## Drawers

- **History (right side):** the full conversation as today's transcript, with
  tool notes, approval outcomes and errors, plus New conversation. Esc or a click
  outside closes it.
- **Settings (left side):** microphone and speaker pickers, the speaker test,
  the voice mode, the panel list (show or hide), and reset layout.

## Files

- `core/static/index.html`: the new shell (markup, and inline boot glue only).
- `core/static/hud.css`: all styles, with the theme as CSS variables.
- `core/static/swarm.js`: Swarm v2 (from the prototype's `swarm2.js`).
- `core/static/panels.js`: panel creation, drag, remember, hide, bring forward,
  and layout switching. Its time rules are pure functions so they can be tested.
- `core/static/drawer.js`: the history and settings drawers.
- `core/static/classic.html`: the current `index.html`, moved, served at
  `/classic` and removed after the fallback period.
- `core/api.py`:
  - serve the new files and `/classic`;
  - add `GET /api/today`;
  - add the zones result if needed.
- Reused unchanged: `voice.js`, `ticket.js`, `chart.js`, `graph.js`,
  `diagram.js`, and `orb.js` as the fallback.

## Testing

- **Python:** `/api/today` (with fake weather and news), `/classic` served, the new
  static files allowlisted, and the zones data if added.
- **JavaScript (`tests/js`, run under Node as today):** the layout-time rules.
  - Market day at 09:19 vs 09:20.
  - After 10:45 when flat vs holding a position.
  - Non-market day.
  - A manual override expiring.
  - Hidden panels resetting the next day.
  - Panel position clamping.
- **Visual:** check in a real (non-headless) Chrome window for each state and both
  layouts, plus a frame-time check with the panels open.

## Left to the builder

- The exact shape of `/api/today` and of the zones data.
- How the QQQ price is sourced when IBKR is down.
- Animation timings.
- The exact panel sizes and default positions; follow the prototype.
- How the existing index.html code is split between the new files.
