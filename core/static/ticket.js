// The entry ticket: CALL / PUT preview, then Confirm (Jarvis buys through the IBKR API, then places one
// target/stop pair per contract). Shared by the HUD's Position panel and the small always-on-top window
// (/ticket), so both run the same code against the same endpoints. Every rule is checked again on Confirm.
// Also shows the IBKR connection and the orders of the trade Jarvis is managing there.
(function () {
  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }
  const px = (x) => x == null ? "–" : x.toFixed(2);
  const usd = (x) => x == null ? "–" : (x < 0 ? "−" : "") + "$" + Math.abs(Math.round(x)).toLocaleString();
  const entering = (r) => `Entering… ${r.n0} × ${r.name || r.symbol || "contract"}`;

  // api: (path, opts) => Promise<json>, with the token. box: the element the ticket lives in.
  window.JarvisTicket = function (api, box) {
    let side = "call", timer = null, built = false, live = null;  // live: the open card's fields, re-priced each second
    const qty = 2;  // his rules: always 2 contracts
    const parts = {};

    function close() { clearTimeout(timer); timer = null; live = null; parts.card.replaceChildren(); }

    function build(st) {
      built = true;
      parts.quotes = el("div", "t-quotes");
      const row = el("div", "t-row");
      const stop = parts.stop = el("input");
      stop.type = "number"; stop.step = "0.5"; stop.min = "1"; stop.title = "Stop, % below the ask";
      const d = st.ticket && st.ticket.stop_pct_default;
      if (d != null) stop.value = d;
      const go = (s) => async () => {
        close(); side = s; parts.err.textContent = "";
        const body = { side: s, qty }; if (stop.value !== "") body.stop_pct = Number(stop.value);
        try {
          const t = await api("/api/trade_ticket", { method: "POST", body: JSON.stringify(body) });
          if (t.error) { parts.err.textContent = t.error; return; }
          show(t);
        } catch (e) { parts.err.textContent = e.message; }
      };
      const call = el("button", "primary", "CALL"), put = el("button", "primary", "PUT");
      call.onclick = go("call"); put.onclick = go("put");
      row.append(el("span", "", "Entry"), call, put, el("span", "", "2 ×"), el("span", "", "stop %"), stop);
      parts.card = el("div");
      parts.err = el("div", "t-err");
      parts.msg = el("div", "t-msg");
      parts.ibkr = el("div", "t-ibkr");
      parts.orders = el("div", "t-orders");
      box.append(parts.ibkr, parts.quotes, row, parts.card, parts.err, parts.msg, parts.orders);
    }

    function show(t) {
      close();
      const card = el("div", "t-card");
      const g = el("div", "pos-grid");
      const line = (k, v) => { const s = el("span", "v", v); g.append(el("span", "k", k), s, el("span", "d", "")); return s; };
      const f = { bidask: line("Bid / Ask", `${px(t.bid)} / ${px(t.ask)}`), stop: line("Stops", px(t.stop)),
        pt1: line("Target A", px(t.pt1)), pt2: line("Target B", px(t.pt2)), risk: line("Risk", usd(t.risk)) };
      const warn = el("div", "t-err");
      const btns = el("div", "t-row");
      const ok = el("button", "primary", "Confirm"), no = el("button", "", "Cancel");
      no.onclick = () => close();
      ok.onclick = async () => {
        ok.disabled = true; no.disabled = true; if (live) live.sent = true;  // one post per token
        try {
          const res = await api("/api/trade_ticket/confirm", { method: "POST", body: JSON.stringify({ token: t.token }) });
          close(); if (!res.ok) parts.err.textContent = res.error || "Not placed.";
        } catch (e) { close(); parts.err.textContent = e.message; }
      };
      btns.append(ok, no);
      live = { token: t.token, f, warn, ok };
      card.append(el("div", "t-title", `${side.toUpperCase()} · ${t.qty} × ${t.name || t.symbol}`), g, warn, btns);
      parts.card.append(card);
      timer = setTimeout(close, 10000);  // the token dies after 10 s
    }

    // the open card, from the Core's live re-pricing (what Confirm would place now)
    function track(tk) {
      const c = tk && tk.card;
      if (!live || !c || c.token !== live.token) return;
      live.f.bidask.textContent = `${px(c.bid)} / ${px(c.ask)}`;
      live.f.stop.textContent = px(c.stop); live.f.pt1.textContent = px(c.pt1); live.f.pt2.textContent = px(c.pt2);
      live.f.risk.textContent = usd(c.risk);
      live.warn.textContent = c.warn || "";
      if (!live.sent) live.ok.disabled = !!c.warn;
    }

    function quotes(tk) {
      const qs = (tk && tk.quotes) || [];
      parts.quotes.replaceChildren(...qs.map((q) => {
        const r = el("div", "t-quote " + q.side);
        r.append(el("span", "n", q.name), el("span", "p", `${px(q.bid)} / ${px(q.ask)}`));
        return r;
      }));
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

    // st: the Core's position status; flat: the account is readable and holds nothing
    // the Core's fast "ticket" message: just the prices (call, put, open card), up to 4 a second
    function prices(tk) { if (built) { quotes(tk); track(tk); } }

    return Object.assign(function render(st, flat) {
      if (!built) build(st);
      const r = st.rules || {}, ib = st.ibkr || {};
      const up = ibkr(st);
      const busy = !flat || !up || ib.state === "entering" || ib.state === "managing";
      box.hidden = false;
      quotes(st.ticket);
      track(st.ticket);
      box.querySelectorAll("button, input").forEach((n) => { if (!parts.card.contains(n)) n.disabled = busy; });
      if (busy) close();
      parts.msg.textContent = r.state === "entering" && flat ? entering(r) : "";  // (old TradingView entries)
      if (busy && !parts.msg.textContent) parts.err.textContent = "";
    }, { prices });
  };
})();
