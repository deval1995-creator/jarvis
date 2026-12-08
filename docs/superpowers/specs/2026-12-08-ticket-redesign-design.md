# Ticket redesign: tiles, quick stops, countdown, price bar, and why it's off

Date: 2026-12-08. Status: approved approach (Core works out the reason); design awaiting approval.

## Why

The entry ticket is used in the first minutes after 09:30, when reading speed matters. Today the prices sit
in a small list above two plain buttons, the stop % is a number box that wraps onto its own line, the
preview vanishes at 10 s without warning, it shows the targets only as prices, and when it can't be used
the buttons just go grey with no reason. The goal: read it at a glance, see exactly what a Confirm would do,
and always know why it's off.

## Goals

1. **Two price tiles** replace the quote list and the CALL/PUT buttons. Each shows the side (CALL green edge,
   PUT red edge), the contract the Core would buy (today's highest ask from $2.50 to $3.30), bid / ask and
   the spread. Clicking a tile opens the preview, exactly as the button does now. A side with no contract
   in the band shows the Core's text (e.g. "no call at $2.50-$3.30") and can't be clicked.
2. **Stop % as three choices**: 10 · 15 · 20, with the config default selected. If the config default
   isn't one of them it's shown as a fourth choice. No free typing.
3. **A 10-second countdown** on the preview: a thin bar that drains, plus seconds left. It ends when the
   token dies (the existing 10 s timer); nothing about the token changes.
4. **The preview as a price bar**: stop, entry (ask), target A, target B on one line, with dollar amounts:
   stop −risk (both contracts, the Core's figure), A +(A − ask) × 100 (one contract), B +(B − ask) × 100
   (one contract). Live re-pricing updates the bar as it does the numbers today. A large Confirm button in
   the side's colour ("CONFIRM CALL"), a small Cancel.
5. **Why it's off**: the Core works out the reason with the same check Confirm runs (`_refusal`), and
   sends it in the ticket status as `blocked` (text, or null). When set, the tiles grey out and one line
   shows the reason instead of the stop row. The page never guesses a reason itself.

## Non-goals

- No change to buying: two clicks, the 10 s single-use token, the 5% move check, every rule re-checked on
  Confirm, always 2 contracts, the $2.50-$3.30 band, the exits priced from the fill.
- No keyboard shortcuts, sounds or daily tally (suggestions 5, 7-11 not picked).
- The "managing" view (orders Jarvis is working) keeps its current look.

## Anti-goals

- A reason on screen that differs from what Confirm would say.
- The ticket offering a buy the Core would refuse, or hiding one it would allow.
- Anything that makes the click target move while aiming (tiles keep their size when prices change).

## Constraints

- Shared code: `core/static/ticket.js` drives both the HUD's Ticket panel and the small always-on-top
  window (`/ticket`, 340 × 380). Both must look right; the window may grow a little if needed.
- Styles: HUD in `core/static/hud.css` (`.ticket …`), window in `core/static/ticket.html`. Theme colours:
  green #3ddc97, red #ff6b6b, amber #ffb547, accent #5cc8ff.
- The Core change needs a live Core restart: only after a read-only flat check and Deval's OK.
- Public repo: no personal details. The LLM never places orders (unchanged: no tool for this).

## Approaches (for the reason, item 5)

- **Core works out the reason (picked).** `trades.status()` adds `ticket.blocked` from the same rule check
  Confirm uses. One source of truth; costs a small Core change and a restart.
- Page guesses from what it knows (flat, IBKR link, clock). No restart, but misses "entry already working"
  and "reading out of date", and is a second copy of the rules that can drift.

## Decided

- `TradeDesk` gets a public `blocked(snap, now, pending, ibkr) -> str | None` that returns `_refusal(...)`;
  `trades.status()` puts it in `ticket.blocked`. The status is already broadcast on every reading (~20 s)
  and on changes; the 09:30 / exit-time edges are picked up by the page asking again each minute.
- Dollar figures and the countdown are computed in the page from the preview's own fields (pure functions,
  tested under Node like `hudlogic.js`).

## Left to the builder

- Exact tile sizes, the price bar's drawing (SVG or CSS), and spacing, within the theme.
- Whether the countdown shows seconds as text as well as the bar.
