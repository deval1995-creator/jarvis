// The Jobs tab: the Job Scout's open data engineering matches (GET /api/jobs, core/jobs.py), newest first.
// It refreshes when the tab opens, when a scan finishes or finds something new, and every 5 minutes while open.
(function () {
  const H = window.Hud, P = window.Panels, L = window.JarvisLogic, { el, api } = H;
  const p = P.add("jobs", { title: "JOBS · DATA ENGINEERING", label: "Jobs", layout: "jobs", col: "left", order: 1,
                            width: 640, cls: "jobs-panel" });
  let busy = false;

  async function load() {
    let d;
    try { d = await api("/api/jobs"); } catch { return render(null, "Can't reach the Core"); }
    if (!d.enabled) return render(null, "The Job Scout is off: no jobs.json in Jarvis's local folder.");
    render(d);
  }

  function render(d, why) {
    const b = p.body; b.replaceChildren();
    const head = el("div", "jhead");
    const note = el("span", "dim small", d ? L.jobsNote(d.last_scan, d.errors) : "");
    const scan = el("button", "mini", busy ? "Scanning…" : "Scan now");
    scan.title = "Search the job boards again now (about 20 seconds)";
    scan.disabled = busy;
    scan.onclick = () => {
      busy = true; render(d, why);
      api("/api/routines/job_scout/run", { method: "POST" }).catch((e) => { busy = false; H.log("· " + e.message, "err"); render(d, why); });
    };
    head.append(note, scan);
    b.append(head);
    if (why) { b.append(el("div", "reason", why)); return; }
    const rows = L.jobRows(d.jobs, new Date());
    if (!rows.length) { b.append(el("div", "reason", "No open matches right now.")); return; }
    const list = el("div", "jlist");
    for (const r of rows) {
      const it = el("div", "jit" + (r.fresh ? " fresh" : ""));
      const name = r.url ? el("a", "jt", `${r.company} · ${r.title}`) : el("span", "jt", `${r.company} · ${r.title}`);
      if (r.url) { name.href = r.url; name.target = "_blank"; name.rel = "noopener noreferrer"; }
      const term = el("span", "", r.term);
      if (r.said) term.title = `"${r.said}"`;
      const detail = el("div", "jd");
      detail.append(el("span", "", r.where + " · "), term);
      const main = el("div", ""); main.append(name, detail);
      it.append(el("span", "jw", r.when === "new" ? "NEW" : r.when), main);
      list.append(it);
    }
    b.append(list);
  }

  H.on("layout", (l) => { if (l === "jobs") load(); });
  H.on("routine", (ev) => {
    if (ev.routine !== "job_scout") return;
    busy = ev.status === "running";
    if (ev.status !== "running") load(); else if (P.layout === "jobs") load();
  });
  H.on("announce", (ev) => { if (ev.title === "New jobs") load(); });
  H.on("core", (up) => { if (up) load(); });
  setInterval(() => { if (P.layout === "jobs") load(); }, 300000);
  load();
})();
