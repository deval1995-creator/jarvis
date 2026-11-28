// Block diagrams for Jarvis's windows: boxes in lanes joined by arrows, drawn as SVG in the HUD style.
//
//   new JarvisDiagram(container, { lanes: [{id, label, sub}],
//                                  nodes: [{id, lane, row, label, sub, detail}],
//                                  edges: [{from, to, label}] })
//
// Lanes are columns left to right; `row` places a box in its lane. Arrows leave the side facing
// their target, and light flows along them. Hover a box to see what it does and light up its links.
// Every string goes in with textContent, so nothing in a diagram can run.
(() => {
  const NS = "http://www.w3.org/2000/svg";
  const NW = 178, NH = 50, PADX = 14, HEAD = 46, GAPX = 70, GAPY = 20, MARGIN = 12;
  const COLOURS = [[190, 140, 255], [79, 227, 161], [92, 200, 255], [255, 196, 92], [255, 120, 160],
                   [120, 235, 230], [240, 240, 140], [160, 200, 255]];
  const rgba = (c, a) => `rgba(${c[0]},${c[1]},${c[2]},${a})`;
  const ELLIPSIS = String.fromCharCode(8230);
  const short = (s, n) => (s && s.length > n ? s.slice(0, n - 1) + ELLIPSIS : s || "");
  let seq = 0;

  const mk = (tag, attrs = {}, parent) => {
    const e = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    if (parent) parent.append(e);
    return e;
  };
  const text = (parent, x, y, s, cls, anchor = "middle") => {
    const t = mk("text", { x, y, class: cls, "text-anchor": anchor }, parent);
    t.textContent = s;
    return t;
  };

  class JarvisDiagram {
    constructor(container, d) {
      this.box = container;
      const id = "jd" + ++seq;
      const laneIdx = new Map(d.lanes.map((l, i) => [l.id, i]));
      const laneW = NW + PADX * 2;
      const rows = Math.max(...d.nodes.map((n) => n.row)) + 1;
      const W = MARGIN * 2 + d.lanes.length * laneW + (d.lanes.length - 1) * GAPX;
      const H = MARGIN * 2 + HEAD + rows * (NH + GAPY) + 4;
      const laneX = (i) => MARGIN + i * (laneW + GAPX);

      const svg = mk("svg", { viewBox: `0 0 ${W} ${H}`, class: "jdiagram", role: "img" });
      svg.style.aspectRatio = `${W} / ${H}`;
      const defs = mk("defs", {}, svg);
      const marker = mk("marker", { id: id + "a", viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 7,
                                    markerHeight: 7, orient: "auto-start-reverse" }, defs);
      mk("path", { d: "M0,0 L10,5 L0,10 z", class: "jd-head" }, marker);

      // lanes: a faint column with its heading
      d.lanes.forEach((l, i) => {
        const c = COLOURS[i % COLOURS.length], g = mk("g", { class: "jd-lane" }, svg);
        g.style.animationDelay = i * 70 + "ms";
        mk("rect", { x: laneX(i), y: MARGIN, width: laneW, height: H - MARGIN * 2, rx: 8,
                     fill: rgba(c, 0.035), stroke: rgba(c, 0.28), "stroke-dasharray": "3 4" }, g);
        text(g, laneX(i) + laneW / 2, MARGIN + 18, short(l.label, 26).toUpperCase(), "jd-lt").style.fill = rgba(c, 0.95);
        if (l.sub) text(g, laneX(i) + laneW / 2, MARGIN + 33, short(l.sub, 32), "jd-ls");
      });

      // where each box sits
      const pos = new Map();
      for (const n of d.nodes) {
        const i = laneIdx.get(n.lane);
        pos.set(n.id, { n, i, x: laneX(i) + PADX, y: MARGIN + HEAD + n.row * (NH + GAPY), c: COLOURS[i % COLOURS.length] });
      }

      // arrows: spread several on one side of a box so they don't sit on top of each other
      const ends = new Map();  // "id:side" -> list of edge indexes
      const plan = d.edges.map((e, k) => {
        const a = pos.get(e.from), b = pos.get(e.to);
        let sa, sb;
        if (a.i === b.i) {
          if (Math.abs(a.n.row - b.n.row) === 1) { sa = a.n.row < b.n.row ? "b" : "t"; sb = sa === "b" ? "t" : "b"; }
          else { sa = sb = "r"; }
        } else { sa = b.i > a.i ? "r" : "l"; sb = sa === "r" ? "l" : "r"; }
        for (const key of [e.from + ":" + sa, e.to + ":" + sb]) (ends.get(key) || ends.set(key, []).get(key)).push(k);
        return { e, a, b, sa, sb };
      });
      const anchor = (p, side, k, id) => {
        const list = ends.get(id + ":" + side), j = list.indexOf(k), off = (j - (list.length - 1) / 2) * 9;
        if (side === "r") return [p.x + NW, p.y + NH / 2 + off];
        if (side === "l") return [p.x, p.y + NH / 2 + off];
        if (side === "t") return [p.x + NW / 2 + off * 2, p.y];
        return [p.x + NW / 2 + off * 2, p.y + NH];
      };

      const edgeLayer = mk("g", {}, svg), labelLayer = mk("g", {}, svg), nodeLayer = mk("g", {}, svg);
      this.edges = plan.map(({ e, a, b, sa, sb }, k) => {
        const [x1, y1] = anchor(a, sa, k, e.from), [x2, y2] = anchor(b, sb, k, e.to);
        let c1, c2;
        if (sa === "r" && sb === "r") { const bulge = 34 + Math.abs(y2 - y1) * 0.08; c1 = [x1 + bulge, y1]; c2 = [x2 + bulge, y2]; }
        else if (sa === "t" || sa === "b") { const dy = (y2 - y1) / 2; c1 = [x1, y1 + dy]; c2 = [x2, y2 - dy]; }
        else { const dx = (x2 - x1) / 2; c1 = [x1 + dx, y1]; c2 = [x2 - dx, y2]; }
        const path = `M${x1},${y1} C${c1[0]},${c1[1]} ${c2[0]},${c2[1]} ${x2},${y2}`;
        const g = mk("g", { class: "jd-edge" }, edgeLayer);
        g.style.animationDelay = 300 + k * 25 + "ms";
        mk("path", { d: path, class: "jd-line", "marker-end": `url(#${id}a)` }, g);
        const flow = mk("path", { d: path, class: "jd-flow" }, g);
        flow.style.stroke = rgba(a.c, 0.9);
        flow.style.animationDelay = -((k * 0.37) % 1.6) + "s";
        let lab = null;
        if (e.label) {  // at the curve's midpoint
          const t = 0.5, u = 1 - t;
          const mx = u ** 3 * x1 + 3 * u * u * t * c1[0] + 3 * u * t * t * c2[0] + t ** 3 * x2;
          const my = u ** 3 * y1 + 3 * u * u * t * c1[1] + 3 * u * t * t * c2[1] + t ** 3 * y2;
          lab = mk("g", { class: "jd-elab" }, labelLayer);
          lab.style.animationDelay = 400 + k * 25 + "ms";
          const w = e.label.length * 5.9 + 10;
          mk("rect", { x: mx - w / 2, y: my - 8, width: w, height: 15, rx: 3 }, lab);
          text(lab, mx, my + 3.5, e.label, "jd-et");
        }
        return { e, g, lab };
      });

      // boxes
      this.nodes = new Map();
      for (const p of pos.values()) {
        const { n, x, y, c } = p, g = mk("g", { class: "jd-node", tabindex: 0 }, nodeLayer);
        g.style.animationDelay = 120 + p.i * 70 + n.row * 30 + "ms";
        mk("rect", { x, y, width: NW, height: NH, rx: 5, fill: rgba(c, 0.09), stroke: rgba(c, 0.75), class: "jd-box" }, g);
        mk("rect", { x, y: y + 6, width: 3, height: NH - 12, fill: rgba(c, 0.95) }, g);
        text(g, x + NW / 2, y + (n.sub ? 21 : 30), short(n.label, 22), "jd-nt");
        if (n.sub) text(g, x + NW / 2, y + 37, short(n.sub, 30), "jd-ns");
        g.addEventListener("mouseenter", () => this.focus(n.id));
        g.addEventListener("focus", () => this.focus(n.id));
        g.addEventListener("mouseleave", () => this.focus(null));
        g.addEventListener("blur", () => this.focus(null));
        this.nodes.set(n.id, { n, g, p });
      }

      this.svg = svg; this.W = W; this.H = H;
      this.tip = document.createElement("div");
      this.tip.className = "jd-tip"; this.tip.hidden = true;
      container.classList.add("jd-wrap");
      container.append(svg, this.tip);
    }

    focus(id) {
      this.svg.classList.toggle("jd-dim", !!id);
      const near = new Set(id ? [id] : []);
      for (const ed of this.edges) {
        const on = !!id && (ed.e.from === id || ed.e.to === id);
        ed.g.classList.toggle("jd-hi", on);
        if (ed.lab) ed.lab.classList.toggle("jd-hi", on);
        if (on) { near.add(ed.e.from); near.add(ed.e.to); }
      }
      for (const [nid, nd] of this.nodes) nd.g.classList.toggle("jd-hi", near.has(nid));
      if (!id) { this.tip.hidden = true; return; }
      const { n, p } = this.nodes.get(id);
      this.tip.replaceChildren();
      const h = document.createElement("b"); h.textContent = n.label;
      this.tip.append(h);
      if (n.sub) { const s = document.createElement("span"); s.textContent = n.sub; this.tip.append(s); }
      if (n.detail) { const t = document.createElement("div"); t.textContent = n.detail; this.tip.append(t); }
      this.tip.hidden = false;
      // place it beside the box, in the wrapper's pixels
      const k = this.svg.getBoundingClientRect().width / this.W;
      const box = this.box.getBoundingClientRect(), sv = this.svg.getBoundingClientRect();
      const left = sv.left - box.left + this.box.scrollLeft, top = sv.top - box.top + this.box.scrollTop;
      let x = left + (p.x + NW + 8) * k, y = top + p.y * k;
      if (x + 270 > this.box.scrollLeft + box.width) x = left + p.x * k - 278;
      this.tip.style.left = Math.max(4, x) + "px";
      this.tip.style.top = Math.max(4, y) + "px";
    }
  }

  window.JarvisDiagram = JarvisDiagram;
})();
