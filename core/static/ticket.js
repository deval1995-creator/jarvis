// The entry ticket: a CALL tile and a PUT tile (the contract the Core would buy, bid / ask, spread), the stop %
// as quick choices, then a preview card with a 10 s countdown, a price bar (stop · entry · A · B, with dollars)
// and Confirm (Jarvis buys through the IBKR API, then places one target/stop pair per contract). Shared by the
// HUD's Ticket panel and the small always-on-top window (/ticket), so both run the same code against the same
// endpoints. Every rule is checked again on Confirm; when the Core says the ticket is off, it says why
// (status.ticket.blocked) and the page shows exactly that. Also shows the IBKR connection and the orders of the
// trade Jarvis is managing there. Arithmetic: ticketlogic.js.
(function () {
  const T = window.JarvisTicketLogic;
  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }
  const px = (x) => x == null ? "–" : x.toFixed(2);
  const usd = (x) => x == null ? "–" : (x < 0 ? "−" : "") + "$" + Math.abs(Math.round(x)).toLocaleString();
  const signed = (x) => x == null ? "" : (x > 0 ? "+" : "") + usd(x);
  const short = (name) => String(name || "").replace(/ \(today\)$/, "");
  const entering = (r) => `Entering… ${r.n0} × ${r.name || r.symbol || "contract"}`;
  const TTL = 10000;  // the preview's token lasts 10 s (core/trade_entry.py)

  // api: (path, opts) => Promise<json>, with the token. box: the element the ticket lives in.
  window.JarvisTicket = function (api, box) {
    let timer = null, tickT = null, built = false, live = null;  // live: the open card, re-priced each second
    let seq = 0;  // previews in flight: only the newest may open a card, and never while the ticket is off
    let stopPct = null, off = true;
    const qty = 2;  // his rules: always 2 contracts
    const parts = {}, tiles = {};

    function close() {
      clearTimeout(timer); clearInterval(tickT); timer = tickT = null; live = null; seq++;
      parts.card.replaceChildren(); box.classList.remove("previewing");
    }

    const go = (s) => async () => {
      close(); parts.err.textContent = "";
      const mine = ++seq;
      const body = { side: s, qty }; if (stopPct != null) body.stop_pct = stopPct;
      try {
        const t = await api("/api/trade_ticket", { method: "POST", body: JSON.stringify(body) });
        if (mine !== seq || off) return;  // a newer click (or the ticket going off) replaced this preview
        if (t.error) { parts.err.textContent = t.error; return; }
        show(t, s);  // the card's side is the side this token was made for
      } catch (e) { parts.err.textContent = e.message; }
    };

    function tile(s) {
      const b = el("button", "t-tile " + s);
      b.type = "button";
      const head = el("span", "t-side", s.toUpperCase());
      const name = el("span", "t-name", "no price yet");
      const ba = el("span", "t-ba", "– / –");
      const sp = el("span", "t-sp", "");
      b.append(head, name, ba, sp);
      b.onclick = go(s);
      return tiles[s] = { b, name, ba, sp, priced: true };
    }

    function build(st) {
      built = true;
      parts.ibkr = el("div", "t-ibkr");
      parts.tiles = el("div", "t-tiles");
      parts.tiles.append(tile("call").b, tile("put").b);
      parts.stopRow = el("div", "t-row t-stops");
      const d = st.ticket && st.ticket.stop_pct_default;
      stopPct = typeof d === "number" ? d : null;  // null: let the Core use its default
      parts.stopRow.append(el("span", "", "Stop"));
      parts.stopBtns = T.stopChoices(stopPct).map((v) => {
        const b = el("button", "t-stop" + (v === stopPct ? " sel" : ""), v + "%");
        b.type = "button";
        b.onclick = () => { stopPct = v; parts.stopBtns.forEach((x) => x.classList.toggle("sel", x === b)); };
        return b;
      });
      parts.stopRow.append(...parts.stopBtns, el("span", "t-qty", "2 contracts"));
      parts.why = el("div", "t-why");
      parts.why.hidden = true;
      parts.card = el("div");
      parts.err = el("div", "t-err");
      parts.msg = el("div", "t-msg");
      parts.orders = el("div", "t-orders");
      box.append(parts.ibkr, parts.tiles, parts.stopRow, parts.why, parts.card, parts.err, parts.msg, parts.orders);
    }

    // the price bar: stop · entry · A · B along one line, dollars under A, B and the stop
    function drawBar(bar, t) {
      const pos = T.barPos(t), l = T.legs(t);
      bar.replaceChildren();
      if (!pos) { bar.append(el("div", "t-bar-none", "Prices unavailable")); return; }
      const track = el("div", "t-track");
      const fill = el("div", "t-fill"); fill.style.left = pos.entry * 100 + "%"; fill.style.right = "0";
      const loss = el("div", "t-loss"); loss.style.left = "0"; loss.style.width = pos.entry * 100 + "%";
      track.append(loss, fill);
      for (const [k, label, cls, money] of [["stop", "stop", "bad", l.stop.usd], ["entry", "entry", "", null],
                                            ["a", "A", "good", l.a.usd], ["b", "B", "good", l.b.usd]]) {
        const m = el("div", "t-mark m-" + k + (cls ? " " + cls : ""));
        m.style.left = pos[k] * 100 + "%";
        m.append(el("i"), el("span", "t-lbl", label), el("span", "t-px", px(l[k].px)));
        if (money != null) m.append(el("span", "t-usd", signed(money)));
        track.append(m);
      }
      bar.append(track);
    }

    function show(t, side) {
      close();
      const card = el("div", "t-card " + side);
      const head = el("div", "t-chead");
      const left = el("span", "t-left", "10s");
      head.append(el("span", "t-title", `${side.toUpperCase()} · ${t.qty} × ${short(t.name || t.symbol)}`), left);
      const clock = el("div", "t-clock"), drain = el("div", "t-drain");
      clock.append(drain);
      const bar = el("div", "t-bar");
      const ba = el("div", "t-cba", `Bid / Ask ${px(t.bid)} / ${px(t.ask)}`);
      const warn = el("div", "t-err");
      const btns = el("div", "t-btns");
      const ok = el("button", "t-confirm " + side, `CONFIRM ${side.toUpperCase()}`), no = el("button", "t-cancel", "Cancel");
      ok.type = no.type = "button";
      no.onclick = () => close();
      ok.onclick = async () => {
        ok.disabled = true; no.disabled = true; if (live) live.sent = true;  // one post per token
        try {
          const res = await api("/api/trade_ticket/confirm", { method: "POST", body: JSON.stringify({ token: t.token }) });
          close(); if (!res.ok) parts.err.textContent = res.error || "Not placed.";
        } catch (e) { close(); parts.err.textContent = e.message; }
      };
      btns.append(ok, no);
      drawBar(bar, t);
      live = { token: t.token, bar, ba, warn, ok };
      card.append(head, clock, bar, ba, warn, btns);
      parts.card.append(card);
      box.classList.add("previewing");
      const start = Date.now();
      const tick = () => {
        const c = T.countdown(start, Date.now(), TTL);
        drain.style.transform = `scaleX(${c.frac})`;
        left.textContent = c.left + "s";
        card.classList.toggle("late", c.left <= 3);
      };
      tick(); tickT = setInterval(tick, 100);
      timer = setTimeout(close, TTL);  // the token dies after 10 s
    }

    // the open card, from the Core's live re-pricing (what Confirm would place now)
    function track(tk) {
      const c = tk && tk.card;
      if (!live || !c || c.token !== live.token) return;
      drawBar(live.bar, c);
      live.ba.textContent = `Bid / Ask ${px(c.bid)} / ${px(c.ask)}`;
      live.warn.textContent = c.warn || "";
      if (!live.sent) live.ok.disabled = !!c.warn;
    }

    function quotes(tk) {
      const qs = (tk && tk.quotes) || [];
      for (const s of ["call", "put"]) {
        const q = qs.find((x) => x.side === s), t = tiles[s];
        if (!q) { t.name.textContent = "no price yet"; t.ba.textContent = "– / –"; t.sp.textContent = ""; t.priced = true; }
        else if (q.ask == null) { t.name.textContent = q.name; t.ba.textContent = "– / –"; t.sp.textContent = ""; t.priced = false; }
        else {
          t.name.textContent = short(q.name); t.ba.textContent = `${px(q.bid)} / ${px(q.ask)}`;
          const sp = T.spread(q); t.sp.textContent = sp == null ? "" : "spread " + sp.toFixed(2); t.priced = true;
        }
        t.b.disabled = off || !t.priced;  // a side with nothing in the band can't be previewed
        t.b.classList.toggle("unpriced", !t.priced);
      }
    }

    function ibkr(st) {
      const ib = st.ibkr || {}, link = ib.link || {};
      const up = link.state === "up" && link.account_ok;
      parts.ibkr.className = "t-ibkr " + (up ? "up" : "down");
      parts.ibkr.textContent = link.state === "off" ? "IBKR off"
        : up ? "IBKR ● connected" : `IBKR not connected${link.why ? " (" + link.why + ")" : ""}`;
      const os = ib.state === "managing" || ib.state === "entering" ? (ib.orders || []) : [];
      const rows = os.map((o) => {
        const r = el("div", "t-order");
        const price = o.type === "TRAIL" ? (ib.trail_est != null ? "≈" + px(ib.trail_est) : "trail") : px(o.price);
        r.append(el("span", "n", o.role), el("span", "p", price), el("span", "s", o.status || ""));
        return r;
      });
      if (ib.state === "managing" || ib.state === "entering") {
        rows.unshift(el("div", "t-title", `${ib.state === "entering" ? "Entering" : "Managing"} · ${ib.qty || 0} × ${ib.symbol || ""}`
          + (ib.avg != null ? ` @ ${px(ib.avg)}` : "")));
      }
      parts.orders.replaceChildren(...rows);
      return up;
    }

    // the Core's fast "ticket" message: just the prices (call, put, open card), up to 4 a second
    function prices(tk) { if (built) { quotes(tk); track(tk); } }

    // st: the Core's position status; flat: the account is readable and holds nothing
    return Object.assign(function render(st, flat) {
      if (!built) build(st);
      const r = st.rules || {}, ib = st.ibkr || {}, tk = st.ticket || {};
      const up = ibkr(st);
      const busy = !flat || !up || ib.state === "entering" || ib.state === "managing";
      // the Core's reason, when it sends one (an older Core doesn't: then it's off only when busy, as before)
      const blocked = typeof tk.blocked === "string" && tk.blocked ? tk.blocked : null;
      off = busy || !!blocked;
      box.hidden = false;
      box.classList.toggle("off", off);
      parts.why.textContent = blocked || "";
      parts.why.hidden = !blocked;
      parts.stopRow.hidden = !!blocked;
      parts.stopBtns.forEach((b) => { b.disabled = off; });
      quotes(st.ticket);
      track(st.ticket);
      if (off) close();
      parts.msg.textContent = r.state === "entering" && flat ? entering(r) : "";  // (old TradingView entries)
      if (off && !parts.msg.textContent) parts.err.textContent = "";
    }, { prices });
  };
})();
