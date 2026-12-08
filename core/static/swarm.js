// Swarm v2: a shapeless GPU particle cloud with flow, light trails, bloom and voice-driven shockwaves.
// Input: () => ({ state, mic, out, spectrum }). Theme: () => { c1, c2, hot, think } (rgb 0-255).
(() => {
  const mix = (a, b, t) => a.map((x, i) => x + (b[i] - x) * t);
  const lift = (c, k) => c.map((x) => x + (255 - x) * k);
  const N = 120000, BANDS = 8;

  const PART_VS = `#version 300 es
precision highp float;
in vec4 aR; in vec4 aS;
uniform float uT, uE, uL, uHeat, uListen, uDim, uSwirl, uScale, uKick, uKickR, uSpark;
uniform float uBands[${BANDS}];
uniform vec3 uC1, uC2, uHot;
out vec3 vC; out float vSoft;
float h3(vec3 p) { return fract(sin(dot(p, vec3(127.1, 311.7, 74.7))) * 43758.5453); }
float n3(vec3 p) { vec3 i = floor(p), f = fract(p); f = f * f * (3.0 - 2.0 * f);
  return mix(mix(mix(h3(i), h3(i + vec3(1,0,0)), f.x), mix(h3(i + vec3(0,1,0)), h3(i + vec3(1,1,0)), f.x), f.y),
             mix(mix(h3(i + vec3(0,0,1)), h3(i + vec3(1,0,1)), f.x), mix(h3(i + vec3(0,1,1)), h3(i + vec3(1,1,1)), f.x), f.y), f.z); }
vec3 flow(vec3 p, float t) {
  return vec3(n3(p + vec3(0.0, 0.0, t)), n3(p + vec3(31.4, 7.1, -t)), n3(p + vec3(-9.2, 23.6, t * 0.7))) - 0.5
       + 0.5 * (vec3(n3(p * 2.1 + vec3(5.0, t, 0.0)), n3(p * 2.1 + vec3(t, 17.0, 3.0)), n3(p * 2.1 + vec3(2.0, 9.0, t))) - 0.5);
}
vec3 rotAxis(vec3 v, vec3 k, float a) { float c = cos(a), s = sin(a); return v * c + cross(k, v) * s + k * dot(k, v) * (1.0 - c); }
void main() {
  float t = uT;
  float th = aR.x * 6.2832, ph = acos(2.0 * aR.y - 1.0);
  vec3 u = vec3(sin(ph) * cos(th), cos(ph), sin(ph) * sin(th));
  float r0 = 0.04 + pow(aR.z, 1.4) * 0.42 + pow(aR.z, 14.0) * 0.3;   // dense body, sparse halo: no edge
  // orbit about a tilted, per-particle axis; inner particles turn faster (phase accumulates, so speed changes are smooth)
  vec3 ax = normalize(vec3(0.25 * (aS.x - 0.5), 1.0, 0.25 * (aS.y - 0.5)));
  u = rotAxis(u, ax, uSwirl * (0.25 + 0.9 * (0.55 - r0)) + aS.x * 6.2832);
  // voice: each direction listens to one band; outer particles move more
  int b = int(min(float(${BANDS - 1}), floor(aS.y * ${BANDS}.0)));
  float band = uBands[b];
  float r = r0 * (1.0 + 0.035 * sin(t * 1.1 + aR.z * 3.0) + uE * 0.22 - uListen * 0.16 - uDim * 0.25) + band * 0.13 * (0.3 + r0 * 1.6);
  r += uKick * 0.09 * exp(-pow((r - uKickR) / 0.08, 2.0));   // shockwave shell
  vec3 p = u * r;
  p += flow(p * 1.7 + aR.w * 0.3, t * (0.12 + uHeat * 0.25)) * (0.1 + r0 * 0.3) * (1.0 + uHeat * 0.3);
  // gentle camera drift and tilt
  float ca = cos(0.38 + 0.06 * sin(t * 0.21)), sa = sin(0.38 + 0.06 * sin(t * 0.21)); p.yz = mat2(ca, sa, -sa, ca) * p.yz;
  float cb = cos(t * 0.03), sb = sin(t * 0.03); p.xz = mat2(cb, sb, -sb, cb) * p.xz;
  float z = 2.4 - p.z;
  gl_Position = vec4(p.xy * 2.4 / z * 1.3, 0.0, 1.0);
  float near = clamp(0.65 + p.z * 1.6, 0.3, 1.6);
  bool spark = aS.z < uSpark;
  float twinkle = 0.55 + 0.45 * sin(t * (1.0 + aS.w * 3.0) + aS.z * 40.0);
  float rr = length(p);
  vec3 col = mix(uC2, uC1, smoothstep(0.55, 0.08, rr));
  col = mix(col, uHot, 0.55 * exp(-rr * rr * 45.0));
  float size = (0.7 + near * 0.9) * (spark ? 2.2 : 1.0);
  float halo = smoothstep(0.5, 0.3, r0) * 0.75 + 0.25;
  float bright = halo * (0.11 + uE * 0.12 + uL * 0.12 + band * 0.15) * twinkle * (spark ? 3.0 : 1.0) * (1.0 - uDim * 0.7);
  vSoft = spark ? 0.15 : 0.35 + (1.0 - min(near, 1.0)) * 0.4;
  gl_PointSize = uScale * size;
  vC = (spark ? mix(col, uHot, 0.6) : col) * bright * mix(0.6, 1.0, min(near, 1.0));
}`;
  const PART_FS = `#version 300 es
precision mediump float; in vec3 vC; in float vSoft; out vec4 o;
void main() { float d = length(gl_PointCoord - 0.5) * 2.0; if (d > 1.0) discard;
  float k = exp(-d * d / (vSoft * 1.2 + 0.05) * 1.5); o = vec4(vC * k, 0.0); }`;
  const QUAD_VS = `#version 300 es
in vec2 a; out vec2 vUv; void main() { vUv = a * 0.5 + 0.5; gl_Position = vec4(a, 0.0, 1.0); }`;
  const FADE_FS = `#version 300 es
precision highp float; in vec2 vUv; uniform sampler2D uTex; uniform float uFade; out vec4 o;
void main() { o = vec4(texture(uTex, vUv).rgb * uFade, 0.0); }`;
  const OUT_FS = `#version 300 es
precision highp float; in vec2 vUv; uniform sampler2D uTex; uniform vec3 uC1, uHot; uniform float uE, uL, uDim, uFlash, uBloom; out vec4 o;
void main() {
  vec3 c = texture(uTex, vUv).rgb, b = vec3(0.0);
  for (int i = 0; i < 16; i++) { float a = float(i) * 2.39996, rad = 0.004 + 0.0022 * float(i); b += texture(uTex, vUv + rad * vec2(cos(a), sin(a))).rgb; }
  c += b / 16.0 * uBloom;
  vec2 q = vUv - 0.5; float r2 = dot(q, q) * 4.0;
  float cr = 0.035 + uE * 0.03 + uL * 0.03;
  c += uHot * exp(-r2 / (cr * cr)) * 0.9 + mix(uC1, uHot, 0.35) * exp(-r2 / (cr * cr * 14.0)) * (0.28 + uL * 0.3);
  c += mix(uC1, uHot, 0.5) * uFlash * 0.3 * exp(-r2 * 5.0);
  c *= (1.0 - uDim * 0.6) * smoothstep(1.0, 0.8, sqrt(r2));
  c = 1.0 - exp(-c * 1.2);
  o = vec4(c, max(c.r, max(c.g, c.b)));
}`;

  class SwarmV2 {
    constructor(cv, input, theme) {
      this.cv = cv; this.input = input; this.theme = theme;
      Object.assign(this, { t: 0, last: performance.now(), E: 0.1, L: 0, Ls: 0, heat: 0, listen: 0, dim: 0, flash: 0, swirl: 0, kick: 0, kickR: 0, cool: 0, prev: null, col: null });
      this.bands = new Float32Array(BANDS);
      const gl = this.gl = cv.getContext("webgl2", { premultipliedAlpha: true, antialias: false });
      if (!gl || !gl.getExtension("EXT_color_buffer_float")) { this.failed = true; return; }
      const prog = (vs, fs) => { const p = gl.createProgram(); for (const [ty, src] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) { const s = gl.createShader(ty); gl.shaderSource(s, src); gl.compileShader(s); if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s)); gl.attachShader(p, s); } gl.linkProgram(p); return p; };
      this.pp = prog(PART_VS, PART_FS); this.fp = prog(QUAD_VS, FADE_FS); this.op = prog(QUAD_VS, OUT_FS);
      const R = new Float32Array(N * 8); for (let i = 0; i < R.length; i++) R[i] = Math.random();
      this.pvao = gl.createVertexArray(); gl.bindVertexArray(this.pvao);
      gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer()); gl.bufferData(gl.ARRAY_BUFFER, R, gl.STATIC_DRAW);
      for (const [name, off] of [["aR", 0], ["aS", 16]]) { const l = gl.getAttribLocation(this.pp, name); gl.enableVertexAttribArray(l); gl.vertexAttribPointer(l, 4, gl.FLOAT, false, 32, off); }
      this.qvao = gl.createVertexArray(); gl.bindVertexArray(this.qvao);
      gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer()); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, -1, 1, 1, -1, 1, 1]), gl.STATIC_DRAW);
      for (const p of [this.fp, this.op]) { const l = gl.getAttribLocation(p, "a"); gl.enableVertexAttribArray(l); gl.vertexAttribPointer(l, 2, gl.FLOAT, false, 0, 0); }
      gl.bindVertexArray(null);
      this.U = new Map(); this.size = 0; this.fb = [];
      requestAnimationFrame((t) => this.frame(t));
    }
    u(p, n) { const k = p === this.pp ? "p" + n : p === this.fp ? "f" + n : "o" + n; if (!this.U.has(k)) this.U.set(k, this.gl.getUniformLocation(p, n)); return this.U.get(k); }
    targets(D) {
      const gl = this.gl; if (this.size === D) return; this.size = D;
      for (const f of this.fb) { gl.deleteTexture(f.tex); gl.deleteFramebuffer(f.fb); }
      this.fb = [0, 1].map(() => {
        const tex = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, tex);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA16F, D, D, 0, gl.RGBA, gl.HALF_FLOAT, null);
        for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) gl.texParameteri(gl.TEXTURE_2D, k, v);
        const fb = gl.createFramebuffer(); gl.bindFramebuffer(gl.FRAMEBUFFER, fb); gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
        gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT); return { tex, fb };
      });
    }
    step(now) {
      const dt = Math.max(0, Math.min(0.05, (now - this.last) / 1000)); this.last = now; this.t += dt;
      const inp = this.input(), st = inp.state === "connecting" ? "idle" : inp.state, ease = (v, g, r) => v + (g - v) * Math.min(1, dt * r);
      if (st !== this.prev) { if (this.prev) this.flash = 1; this.prev = st; }
      this.flash = Math.max(0, this.flash - dt * 1.2);
      const lv = st === "speaking" ? inp.out : st === "listening" ? inp.mic : 0;
      this.L = ease(this.L, lv, lv > this.L ? 20 : 6); this.Ls = ease(this.Ls, this.L, 2.5);
      this.cool -= dt;
      if (this.L - this.Ls > 0.12 && this.cool <= 0 && (st === "speaking" || st === "listening")) { this.kick = Math.min(1, 0.5 + (this.L - this.Ls) * 3); this.kickR = 0.05; this.cool = 0.22; }
      this.kick = Math.max(0, this.kick - dt * 1.6); this.kickR += dt * 0.75;
      const tE = st === "thinking" ? 0.5 + 0.1 * Math.sin(this.t * 5) : Math.max(0.1 + 0.05 * Math.sin(this.t * 1.3), lv * 0.8);
      this.E = ease(this.E, tE, tE > this.E ? 12 : 4);
      this.heat = ease(this.heat, st === "thinking" ? 1 : 0, 2.5);
      this.listen = ease(this.listen, st === "listening" ? 1 : 0, 3);
      this.dim = ease(this.dim, st === "off" ? 1 : 0, 1.5);
      this.swirl += dt * (st === "thinking" ? 2.4 : st === "speaking" ? 0.7 + this.L : st === "off" ? 0.1 : 0.4);
      const spec = inp.spectrum;
      for (let i = 0; i < BANDS; i++) {
        let v = 0;
        if (spec && (st === "speaking" || st === "listening")) { for (let j = 0; j < 6; j++) v += spec[2 + i * 10 + j] || 0; v = v / (6 * 255); }
        this.bands[i] += (v - this.bands[i]) * Math.min(1, dt * (v > this.bands[i] ? 22 : 6));
      }
      const T = this.theme(), h = this.heat;
      const goal = { c1: lift(mix(T.c1, T.think, h * 0.7), this.listen * 0.25), c2: mix(T.c2, T.think, h * 0.3), hot: mix(T.hot, lift(T.think, 0.6), h * 0.55) };
      if (!this.col) this.col = goal;
      for (const n of ["c1", "c2", "hot"]) this.col[n] = mix(this.col[n], goal[n], Math.min(1, dt * 3));
      this.st = st;
    }
    frame(now) {
      requestAnimationFrame((t) => this.frame(t));
      if (this.active === false) { this.last = now; return; }
      this.step(now);
      const dpr = Math.min(2, window.devicePixelRatio || 1), W = this.cv.clientWidth, D = Math.round(W * dpr); if (!D) return;
      if (this.cv.width !== D) this.cv.width = this.cv.height = D;
      const gl = this.gl; this.targets(D);
      const [A, B] = this.fb, c = this.col, v3 = (x) => x.map((y) => y / 255);
      // 1. fade last frame into B (the light trails)
      gl.bindFramebuffer(gl.FRAMEBUFFER, B.fb); gl.viewport(0, 0, D, D); gl.disable(gl.BLEND);
      gl.useProgram(this.fp); gl.bindVertexArray(this.qvao); gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, A.tex);
      gl.uniform1i(this.u(this.fp, "uTex"), 0);
      gl.uniform1f(this.u(this.fp, "uFade"), this.st === "thinking" ? 0.86 : this.st === "speaking" ? 0.72 : this.st === "off" ? 0.6 : 0.78);
      gl.drawArrays(gl.TRIANGLES, 0, 6);
      // 2. particles, additive
      gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE);
      gl.useProgram(this.pp); gl.bindVertexArray(this.pvao);
      const f = { uT: this.t, uE: this.E, uL: this.L, uHeat: this.heat, uListen: this.listen, uDim: this.dim, uSwirl: this.swirl, uScale: (W / 520) * dpr, uKick: this.kick, uKickR: this.kickR, uSpark: 0.012 };
      for (const [k, v] of Object.entries(f)) gl.uniform1f(this.u(this.pp, k), v);
      gl.uniform1fv(this.u(this.pp, "uBands"), this.bands);
      gl.uniform3fv(this.u(this.pp, "uC1"), v3(c.c1)); gl.uniform3fv(this.u(this.pp, "uC2"), v3(c.c2)); gl.uniform3fv(this.u(this.pp, "uHot"), v3(c.hot));
      gl.drawArrays(gl.POINTS, 0, N);
      // 3. to screen with bloom and core glow
      gl.bindFramebuffer(gl.FRAMEBUFFER, null); gl.viewport(0, 0, D, D); gl.disable(gl.BLEND);
      gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT);
      gl.useProgram(this.op); gl.bindVertexArray(this.qvao); gl.bindTexture(gl.TEXTURE_2D, B.tex);
      gl.uniform1i(this.u(this.op, "uTex"), 0);
      for (const [k, v] of Object.entries({ uE: this.E, uL: this.L, uDim: this.dim, uFlash: this.flash, uBloom: 1.1 })) gl.uniform1f(this.u(this.op, k), v);
      gl.uniform3fv(this.u(this.op, "uC1"), v3(c.c1)); gl.uniform3fv(this.u(this.op, "uHot"), v3(c.hot));
      gl.drawArrays(gl.TRIANGLES, 0, 6);
      this.fb = [B, A];
    }
  }
  window.SwarmV2 = SwarmV2;
})();
