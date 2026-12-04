# IBKR API entry: the ticket trades through IBKR directly, exits rest at IBKR

**Date:** 1 Dec 2026 · **Status:** approved by Deval, 1 Dec 2026 · **Supersedes:** `2026-11-30-split-bracket-entry-design.md`
(the TradingView split-bracket entry, which IBKR rejects)

## Change, 3 Dec 2026: his 2-contract rules

Always 2 contracts (no 3). Exits: `A {target +20%, stop -15%}`, `B {target +40%, stop -15%}`; when A's target fills, B's
stop moves to the entry price (`runner_be_offset` 0); B's target keeps resting; **no trail** (the trail sections below
are superseded). His own buy of 1 or 3: a -15% stop on each contract, no targets, and a warning. Same for the ticket,
TWS and TradingView buys (one trade manager). Time rules (10-minute limit, out by 10:45) come next.

**Ticket contract (3 Dec):** today's call/put with the highest ask from $2.50 to $3.30, never above $3.30. Asks come from
IBKR's live quotes (main login) for strikes ATM-3..ATM+10 (calls) and ATM-10..ATM+3 (puts), re-centred as QQQ moves;
TradingView's second user sends no option bid/ask. Confirm keeps the previewed contract and refuses if its ask left the
band or moved more than 5%.

## Why

The split-bracket entry (three 1-contract bracket buys through TradingView) failed live on 1 Dec 09:51: the first
buy filled, its bracket's sells went live, and IBKR rejected the other two buys ("Cannot have open orders on both
sides of the same US Option contract"). TradingView then reported all three as failed, so Jarvis said "Entry
refused" while Deval held a contract. TradingView can't express the order structure IBKR needs, so the ticket's
orders move to IBKR's own API.

What Deval wants is unchanged: one Confirm click buys 2 or 3 contracts at one price; PT1 and PT2 rest at IBKR (no
slippage, and they work even if Jarvis is down); break-even, the trail and the 15:30 exit behave as today; and he
keeps watching and adjusting everything in TradingView.

## Proven on the IBKR paper account (1 Dec 2026, TWS API, ib_async 2.1.0)

- A parent BUY with exits attached does **not** work: IBKR forces every attached exit to the parent's full quantity.
- What works: a **plain market BUY** (filled in 0.10–0.17 s), then right after the fill, **1-contract sell orders in
  linked one-cancels-all (OCA) groups**, accepted 0.3–0.5 s after the fill, no "uncovered" or "both sides" reject:
  `A {PT1 limit, stop}`, `B {PT2 limit, stop}` (3 contracts only), `C {runner stop}`.
- A PT fill cancels only its own stop; the other groups are untouched. A stop hit before PT1 fills all three stops
  together (all at 1.16, ~1 s) and cancels PT1 and PT2: the whole position closes. Stops can be raised (modify) freely.
- The runner can become an IBKR **trailing stop** (TRAIL, 10%): IBKR trails and triggers it by itself (at 1% it sold
  0.98 after a 0.99 high). But IBKR won't change a STP into a TRAIL, and a TRAIL added to the stop's OCA group dies
  when the old stop is cancelled; so the switch is **cancel the stop, then place the trail** (0.05 s apart in the test).
- Time exit (cancel the stop, sell at market) took 0.31 s.
- IBKR's price protection **cancels** a limit moved far through the market (it doesn't fill it).
- Changing an order that just filled returns "Order is already filled" / "Cannot modify a filled order".
- Stops need live data at IBKR to trigger (the paper account without data never triggered).
- The API does not report a TRAIL order's current stop price.
- "Adjustable stops" (IBKR switching a stop to a trail by itself at a price) don't work on standalone orders.

## Decisions made with Deval

- **IBKR API, two usernames.** Jarvis connects to **IB Gateway logged in with Deval's main username**; TradingView's
  IBKR connection moves to a **second username** on the same account, so he still sees and can move every order
  there. (IBKR allows one session per username.) Consequence: logging the main username into anything else (TWS,
  the IBKR mobile app, a second Gateway) disconnects Jarvis; Jarvis must say so at once. Development and testing
  use the **paper account** (TWS paper, port 7497).
- **IBKR does the trailing:** Jarvis switches the runner to an IBKR 10% trailing stop once (when the bid reaches
  +20%); IBKR trails it from there.
- Everything else is as already decided for the ticket: HUD button only (no voice entry, no Claude tool), market
  entry, stop 15% below the price by default (changeable on the ticket), 2 or 3 contracts, today's ATM QQQ option.

## Approaches considered

1. **Jarvis switches the runner to an IBKR trail once (chosen).** Everything rests at IBKR except two moments
   Jarvis handles: raising stops after PT1/PT2, and the switch to the trail. Cost: ~0.05–0.3 s without a runner stop
   during the switch.
2. **Jarvis trails in software (as the RuleBook does today).** Stop moves on every new high; depends on Jarvis
   being up the whole time. Rejected: Deval wants IBKR to trail.
3. **IBKR adjustable stop (fully automatic).** Rejected: not usable on standalone orders (tested).

## Goals, non-goals, anti-goals

- **Goals:** one Confirm buys 2 or 3 at one price; PT1/PT2 and all stops rest at IBKR within ~0.5 s of the fill;
  break-even, lock, trail and the 15:30 exit as today; Jarvis's announcements and the Ticket window show it all;
  the orders show in TradingView as normal IBKR orders.
- **Non-goals:** trades he enters himself WITH his own stop or target (they stay on the RuleBook through
  TradingView, unchanged); any symbol other
  than today's QQQ options; voice or LLM entry; limit entries; automatic IB Gateway login.
- **Anti-goals:** buying without that one Confirm (Jarvis adds exits to his own buys, never buys); ever re-sending a buy after an unclear result; sell orders that
  can exceed the position; contracts left without a stop without Jarvis saying so loudly; trading the live account
  when the config says paper (or the reverse).

## How it works

### Connection (`core/ibkr.py`, new)

- `ib_async` in the Core's own asyncio loop (no Node process). Settings in `%LOCALAPPDATA%\Jarvis\trade_rules.json`:
  `"ibkr": {"enabled": false, "host": "127.0.0.1", "port": 4001, "client_id": 7, "account": "<id>", "live": false}`.
  Repo default: disabled.
- On connect Jarvis checks the account it sees is `account`, and that it is a paper account (`DU…`) unless
  `live: true`. Mismatch = no orders, and it says so.
- Reconnects on its own; the ticket and the Ticket window show "IBKR: connected / not connected"; no entries while
  not connected. A lost connection mid-trade is announced (the exits keep working at IBKR).
- Every order Jarvis places carries `orderRef = "jarvis"` and an OCA group name tagged with the trade.

### Entry (ticket, on Confirm)

Same ticket and preview as today (CALL/PUT, 2|3, stop %, prices from TradingView's ask). The checks move to the
IBKR account: connected, right account, market day 09:30 to the time exit, **no QQQ option position and no working
QQQ option order in the IBKR account**, no entry in progress. Then:

1. **BUY n at market** (plain, nothing attached). Wait for the fill (IBKR order events; give up after 5 s:
   cancel what's unfilled, keep what filled).
2. **Exits, at once, from IBKR's average fill price** `avg` (stop % as ticketed, PT1 +10%, PT2 +20%, prices
   rounded to the cent like today), 1 contract each:
   - 3 filled: `A {PT1, stop}`, `B {PT2, stop}`, `C {runner stop}`
   - 2 filled: `A {PT1, stop}`, `C {runner stop}`
   - 1 filled (partial fill): `C {stop}` only (the RuleBook's 1-contract rule: stop + time exit)
3. Confirm all exits were accepted; announce "You're in, sir: 3 at 2.64. Stop 2.24, PT1 2.91, PT2 3.17."
   If an exit is rejected: retry once; if still rejected, say loudly which contracts have no stop.

### Manual entry: Deval buys himself, Jarvis adds the exits

Deval may also buy 2 or 3 contracts himself (TradingView, second username) with **no target and no stop**. Jarvis sees
the new position through the API (account-wide positions, orders and executions) and adds the same exits itself,
automatically, no click:

- Only when **all** hold: today's QQQ option, long 1–3 contracts, opened today in the session before the time exit,
  and **no working sell order on that contract** (his own stop or target = he's managing it; Jarvis leaves it to
  him and the RuleBook's arm offer, as today).
- **As fast as possible, push-driven:** Jarvis reacts to IBKR's pushed execution/position the instant his buy
  fills, with no fixed wait. It waits only while his buy order is visible with contracts still unfilled (counting the
  pushed executions too: the order's status can lag them by a few ms). It prices the exits from his fill price
  (the position's average cost if no execution arrived), stop at the ticket's default % (15%), places them exactly
  as for a ticket trade and announces it. Paper test 1 Dec: fill -> exits sent 5 ms -> all accepted 480 ms
  (**485 ms total**):
  "Sir, I've protected your 3 at 2.64: stop 2.24, PT1 2.91, PT2 3.17."
- From then on it's managed exactly like a ticket trade (table below).
- 1 contract: stop only (+ time exit). More than 3: Jarvis doesn't touch it and says so.
- **Only a BUY fill opens a trade to protect.** Paper prototype bug (1 Dec 15:07): it treated its own PT1 sale (3 -> 2)
  as a new position and added a second set of exits, twice, leaving 4 stops on 1 contract (IBKR accepted them all, so
  IBKR will NOT stop Jarvis over-covering). Rules: auto-protect triggers only on his BUY executions into a position
  that had no Jarvis exits; a position that goes DOWN is never "new"; Jarvis's own exits (orderRef) count as exits;
  and before placing anything Jarvis checks that its working stops on the contract would not exceed what he holds
  (at most one stop per contract held).
- **Caveat for Deval:** once Jarvis's sells are working, IBKR rejects any further buy on that contract ("both sides"
  rule), so he should buy all his contracts in one order. If he adds later anyway and IBKR rejects it, Jarvis says why.
- Setting: `"ibkr": {"auto_protect": true}`; off = Jarvis never adds exits to trades he enters himself.
- **How his buy is seen (paper, 2 Dec):** an API client other than 0 never receives the fills of orders he types in TWS,
  and his TradingView orders come from another username. What every client does receive is the account's **position
  changes**. So: a rise in his position in today's QQQ option (1-3 contracts, no Jarvis trade) makes Jarvis read ALL
  open orders (`need_orders`), then protect at IBKR's average cost unless he has his own sell order on it or his buy
  is still filling. Jarvis also connects as **client 0** (`client_id: 0`, with auto-open-orders), so his TWS fills
  arrive at once too; whichever comes first protects, never twice.
- **Guards (2 Dec 15:38, a stale fill priced exits at 1.17 for a 0.53 buy and the stops sold at once):** the entry
  price from counted fills is checked against IBKR's average cost (more than 5% apart: IBKR's is used, and Jarvis says
  so); and a starting stop at or above the known bid is never placed: Jarvis says the entry price looks wrong instead.

### Management (`core/ibkr_trade.py`, new engine; replaces `core/split_rules.py`)

Driven by IBKR's order and fill events, plus TradingView's bid for the trail start:

| Event | Jarvis does |
|---|---|
| PT1 fills (IBKR cancels stop A) | raise the other stops to break-even (`avg + 0.03`) |
| PT2 fills (IBKR cancels stop B) | runner: cancel its stop, place IBKR TRAIL 10% with the floor at +10% (see below) |
| 2 contracts: bid reaches +20% after PT1 | runner: same switch to the trail |
| Any stop fills | the rest keeps working; when flat, announce the result |
| 15:30 ET (30 min before an early close) | cancel every exit, then sell what's left at market |
| Deval moves or cancels an order himself (TradingView/TWS) | Jarvis stops managing that order and says so; warns if any contract is left with no stop |

**Trail floor:** today's rule is stop = max(+10%, high × 0.90). An IBKR TRAIL alone would start at
high × 0.90 (+8% at a +20% high). Jarvis sets the TRAIL's initial stop (`trailStopPrice`) to the +10% lock, so it
starts there and only rises once high × 0.90 passes it. **Proven on paper 2 Dec 2026:** a TRAIL 10% with its starting
stop 2% under the bid sold when the bid touched that starting stop (0.47), while a plain 10% trail sat at 0.44.
(`trail_initial_ok: true`; set false to wait until +22.3% instead.)

Since the API doesn't report the trail's current level, Jarvis computes it (highest bid seen × 0.90, never below the
floor) for the Ticket window, labelled as an estimate.

### Failure handling

- **Never re-send a buy.** An unclear buy result (no answer, disconnect) = read IBKR's positions, orders and
  executions; whatever filled gets its exits; nothing is bought again.
- An action on an order that already filled ("already filled", "cannot modify a filled order") is treated as that fill.
- Stops are only ever raised; PT limits are never moved (so price protection can't cancel them).
- Core restart mid-trade: the plan is saved (as the split rules do today) and rebuilt from IBKR's open orders
  (`orderRef`, OCA groups), positions and today's executions.
- **One fixed client id.** IBKR only lets the API client that placed an order change or cancel it (another client
  gets "OrderId … not found", seen in the paper tests). Jarvis always connects with the same `client_id`, so after a
  restart it can still manage its orders. It never changes or cancels his orders.
- **Leftover exits are cancelled at once.** If the position goes to 0 by any sale that isn't the last Jarvis exit
  (he sells himself, 1 Dec 15:15), Jarvis cancels every exit it still has on that contract: a lone stop or PT on a
  flat contract would open a short. If he sells part of it himself, Jarvis cancels exits so its stops never exceed
  what he holds (PT2's group first, then PT1's; the runner's stop stays).
- **Never wait inside an IBKR callback.** A wait inside ib_async's event handling froze the paper prototype; all
  waiting happens in Jarvis's own tasks.
- **The order status can lag its executions by a few ms**: fills are counted from executions, not the order status.
- **IBKR down / restarting** (IB Gateway's daily restart; paper TWS also needs its disclaimer accepted after a
  restart before the API connects): Jarvis retries every few seconds, says "IBKR not connected", refuses entries,
  and reconciles everything from IBKR's orders, positions and executions when it's back.
- **QQQ's own price:** the API has no live QQQ stock quote without an extra IBKR subscription; the ATM strike keeps
  coming from TradingView's QQQ price (as today). Option bid/ask come from IBKR (live) or TradingView.
- **Stop slippage is accepted:** stops stay plain stop orders (paper: 3 c and 10 c in fast drops).
- IBKR connected but TradingView down: exits all still work; only the trail switch (needs the bid) waits, using
  IBKR's own option quote if available, and Jarvis says it can't see prices.

### What Deval sees

- **TradingView:** its IBKR connection (second username) shows the position and every Jarvis order on the chart as usual
  (to be confirmed on the first day with the second username).
- **Ticket window / HUD:** IBKR connection status; the trade's orders (PT1, PT2, stops, trail estimate) and fills.
- **Announcements:** as today ("PT1 sold 1 at 2.91, stop to 2.67", "Runner trailing at IBKR", "Closed: +$84").

### What changes in Jarvis

- **New:** `core/ibkr.py` (connection, account guard, order helpers), `core/ibkr_trade.py` (the trade engine).
- **Changed:** `core/trade_entry.py` (checks against the IBKR account; builds the IBKR entry);
  `core/trades.py` (routes the ticket to the IBKR engine; the RuleBook must ignore the ticket trade's position);
  `core/static/ticket.js` (IBKR status, orders, trail estimate); `pyproject.toml` (`ib_async` pinned);
  README (IB Gateway + second username setup).
- **Removed:** the TradingView entry path: `enter` in `tv/trades.mjs`, `core/split_rules.py` and their tests.
  `tv/trades.mjs` keeps streaming positions and quotes; the RuleBook keeps managing trades he enters himself.

## Testing

1. Unit tests for the engine with a fake IBKR (fills, partial fills, rejects, already-filled, reconnect, restart,
   his manual changes, time exit, both sizes).
2. Paper account through Jarvis itself (TWS paper, 7497), during market hours: 2 contracts, then 3, every step
   including the trail switch and the 15:30 exit (with `exit_at` set earlier for the test, then removed).
3. Live: main username in IB Gateway, second username in TradingView, `live: true`, **one 2-contract trade** with Deval watching; then 3.

## Left to the builder

Module boundaries inside the two new files; event plumbing between ib_async and the existing broadcast/announce
code; the exact wording of announcements (in the style of today's); how the Ticket window lays out the order list.
