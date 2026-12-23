// The market layout (09:20 on market days, until flat after 10:45): Position, Ticket, Morning check, QQQ zones,
// and the switching between layouts. The ticket is static/ticket.js, unchanged: the only way Jarvis buys.
(function () {
  const H = window.Hud, P = window.Panels, L = window.JarvisLogic, W = window.Widgets, { el, api } = H;
  const { row, span, reason, dotLabel } = W;

  const usd = (x, sign = true) => x == null ? "–" : (sign ? (x > 0 ? "+" : x < 0 ? "−" : "") : (x < 0 ? "−" : "")) + "$" + Math.abs(Math.round(x)).toLocaleString();
  const px = (x) => x == null ? "–" : x.toFixed(2);
  const usdc = (x) => x == null ? "–" : (x > 0 ? "+" : x < 0 ? "−" : "") + "$" + Math.abs(x).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const dur = (sec) => { sec = Math.max(0, Math.floor(sec)); const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60; return (h ? h + "h " : "") + (h || m ? m + "m " : "") + s + "s"; };

  // ---------- Position (read from the broker; Jarvis never trades from here) ----------
  const pos = P.add("position", { title: "POSITION · QQQ 0DTE", label: "Position", layout: "market", col: "left", order: 1, width: 340, cls: "pos-panel" });
  const posBody = el("div");
  pos.body.append(posBody);
  // ---------- Ticket ----------
  const tk = P.add("ticket", { title: "TICKET", layout: "market", col: "left", order: 2, width: 340, closable: false });
  const ticketBox = el("div", "ticket");
  tk.body.append(ticketBox);
  tk.head.textContent = "IBKR";
  const renderTicket = window.JarvisTicket(api, ticketBox);

  H.position = null;
  function renderPosition(st) {
    H.position = st;
    const ok = st.status === "ok", ps = ok ? (st.positions || []) : [];
    renderTicket(st, ok && !ps.length);
    const total = ps.reduce((a, p) => a + (p.pl || 0), 0);
    pos.el.classList.toggle("pos-up", ps.length > 0 && total >= 0);
    pos.el.classList.toggle("pos-down", ps.length > 0 && total < 0);
    pos.head.className = "hx " + (ok ? "good" : "warn");
    pos.head.textContent = ok ? "● LIVE" : "NO DATA";
    const today = ok ? `Today: ${st.trades_today ?? 0} trade${st.trades_today === 1 ? "" : "s"} · ${usd(st.daily_pnl)}` : "";
    posBody.replaceChildren();
    if (!ok) { posBody.append(el("div", "pos-msg warn", st.text || "Can't see positions")); return; }
    if (!ps.length) {
      posBody.append(el("div", "pos-flat", "Flat"),
        el("div", "pos-msg dim", st.working ? `${st.working} working order${st.working === 1 ? "" : "s"}` : "No working orders"));
      posBody.append(el("div", "pos-foot", today));
      return;
    }
    for (const p of ps) {
      const c = (p.pl ?? 0) >= 0 ? "upc" : "downc";
      const box = el("div", "pos");
      const top = el("div", "pos-top");
      top.append(el("span", "pos-sym", `${p.qty} × ${p.name}`), el("span", "pos-pnl " + c, usdc(p.pl)));
      const sub = el("div", "pos-sub");
      sub.append(el("span", "dim", `Entry ${px(p.avg)} · now ${px(p.now)}`),
        el("span", "num " + c, p.pl_pct != null ? (p.pl_pct >= 0 ? "+" : "") + (p.pl_pct * 100).toFixed(1) + "%" : ""));
      box.append(top, sub);
      if (p.stop != null && p.target != null && p.now != null) {
        const lo = Math.min(p.stop, p.target), hi = Math.max(p.stop, p.target), span_ = hi - lo || 1;
        const at = (x) => Math.min(100, Math.max(0, (x - lo) / span_ * 100));
        const flip = p.stop > p.target;  // short: stop above, target below
        const where = (x) => (flip ? 100 - at(x) : at(x)) + "%";
        const bar = el("div", "pos-bar"), b = el("b"), i = el("i");
        b.style.left = where(p.avg); i.style.left = where(p.now); bar.append(b, i);
        const scale = el("div", "pos-scale");
        scale.append(el("span", "", "stop " + px(p.stop)), el("span", "", "entry " + px(p.avg)), el("span", "", "target " + px(p.target)));
        box.append(bar, scale);
      }
      const g = el("div", "pos-grid");
      const r = (k, v, d = "", dc = "") => g.append(el("span", "k", k), el("span", "v", v), el("span", "d " + dc, d));
      r("Stop", px(p.stop), p.stop == null ? "none working" : usd(p.at_stop), p.stop == null ? "downc" : (p.at_stop >= 0 ? "upc" : "downc"));
      r("Target", px(p.target), p.target == null ? "" : usd(p.at_target), "upc");
      box.append(g);
      const foot = el("div", "pos-foot"); foot.append(el("span", "since", ""), el("span", "", ps.indexOf(p) === ps.length - 1 ? today : ""));
      foot.firstChild.dataset.since = p.since || "";
      box.append(foot);
      posBody.append(box);
    }
    renderRules(st.rules || {});
    tickSince();
  }
  const ruleNote = (t) => H.log("· Trade rules: " + t, "warnnote");
  const entering = (r) => `Entering… ${r.n0} × ${r.name || r.symbol || "contract"}`;
  // Deval's trade rules for this position: arm / disarm (the rules are code in the Core)
  function renderRules(r) {
    if (!r.state || r.state === "off") return;
    const box = el("div", "rules " + r.state);
    if (r.state === "entering") { box.append(el("span", "rules-txt", entering(r))); posBody.append(box); return; }
    const act = (label, action, cls = "") => {
      const b = el("button", "b " + cls, label);
      b.onclick = async () => {
        b.disabled = true;
        try { const res = await api(`/api/trade_rules/${action}`, { method: "POST" }); if (!res.ok && res.error) ruleNote(res.error); }
        catch (e) { ruleNote(e.message); }
      };
      return b;
    };
    if (r.state === "offered") {
      if (!r.allowed) box.append(el("span", "rules-txt", `Trade rules: ${(r.brokers || []).join(", ")} only for now`));
      else box.append(el("span", "rules-txt", "Trade rules: not armed"), act("Arm rules", "arm", "primary"), act("No", "decline"));
    } else {
      const steps = (r.steps || []).map((x) => (x.done ? "✓ " : "") + x.label);
      if (r.trailing) steps.push("trailing");
      else if (r.stop != null) steps.push("stop " + r.stop.toFixed(2));
      box.append(el("span", "rules-txt", "RULES ARMED · " + (steps.join(" · ") || "time exit only")), act("Disarm", "disarm"));
    }
    posBody.append(box);
  }
  function tickSince() {
    posBody.querySelectorAll(".since").forEach((n) => { if (n.dataset.since) n.textContent = "In trade " + dur(Date.now() / 1000 - Number(n.dataset.since)); });
  }
  setInterval(tickSince, 1000);
  async function loadPosition() { try { onPosition(await api("/api/position")); } catch { onPosition({ status: "error", text: "Can't reach the Core", positions: [] }); } }

  // A position opening, or IBKR dropping during market hours, brings the panel back: once, on the change.
  // Only "ok" readings count: a Core restart or reconnect isn't a change, so a ✕'d panel isn't pulled back by it.
  let lastForward = null, holding = null;
  function onPosition(st) {
    renderPosition(st);
    holding = L.holdingFrom(holding, st);
    if (st.status === "ok") {
      const now = L.etNow(), hours = (H.today?.market_day ?? true) && now.hm >= "09:20" && now.hm < "16:00";
      const want = L.forwardFor({ type: "position", ...st });
      if (want && want !== lastForward && (holding || hours)) P.forward(want);
      lastForward = want;
    }
    renderMorning(); decideLayout();
  }

  // ---------- Morning check ----------
  const morning = P.add("morning", { title: "MORNING CHECK", layout: "market", col: "right", order: 1, width: 360 });
  const MARK = { ok: ["✓", "good"], bad: ["✗", "bad"], wait: ["○", "dim"], run: ["◌", "warn"] };
  function renderMorning() {
    const items = L.morningCheck(H.routines || [], H.position || {}, L.etNow());
    const g = el("div", "chk chk3");
    for (const it of items) {
      const [m, c] = MARK[it.mark];
      const d = span("num small " + (it.mark === "bad" ? "bad" : "dim"), it.detail);
      d.title = it.detail;
      g.append(span(c, m), span("", it.label), d);
    }
    morning.body.replaceChildren(g);
    if (!H.coreUp) { g.classList.add("stale"); morning.body.prepend(reason("Core offline: the last check, not live")); }
  }

  // ---------- QQQ · zones (drawn at 09:27) ----------
  const zp = P.add("zones", { title: "QQQ · ZONES", label: "QQQ zones", layout: "market", col: "right", order: 2, width: 360 });
  function renderZones() {
    const z = H.zones, b = zp.body; b.replaceChildren();
    const day = L.etNow().date;
    if (!z || z.price == null || (z.date && z.date !== day)) {
      b.append(reason("Zones not drawn yet (09:27)"));
      if (z && z.date) b.append(row(span("dim small", "Last drawn"), span("num dim small", `${z.date} · ${z.price?.toFixed(2) ?? ""}`)));
      return;
    }
    const { above, below } = L.nearestZones(z);
    const all = [...(z.resistance || []).map((x) => ({ ...x, k: "r" })), ...(z.support || []).map((x) => ({ ...x, k: "s" }))];
    const lo = Math.min(z.price, ...all.map((x) => x.lo)), hi = Math.max(z.price, ...all.map((x) => x.hi));
    const pad = (hi - lo) * 0.08 || 1, H_ = 110, Wd = 284;
    const y = (v) => H_ - ((v - (lo - pad)) / ((hi + pad) - (lo - pad))) * H_;
    const NS = "http://www.w3.org/2000/svg", svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", `0 0 ${Wd} ${H_}`); svg.setAttribute("class", "zsvg");
    const add = (tag, attrs) => { const e = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); svg.append(e); return e; };
    for (const x of all) {
      const top = y(x.hi), h = Math.max(3, y(x.lo) - y(x.hi));
      add("rect", { x: 0, y: top, width: Wd, height: h, fill: x.k === "r" ? "rgba(255,107,107,.16)" : "rgba(61,220,151,.16)" });
      const t = add("text", { x: 4, y: top + h / 2 + 3, fill: x.k === "r" ? "#d48a8a" : "#7cc7a3", "font-size": 9, "font-family": "Cascadia Mono, Consolas, monospace" });
      t.textContent = `${x.k === "r" ? "R" : "S"} ${x.lo.toFixed(2)}–${x.hi.toFixed(2)}`;
    }
    add("line", { x1: 0, x2: Wd, y1: y(z.price), y2: y(z.price), stroke: "#e4f2ff", "stroke-dasharray": "3 4", "stroke-width": 1 });
    const pt = add("text", { x: Wd - 4, y: y(z.price) - 4, fill: "#e4f2ff", "font-size": 9, "text-anchor": "end", "font-family": "Cascadia Mono, Consolas, monospace" });
    pt.textContent = z.price.toFixed(2);
    b.append(svg);
    b.append(row(span("", "Resistance above"), span("num bad", above ? `${above.lo.toFixed(2)}–${above.hi.toFixed(2)}` : "none")));
    b.append(row(span("", "Support below"), span("num good", below ? `${below.lo.toFixed(2)}–${below.hi.toFixed(2)}` : "none")));
    b.append(row(span("dim small", "QQQ at the 09:27 draw"), span("num dim small", `${z.price.toFixed(2)} · ${(z.at || "").slice(11, 16)}`)));
  }

  // ---------- switching layouts ----------
  const OVERRIDE = "jarvis.override";
  const override = () => { try { return JSON.parse(localStorage.getItem(OVERRIDE)); } catch { return null; } };
  function marketDay() {
    if (H.today && typeof H.today.market_day === "boolean") return H.today.market_day;
    const d = new Date().getDay(); return d > 0 && d < 6;  // the Core can't say: weekdays
  }
  function decideLayout() {
    if (!H.position) return;  // nothing heard yet: don't guess "flat" and flip the page under an open trade
    const l = L.layoutFor(L.etNow(), marketDay(), holding === true, override());
    P.setLayout(l);
    document.getElementById("modeName").textContent = l === "market" ? "MARKET OPEN · QQQ 0DTE" : l === "jobs" ? "JOB SCOUT · DATA ENGINEERING" : "PERSONAL ASSISTANT";
    for (const b of document.querySelectorAll("#layoutToggle button")) b.classList.toggle("on", b.dataset.layout === l);
  }
  for (const b of document.querySelectorAll("#layoutToggle button"))
    b.onclick = () => { localStorage.setItem(OVERRIDE, JSON.stringify({ layout: b.dataset.layout, ...L.etNow() })); decideLayout(); };
  setInterval(decideLayout, 15000);

  H.on("position", onPosition);
  H.on("ticket", (ev) => renderTicket.prices(ev.ticket));
  H.on("routines", renderMorning);
  H.on("zones", renderZones);
  H.on("today", decideLayout);
  H.on("core", (up) => { if (up) loadPosition(); else onPosition({ status: "error", text: "Core offline: no live data", positions: [] }); renderMorning(); });
  setInterval(renderMorning, 30000);
  loadPosition(); renderMorning(); renderZones(); decideLayout();
})();
