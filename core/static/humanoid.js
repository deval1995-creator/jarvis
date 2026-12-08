// Jarvis as a particle humanoid: a head-and-shoulders bust made of glowing points, drawn on a <canvas>.
//
//   new JarvisHumanoid(canvas, () => ({ state, mic, out, spectrum }))   (same input as JarvisOrb)
//
// The shape is generated here (no model file, no library): a displaced ellipsoid head with brow, eye
// sockets, nose, lips and jaw; a neck; shoulders and chest from superellipse cross-sections, fading out
// at the bottom; a small reactor glow in the chest. States:
//   idle       slow breathing and head sway
//   listening  head tilts, eyes brighten, the face shimmers with your voice
//   thinking   amber; a scan line sweeps down the figure
//   speaking   the jaw opens with Jarvis's voice and ripples run out from the mouth
//   off        dim, partly dissolved
// Every state change bursts the particles outward and they reassemble.
(() => {
  const TAU = Math.PI * 2;
  const PALETTE = {
    idle:      { main: [92, 200, 255],  hot: [200, 240, 255] },
    listening: { main: [130, 220, 255], hot: [235, 250, 255] },
    thinking:  { main: [120, 190, 240], hot: [255, 205, 130] },
    speaking:  { main: [92, 200, 255],  hot: [210, 245, 255] },
    off:       { main: [70, 130, 170],  hot: [150, 190, 215] },
  };
  const mix = (a, b, t) => a.map((x, i) => x + (b[i] - x) * t);
  const rgba = (c, a) => `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${Math.max(0, Math.min(1, a)).toFixed(3)})`;
  const smooth = (e0, e1, x) => { const t = Math.max(0, Math.min(1, (x - e0) / (e1 - e0))); return t * t * (3 - 2 * t); };
  let seed = 7;
  const rnd = () => ((seed = (seed * 16807) % 2147483647) - 1) / 2147483646;

  // ---- the shape (y up, z toward the viewer, head radius ~1) ----
  const PIVOT = [0, -0.85, 0];        // the head turns about the top of the neck
  const MOUTH = [0, -0.43, 0.83];

  // A point on the unit sphere -> a point on the face/skull.
  function head(ux, uy, uz) {
    let x = ux * 0.74, y = uy * 1.0, z = uz * (uz < 0 ? 0.95 : 0.86);
    if (y < -0.1) { const k = (-y - 0.1) / 0.9; x *= 1 - 0.4 * k; if (uz < 0) z *= 1 - 0.35 * k; }  // jaw and chin
    const f = Math.max(0, uz);                                                    // features only on the front
    const ax = Math.abs(x);
    z += f * 0.21 * Math.exp(-((x / 0.085) ** 2)) * Math.exp(-(((y + 0.08) / 0.2) ** 2));            // nose
    z -= f * 0.10 * Math.exp(-(((ax - 0.27) / 0.12) ** 2) - (((y - 0.12) / 0.085) ** 2));            // eye sockets
    z += f * 0.05 * Math.exp(-(((y - 0.27) / 0.06) ** 2)) * smooth(0.55, 0.3, ax);                   // brow
    z += f * 0.035 * Math.exp(-(((y + 0.38) / 0.05) ** 2) - ((x / 0.2) ** 2));                       // upper lip
    z -= f * 0.04 * Math.exp(-(((y + 0.44) / 0.025) ** 2) - ((x / 0.22) ** 2));                      // mouth line
    z += f * 0.04 * Math.exp(-(((y + 0.78) / 0.1) ** 2) - ((x / 0.18) ** 2));                        // chin
    x += Math.sign(x) * 0.04 * Math.exp(-((uz / 0.25) ** 2) - (((y - 0.02) / 0.18) ** 2));           // ears
    return [x, y, z];
  }
  const front = (ux, uy) => head(ux, uy, Math.sqrt(Math.max(0, 1 - ux * ux - uy * uy)));

  // P: x y z, kind (0 skull, 1 jaw, 2 feature, 3 body), base alpha, burst direction xyz, phase
  const pts = [];
  const add = (p, kind, alpha) => {
    const u = rnd() * TAU, v = Math.acos(2 * rnd() - 1);
    pts.push({ p, kind, alpha, d: [Math.sin(v) * Math.cos(u), Math.cos(v), Math.sin(v) * Math.sin(u)], ph: rnd() * TAU, r: rnd() });
  };
  const N_HEAD = 3400;
  for (let i = 0; i < N_HEAD; i++) {               // Fibonacci sphere: even spacing
    const y = 1 - (i / (N_HEAD - 1)) * 2, r = Math.sqrt(1 - y * y), th = i * Math.PI * (3 - Math.sqrt(5));
    const p = head(Math.cos(th) * r, y, Math.sin(th) * r);
    add(p, p[1] < -0.41 && p[2] > -0.3 ? 1 : 0, 0.75);
  }
  // feature lines: almond eyes, lips, nose ridge, brows
  for (const s of [-1, 1]) {
    for (let i = 0; i < 46; i++) {
      const a = (i / 46) * TAU, ux = (s * 0.27 + Math.cos(a) * 0.1) / 0.74, uy = 0.12 + Math.sin(a) * 0.04 * (1 - 0.3 * Math.cos(a) * s);
      add(front(ux, uy), 2, 1);
    }
    for (let i = 0; i < 26; i++) {
      const t = i / 25, ux = (s * (0.12 + t * 0.3)) / 0.74, uy = 0.25 + 0.04 * Math.sin(t * Math.PI);
      add(front(ux, uy), 2, 0.85);
    }
  }
  for (let i = 0; i < 60; i++) {
    const t = i / 59, x = (t - 0.5) * 0.44, up = i % 2 === 0;
    const uy = -0.43 + (up ? 0.035 : -0.03) * Math.sin(t * Math.PI);
    const p = front(x / 0.74 / (1 - 0.4 * ((0.43 - 0.1) / 0.9)), uy);
    add(p, up ? 2 : 1, 1);
  }
  for (let i = 0; i < 24; i++) add(front(0, 0.18 - i * 0.017), 2, 0.7);

  // neck, shoulders, chest
  const halfW = (y) => 0.36 + 1.12 * smooth(-1.15, -2.05, y) ** 0.8 - 0.1 * smooth(-2.3, -2.95, y);
  const halfD = (y) => 0.36 + 0.26 * smooth(-1.2, -2.0, y);
  let nb = 0;
  while (nb < 4200) {
    const y = -0.8 - rnd() * 2.15;
    if (rnd() > halfW(y) / 1.5) continue;           // even density by perimeter
    const a = rnd() * TAU, c = Math.cos(a), s = Math.sin(a);
    const top = smooth(-1.2, -1.9, y);              // round the shoulder tops
    const ex = 0.5 + 0.35 * top;
    let x = halfW(y) * Math.sign(c) * Math.abs(c) ** ex, z = halfD(y) * Math.sign(s) * Math.abs(s) ** 0.85 - 0.08;
    z += 0.08 * Math.exp(-(((y + 2.0) / 0.35) ** 2)) * Math.max(0, s) * Math.exp(-((x / 0.7) ** 2));    // chest
    add([x, y, z], 3, 0.7 * smooth(-2.95, -2.25, y));
    nb++;
  }
  const REACTOR = [0, -2.0, halfD(-2.0) + 0.02];
  for (let i = 0; i < 40; i++) { const a = (i / 40) * TAU; add([Math.cos(a) * 0.13, -2.0 + Math.sin(a) * 0.13, REACTOR[2]], 2, 0.9); }
  const MOTES = Array.from({ length: 140 }, () => ({ x: (rnd() - 0.5) * 4.4, y: -3 + rnd() * 4.4, z: (rnd() - 0.5) * 2, v: 0.08 + rnd() * 0.2, r: rnd() }));

  const BUCKETS = 12;

  class JarvisHumanoid {
    constructor(canvas, input) {
      this.cv = canvas; this.g = canvas.getContext("2d"); this.input = input;
      this.t = 0; this.last = performance.now(); this.active = true;
      this.energy = 0; this.heat = 0; this.jaw = 0; this.burst = 0; this.dissolve = 0; this.listen = 0;
      this.yaw = 0; this.pitch = 0; this.roll = 0;
      this.col = PALETTE.idle; this.prevState = null;
      this.bars = new Float32Array(48);
      this.xs = new Float32Array(pts.length + MOTES.length); this.ys = new Float32Array(this.xs.length);
      requestAnimationFrame((now) => this.frame(now));
    }

    frame(now) {
      const dt = Math.min(0.05, (now - this.last) / 1000); this.last = now; this.t += dt;
      const inp = this.input();
      const st = inp.state === "connecting" ? "idle" : inp.state;
      if (st !== this.prevState) { if (this.prevState !== null) this.burst = 0.45; this.prevState = st; }
      const ease = (v, target, rate) => v + (target - v) * Math.min(1, dt * rate);

      const level = st === "speaking" ? inp.out : st === "listening" ? inp.mic : 0;
      const breathe = 0.06 + 0.04 * Math.sin(this.t * 1.6);
      const targetE = st === "thinking" ? 0.35 + 0.1 * Math.sin(this.t * 6) : Math.max(breathe, level);
      this.energy = ease(this.energy, targetE, targetE > this.energy ? 18 : 5);
      this.jaw = ease(this.jaw, st === "speaking" ? Math.min(1, inp.out * 1.6) : 0, 20);
      this.heat = ease(this.heat, st === "thinking" ? 1 : 0, 3);
      this.listen = ease(this.listen, st === "listening" ? 1 : 0, 4);
      this.dissolve = ease(this.dissolve, st === "off" ? 0.22 : 0, 1.5);
      this.burst = Math.max(0, this.burst - dt * 0.9);

      const t = this.t, slow = st === "thinking" ? 0.5 : 1;
      this.yaw = ease(this.yaw, (0.22 * Math.sin(t * 0.23 * slow) + 0.07 * Math.sin(t * 0.61)) * (1 - 0.6 * this.listen), 2);
      this.pitch = ease(this.pitch, 0.04 * Math.sin(t * 0.4) - 0.06 * this.listen + (st === "thinking" ? 0.06 : 0), 2);
      this.roll = ease(this.roll, 0.08 * this.listen + 0.02 * Math.sin(t * 0.3), 2);
      const pal = PALETTE[st] || PALETTE.idle;
      this.col = { main: mix(this.col.main, pal.main, Math.min(1, dt * 4)), hot: mix(this.col.hot, pal.hot, Math.min(1, dt * 4)) };

      const spec = inp.spectrum;
      for (let i = 0; i < this.bars.length; i++) {
        const k = i < 24 ? 23 - i : i - 24;
        const v = spec && (st === "speaking" || st === "listening") ? (spec[2 + Math.floor(k * 2.5)] || 0) / 255
          : 0.05 + 0.04 * Math.sin(t * 2 + i * 0.5) * (st === "thinking" ? 2.5 : 1);
        this.bars[i] += (v - this.bars[i]) * Math.min(1, dt * (v > this.bars[i] ? 25 : 8));
      }
      for (const m of MOTES) { m.y += m.v * dt * (st === "thinking" ? 2.2 : 1); if (m.y > 1.5) { m.y = -3; m.x = (Math.random() - 0.5) * 4.4; } }

      if (this.active) this.draw(level);
      requestAnimationFrame((n) => this.frame(n));
    }

    draw(level) {
      const cv = this.cv, dpr = window.devicePixelRatio || 1, W = cv.clientWidth;
      if (!W) return;
      if (cv.width !== Math.round(W * dpr)) cv.width = cv.height = Math.round(W * dpr);
      const g = this.g, { main, hot } = this.col, E = this.energy, t = this.t;
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.globalCompositeOperation = "source-over"; g.clearRect(0, 0, W, W);
      g.globalCompositeOperation = "lighter";

      const F = W * 0.23, CX = W / 2, CY = W * 0.5, D = 7, YOFF = 0.92;
      // rotations: head (yaw, pitch, roll about PIVOT), body (a quarter of the yaw)
      const hy = this.yaw, hp = this.pitch, hr = this.roll, by = this.yaw * 0.25;
      const [cyh, syh, cph, sph, crh, srh, cyb, syb] = [Math.cos(hy), Math.sin(hy), Math.cos(hp), Math.sin(hp), Math.cos(hr), Math.sin(hr), Math.cos(by), Math.sin(by)];
      const breath = 1 + 0.012 * Math.sin(t * 1.6);
      const out = [0, 0, 0];
      const toHead = (x, y, z) => {
        x -= PIVOT[0]; y -= PIVOT[1]; z -= PIVOT[2];
        let x1 = x * crh - y * srh, y1 = x * srh + y * crh;                  // roll
        let y2 = y1 * cph - z * sph, z2 = y1 * sph + z * cph;                // pitch
        let x3 = x1 * cyh + z2 * syh, z3 = -x1 * syh + z2 * cyh;             // yaw
        out[0] = x3 + PIVOT[0]; out[1] = y2 + PIVOT[1]; out[2] = z3 + PIVOT[2];
      };
      const toBody = (x, y, z) => { y = -0.8 + (y + 0.8) * breath; out[0] = x * cyb + z * syb; out[1] = y; out[2] = -x * syb + z * cyb; };
      const proj = (x, y, z) => { const k = F * D / (D - z); return [CX + x * k, CY - (y + YOFF) * k]; };

      // halo behind the head, and a floor glow under the chest
      const [hx, hyy] = proj(0, -0.1, -1);
      let grd = g.createRadialGradient(hx, hyy, 0, hx, hyy, F * 2.2);
      grd.addColorStop(0, rgba(main, 0.16 + E * 0.25)); grd.addColorStop(0.5, rgba(main, 0.05 + E * 0.06)); grd.addColorStop(1, rgba(main, 0));
      g.fillStyle = grd; g.fillRect(0, 0, W, W);

      // the mouth, for ripples
      toHead(MOUTH[0], MOUTH[1], MOUTH[2]); const mx = out[0], my = out[1], mz = out[2];
      const scanY = 1.2 - ((t * 0.55) % 1) * 4.4;
      const burst = this.burst, dis = this.dissolve, jaw = this.jaw;
      const groups = Array.from({ length: BUCKETS * 2 }, () => []);

      for (let i = 0; i < pts.length; i++) {
        const q = pts[i]; let [x, y, z] = q.p;
        if (q.kind === 1) { const w = smooth(-0.41, -0.47, y); y -= jaw * 0.13 * w; z -= jaw * 0.04 * w; }
        if (q.kind === 3) toBody(x, y, z); else toHead(x, y, z);
        x = out[0]; y = out[1]; z = out[2];
        const shimmer = 0.012 * Math.sin(t * 2.3 + q.ph);
        const sc = burst * (0.6 + q.r) * (q.kind === 3 ? 0.7 : 1) + dis * q.r * q.r + (this.listen * level * 0.04 * Math.sin(t * 9 + q.ph));
        x += q.d[0] * (sc + shimmer); y += q.d[1] * (sc + shimmer); z += q.d[2] * (sc + shimmer);

        let a = q.alpha * (0.22 + 0.78 * smooth(-1.1, 1.0, z));            // depth shading
        let boost = 0;
        if (this.heat > 0.01) boost += this.heat * 1.2 * Math.exp(-(((y - scanY) / 0.13) ** 2));
        if (jaw > 0.02 || level > 0.02) {
          const dm = Math.hypot(x - mx, y - my, z - mz);
          boost += Math.max(jaw, level * 0.5) * 0.9 * Math.max(0, Math.sin(dm * 9 - t * 11)) * Math.exp(-dm * 0.9);
        }
        if (q.kind === 2) boost += 0.15 + this.listen * 0.25;
        a = Math.min(1, a * (0.75 + E * 0.6) + boost * 0.8) * (1 - dis * 1.2);
        if (a < 0.03) continue;
        const [sx, sy] = proj(x, y, z);
        const b = Math.min(BUCKETS - 1, (a * BUCKETS) | 0) + (boost > 0.35 ? BUCKETS : 0);
        groups[b].push(sx, sy);
      }
      for (const m of MOTES) {
        const [sx, sy] = proj(m.x, m.y, m.z); const a = 0.12 + 0.25 * m.r * Math.sin(Math.min(1, (m.y + 3) / 4.5) * Math.PI);
        groups[Math.min(BUCKETS - 1, (a * BUCKETS) | 0)].push(sx, sy);
      }
      for (let b = 0; b < groups.length; b++) {
        const xs = groups[b]; if (!xs.length) continue;
        const lvl = ((b % BUCKETS) + 0.5) / BUCKETS, s = 0.7 + lvl * 1.5;
        g.fillStyle = rgba(b >= BUCKETS ? hot : main, lvl);
        g.beginPath();
        for (let i = 0; i < xs.length; i += 2) g.rect(xs[i] - s / 2, xs[i + 1] - s / 2, s, s);
        g.fill();
      }

      // thinking: the scan line itself
      if (this.heat > 0.02) {
        const [, ly] = proj(0, scanY, 0);
        grd = g.createLinearGradient(W * 0.1, 0, W * 0.9, 0);
        grd.addColorStop(0, rgba(hot, 0)); grd.addColorStop(0.5, rgba(hot, 0.45 * this.heat)); grd.addColorStop(1, rgba(hot, 0));
        g.fillStyle = grd; g.fillRect(W * 0.1, ly - 0.75, W * 0.8, 1.5);
      }
      // eyes: two soft lights in the sockets
      const eyeA = (0.35 + E * 0.5 + this.listen * 0.4 + this.heat * 0.2) * (1 - dis * 2.5);
      for (const s of [-1, 1]) {
        toHead(s * 0.27, 0.12, 0.62); const [ex, ey] = proj(out[0], out[1], out[2]);
        const er = F * (0.11 + this.listen * 0.04 + E * 0.04) * (0.6 + 0.4 * Math.max(0, out[2]));
        grd = g.createRadialGradient(ex, ey, 0, ex, ey, er);
        grd.addColorStop(0, rgba([255, 255, 255], eyeA)); grd.addColorStop(0.25, rgba(hot, eyeA * 0.8)); grd.addColorStop(1, rgba(hot, 0));
        g.fillStyle = grd; g.beginPath(); g.arc(ex, ey, er, 0, TAU); g.fill();
      }
      // chest reactor
      toBody(REACTOR[0], REACTOR[1], REACTOR[2]); const [rx, ry] = proj(out[0], out[1], out[2]);
      const rr = F * (0.22 + E * 0.25);
      grd = g.createRadialGradient(rx, ry, 0, rx, ry, rr);
      grd.addColorStop(0, rgba([255, 255, 255], 0.7 * (1 - dis * 2))); grd.addColorStop(0.2, rgba(hot, 0.55)); grd.addColorStop(1, rgba(hot, 0));
      g.fillStyle = grd; g.beginPath(); g.arc(rx, ry, rr, 0, TAU); g.fill();

      // voice bars along the bottom
      const n = this.bars.length, bw = W * 0.5 / n, base = W * 0.965;
      for (let i = 0; i < n; i++) {
        const v = this.bars[i], h = W * (0.006 + v * 0.07);
        g.fillStyle = rgba(v > 0.45 ? hot : main, 0.3 + v * 0.7);
        g.fillRect(W * 0.25 + i * bw + bw * 0.2, base - h, bw * 0.6, h);
      }
      g.globalCompositeOperation = "source-over";
    }
  }
  window.JarvisHumanoid = JarvisHumanoid;
})();
