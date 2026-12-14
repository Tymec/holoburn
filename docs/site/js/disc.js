// A simulated DVD-R, drawn with WebGL2. No libraries.
//
// Units: the disc radius (60 mm) is 1. For every pixel the shader finds the point on the disc, the direction to the
// lamp and the direction to the eye, and asks the grating equation which wavelengths leave the 740 nm track spacing
// in that direction: |(l + v) . r| * 740 nm = m * wavelength. The picture is a second set of gratings on top.
// It shows the principle. It does not predict how a particular burned disc will look.
(() => {
  "use strict";

  const DISC_VS = `#version 300 es
in vec2 p; void main() { gl_Position = vec4(p, 0., 1.); }`;

  const DISC_FS = `#version 300 es
precision highp float;
out vec4 frag;
uniform vec2 uCentre; uniform float uR; uniform mat3 uM; uniform vec3 uEye, uLamp;
uniform vec2 uLampPx; uniform float uDark, uMode, uSpin, uShift, uBlur, uGain, uLampOn, uHs;
uniform vec4 uTilt;
uniform sampler2D uPic, uHub;

const float PITCH = 740.;
const float TAU = 6.2831853;

float lobe(float w, float c, float lo, float hi) { float t = (w - c) * (w < c ? lo : hi); return exp(-.5 * t * t); }

// CIE 1931 fit by Wyman, Sloan and Shirley (2013), the same one the app's LED preview uses.
vec3 cie(float w) {
  if (w < 375. || w > 735.) return vec3(0.);
  float x = .362 * lobe(w, 442., .0624, .0374) + 1.056 * lobe(w, 599.8, .0264, .0323) - .065 * lobe(w, 501.1, .049, .0382);
  float y = .821 * lobe(w, 568.8, .0213, .0247) + .286 * lobe(w, 530.9, .0613, .0322);
  float z = 1.217 * lobe(w, 437., .0845, .0278) + .681 * lobe(w, 459., .0385, .0725);
  return max(vec3(3.2406 * x - 1.5372 * y - .4986 * z, -.9689 * x + 1.8758 * y + .0415 * z, .0557 * x - .204 * y + 1.057 * z), 0.);
}
vec3 orders(float path) { return cie(path) * 1.1 + cie(path * .5) * .6 + cie(path / 3.) * .3; }

float hash(vec2 p) { vec3 q = fract(vec3(p.xyx) * .1031); q += dot(q, q.yzx + 33.33); return fract((q.x + q.y) * q.z); }

float box(vec2 q) { vec2 a = smoothstep(vec2(1.), vec2(.96), abs(q)); return a.x * a.y; }

// x: how bright the picture is here, y: depth in the picture
vec2 picture(vec2 p, float r, float ang) {
  if (uMode < .5 || uMode > 3.5) {
    vec2 q = (p - vec2(0., .683)) / uHs;
    vec4 t = texture(uPic, q * .5 + .5);
    return vec2(t.r, t.g) * box(q);
  }
  if (uMode < 1.5) {
    vec2 q = (p - vec2(0., .683)) / uHs;
    vec2 uv = clamp(q * .5 + .5, .01, .99); uv.y = 1. - uv.y;
    vec4 s = vec4(texture(uPic, uv * .5).r, texture(uPic, uv * .5 + vec2(.5, 0.)).r,
                  texture(uPic, uv * .5 + vec2(0., .5)).r, texture(uPic, uv * .5 + .5).r);
    return vec2(dot(s, uTilt), dot(uTilt, vec4(.1, .4, .7, 1.))) * box(q);
  }
  if (uMode < 2.5) {
    vec2 uv = p / .99 * .5 + .5;
    return vec2(texture(uPic, vec2(uv.x, 1. - uv.y)).r, .5);
  }
  float acc = 0.;
  for (int i = 0; i < 9; i++) {
    float a = ang + uSpin + (float(i) - 4.) * uBlur;
    float s = a / TAU * 16., slot = floor(s + .5);
    vec2 q = vec2((s - slot) * TAU / 16. * .69, r - .69) / .135;
    float f = mod(slot + uShift, 16.);
    vec2 uv = clamp(q * .5 + .5, .01, .99); uv.y = 1. - uv.y;
    acc += texture(uPic, (uv + vec2(mod(f, 8.), floor(f / 8.))) * vec2(.125, .5)).r * box(q);
    if (uBlur == 0.) { acc *= 9.; break; }
  }
  return vec2(acc / 9., .5);
}

void main() {
  vec2 s = (gl_FragCoord.xy - uCentre) / uR;
  float px = 1.5 / uR;
  vec3 S = vec3(s, 0.) * uM;             // world to disc space
  vec3 dir = S - uEye;
  vec3 P = uEye + dir * (-uEye.z / dir.z);
  vec2 p = P.xy;
  float r = length(p);

  // the lamp and its halo are added on top of whatever is behind the canvas
  float dl = length(gl_FragCoord.xy - uLampPx) / uR;
  vec3 halo = vec3(.62, .74, 1.) * (exp(-dl * 5.) * .10 + exp(-dl * 17.) * .22) * uLampOn;
  float led = smoothstep(.0155, .0135, dl) + exp(-pow(dl / .024, 2.)) * .75;

  float inside = smoothstep(1. + px, 1. - px, r) * smoothstep(.125 - px, .125 + px, r);
  vec3 col = vec3(0.);
  if (inside > 0.) {
    vec2 rh = p / max(r, 1e-4), th = vec2(rh.y, -rh.x);
    vec3 v = normalize(uEye - P), tl = uLamp - P, l = normalize(tl);
    float fall = 2.6 / (1.1 + dot(tl, tl));
    vec2 k = l.xy + v.xy;
    float u = dot(k, rh), t = dot(k, th);
    float nl = max(l.z, 0.);
    float ang = atan(p.x, p.y);
    float cell = hash(floor(vec2(r * 260., (ang + uSpin) * 110.)));
    float groove = .95 + .05 * sin(r * 620.);

    // where the data starts and ends, softened over a pixel so the edge has no steps
    float data = smoothstep(.4 - px * .5, .4 + px * .5, r) * smoothstep(.966 + px * .5, .966 - px * .5, r);
    if (data > 0.) {
      // zero order: the lamp mirrored in the tracks, smeared along the radius
      float mirror = exp(-u * u * 1100. - t * t * 1100.);
      float streak = exp(-t * t * 600.) * exp(-u * u * 9.);
      // first three orders: the rainbow
      vec3 rain = orders(abs(u) * PITCH * 1.04);
      float tight = exp(-t * t * 110.), wide = exp(-t * t * 8.);
      vec3 dye = mix(vec3(.010, .011, .046), vec3(.0045, .004, .020), uDark);
      col = dye * (.5 + .9 * nl) + vec3(.04, .05, .14) * pow(1. - v.z, 2.);
      // two faint, far sources so the disc keeps its shape
      for (int i = 0; i < 2; i++) {
        vec3 l2 = i == 0 ? vec3(-.80, .18, .57) : vec3(.52, -.62, .59);
        vec2 k2 = l2.xy + v.xy; float t2 = dot(k2, th);
        col += orders(abs(dot(k2, rh)) * PITCH) * exp(-t2 * t2 * 48.) * (i == 0 ? .10 : .05);
      }
      vec2 pic = picture(p, r, ang);
      float on = smoothstep(.08, .8, pic.x) * uGain;
      float speck = .78 + .44 * cell;
      col += (rain * (tight * 2.1 + exp(-t * t * 26.) * .5 + wide * .34) + vec3(.8, .86, 1.) * (streak * .32)) * groove * speck * fall * uLampOn * (1. - .8 * on);
      // the picture: its own gratings turn the light towards you. Its colour still follows the lamp, but runs up and
      // down the spectrum instead of going dark between orders, so the picture never disappears.
      float sweep = abs(u) * 2.1 + .60 * pic.y + 1.15 * p.y;
      vec3 tint = cie(545. - 92. * cos(sweep * 3.1416)) * 1.1;
      float lit = (.30 + fall) * (.45 + .75 * wide + .2 * nl) * uLampOn;
      col += (tint * 1.55 + vec3(.10, .13, .20)) * on * lit * (.84 + .32 * cell);
      if (uMode > 3.5) {                  // Mixtape: a ring of ordinary files at the rim
        float ring = smoothstep(.868, .872, r);
        float sector = hash(vec2(floor((ang + uSpin) * 84.), floor(r * 190.)));
        vec3 files = vec3(.16, .19, .28) * (.45 + .9 * sector) * (.35 + fall) + rain * tight * .5 * fall;
        col = mix(col, files, ring);
        col *= 1. - .8 * smoothstep(.006, .002, abs(r - .866));
      }
      col += vec3(.95, .97, 1.) * mirror * 2.2 * fall * uLampOn;
    }
    if (data < 1.) {
      // clear polycarbonate: hub, stacking ring, outer edge
      float g = exp(-dot(k, k) * 30.);
      vec3 plain = mix(vec3(.22, .26, .36), vec3(.010, .012, .022), uDark) + vec3(.6, .7, .95) * g * .4 * fall * uLampOn;
      if (r < .4) {
        float a = fract((ang + uSpin) / TAU + .5);
        float h = texture(uHub, vec2(a, clamp((.335 - r) / .05, 0., 1.))).r * step(.285, r) * step(r, .335);
        plain = max(plain + vec3(.55, .62, .85) * h * (.10 + .8 * g * fall) * mix(-2., 1., uDark), 0.);
      }
      col = mix(plain, col, data);
    }
    float edge = smoothstep(.008, 0., abs(r - .4)) * .30 + smoothstep(.006, 0., abs(r - .275)) * .16
      + smoothstep(.012, 0., abs(r - .13)) * .35 + smoothstep(.010, 0., abs(r - .994)) * .42 + smoothstep(.004, 0., abs(r - .968)) * .2;
    float rimlight = .25 + 1.6 * exp(-dot(k, k) * 2.5) * fall * uLampOn;
    col += vec3(.36, .42, .62) * edge * rimlight * uDark;
    col *= 1. - min(edge, .4) * 1.4 * (1. - uDark);
  }
  col = mix(vec3(dot(col, vec3(.25, .6, .15))), col, .93);
  col = 1. - exp(-col * 1.55);
  col = pow(col, vec3(1. / 2.2));
  col = clamp(col + (hash(gl_FragCoord.xy) - .5) / 160., 0., 1.);

  // the clear hub lets the page through, more so in the light
  float clear = step(r, .4) * mix(.45, .06, uDark) * (1. - clamp(dot(col, vec3(.5)), 0., 1.) * uDark);
  float a = inside * (1. - clear);
  vec3 pre = col * a;
  // light theme: the disc casts a shadow instead of glowing
  vec2 sh = s - vec2(-uLampPx.x + uCentre.x, -uLampPx.y + uCentre.y) / uR * .05 - vec2(0., -.03);
  float shade = (1. - smoothstep(.88, 1.16, length(sh))) * .30 * (1. - uDark) * smoothstep(.9, 1., r);
  a = a + (1. - a) * shade;
  vec3 add = halo * mix(.35, 1., uDark) + vec3(1., .97, .92) * led * uLampOn;
  pre = pre + add * (1. - pre);
  a = max(a, mix(clamp(led, 0., 1.) * uLampOn, 0., uDark));
  frag = vec4(pre, a);
}`;

  const MESH_VS = `#version 300 es
in vec3 p; in vec3 n; uniform mat3 uRot; uniform float uZoom; out vec3 vn; out float vz;
void main() { vec3 q = uRot * p; vn = uRot * n; vz = q.z; float w = 5.2 - q.z; gl_Position = vec4(q.xy * uZoom * 5.2, -q.z * .5, w); }`;

  const MESH_FS = `#version 300 es
precision highp float; in vec3 vn; in float vz; out vec4 o;
void main() {
  vec3 n = normalize(vn);
  float key = max(dot(n, normalize(vec3(-.45, .65, .62))), 0.), rim = pow(1. - max(n.z, 0.), 2.5);
  o = vec4(clamp(.16 + .80 * key * key + .42 * rim, 0., 1.), clamp(vz * .42 + .5, 0., 1.), 0., 1.);
}`;

  const compile = (gl, vs, fs) => {
    const prog = gl.createProgram();
    for (const [type, src] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) {
      const sh = gl.createShader(type);
      gl.shaderSource(sh, src); gl.compileShader(sh); gl.attachShader(prog, sh);
    }
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog) || "shader");
    const u = {};
    for (let i = gl.getProgramParameter(prog, gl.ACTIVE_UNIFORMS); i--;) {
      const name = gl.getActiveUniform(prog, i).name;
      u[name] = gl.getUniformLocation(prog, name);
    }
    return { prog, u };
  };

  // The same torus knot the app ships as a sample model.
  const torusKnot = (segs, sides) => {
    const at = (t) => { const c = 2 + Math.cos(3 * t); return [c * Math.cos(2 * t), c * Math.sin(2 * t), 1.15 * Math.sin(3 * t)]; };
    const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
    const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
    const unit = (a) => { const l = Math.hypot(...a); return [a[0] / l, a[1] / l, a[2] / l]; };
    const v = [], idx = [];
    for (let i = 0; i <= segs; i++) {
      const t = (i / segs) * Math.PI * 2, c = at(t), n = at(t + 0.01);
      const T = unit(sub(n, c)), B = unit(cross(T, [c[0] + n[0], c[1] + n[1], c[2] + n[2]])), N = cross(B, T);
      for (let j = 0; j <= sides; j++) {
        const a = (j / sides) * Math.PI * 2, x = Math.cos(a), y = Math.sin(a);
        const d = [N[0] * x + B[0] * y, N[1] * x + B[1] * y, N[2] * x + B[2] * y];
        v.push((c[0] + d[0] * 0.56) / 3.7, (c[1] + d[1] * 0.56) / 3.7, (c[2] + d[2] * 0.56) / 3.7, ...d);
        if (i < segs && j < sides) { const q = i * (sides + 1) + j, w = q + sides + 1; idx.push(q, w, q + 1, w, w + 1, q + 1); }
      }
    }
    return { v: new Float32Array(v), idx: new Uint16Array(idx) };
  };

  const hubTexture = () => {
    const c = document.createElement("canvas"); c.width = 2048; c.height = 44;
    const g = c.getContext("2d"), text = "HOLOBURN   ·   SIMULATED DISC   ·   0.74 µm   ·   ";
    g.fillStyle = "#000"; g.fillRect(0, 0, 2048, 44);
    g.fillStyle = "#fff"; g.font = "500 32px ui-monospace, Menlo, Consolas, monospace"; g.textBaseline = "middle";
    const w = g.measureText(text).width, n = Math.max(1, Math.floor(2048 / w)), step = 2048 / n;
    for (let i = 0; i < n; i++) { g.save(); g.translate(i * step, 23); g.scale(step / w, 1); g.fillText(text, 0, 0); g.restore(); }
    return c;
  };

  const MODES = { hologram: 0, tilt: 1, art: 2, zoetrope: 3, mixtape: 4 };
  const IMAGES = { tilt: "/img/tilt.png", art: "/img/mandala.png", zoetrope: "/img/runner.png" };
  const mix = (a, b, t) => a + (b - a) * t;

  class Disc {
    /** layout(width, height) returns the disc centre and radius in CSS px, with y pointing down. */
    constructor(canvas, { layout, pose = [0.16, 0], maxScale = 2 }) {
      const gl = canvas.getContext("webgl2", { alpha: true, premultipliedAlpha: true, antialias: false, powerPreference: "low-power" });
      if (!gl) throw new Error("WebGL2 is not available");
      Object.assign(this, { canvas, gl, layout, pose, maxScale });
      this.lamp = [-0.35, 0.95]; this.tilt = [0, 0]; this.lampOn = 1;
      this.mode = "hologram"; this.spin = 0; this.shift = 0; this.blur = 0; this.gain = 1; this.turn = 0;
      this.height = 0.62; this.quality = 1; this.textures = {};
      this.init();
      canvas.addEventListener("webglcontextlost", (e) => { e.preventDefault(); this.lost = true; });
      canvas.addEventListener("webglcontextrestored", () => { this.lost = false; this.textures = {}; this.init(); this.onready?.(); });
    }

    init() {
      const gl = this.gl;
      this.disc = compile(gl, DISC_VS, DISC_FS);
      this.mesh = compile(gl, MESH_VS, MESH_FS);
      const attr = (prog, name, size, stride, off) => {
        const loc = gl.getAttribLocation(prog, name);
        gl.enableVertexAttribArray(loc); gl.vertexAttribPointer(loc, size, gl.FLOAT, false, stride, off);
      };
      this.quad = gl.createVertexArray(); gl.bindVertexArray(this.quad);
      gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
      attr(this.disc.prog, "p", 2, 0, 0);

      const knot = torusKnot(200, 18);
      this.knot = gl.createVertexArray(); this.knotCount = knot.idx.length; gl.bindVertexArray(this.knot);
      gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer()); gl.bufferData(gl.ARRAY_BUFFER, knot.v, gl.STATIC_DRAW);
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, gl.createBuffer()); gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, knot.idx, gl.STATIC_DRAW);
      attr(this.mesh.prog, "p", 3, 24, 0); attr(this.mesh.prog, "n", 3, 24, 12);

      const N = (this.fboSize = 768);
      this.view = this.texture(null, N);
      this.msaa = gl.createFramebuffer(); gl.bindFramebuffer(gl.FRAMEBUFFER, this.msaa);
      for (const [fmt, at] of [[gl.RGBA8, gl.COLOR_ATTACHMENT0], [gl.DEPTH_COMPONENT16, gl.DEPTH_ATTACHMENT]]) {
        const rb = gl.createRenderbuffer(); gl.bindRenderbuffer(gl.RENDERBUFFER, rb);
        gl.renderbufferStorageMultisample(gl.RENDERBUFFER, Math.min(4, gl.getParameter(gl.MAX_SAMPLES)), fmt, N, N);
        gl.framebufferRenderbuffer(gl.FRAMEBUFFER, at, gl.RENDERBUFFER, rb);
      }
      this.resolve = gl.createFramebuffer(); gl.bindFramebuffer(gl.FRAMEBUFFER, this.resolve);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, this.view, 0);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      this.hub = this.texture(hubTexture());
      this.viewYaw = null;
    }

    texture(src, size = 1) {
      const gl = this.gl, t = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, t);
      if (src) gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, src);
      else gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, size, size, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
      for (const k of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T]) gl.texParameteri(gl.TEXTURE_2D, k, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, src && src.width !== 1 ? gl.LINEAR_MIPMAP_LINEAR : gl.LINEAR);
      if (src) gl.generateMipmap(gl.TEXTURE_2D);
      return t;
    }

    /** Loads the picture for a kind of disc. Resolves when it can be drawn. */
    async load(mode) {
      if (!IMAGES[mode] || this.textures[mode]) return;
      const img = new Image(); img.src = IMAGES[mode];
      await img.decode();
      this.textures[mode] = this.texture(img);
    }

    resize() {
      const w = this.canvas.clientWidth, h = this.canvas.clientHeight;
      const scale = Math.min(window.devicePixelRatio || 1, this.maxScale) * this.quality;
      const W = Math.max(1, Math.round(w * scale)), H = Math.max(1, Math.round(h * scale));
      if (this.canvas.width !== W || this.canvas.height !== H) { this.canvas.width = W; this.canvas.height = H; }
      this.box = { w, h, scale, ...this.layout(w, h) };
    }

    /** Where a point in the canvas (CSS px) is in disc units, y up. */
    // Reads the size afresh and leaves the canvas alone: setting its size would wipe a resting picture.
    toDisc(x, y) { const b = this.layout(this.canvas.clientWidth, this.canvas.clientHeight); return [(x - b.cx) / b.r, -(y - b.cy) / b.r]; }

    render() {
      if (this.lost) return;
      this.resize();
      const gl = this.gl, b = this.box;
      const pitch = this.pose[0] + this.tilt[1], yaw = this.pose[1] + this.tilt[0];
      const cp = Math.cos(pitch), sp = Math.sin(pitch), cy = Math.cos(yaw), sy = Math.sin(yaw);
      // columns are the disc's x, y and normal in world space
      const M = [cy, 0, -sy, sp * sy, cp, sp * cy, cp * sy, -sp, cp * cy];
      const toLocal = (a) => [0, 3, 6].map((i) => a[0] * M[i] + a[1] * M[i + 1] + a[2] * M[i + 2]);
      const D = 4.6, H = this.height;
      const eye = toLocal([0, 0, D]);
      const lampW = [this.lamp[0] * (D - H) / D, this.lamp[1] * (D - H) / D, H];
      const lamp = toLocal(lampW);

      const pic = MODES[this.mode], solid = pic === 0 || pic === 4;
      const around = Math.atan2(eye[0], eye[2]);             // how far round the picture you are
      if (solid) this.drawKnot(around * 2.6 + this.turn);

      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.viewport(0, 0, this.canvas.width, this.canvas.height);
      gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT);
      const tex = solid ? this.view : this.textures[this.mode];
      const { prog, u } = this.disc, s = b.scale, fy = (y) => (b.h - y) * s;
      gl.useProgram(prog); gl.bindVertexArray(this.quad); gl.disable(gl.DEPTH_TEST);
      gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D, this.hub);
      gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, tex || this.hub);
      gl.uniform1i(u.uPic, 0); gl.uniform1i(u.uHub, 1);
      gl.uniform2f(u.uCentre, b.cx * s, fy(b.cy)); gl.uniform1f(u.uR, b.r * s);
      gl.uniformMatrix3fv(u.uM, false, M);
      gl.uniform3fv(u.uEye, eye); gl.uniform3fv(u.uLamp, lamp);
      gl.uniform2f(u.uLampPx, (b.cx + this.lamp[0] * b.r) * s, fy(b.cy - this.lamp[1] * b.r));
      gl.uniform1f(u.uDark, this.light ? 0 : 1); gl.uniform1f(u.uMode, pic);
      gl.uniform1f(u.uSpin, this.spin); gl.uniform1f(u.uShift, this.shift); gl.uniform1f(u.uBlur, this.blur);
      gl.uniform1f(u.uGain, tex ? this.gain : 0); gl.uniform1f(u.uLampOn, this.lampOn);
      gl.uniform1f(u.uHs, pic === 4 ? 0.2 : 0.285);
      // a tilt disc sends each picture to its own angle, with a little overlap
      const at = mix(1.5, 1.5 + this.tilt[0] * 9, 1), w = [0, 1, 2, 3].map((i) => Math.exp(-Math.pow((at - i) / 0.42, 2)));
      gl.uniform4fv(u.uTilt, w);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    }

    drawKnot(yaw) {
      if (this.viewYaw !== null && Math.abs(yaw - this.viewYaw) < 1e-4) return;
      this.viewYaw = yaw;
      const gl = this.gl, N = this.fboSize, { prog, u } = this.mesh;
      const c = Math.cos(yaw), s = Math.sin(yaw), a = -0.35, ca = Math.cos(a), sa = Math.sin(a);
      gl.bindFramebuffer(gl.FRAMEBUFFER, this.msaa); gl.viewport(0, 0, N, N);
      gl.enable(gl.DEPTH_TEST); gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      gl.useProgram(prog); gl.bindVertexArray(this.knot);
      gl.uniformMatrix3fv(u.uRot, false, [c, sa * s, -ca * s, 0, ca, sa, s, -sa * c, ca * c]);
      gl.uniform1f(u.uZoom, 0.86);
      gl.drawElements(gl.TRIANGLES, this.knotCount, gl.UNSIGNED_SHORT, 0);
      gl.bindFramebuffer(gl.READ_FRAMEBUFFER, this.msaa); gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, this.resolve);
      gl.blitFramebuffer(0, 0, N, N, 0, 0, N, N, gl.COLOR_BUFFER_BIT, gl.NEAREST);
      gl.bindTexture(gl.TEXTURE_2D, this.view); gl.generateMipmap(gl.TEXTURE_2D);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
    }
  }

  window.HoloDisc = Disc;
})();
