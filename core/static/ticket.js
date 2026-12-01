// The entry ticket: CALL / PUT preview, then Confirm (Jarvis places one bracket per contract).
// Shared by the HUD's Position panel and the small always-on-top window (/ticket), so both run the
// same code against the same endpoints. Every rule is checked again in the Core and in Node on Confirm.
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
    let side = "call", qty = 3, timer = null, built = false;
    const parts = {};

    function close() { clearTimeout(timer); timer = null; parts.card.replaceChildren(); }

    function build(st) {
      built = true;
      parts.quotes = el("div", "t-quotes");
      const row = el("div", "t-row");
      const qtyBtns = [2, 3].map((n) => {
        const b = el("button", n === qty ? "sel" : "", String(n));
        b.onclick = () => { qty = n; qtyBtns.forEach((x, i) => x.classList.toggle("sel", [2, 3][i] === n)); };
        return b;
      });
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
      row.append(el("span", "", "Entry"), call, put, el("span", "", "qty"), ...qtyBtns, el("span", "", "stop %"), stop);
      parts.card = el("div");
      parts.err = el("div", "t-err");
      parts.msg = el("div", "t-msg");
      box.append(parts.quotes, row, parts.card, parts.err, parts.msg);
    }

    function show(t) {
      close();
      const card = el("div", "t-card");
      const g = el("div", "pos-grid");
      const line = (k, v) => g.append(el("span", "k", k), el("span", "v", v), el("span", "d", ""));
      line("Ask", px(t.ask)); line("Stop", px(t.stop)); line("PT1", px(t.pt1));
      if (t.pt2 != null) line("PT2", px(t.pt2));
      line("Risk", usd(t.risk));
      const btns = el("div", "t-row");
      const ok = el("button", "primary", "Confirm"), no = el("button", "", "Cancel");
      no.onclick = () => close();
      ok.onclick = async () => {
        ok.disabled = true; no.disabled = true;  // one post per token
        try {
          const res = await api("/api/trade_ticket/confirm", { method: "POST", body: JSON.stringify({ token: t.token }) });
          close(); if (!res.ok) parts.err.textContent = res.error || "Not placed.";
        } catch (e) { close(); parts.err.textContent = e.message; }
      };
      btns.append(ok, no);
      card.append(el("div", "t-title", `${side.toUpperCase()} · ${t.qty} × ${t.name || t.symbol}`), g, btns);
      parts.card.append(card);
      timer = setTimeout(close, 10000);  // the token dies after 10 s
    }

    function quotes(st) {
      const qs = (st.ticket && st.ticket.quotes) || [];
      parts.quotes.replaceChildren(...qs.map((q) => {
        const r = el("div", "t-quote " + q.side);
        r.append(el("span", "n", q.name), el("span", "p", `${px(q.bid)} / ${px(q.ask)}`));
        return r;
      }));
    }

    // st: the Core's position status; flat: the account is readable and holds nothing
    return function render(st, flat) {
      if (!built) build(st);
      const r = st.rules || {};
      const busy = !flat || r.state === "entering" || r.state === "armed" && r.mode === "split";
      box.hidden = false;
      quotes(st);
      box.querySelectorAll("button, input").forEach((n) => { if (!parts.card.contains(n)) n.disabled = busy; });
      if (busy) close();
      parts.msg.textContent = r.state === "entering" && flat ? entering(r) : "";
      if (busy && !parts.msg.textContent) parts.err.textContent = "";
    };
  };
})();
