# Faster profit sale (approach C)

**Date:** 30 Nov 2026 · **Status:** awaiting Deval's approval

## Why

First live PT1 (30 Nov 10:15, 3 QQQ 655 puts): the bid hit 3.28 against a 3.25 target, but the sale filled at
3.22, 1.42 s after the trigger. Of that, 0.9 s was waiting for IBKR to confirm the stop change before the
market sale could be sent. Deval wants less PT slippage now, with split brackets (approach A) possibly later.

## Goals / non-goals

- Goal: cut the trigger-to-sale time, mainly by not waiting for the stop change's confirmation.
- Goal: measure it. The existing `PTn slippage:` log line stays, plus the time of each step.
- Non-goal: stop-order slippage (stop-market orders stay as they are; a guaranteed exit is worth 5-7 cents).
- Non-goal: resting profit orders at the exchange (that's approach A).
- Anti-goal: anything that leaves the remaining contracts without a stop, or that IBKR could see as uncovered.

## Approaches considered

- **A. Split brackets** (resting TPs at the exchange): the real fix, later; needs a different entry and a rules mode.
- **B. Direct IBKR API**: fastest and most capable, but needs IB Gateway, likely a second IBKR user, and days of work.
- **C. Faster software sale** (chosen by Deval, 30 Nov): same flow, steps overlapped.

## Design

1. **One combined command, `take_profit`**, sent to `tv/trades.mjs` instead of "modify, wait, then sell".
   Inside TradingView it starts the stop change (one contract fewer, raised to break-even or the lock), then sends
   the market sale of 1 after a short delay (`pt_overlap_ms`, default 150 ms) without waiting for IBKR to confirm
   the stop change. Node's "sells never exceed the position" check counts the stop at its new size.
2. **If IBKR rejects the sale** because it saw it before the stop change, the command waits for the stop change to
   finish and sends the sale once more. It reports success, or which step failed and IBKR's reason.
3. **If the stop change fails**, the sale can't have been accepted (IBKR would see 2 stops' worth of sells), so the
   existing recovery applies: the stop is left as it was, Jarvis says so, and retries after 30 s.
4. **Optional price floor, off by default:** `pt_floor` in `trade_rules.json` (e.g. 0.05) makes the sale a limit at
   target minus the floor instead of market. Off, because Deval chose to keep market sales and measure first.
5. **Timing in the log:** `PTn timing: stop change X s, sale Y s, retried yes/no`, next to the slippage line.

## Left to the builder

- The exact overlap delay is a guess; 150 ms is a starting point, adjustable in `trade_rules.json`.
- Tests: the simulated broker gains a "sale arrives before the stop change" mode, to exercise the retry.
