// The two drawers. History (right): the whole conversation, with tool notes, approvals and errors, and New.
// Settings (left): microphone and speaker, voice mode, which panels show, reset layout.
// Esc (when no reply is running) or a click outside closes them.
(function () {
  const H = window.Hud, P = window.Panels, { el } = H, voice = H.voice;
  const $ = (id) => document.getElementById(id);
  const drawers = { history: $("drawerHistory"), settings: $("drawerSettings") };
  const buttons = { history: $("btnHistory"), settings: $("btnSettings") };
  let open = null;

  function setOpen(name) {
    open = name;
    for (const [k, d] of Object.entries(drawers)) {
      d.hidden = false;  // kept in the layout so the slide animates
      d.classList.toggle("open", k === name);
      buttons[k].classList.toggle("on", k === name);
    }
    if (name === "history") { renderHistory(); scrollEnd(); }
    if (name === "settings") { renderPanelList(); loadDevices(); }
  }
  const Drawer = window.Drawer = {
    open: setOpen, close: () => setOpen(null), toggle: (name) => setOpen(open === name ? null : name),
    get current() { return open; },
  };
  buttons.history.onclick = (e) => { e.stopPropagation(); Drawer.toggle("history"); };
  buttons.settings.onclick = (e) => { e.stopPropagation(); Drawer.toggle("settings"); };
  H.on("escape", () => { if (open) Drawer.close(); });
  document.addEventListener("pointerdown", (e) => {
    if (open && !e.target.closest(".drawer, .icon, #modal")) Drawer.close();
  });
  const typing = (e) => ["TEXTAREA", "INPUT", "SELECT"].includes(e.target.tagName);
  document.addEventListener("keydown", (e) => {
    if (!typing(e) && !e.ctrlKey && !e.altKey && !e.metaKey && (e.key === "h" || e.key === "H")) Drawer.toggle("history");
  });

  // ---------- history ----------
  const hist = drawers.history;
  const head = el("div", "dhead");
  const newBtn = el("button", "b", "New conversation");
  newBtn.onclick = () => H.newConversation().catch((e) => H.log("· " + e.message, "err"));
  head.append(el("h3", "", "CONVERSATION"), newBtn);
  const log = el("div", "dlog");
  hist.append(head, log);
  const nodes = new WeakMap();
  const scrollEnd = () => { log.scrollTop = log.scrollHeight; };
  function nodeFor(t) {
    if (t.kind === "note") return el("div", "note " + (t.cls || ""), t.text);
    const m = el("div", "msg " + t.role + (t.cut ? " cut" : "") + (t.err ? " err" : ""));
    const who = t.role === "user" ? "YOU" + (t.source && t.source !== "typed" ? " · " + t.source.toUpperCase() : "") : "JARVIS";
    m.append(el("span", "who", who), el("span", "body", t.text));
    return m;
  }
  function renderHistory() {
    log.replaceChildren(...H.turns.map((t) => { const n = nodeFor(t); nodes.set(t, n); return n; }));
    if (!H.turns.length) log.append(el("div", "empty", "Nothing said yet."));
  }
  H.on("log", (t) => {
    if (open !== "history") return;
    const near = log.scrollHeight - log.scrollTop - log.clientHeight < 60;
    const old = nodes.get(t), n = nodeFor(t);
    nodes.set(t, n);
    if (old && old.isConnected) old.replaceWith(n);
    else {
      log.querySelector(".empty")?.remove();
      const i = H.turns.indexOf(t), next = H.turns[i + 1] && nodes.get(H.turns[i + 1]);
      if (next && next.isConnected) log.insertBefore(n, next); else log.append(n);
    }
    if (near) scrollEnd();
  });
  H.on("log_reset", () => { if (open === "history") renderHistory(); });

  // ---------- settings ----------
  const set = drawers.settings;
  const shead = el("div", "dhead"); shead.append(el("h3", "", "SETTINGS")); set.append(shead);
  const sec = (title) => { const s = el("section", "dsec"); s.append(el("h4", "", title)); set.append(s); return s; };
  const audio = sec("VOICE");
  const field = (label, ctl) => { const l = el("label", "field"); l.append(el("span", "", label), ctl); return l; };
  const mode = el("select");
  for (const [v, t] of [["off", "Mic off"], ["ptt", "Push-to-talk (hold Space)"], ["hands-free", "Hands-free"]]) mode.append(new Option(t, v));
  mode.onchange = () => H.setVoiceMode(mode.value);
  const syncMode = () => { mode.value = voice.micState === "off" && voice.state === "connecting" ? voice.mode : voice.micState; };
  H.on("mic", syncMode);
  const micdev = el("select"), spkdev = el("select"), test = el("button", "b", "Test speaker");
  micdev.onchange = () => voice.setMic(micdev.value);
  spkdev.onchange = () => voice.setSpeaker(spkdev.value);
  test.onclick = () => voice.testSpeaker();
  audio.append(field("Voice mode", mode), field("Microphone", micdev), field("Speaker", spkdev), test);
  async function loadDevices() {
    let d;
    try { d = await voice.devices(); } catch { return; }
    const fill = (sel, list, chosen, what) => {
      sel.replaceChildren(new Option(`System default ${what}`, ""), ...list.map((x) => new Option(x.label, x.id)));
      sel.value = list.some((x) => x.id === chosen) ? chosen : "";
    };
    fill(micdev, d.mics, d.mic, "microphone");
    fill(spkdev, d.speakers, d.speaker, "speaker");
    spkdev.disabled = !d.canPickSpeaker;
    if (!d.canPickSpeaker) spkdev.title = "This browser can't choose a speaker";
    if (d.mics.length && !d.mics[0].label.trim()) micdev.title = "Turn the mic on once to see device names";
  }
  voice.onDevicesChanged(loadDevices);
  voice.on("state", (s) => { if (s === "idle") loadDevices(); });  // names appear once the mic is allowed

  const panels = sec("PANELS");
  const plist = el("div", "plist");
  const reset = el("button", "b", "Reset layout");
  reset.title = "Put every panel back in its place and show the hidden ones";
  reset.onclick = () => { P.reset(); renderPanelList(); };
  panels.append(plist, reset);
  function renderPanelList() {
    const names = { day: "day", market: "market", jobs: "jobs", any: "" };
    plist.replaceChildren(...P.list().map((p) => {
      const l = el("label", "pitem"), cb = el("input");
      cb.type = "checkbox"; cb.checked = !p.hidden;
      cb.onchange = () => (cb.checked ? P.show(p.id) : P.hide(p.id));
      l.append(cb, el("span", "", p.title), el("span", "dim small", names[p.layout] || ""));
      return l;
    }));
  }
  H.on("panels", () => { if (open === "settings") renderPanelList(); });

  const note = el("div", "dnote", "The previous HUD stays at "), a = el("a", "", "/classic");
  a.href = "/classic"; note.append(a, document.createTextNode(" for now.")); set.append(note);
  syncMode(); loadDevices();
})();
