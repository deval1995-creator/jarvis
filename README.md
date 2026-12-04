# Jarvis

A personal assistant that runs on one Windows PC. You talk to it by typing or by voice in a
browser HUD. It remembers what matters, reads your mail and calendar, searches the web, opens
data windows on screen, drives your TradingView chart, and watches your broker positions.

- **Brain:** Claude Code through the Claude Agent SDK, on a Claude Pro plan.
- **Core:** a local Python service (FastAPI) that owns everything else.
- **Memory:** SQLite.
- **Voice:** local speech models on the GPU.

Nothing listens beyond `127.0.0.1`. Keys and the live database stay in `%LOCALAPPDATA%\Jarvis`,
never in this repo.

## Architecture

```mermaid
flowchart LR
    subgraph PC["Your PC (127.0.0.1 only)"]
        direction LR
        HUD["Browser HUD<br/>core/static<br/>chat · orb · windows · Position panel"]

        subgraph VOICE["Voice service :8766<br/>voice/"]
            STT["faster-whisper<br/>(speech to text)"]
            TURN["Silero VAD +<br/>Smart Turn v3"]
            TTS["Kokoro<br/>(text to speech)"]
        end

        subgraph CORE["Jarvis Core :8765<br/>core/"]
            API["api.py<br/>HTTP + WebSocket, token"]
            SESS["sessions.py + backend.py<br/>one conversation, interruptible"]
            PERM["connectors.py + approvals.py<br/>allow / approve / block"]
            MCP["In-process MCP servers<br/>memory · display · tools"]
            SCHED["scheduler.py + routines.py<br/>pre-market jobs"]
            WATCH["trades.py<br/>Position panel, announcements"]
            RULES["trade_rules.py<br/>exit rules (code, no AI)"]
            DB[("SQLite<br/>jarvis.db")]
        end

        subgraph NODE["Node helpers<br/>tv/"]
            BRIDGE["bridge.mjs<br/>chart drawings"]
            TMJS["trades.mjs<br/>positions, quotes, orders"]
        end

        TV["TradingView Desktop<br/>(debug port 9222)"]
        SUP["scripts/jarvis_service.py<br/>supervisor + Windows task"]
    end

    subgraph CLOUD["Internet"]
        CLAUDE["Claude Code / Agent SDK"]
        CONN["claude.ai connectors<br/>Gmail · Calendar · IBKR (read-only)"]
        WEB["Tavily · Open-Meteo ·<br/>Google Places · ForexFactory"]
        BROKER["Interactive Brokers"]
    end

    HUD <-- "WebSocket + REST" --> API
    HUD <-- "WebRTC audio" --> VOICE
    VOICE <-- "WebSocket" --> API
    API --> SESS --> CLAUDE
    CLAUDE --> PERM --> MCP
    CLAUDE --> CONN
    MCP --> DB
    MCP --> WEB
    MCP --> BRIDGE --> TV
    SCHED --> BRIDGE
    TMJS <-- "CDP" --> TV
    TV <--> BROKER
    TMJS -- "JSON lines" --> WATCH
    WATCH --> RULES
    RULES -- "orders, only when armed" --> TMJS
    WATCH --> API
    SESS --> DB
    SUP -. "keeps running" .-> CORE
    SUP -. "keeps running" .-> VOICE
```

### One turn

1. You type in the HUD, or speak. The voice service turns speech into text (Whisper) and decides
   when you've finished (VAD + Smart Turn).
2. The text reaches the Core, which saves it and passes it to the single long-lived Claude
   session. New input interrupts a reply already in progress.
3. Claude answers using its tools. Every tool call goes through the permission layer:
   - reads run freely;
   - actions outside the PC (sending an email, creating an event, clicking in a web page) wait
     for an approval card;
   - anything else is blocked.
   Every call is written to the audit log.
4. The reply streams back to the HUD. In voice mode, Kokoro speaks it a sentence at a time.
   Talking over Jarvis stops the audio and the reply.

### Trade watching and rules

```mermaid
sequenceDiagram
    participant TV as TradingView Desktop
    participant W as tv/trades.mjs
    participant T as core/trades.py
    participant R as core/trade_rules.py
    participant H as HUD / voice

    TV-->>W: position updates and quotes (in-page push, about 150 ms)
    W->>T: snapshot (JSON line)
    T->>H: Position panel, "You're in…  Shall I arm the rules?"
    H->>T: Arm (button or "yes")
    T->>R: arm(snapshot)
    loop every snapshot
        R->>W: cut the stop by 1, then sell 1 at market / move the stop / close (sell side only)
        W->>TV: broker order call
        W-->>R: result
        R->>H: "PT1 sold, sir." / "Stop to break-even." / "Trailing…"
    end
```

The watcher reads every 300 ms during a trade and every 1 s when you're flat, and pushes any
change within about 150 ms. It never clicks in TradingView.

The rules run in code, never in the LLM. They act only after you arm them for that trade, and
only on a long position of 1 to 3 contracts that you opened yourself:

| Contracts | What happens |
|---|---|
| 1 | Time exit only. |
| 2 | **PT1 at +10%** sells 1. The runner's stop moves to entry + 0.03. Once the bid reaches +20%, the stop trails 10% below the highest bid, never below +10%. |
| 3 | **PT1 at +10%** sells 1 and moves the stop on the other 2 to entry + 0.03. **PT2 at +20%** sells 1 and locks the runner's stop at +10%. The runner then trails as above. |
| Always | Anything still open 30 minutes before the close (15:30 ET on a normal day) is closed at market. |

Safety rules:

- **Sell side only.** The rules never buy, add or reverse a position, and stops only move up.
- **Brokers.** Orders go only to brokers on the allow-list, checked in both Python and Node. The
  repo default is TradingView Paper Trading. To allow more, list them in
  `%LOCALAPPDATA%\Jarvis\trade_rules.json`, for example `{"brokers": ["paper", "ibkr"]}`.
- **Never more sells than you hold.** IBKR rejects any sell order that, added to the ones already
  working, could leave you short ("this account may not hold uncovered options positions"). So
  there is exactly one stop, sized to your position, and no profit order rests beside it. When the
  bid reaches a target, the stop is changed in one step (one contract fewer, raised to its next
  level) and that contract is sold at market. Both Python and Node check the total before sending.
- **Your bracket stop.** When you arm, your bracket stop is cancelled and a plain stop goes in at
  the same price, so Jarvis can change it in one step later. That's a gap of about 0.3 s without a
  stop, chosen to happen at a calm moment rather than at PT1. If the new stop is refused it tries
  once more, then tells you out loud that you have no stop.
- **Takeover.** If you change the position or the orders yourself, the rules step back. If you
  hold fewer contracts than your stop covers, they shrink the stop to match.

Every threshold lives in `core/trade_rules.py` (`DEFAULTS`) and can be overridden in the same
JSON file.

### The HUD trade ticket and auto-protect (IBKR API)

Ticket entries, and your own QQQ option buys placed without any exits, are handled through **IBKR's own API**
(`core/ibkr.py`), not TradingView. The trade manager is `core/ibkr_trade.py`. The design is
`docs/superpowers/specs/2026-12-01-ibkr-api-entry-design.md`; every behaviour below was first proven on the IBKR
paper account.

What you do:

1. Click **CALL** or **PUT** (always **2** contracts), and set the stop % (default 15, from
   `entry_stop_pct`). The ticket picks today's QQQ call (or put) with the **highest ask from $2.50 to $3.30, never
   above $3.30** (`entry_ask_min` / `entry_ask_max`). Jarvis streams live bid/ask for a window of strikes from IBKR
   (your main login), so the card appears at once; if nothing is in the band it says so and shows the nearest.
2. Read the confirm card: the contract, the ask, the stops, target A, target B and the risk.
3. Click **Confirm** (or Cancel).

Or buy 1-3 contracts yourself, **in one order, with no target or stop**: Jarvis protects them the moment the fill
arrives (about half a second until IBKR has accepted the exits). If you attach your own stop or target, Jarvis leaves
the trade to you (and today's "Shall I arm the rules?" flow).

The same ticket also runs in a small window of its own (`/ticket`), so you can enter while watching
the chart. The **Jarvis Ticket** shortcut (`scripts/open_ticket.py`) opens it as a Chrome app window,
pinned on top in the bottom-right corner of the screen TradingView is on. It shows the IBKR connection,
the at-the-money call and put bid/ask, the ticket, and once you're in, the trade's orders (PT1, PT2, stops,
the trail as an estimate). Both use `core/static/ticket.js` and the same endpoints and checks.

What Jarvis does:

- **One BUY at market** for all the contracts (never re-sent; an unclear answer is resolved from IBKR's
  executions, never by buying again).
- Right after the fill, **1-contract exits in linked groups**, priced from IBKR's fill price. **Always 2 contracts**
  (his rules, 3 Dec 2026): `A {target +20% limit, stop -15%}` and `B {target +40% limit, stop -15%}`. When A's target
  fills, IBKR cancels only A's stop and Jarvis moves **B's stop to the entry price**; B's +40% target keeps resting.
  No trailing stop. Exits attached to the BUY itself can't be used: IBKR forces them to the BUY's full size.
- If you buy **1 or 3** yourself, Jarvis puts a −15% stop on each contract (no targets) and says the rules are for 2.
- **15:30 ET** (30 min before an early close): cancel every exit, then sell what's left at market, once.
- **Your changes:** sell part of it and Jarvis cancels exits so its stops never exceed what you hold (PT2's
  group first); sell all of it and Jarvis cancels every leftover exit; move one of its orders and that order is
  yours from then on; cancel a stop and Jarvis tells you a contract has no stop.
- **Restart or reconnect:** the trade is saved and rebuilt from IBKR's orders, positions and executions; missing
  stops are put back (never more than you hold).

The fences:

- Jarvis buys only on your **Confirm**, within 10 s of the card (single-use token), and only if the ask moved
  at most 5% since the card. QQQ options, today's expiry, 2 contracts, long only, 09:30 to the exit time.
- IBKR must be connected to **the configured account**, and that account must be a **paper (DU…) account unless
  `live` is true**. No other QQQ option position or order at IBKR (or in TradingView) and no entry working.
- Jarvis's stops on a contract never exceed the contracts held (IBKR would accept more), stops only move up,
  and targets are never moved. It never changes or cancels an order that isn't its own (`orderRef "jarvis"`).
- No Claude or MCP tool can reach any of it: there is only the HUD button and its API endpoint.

Setup (`%LOCALAPPDATA%\Jarvis\trade_rules.json`, never in the repo):

```json
{"ibkr": {"enabled": true, "port": 4001, "account": "<your account id>", "live": false}}
```

- **Live:** IB Gateway logged in with your **main** IBKR username (API port 4001, "Read-Only API" off, trusted
  127.0.0.1). TradingView's IBKR connection uses a **second** username on the same account, so you keep seeing and
  moving every order there. Logging the main username in anywhere else (TWS, the mobile app) disconnects Jarvis;
  the exits keep working at IBKR and Jarvis says so. Then set `"live": true`.
- **Paper:** TWS logged in to the paper account, API port 7497, `"port": 7497` and the paper account id. After a
  TWS restart, accept the paper-trading disclaimer or the API won't connect.
- Jarvis always connects with the same `client_id` (default 0): IBKR lets only the client that placed an order
  change it, and client 0 also receives the orders and fills you type in TWS. Buys from TradingView (or anywhere)
  are seen as a position change; Jarvis then reads all open orders before protecting.

## What each part does

### `core/` — Jarvis Core (`uv run python -m core`, port 8765)

| File | What it does |
|---|---|
| `__main__.py` | Starts the Core on 127.0.0.1. |
| `api.py` | HTTP and WebSocket API. Every call needs the local token, and the Host header is checked to block DNS rebinding. It wires up all the other parts. |
| `sessions.py` | The main conversation: one turn at a time. New input interrupts the current reply. Messages are saved before and after each turn, so a restart resumes the chat. |
| `backend.py` | The Claude side: one long-lived `ClaudeSDKClient`, resumed from a stored session id. Tests swap in a fake. |
| `connectors.py` | Which claude.ai connectors Jarvis may use: Gmail and Calendar (reads free, actions with approval) and IBKR (read-only, trading tools blocked). Every other server is switched off. |
| `approvals.py` | Approval cards. The exact arguments are stored with a hash and run unchanged once you approve. One approval covers one call; no answer means no. |
| `audit.py` | One row per tool call, from request to result. Pruned after a retention period. |
| `db.py`, `store.py` | SQLite schema (numbered migrations) and conversation/message storage. |
| `memory.py` | Long-term memory. Claude can only propose a change; it's saved by auto-save policy or your approval. Health and finance memories stay local and are never sent to Claude. |
| `memory_review.py` | When a conversation goes quiet, a short separate session looks for memories the chat missed. |
| `memory_mcp.py` | Memory tools for Claude: `get_profile`, `recall`, `network`, `remember`, `update`, `forget`, `log`. |
| `display_mcp.py` | `show_window` / `close_window`: Claude lays out HUD windows from stats, tables, timelines, charts, graphs, diagrams and text. `show_architecture` opens Jarvis's own architecture as a diagram. |
| `architecture.py` | The architecture diagrams Jarvis shows: `overview` (every part) and `trades` (watching and exit rules). Keep it in step with this README. |
| `tools_mcp.py` | Jarvis's own tools: weather, search, read_page, places, the TradingView tools (`mark_zones`, `zones_today`, `draw_level`, `clear_my_drawings`), `trade_status`, `trade_rules` and the `browser_*` tools. |
| `tavily.py` | Web search and page reading through Tavily. Results are treated as data, never instructions. |
| `weather.py` | Open-Meteo forecasts (no key). |
| `places.py` | Nearby places through Google Places API (New). |
| `news.py` | Today's high-impact economic releases from the ForexFactory feed, cached on disk. |
| `browser.py` | Jarvis's own headless Chromium (Playwright) with no logins. Reading is free; clicking and typing need approval. |
| `scheduler.py` | Runs routines on NYSE days in Eastern Time. A missed run catches up within a window, each routine runs at most once a day, and failed runs retry. |
| `routines.py` | The routines: an 08:00 red-folder news brief, a heads-up 10 minutes before each release, and QQQ zones on the chart at 09:27. |
| `zones.py` | Support and resistance zones from 15-minute bars (pure functions). |
| `tradingview.py` | The single way Jarvis drives the TradingView chart, through `tv/bridge.mjs`, under a lock. It only removes drawings it made. |
| `trades.py` | Trade watcher: runs `tv/trades.mjs` and turns its readings into the Position panel and entry/exit announcements. It routes snapshots and order results to the trade rules. |
| `trade_rules.py` | The exit rules described above. The plan is saved in the settings table, so a restart picks up where it left off. |
| `trade_entry.py` | The HUD trade ticket: prices today's ATM call and put, issues a single-use 10 s confirm token, checks the entry fences and returns the IBKR entry. |
| `ibkr.py` | Jarvis's IBKR API connection (ib_async): account guard, reconnects, QQQ option events in, orders out. Only orders tagged "jarvis" are ever changed. |
| `ibkr_plan.py` | The exit structure (per-contract linked PT/stop groups), the auto-protect decision and the rule that keeps stops at or below the contracts held. |
| `ibkr_trade.py` | The IBKR trade manager: ticket entry or auto-protect, then break-even, the IBKR trail switch, the 15:30 exit, your changes, restart and reconcile. The only place Jarvis buys. |
| `static/` | The HUD: `index.html` (chat, cards, windows, Position panel), `ticket.html` + `ticket.js` (the entry ticket, shared with the small always-on-top window), `orb.js` (animated reactor), `chart.js`, `graph.js` (force-layout networks), `diagram.js` (boxes in lanes with arrows), `voice.js` (WebRTC client for the voice service). |

### `voice/` — voice service (`uv run python -m voice`, port 8766)

| File | What it does |
|---|---|
| `server.py` | Local web server that runs one Pipecat pipeline per browser connection over WebRTC. |
| `pipeline.py` | Mic → push-to-talk gate → Whisper → turn-taking → the Core → Kokoro → speaker. Interruptions stop the audio and the Core's reply. |
| `bot.py` | Assembles a connection's pipeline (VAD settings, transport). |
| `models.py` | Loads Whisper large-v3-turbo and Kokoro once, on the GPU, shared by every connection. |
| `core_client.py` | The voice service's WebSocket line to the Core. |
| `cuda.py` | Makes the CUDA 12 and cuDNN 9 DLLs from the pip wheels loadable on Windows. |
| `static/` | A standalone voice test page. |

Claude is reached only through the Core, so voice turns share the session, memory, approvals and
audit with typed ones.

### `tv/` — Node helpers for TradingView Desktop

These connect to TradingView Desktop's debug port (`127.0.0.1:9222`) using the CDP client from
`tradingview-mcp-main`.

| File | What it does |
|---|---|
| `bridge.mjs` | Draws and removes Jarvis's zones and levels on the one chart showing QQQ, in one layout. It never changes a chart's symbol. |
| `trades.mjs` | Listens to TradingView's broker feeds and streams snapshots (positions, orders, fills, P&L, live quotes) to `core/trades.py` as JSON lines. It also executes the rules' sell-side commands, checking the broker allow-list, position and quantity again first (`watch` streams quotes for the ticket's contracts, `cancel` pulls working sell orders). It never buys: `enter` is refused, entries go through the IBKR API. |

### `jarvis_home/`

Jarvis's persona and standing instructions (`CLAUDE.md`). It's copied on every Core start to
`%LOCALAPPDATA%\Jarvis\home`, the working directory of Jarvis's Claude sessions. It lives outside
the repo there, so development sessions in this folder don't load the persona.

### `scripts/`

| File | What it does |
|---|---|
| `jarvis_service.py` | Supervisor. It starts the Core and voice service, restarts either one if it exits or stops answering, and backs off when a service keeps failing. |
| `install_watchdog.ps1` | Windows scheduled task that checks every 30 s that the supervisor is running. |
| `install_autostart.cmd` | Starts the supervisor at login. |
| `sdk_smoke.py` | Checks the Agent SDK answers on the Pro plan, and how fast. |
| `voice_e2e.py` | End-to-end voice test with generated speech; no microphone needed. |
| `open_tradingview.py` | Opens TradingView with the debug port Jarvis needs (reopens it if it's open without). The "TradingView (Jarvis)" desktop and Start-menu shortcuts run it. |
| `open_ticket.py` | Opens the small entry-ticket window, always on top, bottom right of TradingView's screen. The "Jarvis Ticket" desktop and Start-menu shortcuts run it. |

### `tests/`

pytest suite covering the API, approvals, memory, scheduler, zones, the trade watcher and the
trade rules (with a broker simulator), voice and more. It uses fakes, so it never spends Claude
usage.

## Data and secrets

Everything lives in `%LOCALAPPDATA%\Jarvis`; set `JARVIS_DATA_DIR` to use another folder.

| Path | What it holds |
|---|---|
| `jarvis.db` | Conversations, messages, memories, proposals, approvals, the audit log, routine runs, zones and settings (including an armed trade plan). It's kept out of OneDrive, which can corrupt a live SQLite database. |
| `api_token` | The local API token, generated once. |
| `tavily_api_key`, `google_places_api_key` | Keys for web search and places. |
| `trade_rules.json` | Optional overrides for the trade rules, including allowed brokers and the `ibkr` block (IBKR API connection and account). |
| `home\` | Jarvis's Claude Code home (persona copied from `jarvis_home/`). |
| `logs\` | Core, voice and supervisor logs (`core.log`, …). |

## Run

The supervisor keeps the Core and voice service running. A Windows task checks every 30 s that
the supervisor itself is running. Install once (no admin needed):

    powershell -File scripts\install_watchdog.ps1   # undo: Unregister-ScheduledTask "Jarvis watchdog"
    scripts\install_autostart.cmd                   # also at login; undo: delete it from shell:startup

Then open http://127.0.0.1:8765. To run the parts by hand instead:

    uv run python -m core                           # Core + HUD
    uv run python -m voice                          # voice (needs the Core)

The first voice start downloads Whisper large-v3-turbo (~1.6 GB) and Kokoro (~350 MB). Both run
on the GPU; CUDA 12 and cuDNN 9 come from pip wheels, so no CUDA install is needed.

Voice modes on the HUD:

- **Push-to-talk:** hold the button or Space. Pressing while Jarvis speaks cuts it off.
- **Hands-free:** Silero VAD and Smart Turn v3 decide when you're done.

TradingView features need TradingView Desktop running with its debug port open (9222), and a
copy of `tradingview-mcp-main` (its CDP client). Point `JARVIS_TV_MCP` at that folder.

### Settings (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `JARVIS_DATA_DIR` | `%LOCALAPPDATA%\Jarvis` | Data folder |
| `JARVIS_VOICE` | `bm_fable` | Kokoro voice, or a blend like `bm_george:0.6+bm_fable:0.4` |
| `JARVIS_VOICE_SPEED` | `1.05` | Speaking speed |
| `JARVIS_WHISPER_MODEL` | large-v3-turbo | Whisper model |
| `JARVIS_WHISPER_DEVICE`, `JARVIS_TTS_DEVICE` | `cuda` | `cuda` or `cpu` |
| `JARVIS_VAD_START_SECS` | `0.2` | Hands-free: how much speech counts as talking over Jarvis |
| `JARVIS_TV_MCP` | (local path) | Folder of `tradingview-mcp-main`, used by `tv/*.mjs` |
| `JARVIS_TV_PORT`, `JARVIS_TV_LAYOUT` | `9222`, `Main` | TradingView debug port and the layout Jarvis draws on |
| `JARVIS_TRADES_DEBUG` | off | Log the watcher's push events to stderr |

## Internet tools

| Tool | Source | Key |
|---|---|---|
| `search`, `read_page` | Tavily | `tavily_api_key` |
| `places` | Google Places API (New) | `google_places_api_key` |
| `weather` | Open-Meteo | none |
| `browser_*` | Playwright headless Chromium, no logins. Clicks and typing need approval. One-time setup: `uv run python -m playwright install chromium` | none |
| Fallback | Claude Code's WebSearch / WebFetch | — |

## Commands

    uv run pytest                                   # tests
    uv run python scripts/sdk_smoke.py --runs 5     # SDK on the Pro plan, with timings
    uv run python scripts/voice_e2e.py --interrupt [--mode hands-free]   # voice timings
