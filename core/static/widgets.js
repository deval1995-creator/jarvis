// What the panels show. Day: Today, Routines, Systems, Markets. Market: Position, Ticket, Morning check, Zones.
// Every number comes from the Core; a panel whose source fails says why, in dim text, and never shows old
// numbers as live.
(function () {
  const H = window.Hud, P = window.Panels, L = window.JarvisLogic, { el, api } = H;
  const hm = (iso) => (iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false }) : "");
  const row = (...kids) => { const r = el("div", "row"); r.append(...kids); return r; };
  const span = (cls, text) => el("span", cls, text);
  const reason = (text) => el("div", "reason", text);

  // ---------- Today: weather, today's red-folder events, the market close ----------
  const today = P.add("today", { title: "TODAY", layout: "day", col: "left", order: 1, width: 300 });
  H.today = null;
  async function loadToday() {
    try { H.today = await api("/api/today"); } catch (e) { H.today = null; renderToday(e.message); return; }
    renderToday(); renderMarkets(); H.emit("today", H.today);
  }
  function renderToday(err) {
    const b = today.body; b.replaceChildren();
    const t = H.today;
    if (!t) { b.append(reason(err ? "Can't reach the Core: " + err : "Loading…")); return; }
    if (t.weather && t.weather.now) {
      const w = t.weather, d = w.today || {};
      const bits = [w.now.conditions, d.high != null ? `high ${Math.round(d.high)}°` : null,
        d.precip_chance_pct ? `${d.precip_chance_pct}% rain` : null].filter(Boolean);
      const r = row(span("big num", Math.round(w.now.temperature) + "°"), span("dim wx", bits.join(" · ")));
      r.classList.add("weather"); b.append(r);
    } else b.append(reason("Weather unavailable" + (t.weather_error ? ": " + t.weather_error : "")));
    const now = Date.now();
    const events = (t.events || []).filter((e) => !e.holiday);
    if (t.news_error) b.append(reason("Red-folder news unavailable"));
    else if (!events.length) b.append(row(span("dim", (t.events || []).some((e) => e.holiday) ? "Bank holiday" : "No red-folder events today")));
    for (const e of events) {
      const past = new Date(e.at).getTime() < now;
      b.append(row(dotLabel("warn", e.title), span("num dim", e.hm + (past ? " ✓" : ""))));
    }
    b.append(row(dotLabel("dimdot", t.market_close ? "Market closes" : "Market closed today"), span("num dim", t.market_close || "")));
  }
  function dotLabel(kind, text) { const s = el("span"); s.append(el("i", "dot " + kind), document.createTextNode(text)); return s; }

  // ---------- Routines: the two morning jobs, how they last ran, Run now ----------
  const routines = P.add("routines", { title: "ROUTINES", layout: "day", col: "left", order: 2, width: 330 });
  H.routines = [];
  async function loadRoutines() {
    try { H.routines = await api("/api/routines"); } catch { routines.body.replaceChildren(reason("Can't reach the Core")); return; }
    renderRoutines(); H.emit("routines", H.routines);
  }
  function renderRoutines() {
    const b = routines.body; b.replaceChildren();
    if (!H.routines.length) { b.append(reason("No routines.")); return; }
    const day = L.etNow().date, list = el("div", "chk");
    for (const r of H.routines) {
      const last = L.ranToday(r.last, day) ? r.last : null;
      const [mark, cls] = r.running ? ["◌", "warn"] : !last ? ["○", "dim"] : last.status === "done" ? ["✓", "good"]
        : last.status === "skipped" ? ["–", "dim"] : ["✗", "bad"];
      const name = span("nm", r.title);
      name.title = last ? (last.status === "done" ? last.summary || "done" : last.error || last.status) : "not run today";
      const run = el("button", "mini", "Run");
      run.title = "Run now"; run.disabled = r.running;
      run.onclick = () => api(`/api/routines/${r.name}/run`, { method: "POST" }).then(loadRoutines).catch((e) => H.log("· " + e.message, "err"));
      list.append(span(cls, mark), name, span("num dim", last && last.status === "done" ? L.hmOf(last.finished_at) : r.at), run);
      if (last && last.status !== "done" && last.status !== "skipped")
        list.append(span(""), Object.assign(span("bad small span3", last.status === "missed" ? "missed: Jarvis wasn't running" : last.error || last.status)));
    }
    b.append(list);
    const next = H.routines.map((r) => r.next_run).filter(Boolean).sort()[0];
    if (next) b.append(row(span("dim small", "Next run"), span("num dim small", whenText(next))));
  }
  function whenText(iso) {
    const d = new Date(iso), now = new Date();
    const day = d.toDateString() === now.toDateString() ? "today"
      : d.toDateString() === new Date(now.getTime() + 864e5).toDateString() ? "tomorrow"
      : d.toLocaleDateString([], { weekday: "short" });
    return `${day} ${hm(iso)}`;
  }

  // ---------- Systems: one line when all is well; click for every row and the response numbers ----------
  const systems = P.add("systems", { title: "SYSTEMS", layout: "day", col: "right", order: 1, width: 300 });
  let expanded = false;
  systems.body.addEventListener("click", (e) => { if (!e.target.closest("button")) { expanded = !expanded; renderSystems(); } });
  systems.body.title = "Click for details";
  function renderSystems() {
    const s = L.systemsSummary(H.status, H.coreUp, H.memCount, H.voice.micState);
    const b = systems.body; b.replaceChildren();
    const unchecked = s.rows.some(([n, , c]) => ["GMAIL", "CALENDAR", "IBKR"].includes(n) && c === "off");
    if (s.ok && unchecked) b.append(row(dotLabel("dimdot", "Core online · connectors not checked yet")));
    else if (s.ok) b.append(row(dotLabel("gooddot", "All systems online")));
    else for (const p of s.problems) b.append(row(dotLabel("warn", p)));
    if (!expanded) { b.append(row(span("dim small", "Claude · Voice · Memory · Gmail · Calendar · IBKR"))); return; }
    const g = el("div", "kv");
    for (const [k, v, c] of s.rows) g.append(span("k", k), span("v " + c, v));
    b.append(g);
    const u = H.status?.usage_today_utc || {}, lv = H.lastVoice, lc = H.lastCore;
    const ms = (x) => (x === undefined || x === null ? "–" : x + " ms");
    const n = el("div", "kv");
    for (const [k, v, c] of [["TURNS TODAY", u.turns ?? "–"], ["TOKENS OUT", u.output_tokens?.toLocaleString() ?? "–"],
      ["HEARD", ms(lv.transcribe)], ["FIRST AUDIO", ms(lv.first_audio), lv.first_audio > 2500 ? "warn" : ""],
      ["CLAUDE FIRST TEXT", ms(lc.first_token_ms)], ["TOTAL", ms(lc.total_ms)], ["CUT-OFF", ms(lv.interrupt), lv.interrupt > 300 ? "warn" : ""]])
      n.append(span("k", k), span("v num " + (c || ""), String(v)));
    const box = el("div", "gaugebox"), cv = el("canvas", "gauge");
    box.append(cv, n); b.append(box);
    drawGauge(cv);
  }
  // The gauge: last first-audio time (or Claude's first text) against the 2.5 s target.
  function drawGauge(cv) {
    const dpr = devicePixelRatio || 1, S = 84;
    cv.width = cv.height = S * dpr; cv.style.width = cv.style.height = S + "px";
    const g = cv.getContext("2d"); g.scale(dpr, dpr);
    const cx = S / 2, r = 34, v = H.lastVoice.first_audio ?? H.lastCore.first_token_ms;
    const frac = v === undefined || v === null ? 0 : Math.min(1, v / 2500);
    g.lineWidth = 5; g.strokeStyle = "rgba(150,205,255,.14)";
    g.beginPath(); g.arc(cx, cx, r, .75 * Math.PI, 2.25 * Math.PI); g.stroke();
    g.strokeStyle = frac >= 1 ? "#ffb547" : "#5cc8ff"; g.lineCap = "round";
    if (frac) { g.beginPath(); g.arc(cx, cx, r, .75 * Math.PI, (.75 + 1.5 * frac) * Math.PI); g.stroke(); }
    g.fillStyle = "#e4f2ff"; g.font = "14px 'Cascadia Mono', Consolas, monospace"; g.textAlign = "center";
    g.fillText(v === undefined || v === null ? "–" : (v / 1000).toFixed(1) + "s", cx, cx + 4);
    g.fillStyle = "#6f8fa8"; g.font = "8px 'Cascadia Mono', Consolas, monospace"; g.fillText("OF 2.5s", cx, cx + 17);
  }

  // ---------- Markets: QQQ (the 09:27 zones price, with its time) and the next red-folder event ----------
  const markets = P.add("markets", { title: "MARKETS", layout: "day", col: "right", order: 2, width: 300 });
  H.zones = null;
  let zonesErr = null;
  async function loadZones() {
    try { H.zones = await api("/api/zones"); zonesErr = null; } catch (e) { zonesErr = e.message || "error"; }
    renderMarkets(); H.emit("zones", H.zones);
  }
  function renderMarkets() {
    const b = markets.body; b.replaceChildren();
    const z = H.zones, day = L.etNow().date;
    if (z && z.price != null) {
      const fresh = (z.date || "") === day;
      b.append(row(span("", "QQQ"), span("num", z.price.toFixed(2))));
      b.append(row(span("dim small", fresh ? "at the 09:27 zones" : "last zones"), span("num dim small", z.at ? (fresh ? "" : z.at.slice(5, 10) + " ") + z.at.slice(11, 16) : "")));
    } else b.append(row(span("", "QQQ"), span("dim", zonesErr ? "can't reach the Core" : "no price yet")));
    const e = H.today && H.today.next_event;
    const when = e ? (e.at.slice(0, 10) === day ? e.hm : `${e.day || new Date(e.at).toLocaleDateString([], { weekday: "short" })} ${e.hm}`) : "";
    b.append(row(span("", "Next red folder"), span("num dim", e ? when : H.today ? "none this week" : "–")));
    if (e) b.append(row(dotLabel("warn", e.title)));
  }

  // ---------- bring panels forward when something happens ----------
  // Core offline: what's shown is the last thing heard, so say so, grey it and switch its buttons off.
  function markStale(p) {
    p.body.classList.toggle("stale", !H.coreUp);
    if (H.coreUp) return;
    p.body.prepend(reason("Core offline: last known, not live"));
    p.body.querySelectorAll("button").forEach((b) => { b.disabled = true; });
  }
  const staleAfter = (fn, p) => (...a) => { fn(...a); markStale(p); };
  renderToday = staleAfter(renderToday, today);
  renderRoutines = staleAfter(renderRoutines, routines);
  renderMarkets = staleAfter(renderMarkets, markets);

  H.on("*", (ev, type) => {
    if (type === "position") return;  // the market widgets decide that one (only on a change, in market hours)
    const id = L.forwardFor(ev);
    if (id) P.forward(id);
  });

  H.on("core", (up) => { if (up) { loadToday(); loadRoutines(); loadZones(); } else { renderToday(); renderRoutines(); renderMarkets(); } renderSystems(); });
  H.on("routine", (ev) => { loadRoutines(); if (ev.routine === "premarket_zones" && ev.status === "done") loadZones(); });
  for (const t of ["status", "mic", "timings"]) H.on(t, renderSystems);
  setInterval(loadToday, 10 * 60000);
  setInterval(loadRoutines, 60000);
  setInterval(loadZones, 5 * 60000);
  renderToday(); renderSystems(); renderMarkets();
  window.Widgets = { loadToday, loadRoutines, loadZones, hm, row, span, reason, dotLabel };
})();
