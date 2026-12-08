// The HUD's page logic: the Core connection (websocket + REST), the conversation, voice, the face, approvals.
// Panels (static/panels.js) and drawers (static/drawer.js) build on window.Hud. The rules that need no page are
// in static/hudlogic.js (tested under Node).
(function () {
  const TOKEN = window.JARVIS_TOKEN;
  const headers = { "X-Jarvis-Token": TOKEN, "Content-Type": "application/json" };
  const $ = (id) => document.getElementById(id);
  const L = window.JarvisLogic;

  const api = (path, opts = {}) => fetch(path, { headers, ...opts }).then(async (r) => {
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
    return r.json();
  });

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  // ---------- a tiny event bus: every websocket message, plus the page's own events ----------
  const listeners = new Map();
  const on = (type, fn) => { if (!listeners.has(type)) listeners.set(type, []); listeners.get(type).push(fn); };
  const emit = (type, ev) => { for (const fn of listeners.get(type) || []) { try { fn(ev); } catch (e) { console.error(e); } }
                               for (const fn of listeners.get("*") || []) { try { fn(ev, type); } catch (e) { console.error(e); } } };

  const Hud = window.Hud = { api, el, on, emit, status: null, coreUp: false, untrusted: false, memCount: 0,
                             turns: [], lastVoice: {}, lastCore: {}, subtitle, log: logNote };

  // ---------- the conversation: subtitles under the swarm, the full record for the history drawer ----------
  let current = null, speakingTurn = false;
  function subtitle(you, reply) {
    if (you !== undefined) $("subYou").textContent = you;
    if (reply !== undefined) $("subReply").textContent = reply;
  }
  function addTurn(role, text, source) {
    const t = { kind: "msg", role, text, source };
    Hud.turns.push(t); emit("log", t);
    return t;
  }
  function logNote(text, cls = "", before = null) {
    const n = { kind: "note", text, cls };
    const i = before ? Hud.turns.indexOf(before) : -1;
    if (i >= 0) Hud.turns.splice(i, 0, n); else Hud.turns.push(n);
    emit("log", n);
    return n;
  }

  const TOOL_LABELS = { recall: "checked memory", get_profile: "loaded your profile", remember: "noted to memory",
    update: "updated a memory", forget: "removed a memory", log: "added a journal entry",
    search_threads: "searched Gmail", get_thread: "read an email", list_events: "checked the calendar",
    search_events: "searched the calendar", get_event: "read an event",
    show_window: "opened a window", close_window: "closed a window", network: "mapped the memory network", weather: "checked the forecast", search: "searched the web", places: "looked up nearby places", mark_zones: "marked zones in TradingView", zones_today: "checked today’s zones", trade_status: "checked your position", draw_level: "drew a level in TradingView", clear_my_drawings: "cleared its TradingView drawings", browser_open: "opened a web page", browser_read: "read the page", browser_follow: "followed a link", browser_back: "went back", browser_scroll: "scrolled the page", browser_reveal: "opened a tab on the page", browser_screenshot: "took a screenshot", browser_click: "clicked on the page", browser_type: "typed into the page", read_page: "read a page", WebSearch: "searched the web", WebFetch: "read a page",
    get_account_positions: "read IBKR positions", get_account_summary: "read the IBKR account",
    get_account_balances: "read IBKR balances", get_price_snapshot: "checked prices" };
  const shortTool = (tool) => tool.replace(/^mcp__\w+?__/, "");
  const toolNote = (name) => logNote("· " + (TOOL_LABELS[shortTool(name)] || "used " + shortTool(name)), "", current);

  // ---------- approval cards (pop-up) ----------
  const ACTION_TITLES = {
    send_message: "Send this email?", reply: "Send this reply?", create_draft: "Save this draft in Gmail?",
    create_event: "Create this calendar event?", update_event: "Change this calendar event?",
    respond_to_event: "Answer this invitation?",
    browser_click: "Click this on the web page?", browser_type: "Type this into the web page?",
  };
  const OUTCOMES = { approved: "approved", rejected: "rejected", expired: "expired: no answer in 10 minutes", cancelled: "cancelled" };
  const cards = new Map();
  function fmt(v) {
    if (Array.isArray(v)) return v.map(fmt).join(", ");
    if (v && typeof v === "object") return Object.entries(v).map(([k, x]) => `${k}: ${fmt(x)}`).join("\n");
    return String(v);
  }
  const actionTitle = (tool) => ACTION_TITLES[shortTool(tool)] || `Allow ${shortTool(tool)}?`;
  function approvalCard(a) {
    const c = el("div", "approval");
    c.append(el("h3", "", "⚠ " + actionTitle(a.tool)));
    const dl = el("dl");
    for (const [k, v] of Object.entries(a.arguments)) {
      if (v === null || v === "" || (Array.isArray(v) && !v.length)) continue;
      dl.append(el("dt", "", k.replace(/_/g, " ")), el("dd", "", fmt(v)));
    }
    c.append(dl);
    if (a.untrusted) c.append(el("div", "warn",
      "This conversation has read email or calendar content written by other people. Check this is what you asked for."));
    const actions = el("div", "actions");
    const yes = el("button", "b primary", "Approve"), no = el("button", "b", "Reject");
    yes.onclick = () => api(`/api/approvals/${a.id}/approve`, { method: "POST" }).catch((e) => alert(e.message));
    no.onclick = () => api(`/api/approvals/${a.id}/reject`, { method: "POST" }).catch((e) => alert(e.message));
    actions.append(yes, no); c.append(actions);
    cards.set(a.id, c);
    return c;
  }
  function showApproval(a) {
    if (cards.has(a.id) || a.status !== "pending") return;
    $("modal").append(approvalCard(a));
    $("modal").classList.add("show");
    subtitle(undefined, "Your approval is needed, sir.");
  }
  function settleCard(a) {
    const c = cards.get(a.id);
    if (c) { c.remove(); cards.delete(a.id); }
    if (!$("modal").children.length) $("modal").classList.remove("show");
    logNote(`· ${actionTitle(a.tool).replace("?", "")}: ${OUTCOMES[a.status] || a.status}`);
  }
  async function loadApprovals() { for (const a of await api("/api/approvals")) showApproval(a); }

  // ---------- status, memory count, chips ----------
  async function loadStatus() {
    try { Hud.status = await api("/api/status"); Hud.untrusted = Hud.status.untrusted; } catch { Hud.status = null; }
    renderChips(); emit("status", Hud.status);
  }
  async function loadMemories() {
    try { Hud.memCount = (await api("/api/memory")).length; } catch { return; }
    emit("status", Hud.status);
  }
  function renderChips() {
    const box = $("chips"); box.replaceChildren();
    if (!Hud.coreUp) box.append(el("span", "chip", "CORE OFFLINE"));
    if (Hud.untrusted) box.append(el("span", "chip", "READ OUTSIDE CONTENT"));
  }

  // ---------- history ----------
  async function loadHistory() {
    const c = await api("/api/conversations/current");
    Hud.turns.length = 0;
    for (const m of c.messages) Hud.turns.push({ kind: "msg", role: m.role, text: m.content, source: m.source });
    emit("log_reset");
    const last = c.messages.filter((m) => m.role === "assistant").pop();
    const lastYou = c.messages.filter((m) => m.role === "user").pop();
    if (last) subtitle(lastYou?.content || "", last.content);
  }

  // ---------- the Core connection ----------
  let ws;
  function connect() {
    ws = new WebSocket(`ws://${location.host}/ws`);
    ws.onopen = () => ws.send(JSON.stringify({ type: "auth", token: TOKEN }));
    ws.onclose = () => {
      Hud.coreUp = false; renderChips(); emit("core", false);
      setTimeout(connect, 1500);
    };
    ws.onmessage = (e) => {
      const ev = JSON.parse(e.data);
      handle(ev);
      emit(ev.type, ev);
    };
  }
  function handle(ev) {
    if (ev.type === "ready") {
      Hud.coreUp = true; renderChips(); emit("core", true);
      loadHistory().then(loadApprovals).catch(() => {}); loadMemories(); loadStatus();
    }
    else if (ev.type === "approval_request") {
      host.notify("Jarvis needs your approval", actionTitle(ev.approval.tool) + " Open Jarvis to approve or reject.");
      showApproval(ev.approval);
    }
    else if (ev.type === "approval_decided") settleCard(ev.approval);
    else if (ev.type === "connectors") loadStatus();
    else if (ev.type === "announce") {
      logNote(`${ev.spoken ? "🔊" : "·"} ${ev.title}: ${ev.text}`, ev.level === "warn" ? "warnnote" : "");
      subtitle(ev.title, ev.text);
      host.notify(ev.title, ev.text);
      if (!ev.spoken && ev.say) voice.speak(ev.say, true);  // mic off: say it on the speaker
    }
    else if (ev.type === "routine") {
      if (ev.status === "failed" || ev.status === "missed") {
        const msg = ev.status === "missed" ? `${ev.title}: missed (Jarvis wasn't running in time)`
          : `${ev.title} failed: ${ev.error}` + (ev.retry_in_minutes ? ` · retrying in ${ev.retry_in_minutes} min` : "");
        logNote("· " + msg, "err");
        host.notify("Jarvis routine", msg);
      }
    }
    else if (ev.type === "start") {
      addTurn("user", ev.text, ev.source); current = addTurn("assistant", "");
      voice.stopSpeaking();
      speakingTurn = ev.source !== "voice";  // voice turns are already spoken by the voice link
      subtitle(ev.text, "…"); $("subReply").classList.remove("err");
      if (Hud.status) Hud.status.busy = true;
      $("stop").hidden = false; emit("status", Hud.status);
    }
    else if (ev.type === "delta" && current) {
      current.text += ev.text; subtitle(undefined, current.text); emit("log", current);
      if (speakingTurn) voice.speak(ev.text);
    }
    else if (ev.type === "tool" && current) toolNote(ev.name);
    else if (ev.type === "untrusted") { Hud.untrusted = true; renderChips(); emit("status", Hud.status); }
    else if (ev.type === "memory_decided") loadMemories();
    else if (ev.type === "memory_review") {
      const parts = [];
      if (ev.saved.length) parts.push("saved " + ev.saved.join("; "));
      if (ev.pending.length) parts.push(ev.pending.length + " waiting for your approval");
      logNote("· looked back over the conversation: " + (parts.join(", ") || "nothing new"));
      loadMemories();
    }
    else if (["done", "interrupted", "error"].includes(ev.type) && "total_ms" in ev) {
      if (ev.type === "done" && document.hidden && current && ev.source !== "voice")
        host.notify("Jarvis", current.text.slice(0, 180));
      if (current) {
        if (ev.type === "interrupted") current.cut = true;
        if (ev.type === "error") { current.err = true; current.text += (current.text ? "\n" : "") + "Error: " + ev.error;
                                   $("subReply").classList.add("err"); }
        subtitle(undefined, current.text || (ev.type === "interrupted" ? "Stopped." : ""));
        emit("log", current);
      }
      if (speakingTurn && ev.type === "done") voice.speak("", true);
      speakingTurn = false;
      current = null; $("stop").hidden = true;
      Object.assign(Hud.lastCore, { first_token_ms: ev.first_token_ms, total_ms: ev.total_ms });
      loadStatus();
    }
    else if (ev.type === "new_conversation") {
      Hud.untrusted = false; renderChips();
      if (ev.reason === "auto") logNote("· fresh conversation started to keep replies fast · memories carried over");
      else { Hud.turns.length = 0; emit("log_reset"); subtitle("", "New conversation, sir."); }
      loadStatus();
    }
    else if (ev.type === "error") { const t = addTurn("assistant", "Error: " + ev.error); t.err = true; subtitle(undefined, t.text); }
  }
  Hud.send = (text) => {
    if (!text || !ws || ws.readyState !== WebSocket.OPEN) return false;
    ws.send(JSON.stringify({ type: "message", text, source: "typed" }));
    return true;
  };
  Hud.stop = () => { voice.stopSpeaking(); if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "interrupt" })); };
  Hud.newConversation = () => api("/api/conversations/new", { method: "POST" });

  // ---------- typing ----------
  const input = $("input");
  const fit = () => { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 110) + "px"; };
  $("chat").onsubmit = (e) => {
    e.preventDefault();
    if (Hud.send(input.value.trim())) { input.value = ""; fit(); }
  };
  input.addEventListener("input", fit);
  input.onkeydown = (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("chat").requestSubmit(); } };
  $("stop").onclick = Hud.stop;
  // Esc stops a reply first; with nothing running it closes whatever is open (drawers listen for "escape")
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (current) Hud.stop(); else emit("escape");
  });

  // ---------- pop-ups (the browser's notifications, when this tab isn't in front) ----------
  const host = {
    notify(title, body) {
      if (!document.hidden && document.hasFocus()) return;
      if (window.Notification && Notification.permission === "granted") new Notification(title, { body });
    },
  };
  if (window.Notification && Notification.permission === "default")
    document.addEventListener("click", () => Notification.requestPermission(), { once: true });

  // ---------- voice: the mic button cycles off → push-to-talk → hands-free; hold it (or Space) to talk ----------
  const voice = window.jarvisVoice;
  Hud.voice = voice;
  const mic = $("mic");
  const MODES = ["off", "ptt", "hands-free"];
  Hud.setVoiceMode = (m) => (m === "off" ? voice.setMuted(true) : voice.connect(m));
  function renderMic() {
    const m = voice.micState;
    mic.className = m === "off" ? "" : m;
    mic.title = m === "off" ? "Mic off: click for push-to-talk" : m === "ptt" ? "Push-to-talk: hold to talk (or hold Space); click for hands-free"
      : "Hands-free: click to turn the mic off";
    $("spaceHint").hidden = m !== "ptt";
  }
  voice.on("mic", () => { renderMic(); emit("mic", voice.micState); });
  voice.on("state", () => emit("voice_state", voice.state));
  voice.on("timings", (t) => {
    if ("heard_stop" in t) Hud.lastVoice.interrupt = t.heard_stop;
    else if (!("interrupt_stop" in t)) Object.assign(Hud.lastVoice, t);
    emit("timings", t);
  });
  voice.on("log", (text) => { if (!text.startsWith("heard:")) logNote("· " + text, "err"); });
  let holdTimer = null, held = false;
  const talk = (down) => { held = down; voice.ptt(down); mic.classList.toggle("held", down); $("spaceHint").classList.toggle("held", down); };
  mic.addEventListener("pointerdown", (e) => {
    mic.setPointerCapture(e.pointerId);
    if (voice.micState === "ptt") holdTimer = setTimeout(() => { holdTimer = null; talk(true); }, 220);
  });
  mic.addEventListener("pointerup", () => {
    if (held) { talk(false); return; }
    if (holdTimer) { clearTimeout(holdTimer); holdTimer = null; }
    const now = voice.micState === "off" && voice.state === "connecting" ? voice.mode : voice.micState;
    Hud.setVoiceMode(MODES[(MODES.indexOf(now) + 1) % MODES.length]);
  });
  mic.addEventListener("pointercancel", () => { if (held) talk(false); });
  const typing = (e) => ["TEXTAREA", "INPUT", "SELECT"].includes(e.target.tagName);
  document.addEventListener("keydown", (e) => {
    if (e.code === "Space" && !e.repeat && !typing(e) && voice.micState === "ptt") { e.preventDefault(); talk(true); }
  });
  document.addEventListener("keyup", (e) => { if (e.code === "Space" && !typing(e) && held) talk(false); });
  window.addEventListener("blur", () => { if (held) talk(false); });
  renderMic();
  if (voice.wantsOn && localStorage.getItem("voiceMode")) voice.connect();

  // ---------- the face ----------
  // ?demo=listening|thinking|speaking shows a state with a made-up voice (for previews). ?face=orb forces the old orb.
  const params = new URLSearchParams(location.search);
  const DEMO = params.get("demo");
  const demoBins = new Uint8Array(256);
  const STATE_TEXT = { off: "MIC OFF", connecting: "CONNECTING", idle: "IDLE", listening: "LISTENING", thinking: "THINKING", speaking: "SPEAKING" };
  let shown = "";
  function faceInput() {
    let out;
    if (DEMO) {
      const t = performance.now() / 1000, lvl = 0.35 + 0.3 * Math.abs(Math.sin(t * 3.1) * Math.sin(t * 1.7));
      for (let i = 0; i < 256; i++) demoBins[i] = Math.max(0, 230 * lvl * Math.exp(-i / 45) * (0.6 + 0.4 * Math.sin(t * 9 + i * 0.7)));
      out = { state: DEMO, mic: lvl, out: lvl, spectrum: demoBins };
    } else {
      const lv = voice.levels(), spec = voice.spectrum();
      let state = voice.state;
      if ((state === "off" || state === "idle") && Hud.status?.busy) state = "thinking";  // typed turns animate too
      out = { state, mic: lv.mic, out: lv.out, spectrum: state === "listening" ? spec.mic : spec.out };
    }
    if (out.state !== shown) {
      shown = out.state;
      $("stateTxt").textContent = STATE_TEXT[shown] || shown.toUpperCase();
      $("statePill").className = "pill " + shown;
    }
    return out;
  }
  const THEME = { c1: [92, 200, 255], c2: [30, 70, 210], hot: [225, 248, 255], think: [185, 160, 255] };
  let face = null;
  // A face that can't start (no WebGL2, a shader the driver won't compile) must never stop the page connecting.
  if (params.get("face") !== "orb" && window.SwarmV2) {
    try { face = new SwarmV2($("swarm"), faceInput, () => THEME); if (face.failed) face = null; }
    catch (e) { console.error("swarm face failed, using the orb:", e); face = null; }
  }
  if (!face) {  // no WebGL2 / float buffers / shader failure (or ?face=orb): the old orb
    $("swarm").hidden = true; $("orb").hidden = false;
    try { face = new JarvisOrb($("orb"), faceInput); } catch (e) { console.error("orb face failed:", e); }
  }

  // ---------- clock ----------
  function tick() {
    const d = new Date(), market = document.body.classList.contains("market");
    $("clock").textContent = d.toLocaleTimeString([], { hour12: false, hour: "2-digit", minute: "2-digit", second: market ? "2-digit" : undefined });
    $("date").textContent = d.toLocaleDateString([], { weekday: "long" }).toUpperCase() + " · "
      + d.toLocaleDateString([], { day: "numeric", month: "long" }).toUpperCase();
  }
  setInterval(tick, 1000); tick();

  setInterval(loadStatus, 30000);
  renderChips();
  const hr = new Date().getHours();
  subtitle("", hr < 5 ? "Good evening, sir." : hr < 12 ? "Good morning, sir." : hr < 18 ? "Good afternoon, sir." : "Good evening, sir.");
  // panels.js and drawer.js load after this file and subscribe before the first message arrives
  setTimeout(connect, 0);
})();
