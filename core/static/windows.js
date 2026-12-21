// Windows Jarvis opens (stats, tables, charts, graphs, diagrams) as glass panels, and the memory approvals inbox,
// which shows only while something waits for Deval and can't be dismissed until it's answered.
(function () {
  const H = window.Hud, P = window.Panels, { el, api } = H;

  // ---------- windows ----------
  const isNum = (v) => /^[+\-−]?\s?[$€£₹]?\s?\d[\d,]*(\.\d+)?\s?%?$/.test(v.trim());
  const toneOf = (v) => (/^\+/.test(v.trim()) ? "up" : /^[-−]\s?[$€£₹]?\s?\d/.test(v.trim()) ? "down" : "");
  function renderPanel(pn, size) {
    const box = el("section", "panelw");
    if (pn.span > 1) box.style.gridColumn = `span ${pn.span}`;
    if (pn.title) box.append(el("h5", "", pn.title));
    if (pn.type === "stats") {
      const g = el("div", "stats");
      for (const st of pn.stats) {
        const c = el("div", "stat");
        const tone = { up: "up", down: "down", warn: "warnc" }[st.tone] || "";
        c.append(el("div", "v " + tone, st.value), el("div", "l", st.label));
        g.append(c);
      }
      box.append(g);
    } else if (pn.type === "table") {
      const tb = pn.table, wrap = el("div", "tablewrap"), t = el("table"), head = el("tr");
      const numeric = tb.columns.map((_, i) => tb.rows.length > 0 && tb.rows.every((r) => !r[i] || isNum(r[i])));
      tb.columns.forEach((c, i) => head.append(el("th", numeric[i] ? "num" : "", c)));
      t.append(head);
      for (const r of tb.rows) {
        const tr = el("tr");
        tb.columns.forEach((_, i) => tr.append(el("td", ((numeric[i] ? "num " : "") + toneOf(r[i] || "")).trim(), r[i] ?? "")));
        t.append(tr);
      }
      wrap.append(t); box.append(wrap);
    } else if (pn.type === "items") {
      const list = el("div", "items");
      for (const it of pn.items) {
        const row = el("div", "it"), right = el("div");
        if (it.url && /^https?:\/\//i.test(it.url)) {  // the Core keeps only http(s) links
          const a = el("a", "", it.title);
          a.href = it.url; a.target = "_blank"; a.rel = "noopener noreferrer";
          const t = el("div"); t.append(a); right.append(t);
        } else {
          right.append(el("div", "", it.title));
        }
        if (it.detail) right.append(el("div", "d", it.detail));
        row.append(el("div", "wh", it.when || ""), right);
        list.append(row);
      }
      box.append(list);
    } else if (pn.type === "image") {
      const img = el("img", "wimg"); img.src = pn.image.src; img.alt = pn.image.caption || "";
      box.append(img);
      if (pn.image.caption) box.append(el("div", "note", pn.image.caption));
    } else if (pn.type === "text") {
      box.append(el("div", "wtext", pn.text));
    } else if (pn.type === "chart") {
      const cv = el("canvas", "wchart " + size);
      box.append(cv);
      requestAnimationFrame(() => new JarvisChart(cv, pn.chart));
    } else if (pn.type === "graph") {
      const cv = el("canvas", "wgraph " + size);
      box.append(cv);
      requestAnimationFrame(() => new JarvisGraph(cv, pn.graph));
    } else if (pn.type === "diagram") {
      const wrap = el("div");
      box.append(wrap);
      new JarvisDiagram(wrap, pn.diagram);
    }
    return box;
  }

  const SIZE_W = { small: 380, medium: 640, large: 940 };
  const wins = new Map();
  let winN = 0;
  function renderWindow(w) {
    const pid = "win-" + w.id, size = w.size || "medium";
    let p = wins.get(w.id);
    const fresh = !p;
    if (fresh) {
      p = P.add(pid, { title: w.title, layout: "any", floating: true, width: SIZE_W[size] || 640, cls: "win" });
      p.x.title = "Close";
      p.x.onclick = (e) => { e.stopPropagation(); api(`/api/windows/${w.id}`, { method: "DELETE" }).catch(() => dropWindow(w.id)); };
      wins.set(w.id, p);
    }
    p.titleEl.textContent = w.title;
    p.head.textContent = w.subtitle || "";
    p.el.className = "w win size-" + size;
    if (fresh || p.el.dataset.size !== size) {  // place it: centred, cascading; full fills the screen
      if (size === "full") { p.el.style.width = `calc(100vw - 68px)`; p.el.style.left = "34px"; p.el.style.top = "110px"; }
      else {
        const k = winN++ % 5, width = Math.min(SIZE_W[size] || 640, innerWidth - 40);
        p.el.style.width = width + "px";
        p.el.style.left = Math.max(10, (innerWidth - width) / 2 + (k - 2) * 28) + "px";
        p.el.style.top = 120 + k * 24 + "px";
      }
      p.el.dataset.size = size;
    }
    const grid = el("div", "pgrid");
    grid.style.gridTemplateColumns = `repeat(${w.columns || 1}, minmax(0, 1fr))`;
    for (const pn of w.panels || []) grid.append(renderPanel(pn, size));
    if (!(w.panels || []).length) grid.append(el("div", "empty", "Nothing to show."));
    p.body.replaceChildren(grid);
    if (w.note) p.body.append(el("div", "note", w.note));
    P.forward(pid);
  }
  function dropWindow(id) {
    const p = wins.get(id);
    if (!p) return;
    wins.delete(id);
    p.el.classList.add("off");
    setTimeout(() => P.remove("win-" + id), 450);
  }
  async function loadWindows() { try { for (const w of await api("/api/windows")) renderWindow(w); } catch { /* Core offline */ } }

  // ---------- memory approvals ----------
  const inbox = P.add("inbox", { title: "NEEDS YOUR APPROVAL", layout: "any", col: "left", order: 3, width: 340,
                                 conditional: true, closable: false });
  function describe(p) {
    if (p.action === "forget") return "Forget: " + p.text;
    if (p.action === "update") return "Change to: " + p.text;
    return p.text;
  }
  function proposalCard(p) {
    const c = el("div", "item");
    c.append(el("div", "tag", [p.action, p.kind, p.category, p.confidence && p.confidence < 1 ? "inferred" : null]
      .filter(Boolean).join(" · ")));
    c.append(el("div", "", describe(p)));
    if (p.review_reason) c.append(el("div", "why", p.review_reason));
    const actions = el("div", "actions");
    const yes = el("button", "b primary", "Approve"), edit = el("button", "b", "Edit"), no = el("button", "b", "Reject");
    let editor = null;
    edit.onclick = () => {
      if (editor || p.action === "forget") return;
      editor = el("input"); editor.type = "text"; editor.value = p.text;
      c.insertBefore(editor, actions); editor.focus();
    };
    yes.onclick = () => api(`/api/memory/proposals/${p.id}/approve`, { method: "POST",
      body: JSON.stringify(editor ? { text: editor.value } : {}) }).catch((e) => alert(e.message));
    no.onclick = () => api(`/api/memory/proposals/${p.id}/reject`, { method: "POST" }).catch((e) => alert(e.message));
    actions.append(yes);
    if (p.action !== "forget") actions.append(edit);
    actions.append(no);
    c.append(actions);
    return c;
  }
  async function loadInbox() {
    let items = [];
    try { items = await api("/api/memory/proposals"); } catch { return; }
    inbox.body.replaceChildren(...items.map(proposalCard));
    inbox.head.textContent = items.length ? String(items.length) : "";
    P.setActive("inbox", items.length > 0);
  }

  H.on("window", (ev) => renderWindow(ev.window));
  H.on("window_closed", (ev) => dropWindow(ev.id));
  for (const t of ["memory_proposal", "memory_decided", "memory_review"]) H.on(t, loadInbox);
  H.on("core", (up) => { if (up) { loadWindows(); loadInbox(); } });
})();
