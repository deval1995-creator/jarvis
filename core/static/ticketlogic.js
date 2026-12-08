// The entry ticket's arithmetic, kept free of the page so it can be tested under Node (tests/js/ticketlogic.test.mjs).
// Display only: every price and rule that matters is the Core's (core/trade_entry.py); nothing here decides a buy.
(function () {
  const num = (x) => typeof x === "number" && isFinite(x);

  // The stop % choices: 10 · 15 · 20, plus the configured default if it isn't one of them.
  function stopChoices(defaultPct) {
    const out = [10, 15, 20];
    if (num(defaultPct) && !out.includes(defaultPct)) out.push(defaultPct);
    return out.sort((a, b) => a - b);
  }

  // Dollars at each level of a preview: the stop loses the Core's risk figure (both contracts);
  // target A and target B each close one contract.
  function legs(t) {
    const ask = t && t.ask, gain = (px) => (num(px) && num(ask) ? Math.round((px - ask) * 100) : null);
    const p = (x) => (num(x) ? x : null);
    return {
      stop: { px: p(t && t.stop), usd: num(t && t.risk) ? -Math.round(t.risk) : null },
      entry: { px: p(ask) },
      a: { px: p(t && t.pt1), usd: gain(t && t.pt1) },
      b: { px: p(t && t.pt2), usd: gain(t && t.pt2) },
    };
  }

  // Where each level sits on a bar from the stop (0) to target B (1).
  function barPos(t) {
    if (!t || ![t.ask, t.stop, t.pt1, t.pt2].every(num) || t.pt2 <= t.stop) return null;
    const f = (x) => Math.min(1, Math.max(0, (x - t.stop) / (t.pt2 - t.stop)));
    return { stop: 0, entry: f(t.ask), a: f(t.pt1), b: 1 };
  }

  // The preview's token lasts 10 s: whole seconds left and the fraction left.
  function countdown(startMs, nowMs, ttlMs = 10000) {
    const left = Math.max(0, ttlMs - (nowMs - startMs));
    return { left: Math.ceil(left / 1000), frac: left / ttlMs };
  }

  const spread = (q) => (q && num(q.bid) && num(q.ask) ? Math.round((q.ask - q.bid) * 100) / 100 : null);

  globalThis.JarvisTicketLogic = { stopChoices, legs, barPos, countdown, spread };
})();
