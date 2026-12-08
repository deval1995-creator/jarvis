// Frosted-glass panels floating over the swarm: drag by the header (position remembered per layout), ✕ hides a
// panel for the rest of the day, forward() brings one back when something happens. Panels nobody has moved stack
// themselves in a left or right column. A panel never moves on its own while the pointer is over it or it's held.
(function () {
  const L = window.JarvisLogic, { el } = window.Hud;
  const root = document.getElementById("panels");
  const GAP = 16, TOP = 150, SIDE = 34, BOTTOM_ROOM = 190;  // below the top bar; above the subtitles and input
  const panels = new Map();
  let layout = "day", z = 10;

  const today = () => L.etNow().date;
  const load = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } };
  const save = (k, v) => localStorage.setItem(k, JSON.stringify(v));
  const hiddenMap = () => load("jarvis.hidden", {});
  const posKey = (p) => `jarvis.pos.${p.layout === "any" ? "any" : layout}.${p.id}`;
  const busy = (p) => p.el.matches(":hover") || p.dragging;

  // opts: {title, layout: "day"|"market"|"any", col: "left"|"right", order, width, closable, conditional, cls}
  function add(id, opts) {
    const p = { id, layout: "day", col: "left", order: 0, width: 260, closable: true, conditional: false, active: true,
                forced: false, ...opts };
    if (p.conditional) p.active = false;  // shown only while it has something (approvals waiting)
    p.el = el("section", "w" + (p.cls ? " " + p.cls : ""));
    p.el.dataset.id = id;
    p.el.style.width = p.width + "px";
    const h = el("h4");
    p.titleEl = el("span", "t", p.title);
    p.head = el("span", "hx");
    h.append(p.titleEl, p.head);
    if (p.closable) {
      p.x = el("button", "x", "✕"); p.x.title = "Hide until tomorrow";
      p.x.onclick = (e) => { e.stopPropagation(); hide(id); };
      h.append(p.x);
    }
    p.body = el("div", "wb");
    p.el.append(h, p.body);
    root.append(p.el);
    drag(p, h);
    p.el.addEventListener("pointerdown", () => { p.el.style.zIndex = ++z; });
    new ResizeObserver(() => reflow()).observe(p.el);
    panels.set(id, p);
    apply();
    return p;
  }

  function drag(p, handle) {
    handle.addEventListener("pointerdown", (e) => {
      if (e.target.closest("button, input, select, a")) return;
      const r = p.el.getBoundingClientRect(), dx = e.clientX - r.left, dy = e.clientY - r.top;
      handle.setPointerCapture(e.pointerId);
      p.dragging = true; p.el.classList.add("dragging");
      handle.onpointermove = (m) => place(p, L.clampPos({ x: m.clientX - dx, y: m.clientY - dy }, size(p), view()));
      handle.onpointerup = () => {
        handle.onpointermove = null; p.dragging = false; p.el.classList.remove("dragging");
        save(posKey(p), { x: parseFloat(p.el.style.left), y: parseFloat(p.el.style.top) });
      };
    });
  }

  const view = () => ({ W: innerWidth, H: innerHeight });
  const size = (p) => ({ w: p.el.offsetWidth || p.width, h: p.el.offsetHeight || 100 });
  const place = (p, pos) => { p.el.style.left = pos.x + "px"; p.el.style.top = pos.y + "px"; };
  const visible = (p) => !p.el.classList.contains("off");

  // Unmoved panels stack in their column; moved ones stay where Deval put them (kept on screen).
  function reflow() {
    const cols = { left: TOP, right: TOP };
    const vis = [...panels.values()].filter(visible);
    const list = L.stackOrder(vis).map((id) => panels.get(id));
    for (const p of list) {
      const saved = load(posKey(p), null), s = size(p);
      if (p.floating) continue;  // windows Jarvis opens place themselves
      let pos;
      if (saved) pos = L.clampPos(saved, s, view());
      else {
        const y = cols[p.col];
        cols[p.col] = y + s.h + GAP;
        pos = { x: p.col === "left" ? SIDE : innerWidth - s.w - SIDE, y };
        if (y + s.h > innerHeight - BOTTOM_ROOM && p.col === "left") pos.x = SIDE;  // tall stacks may overlap the input; rare
      }
      if (busy(p)) continue;
      place(p, pos);
    }
  }

  function apply() {
    const hidden = hiddenMap(), day = today();
    for (const p of panels.values()) {
      const inLayout = p.layout === "any" || p.layout === layout;
      const show = p.active && (p.forced || (inLayout && !(p.closable && L.isHidden(hidden, p.id, day))));
      p.el.classList.toggle("off", !show);
    }
    reflow();
  }

  function hide(id) {
    const h = hiddenMap(); h[id] = today(); save("jarvis.hidden", h);
    const p = panels.get(id); if (p) p.forced = false;
    apply(); window.Hud.emit("panels");
  }
  function show(id) {
    const h = hiddenMap(); delete h[id]; save("jarvis.hidden", h);
    apply(); window.Hud.emit("panels");
  }
  // Something happened that Deval should see: un-hide it, and show it even outside its layout until the layout changes.
  function forward(id) {
    const p = panels.get(id);
    if (!p) return;
    const h = hiddenMap(); delete h[id]; save("jarvis.hidden", h);
    if (p.layout !== "any" && p.layout !== layout) p.forced = true;
    apply();
    p.el.style.zIndex = ++z;
    p.el.classList.remove("pulse"); void p.el.offsetWidth; p.el.classList.add("pulse");
    window.Hud.emit("panels");
  }
  function setLayout(l) {
    if (l === layout) return;
    layout = l;
    for (const p of panels.values()) p.forced = false;
    document.body.classList.toggle("market", l === "market");
    document.body.classList.toggle("day", l !== "market");
    apply(); window.Hud.emit("layout", l);
  }
  function setActive(id, on) { const p = panels.get(id); if (p && p.active !== on) { p.active = on; apply(); } }
  const list = () => [...panels.values()].filter((p) => p.closable && !p.floating)
    .map((p) => ({ id: p.id, title: p.label || p.title.charAt(0) + p.title.slice(1).toLowerCase(), layout: p.layout, hidden: L.isHidden(hiddenMap(), p.id, today()) }));
  function reset() {
    for (const k of Object.keys(localStorage)) if (k.startsWith("jarvis.pos.") || k === "jarvis.hidden") localStorage.removeItem(k);
    apply(); window.Hud.emit("panels");
  }
  function remove(id) { const p = panels.get(id); if (p) { p.el.remove(); panels.delete(id); reflow(); } }

  addEventListener("resize", reflow);
  setInterval(apply, 60000);  // a panel hidden yesterday comes back after midnight
  document.body.classList.add("day");
  window.Panels = { add, show, hide, forward, setLayout, setActive, list, reset, remove, get: (id) => panels.get(id),
                    get layout() { return layout; }, reflow };
})();
