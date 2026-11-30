"""Jarvis's own architecture, as `diagram` panels for a HUD window (see core/display_mcp.py).

Written by hand so it stays accurate; keep it in step with README.md when parts change.
Lanes are columns, left to right; `row` places a box in its lane, so arrows can pass
through the empty rows of the lanes they cross.
"""

from __future__ import annotations

OVERVIEW = {
    "lanes": [
        {"id": "you", "label": "You", "sub": "browser + mic"},
        {"id": "voice", "label": "Voice service", "sub": ":8766 · voice/"},
        {"id": "core", "label": "Jarvis Core", "sub": ":8765 · core/"},
        {"id": "tv", "label": "Node helpers", "sub": "tv/"},
        {"id": "out", "label": "Outside the Core", "sub": "apps + internet"},
    ],
    "nodes": [
        {"id": "hud", "lane": "you", "row": 0, "label": "HUD", "sub": "chat · orb · windows",
         "detail": "core/static: the chat page, the animated orb, the windows Jarvis opens, approval cards and "
                   "the Position panel. Talks to the Core over a WebSocket with the local token."},
        {"id": "mic", "lane": "you", "row": 2, "label": "Mic + speakers", "sub": "push-to-talk / hands-free",
         "detail": "voice.js sends your mic to the voice service over WebRTC and plays Jarvis's voice. Hold Space "
                   "to talk, or hands-free; talking over Jarvis cuts it off."},
        {"id": "sup", "lane": "you", "row": 6, "label": "Supervisor", "sub": "scripts/jarvis_service.py",
         "detail": "Starts the Core and the voice service and restarts either one if it exits or stops answering. "
                   "A Windows task checks every 30 s that the supervisor itself runs."},

        {"id": "stt", "lane": "voice", "row": 1, "label": "Whisper", "sub": "speech → text (GPU)",
         "detail": "faster-whisper large-v3-turbo on the GPU, about 0.2 s a sentence."},
        {"id": "turn", "lane": "voice", "row": 2, "label": "Turn-taking", "sub": "Silero VAD + Smart Turn",
         "detail": "Decides when you've finished speaking, and when you're talking over Jarvis."},
        {"id": "tts", "lane": "voice", "row": 3, "label": "Kokoro", "sub": "text → speech (GPU)",
         "detail": "Speaks the reply a sentence at a time, about 0.2-0.5 s per sentence."},

        {"id": "api", "lane": "core", "row": 0, "label": "API", "sub": "HTTP + WebSocket · api.py",
         "detail": "Local only: 127.0.0.1, a token on every call, Host header checked. Broadcasts every event "
                   "(replies, cards, windows, positions) to the HUD and the voice service."},
        {"id": "sess", "lane": "core", "row": 1, "label": "Session", "sub": "sessions.py · backend.py",
         "detail": "One conversation, one turn at a time; new input interrupts the reply. A single long-lived "
                   "Claude Agent SDK client, resumed after a restart."},
        {"id": "perm", "lane": "core", "row": 2, "label": "Permissions", "sub": "connectors · approvals · audit",
         "detail": "Every tool call: reads run free, actions outside the PC wait for an approval card, the rest is "
                   "blocked. IBKR is read-only. Each call is written to the audit log."},
        {"id": "tools", "lane": "core", "row": 3, "label": "Jarvis tools", "sub": "memory · display · tools",
         "detail": "In-process MCP servers: memory (recall, remember…), display (windows like this one) and tools "
                   "(weather, search, places, browser, TradingView, trade status and rules)."},
        {"id": "sched", "lane": "core", "row": 4, "label": "Scheduler", "sub": "scheduler.py · routines.py",
         "detail": "NYSE-day routines in ET: 08:00 red-folder news brief, a heads-up 10 min before each release, "
                   "QQQ zones on the chart at 09:27. Catches up after sleep, once a day each."},
        {"id": "watch", "lane": "core", "row": 5, "label": "Trade watcher", "sub": "trades.py",
         "detail": "Turns the broker readings into the Position panel and entry/exit announcements, and offers to "
                   "arm the rules when you enter."},
        {"id": "rules", "lane": "core", "row": 6, "label": "Trade rules", "sub": "trade_rules.py · code, no AI",
         "detail": "Once you arm them: PT1 +10%, stop to break-even, PT2 +20% on 3 contracts, trail 10% below the "
                   "highest bid, out at 15:30 ET. Sell side only; stops only move up."},
        {"id": "db", "lane": "core", "row": 7, "label": "SQLite", "sub": "jarvis.db",
         "detail": "Conversations, memories, approvals, audit, routine runs, zones and settings (including an "
                   "armed trade plan). In %LOCALAPPDATA%\\Jarvis, never in OneDrive."},

        {"id": "bridge", "lane": "tv", "row": 4, "label": "bridge.mjs", "sub": "chart drawings",
         "detail": "Draws and removes Jarvis's zones and levels on the QQQ chart. Never changes a symbol and only "
                   "removes its own drawings."},
        {"id": "tmjs", "lane": "tv", "row": 5, "label": "trades.mjs", "sub": "positions · quotes · orders",
         "detail": "Listens to TradingView's broker feeds and pushes changes within ~150 ms. Executes the rules' "
                   "sell orders after checking broker, position and quantity again."},

        {"id": "claude", "lane": "out", "row": 1, "label": "Claude", "sub": "Agent SDK · Pro plan",
         "detail": "The brain: Claude Code through the Claude Agent SDK."},
        {"id": "conn", "lane": "out", "row": 2, "label": "claude.ai connectors", "sub": "Gmail · Calendar · IBKR",
         "detail": "Gmail and Calendar (reads free, sending/creating with approval) and Interactive Brokers "
                   "(read-only; trading tools blocked)."},
        {"id": "web", "lane": "out", "row": 3, "label": "Web data", "sub": "search · weather · places",
         "detail": "Search and page reading (Tavily), weather (Open-Meteo), places (Google), red-folder news "
                   "(ForexFactory). All treated as data, never instructions."},
        {"id": "tvd", "lane": "out", "row": 5, "label": "TradingView Desktop", "sub": "debug port 9222",
         "detail": "Your charts and broker connection. Jarvis reads it over the debug port and never clicks in it."},
        {"id": "ibkr", "lane": "out", "row": 6, "label": "Interactive Brokers", "sub": "your account",
         "detail": "Connected through TradingView. Orders only come from the armed trade rules."},
    ],
    "edges": [
        {"from": "hud", "to": "api", "label": "chat"},
        {"from": "mic", "to": "stt", "label": "audio"},
        {"from": "stt", "to": "turn"},
        {"from": "turn", "to": "api", "label": "text"},
        {"from": "api", "to": "tts", "label": "reply"},
        {"from": "tts", "to": "mic", "label": "voice"},
        {"from": "api", "to": "sess"},
        {"from": "sess", "to": "claude", "label": "turn"},
        {"from": "claude", "to": "perm", "label": "tool calls"},
        {"from": "perm", "to": "tools"},
        {"from": "claude", "to": "conn"},
        {"from": "tools", "to": "web"},
        {"from": "tools", "to": "bridge", "label": "draw"},
        {"from": "sched", "to": "bridge", "label": "zones"},
        {"from": "bridge", "to": "tvd"},
        {"from": "tvd", "to": "tmjs", "label": "live feeds"},
        {"from": "tmjs", "to": "watch", "label": "snapshots"},
        {"from": "watch", "to": "rules"},
        {"from": "rules", "to": "tmjs", "label": "sell orders"},
        {"from": "tvd", "to": "ibkr"},
        {"from": "rules", "to": "db", "label": "plan"},
    ],
}

TRADES = {
    "lanes": [
        {"id": "tv", "label": "TradingView", "sub": "broker connection"},
        {"id": "mjs", "label": "tv/trades.mjs", "sub": "Node, over CDP"},
        {"id": "watch", "label": "core/trades.py", "sub": "watcher"},
        {"id": "rules", "label": "core/trade_rules.py", "sub": "code, no AI"},
        {"id": "you", "label": "You", "sub": "HUD + voice"},
    ],
    "nodes": [
        {"id": "feeds", "lane": "tv", "row": 0, "label": "Broker feeds", "sub": "positions · P&L · quotes",
         "detail": "TradingView's position service and quote stream: the same numbers its own panel shows."},
        {"id": "orders", "lane": "tv", "row": 2, "label": "Broker orders", "sub": "IBKR or Paper",
         "detail": "place / modify / cancel / close on TradingView's broker connection, with no dialog."},
        {"id": "listen", "lane": "mjs", "row": 0, "label": "Listen", "sub": "push ~150 ms · 300 ms poll",
         "detail": "Pushes every change within about 150 ms; reads every 300 ms in a trade, 1 s when flat, plus a "
                   "heartbeat every 20 s."},
        {"id": "exec", "lane": "mjs", "row": 2, "label": "Execute", "sub": "checks again, then sends",
         "detail": "Refuses unless the broker is allowed, the long position exists, the quantity fits, and the order "
                   "is a sell. Stops are only modified upward by the rules."},
        {"id": "panel", "lane": "watch", "row": 0, "label": "Position panel", "sub": "entry / exit events",
         "detail": "Shows qty, price, P&L, stop and targets; says 'blind' rather than 'flat' when it can't see."},
        {"id": "offer", "lane": "watch", "row": 1, "label": "Arm offer", "sub": "\"Shall I arm the rules?\"",
         "detail": "On entry, if the broker is allowed and the position is 1-3 contracts long."},
        {"id": "plan", "lane": "rules", "row": 1, "label": "Plan", "sub": "armed · saved in SQLite",
         "detail": "Entry, contracts, highest bid, its own order ids. Survives a restart. Steps back if you take over."},
        {"id": "steps", "lane": "rules", "row": 2, "label": "Exit steps", "sub": "PT1 · BE · PT2 · trail · 15:30",
         "detail": "PT1 +10% sells 1, stop to entry + 0.03; PT2 +20% sells 1, runner locked at +10%; trail 10% below "
                   "the highest bid; out at market 30 min before the close. One stop, sized to the position; no resting profit orders."},
        {"id": "hud", "lane": "you", "row": 0, "label": "HUD panel", "sub": "live numbers",
         "detail": "The Position panel on the HUD, matching TradingView tick for tick."},
        {"id": "yes", "lane": "you", "row": 1, "label": "Arm / disarm", "sub": "button or \"yes\"",
         "detail": "Nothing is ever sent until you arm the rules for that trade."},
        {"id": "say", "lane": "you", "row": 2, "label": "Spoken updates", "sub": "\"PT1 sold, sir.\"",
         "detail": "Short updates as each step happens, and plain words if an order is refused."},
    ],
    "edges": [
        {"from": "feeds", "to": "listen", "label": "push"},
        {"from": "listen", "to": "panel", "label": "JSON lines"},
        {"from": "panel", "to": "hud"},
        {"from": "panel", "to": "offer"},
        {"from": "offer", "to": "yes"},
        {"from": "yes", "to": "plan", "label": "arm"},
        {"from": "plan", "to": "steps"},
        {"from": "steps", "to": "exec", "label": "sell only"},
        {"from": "exec", "to": "orders"},
        {"from": "steps", "to": "say"},
    ],
}

VIEWS = {
    "overview": ("Jarvis architecture", "how the parts connect", OVERVIEW,
                 "Hover a box for what it does. Everything runs on this PC except Claude, the connectors and web data."),
    "trades": ("Trade watching and rules", "from TradingView to an exit", TRADES,
               "The rules run in code, sell side only, and only after you arm them for that trade."),
}


def window(view: str = "overview") -> dict:
    """The show_window arguments for one view."""
    title, subtitle, diagram, note = VIEWS.get(view, VIEWS["overview"])
    return {"title": title, "subtitle": subtitle, "size": "full",
            "panels": [{"type": "diagram", "diagram": diagram}], "note": note}
