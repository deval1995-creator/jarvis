// The HUD's rules that need no page: when the market layout shows, keeping panels in view, the morning check,
// the systems summary, the nearest zones, and which panel an event brings forward. Pure functions, so they're
// tested under Node (tests/js/hudlogic.test.mjs). Times are New York: {date: "YYYY-MM-DD", hm: "HH:MM"}.
(function () {
  const BOUNDARIES = ["09:20", "10:45"];  // market layout from 09:20; back to day after 10:45 once flat
  const TOP = 56, GRAB = 40;              // top bar height; how much of a panel's header must stay on screen

  const fmt = new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York", year: "numeric", month: "2-digit",
    day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

  function etNow(d) {
    const p = {};
    for (const x of fmt.formatToParts(d || new Date())) p[x.type] = x.value;
    return { date: `${p.year}-${p.month}-${p.day}`, hm: `${p.hour}:${p.minute}` };
  }

  // A manual choice holds until the next switch time (or the day ends); then the automatic rule applies.
  function layoutFor(now, marketDay, holding, override) {
    if (override && override.date === now.date && !BOUNDARIES.some((b) => override.hm < b && b <= now.hm))
      return override.layout;
    if (holding) return "market";
    return marketDay && now.hm >= BOUNDARIES[0] && now.hm < BOUNDARIES[1] ? "market" : "day";
  }

  function clampPos(pos, size, view) {
    const x = Math.min(Math.max(0, pos.x), Math.max(0, view.W - size.w));
    const y = Math.min(Math.max(TOP, pos.y), Math.max(TOP, view.H - GRAB));
    return { x, y };
  }

  const isHidden = (hidden, id, today) => !!hidden && hidden[id] === today;

  // finished_at is a UTC timestamp; show it as New York time
  const hmOf = (iso) => { const d = iso ? new Date(iso) : null; return d && !isNaN(d) ? etNow(d).hm : ""; };
  // run_date is "YYYY-MM-DD", or "YYYY-MM-DD manual HH:MM:SS" for a Run-now
  const ranToday = (last, date) => !!last && String(last.run_date || "").slice(0, 10) === date;

  function routineItem(key, name, fallbackTitle, routines, now) {
    const r = (routines || []).find((x) => x.name === name);
    if (!r) return { key, label: fallbackTitle, mark: "bad", detail: "not set up" };
    const label = r.title || fallbackTitle, last = ranToday(r.last, now.date) ? r.last : null;
    if (r.running) return { key, label, mark: "run", detail: "running" };
    if (last && last.status === "done") return { key, label, mark: "ok", detail: hmOf(last.finished_at) || r.at };
    if (last && last.status === "failed") return { key, label, mark: "bad", detail: last.error || "failed" };
    if (last && last.status === "missed") return { key, label, mark: "bad", detail: "missed" };
    if (last && last.status === "skipped") return { key, label, mark: "wait", detail: "skipped" };
    return now.hm < r.at ? { key, label, mark: "wait", detail: r.at } : { key, label, mark: "bad", detail: "didn't run" };
  }

  // The 09:27 check: did the two routines run, is TWS up, are the trade rules ready. Always four items.
  function morningCheck(routines, position, now) {
    const link = (position && position.ibkr && position.ibkr.link) || null;
    const tws = link && link.state === "up" && link.account_ok
      ? { key: "tws", label: "TWS connected", mark: "ok", detail: "connected" }
      : { key: "tws", label: "TWS connected", mark: "bad", detail: (link && link.why) || "not connected" };
    const state = position && position.rules && position.rules.state;
    // the rules arm only once there's a position, so "not armed" while flat isn't a failure
    const rules = state === "armed" ? { key: "rules", label: "Trade rules", mark: "ok", detail: "armed" }
      : state === "offered" ? { key: "rules", label: "Trade rules", mark: "wait", detail: "offered: arm it" }
      : { key: "rules", label: "Trade rules", mark: "wait", detail: "arms with a position" };
    return [routineItem("news", "premarket_news", "Red-folder news brief", routines, now),
      routineItem("zones", "premarket_zones", "QQQ zones in TradingView", routines, now), tws, rules];
  }

  const CONNECTORS = [["GMAIL", "claude.ai Gmail"], ["CALENDAR", "claude.ai Google Calendar"],
    ["IBKR", "claude.ai Interactive Brokers (IBKR)"]];

  // The Systems panel: every row (as the old HUD showed them), and just the problems for the collapsed line.
  function systemsSummary(status, coreUp, memCount, micState) {
    const rows = [];
    const conn = (status && status.connectors) || {};
    rows.push(["CORE", coreUp ? "ONLINE" : "OFFLINE", coreUp ? "ok" : "bad"]);
    rows.push(["CLAUDE", status ? (status.busy ? "WORKING" : "READY") : "—", status ? (status.busy ? "warn" : "ok") : "off"]);
    for (const [name, key] of CONNECTORS) {
      const s = conn[key];
      rows.push([name, s === "connected" ? "ONLINE" : s ? String(s).toUpperCase() : "—", s === "connected" ? "ok" : s ? "warn" : "off"]);
    }
    rows.push(["MEMORY", `${memCount || 0} SAVED`, "ok"]);
    rows.push(["VOICE", micState === "off" ? "OFF" : micState === "ptt" ? "PUSH-TO-TALK" : "HANDS-FREE", micState === "off" ? "off" : "ok"]);
    const untrusted = !!(status && status.untrusted);
    rows.push(["CONVERSATION", untrusted ? "READ OUTSIDE MAIL" : "CLEAN", untrusted ? "warn" : "ok"]);
    const problems = rows.filter(([n, , c]) => (c === "bad" || c === "warn") && n !== "CLAUDE").map(([n, v]) => `${n}: ${v}`);
    return { ok: problems.length === 0, problems, rows };
  }

  function nearestZones(z) {
    const res = (z && z.resistance) || [], sup = (z && z.support) || [];
    const above = res.length ? res.reduce((a, b) => (b.lo < a.lo ? b : a)) : null;
    const below = sup.length ? sup.reduce((a, b) => (b.hi > a.hi ? b : a)) : null;
    return { above, below };
  }

  // Which panel a websocket event should bring back into view (even if Deval closed it today).
  function forwardFor(ev) {
    if (!ev) return null;
    if (ev.type === "routine") return ev.status === "failed" || ev.status === "missed" ? "routines" : null;
    if (ev.type === "position") {
      const holding = ev.status === "ok" && (ev.positions || []).length > 0;
      const down = !!(ev.ibkr && ev.ibkr.link && ev.ibkr.link.state !== "up");
      return holding || down ? "position" : null;
    }
    if (ev.type === "memory_proposal") return "inbox";
    return null;
  }

  // Whether he's in a trade. Only an "ok" reading can say; anything else (Core offline, the watcher starting or
  // reconnecting) keeps what we last knew, so a blip mid-trade never reads as flat. null = not known yet.
  function holdingFrom(prev, reading) {
    if (!reading || reading.status !== "ok") return prev ?? null;
    return (reading.positions || []).length > 0;
  }

  // Column stacking: a layout's own panels first (by order, then as added); panels brought in from the other
  // layout go underneath, so nothing appears above the ticket.
  const stackOrder = (list) => list.map((p, i) => [p, i])
    .sort(([a, i], [b, j]) => (!!a.forced - !!b.forced) || (a.order || 0) - (b.order || 0) || i - j)
    .map(([p]) => p.id);


  // ---------- the Jobs tab: the Job Scout's open matches (GET /api/jobs) ----------
  const dayFmt = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", month: "short", day: "numeric" });
  function jobRows(jobs, now) {
    const t = (now || new Date()).getTime();
    return (jobs || []).map((j) => {
      const seen = j.first_seen ? new Date(j.first_seen) : null;
      const ok = seen && !isNaN(seen), fresh = !!ok && t - seen.getTime() < 864e5;
      const where = (j.location || "location not given") + (j.place === "location unclear" ? " (location unclear)" : "");
      const term = !j.term || j.term === "not stated" ? "term not stated" : j.term;
      return { company: j.company || "", title: j.title || "", url: /^https?:\/\//i.test(j.url || "") ? j.url : "",
               where, term, said: String(j.term_said || "").slice(0, 80), when: fresh ? "new" : ok ? dayFmt.format(seen) : "", fresh };
    });
  }
  function jobsNote(at, errors) {
    if (!at) return "not scanned yet";
    const n = Object.keys(errors || {}).length;
    return `last scan ${hmOf(at)} ET` + (n ? ` · ${n} feed${n === 1 ? "" : "s"} failed` : "");
  }

  globalThis.JarvisLogic = { etNow, layoutFor, clampPos, isHidden, ranToday, hmOf, morningCheck, systemsSummary, nearestZones, forwardFor,
                             holdingFrom, stackOrder, jobRows, jobsNote };
})();
