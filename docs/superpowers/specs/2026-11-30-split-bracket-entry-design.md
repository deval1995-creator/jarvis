# Split-bracket entry: Jarvis places the trade, exits rest at IBKR

**Date:** 30 Nov 2026 · **Status:** awaiting Deval's approval · **Supersedes:** `2026-11-30-faster-profit-sale-design.md` (C), not built

## Why

Profit targets are taken by software today: when the bid reaches the target, Jarvis cuts the stop, waits for IBKR,
then sells at market. On the first live PT1 (30 Nov 10:15) that took 1.4 s and filled at 3.22 against a 3.25
target (bid 3.28 at the trigger). It also depends on Jarvis and TradingView being up at that moment.

IBKR rejects unlinked sell orders that add up to more than the position, so a resting PT limit can't sit beside a
stop for the whole position. A bracket's take-profit and stop are linked (one cancels the other), so one bracket per
contract lets every target rest at the exchange: no PT slippage, and the targets work even if Jarvis is down.
Placing 2-3 brackets by hand is slow and the fills can differ, so Jarvis places them all at once.

## Decisions made with Deval

- **Option 2:** Jarvis places the entry as one-contract bracket orders through TradingView's IBKR connection, only
  on Deval's confirmation. (The alternative, a second IBKR username with IB Gateway splitting a normal entry, was
  rejected for now: more setup and build.)
- **HUD button only** (no voice entry for now).
- **Market orders** for the entry.
- **Stop 15% below the fill by default**, changeable on the ticket; Deval may change the default later.
- **His stops stay draggable;** before PT1 Jarvis keeps the per-contract stops together.

## Goals, non-goals, anti-goals

- Goals: one confirm click enters 2 or 3 contracts at one price; PT1/PT2 rest at IBKR; break-even, trail and the
  15:30 exit behave as today.
- Non-goals: voice entry; IB Gateway / second username; any symbol other than QQQ options; stop-order slippage
  (stops stay stop-market).
- Anti-goals: Jarvis buying anything without that one confirm click; sell orders that could ever exceed the
  position; a failure that leaves contracts without a stop.

## The rule change (Jarvis now buys)

Jarvis may place an **entry** only when **all** hold, checked in Python and again in Node:
- Deval clicked **Confirm** on the HUD ticket in the last 10 s (one confirm = one entry; never replayed);
- QQQ options, today's expiry, 2 or 3 contracts, long only;
- market hours, before the 15:30 exit time;
- no open QQQ option position and no working entry already;
- the broker is on the allow-list (`trade_rules.json` `brokers`).

The LLM can never place an entry: there is no Claude tool for it, only the HUD button and its API endpoint.

## How it works

1. **Ticket (HUD):** CALL / PUT, contracts 2 | 3, stop % (default 15). Jarvis keeps today's ATM call and put
   (strike nearest QQQ's last price, $1 strikes) and their bid/ask updated every second, so the card is instant:
   ```
   Buy 3 × QQQ 656 Call (today)    ask 2.64
   Stop 2.24 (−15%)   PT1 2.91 · PT2 3.17 · runner trails
   Risk ≈ $120                      [ Confirm ]  [ Cancel ]
   ```
   Prices on the card use the ask; risk = (ask − stop) × contracts × 100.
2. **Send:** one market order per contract, all sent at once, each with brackets computed from the ask:
   - 2 contracts: #1 TP at PT1 + stop; #2 (runner) stop only.
   - 3 contracts: #1 TP at PT1 + stop; #2 TP at PT2 + stop; #3 (runner) stop only.
3. **After the fills:** Jarvis corrects every stop and TP to exact percentages of the real average fill (TradingView's
   average, which includes commissions, as today), and the rules are armed automatically.
   If fewer contracts filled than ordered, Jarvis re-plans for what filled (1 = time exit only; 2 = PT1 + runner)
   and fixes the TPs to match.
4. **Before PT1:** Deval drags any stop line → Jarvis moves the other stops to the same price (~0.5 s).
   TP lines can be dragged too; each moves only its own contract and Jarvis leaves it.
5. **PT1 fills (at IBKR):** IBKR cancels that contract's stop by itself. Jarvis moves the remaining stops to
   entry + 0.03. **PT2 fills:** the runner's stop goes to +10%. Then the runner trails 10% below the highest bid
   once the bid has reached +20%, never below +10%, as today. Jarvis announces each step as today.
6. **After PT1, a stop Deval drags = takeover:** Jarvis steps back (today's rule).
7. **15:30 ET** (30 min before an early close): Jarvis cancels all remaining TPs and stops, then closes at market.
8. **Trades Deval enters himself** keep today's flow (offer to arm; software PTs).

## Failure handling

- An entry order rejected → the others still count; Jarvis re-plans (step 3) and says what filled.
- No fill within 5 s (market orders should fill at once) → cancel what's still working, say so.
- A stop or TP correction refused → the bracket keeps its ask-based price (close to right); Jarvis says so.
- Jarvis or TradingView down after entry → TPs and stops keep working at IBKR; break-even/trail/15:30 resume when
  Jarvis is back (the plan is saved, as today).

## Rollout

1. TradingView **Paper Trading**: full runs with 2 and 3 contracts (Paper doesn't apply IBKR's uncovered rule, so it
   tests the mechanics only). Paper may not offer QQQ options (the 27 Nov tests used COINBASE:SOLUSD), so a
   test-only setting in `trade_rules.json` may allow one other symbol on Paper; it must never apply to IBKR.
2. **Live IBKR, 2 contracts:** proves IBKR accepts two brackets on one position, the stop sync and the TP correction.
3. Then 3 contracts.

## Left to the builder

- Finding the option's TradingView symbol (`OPRA:QQQ<yymmdd><C|P><strike>.0`) and confirming it resolves before
  showing the card.
- How the bracket's prices are passed in TradingView's `placeOrder` (`takeProfit` / `stopLoss` on the PreOrder) and
  how a bracket child is identified for later modification (`parentId`, `parentType`).
- Tests: the simulated broker gains linked brackets (a TP fill cancels its own stop) and entry orders.
