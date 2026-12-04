/* showcase.html / simulator.html 共通の 3D 描画 (WebGL、外部ライブラリなし)
   - 形: {faces: [[点, ...], ...]} (箱・円柱などの多角形) か {mesh: {v, t, sharp}} (印刷部品の CAD メッシュ、viewer-mesh.js)
   - 座標: x=右・y=上・z=前 (mm)。renderScene が返す proj で、同じ視点の 2D 重ね描き (配線・顔) ができる
   - 深度バッファで前後を決め、半透明 (alpha<1) は不透明のあとに奥から順に重ねる */
"use strict";

const V3D_LIGHT = (() => { const v = [0.45, 0.8, 0.5]; const l = Math.hypot(...v); return v.map(x => x / l); })();
function v3dRotY(p, a) { const c = Math.cos(a), s = Math.sin(a); return [p[0] * c + p[2] * s, p[1], -p[0] * s + p[2] * c]; }
function v3dRotX(p, a) { const c = Math.cos(a), s = Math.sin(a); return [p[0], p[1] * c - p[2] * s, p[1] * s + p[2] * c]; }
function v3dNormal(a, b, c) {
  const u = [b[0] - a[0], b[1] - a[1], b[2] - a[2]], v = [c[0] - b[0], c[1] - b[1], c[2] - b[2]];
  const n = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]];
  const l = Math.hypot(...n) || 1;
  return [n[0] / l, n[1] / l, n[2] / l];
}

// ---- 印刷部品の CAD メッシュ (viewer-mesh.js が無ければ空で、各部品は箱の近似で描かれる) ----
const MESH_SHARP = Math.cos(35 * Math.PI / 180);   // 隣の面との角度がこれより大きい辺を輪郭線として描く
function decodeMesh(m) {
  const bin = (b64) => Uint8Array.from(atob(b64), c => c.charCodeAt(0)).buffer;
  const q = new Int16Array(bin(m.v)), t = new Uint16Array(bin(m.t));
  const v = new Float32Array(q.length);
  for (let i = 0; i < q.length; i++) v[i] = q[i] * 0.1;
  const P = (i) => [v[3 * i], v[3 * i + 1], v[3 * i + 2]];
  const nf = t.length / 3, nrm = [], edge = new Map(), sharp = new Uint8Array(nf);
  for (let f = 0; f < nf; f++) {
    nrm.push(v3dNormal(P(t[3 * f]), P(t[3 * f + 1]), P(t[3 * f + 2])));
    for (let k = 0; k < 3; k++) {
      const a = t[3 * f + k], b = t[3 * f + (k + 1) % 3], key = Math.min(a, b) * 65536 + Math.max(a, b);
      const o = edge.get(key);
      if (o === undefined) { edge.set(key, 3 * f + k); continue; }
      const n1 = nrm[f], n2 = nrm[Math.floor(o / 3)];
      if (n1[0] * n1[0] + n1[1] * n1[1] + n1[2] * n1[2] < 0.5 || n2[0] * n2[0] + n2[1] * n2[1] + n2[2] * n2[2] < 0.5) continue;  // 面積ゼロの三角形は判定しない
      if (n1[0] * n2[0] + n1[1] * n2[1] + n1[2] * n2[2] < MESH_SHARP) sharp[f] |= 1 << k;    // 辺は片側の面だけに持たせる (二重に描かない)
    }
  }
  return { v, t, sharp };
}
const MESH = {};
if (typeof VIEWER_MESH !== "undefined") for (const k in VIEWER_MESH) MESH[k] = decodeMesh(VIEWER_MESH[k]);
function meshOr(key, color, boxes) { return MESH[key] ? [{ color, mesh: MESH[key] }] : boxes; }
function shapePoints(sh) {                         // 形の点 (外形の計算用)
  if (!sh.mesh) return sh.faces.flat();
  const v = sh.mesh.v, pts = [];
  for (let i = 0; i < v.length; i += 3) pts.push([v[i], v[i + 1], v[i + 2]]);
  return pts;
}

// ---- WebGL (1 枚の裏キャンバスに描いて、呼び出し元の 2D キャンバスへ写す) ----
let v3dGL = null;
function v3dInit() {
  const cv = document.createElement("canvas");
  const gl = cv.getContext("webgl", { antialias: true, premultipliedAlpha: true, preserveDrawingBuffer: true });
  if (!gl) throw new Error("WebGL が使えない");
  const sh = (type, src) => { const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s); return s; };
  const prog = gl.createProgram();
  gl.attachShader(prog, sh(gl.VERTEX_SHADER, "attribute vec3 p; attribute vec4 c; varying vec4 vc; void main(){ gl_Position = vec4(p, 1.0); vc = c; }"));
  gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, "precision mediump float; varying vec4 vc; void main(){ gl_FragColor = vc; }"));
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog));
  gl.useProgram(prog);
  const buf = gl.createBuffer(), aP = gl.getAttribLocation(prog, "p"), aC = gl.getAttribLocation(prog, "c");
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.enableVertexAttribArray(aP); gl.enableVertexAttribArray(aC);
  gl.vertexAttribPointer(aP, 3, gl.FLOAT, false, 28, 0);
  gl.vertexAttribPointer(aC, 4, gl.FLOAT, false, 28, 12);
  v3dGL = { cv, gl };
}
function v3dDraw(gl, data, n, mode) {
  if (!n) return;
  gl.bufferData(gl.ARRAY_BUFFER, data.subarray(0, n * 7), gl.DYNAMIC_DRAW);
  gl.drawArrays(mode, 0, n);
}

// items = [{faces | mesh, xf?, color, alpha}], tf = 点変換 (世界座標へ), view = {az, el, zoom, cx, cy, ty?}
function renderScene(ctx, w, h, items, tf, view, ground) {
  const ty = view.ty || 0, near = 400;
  const eye = (p) => v3dRotX(v3dRotY([p[0], p[1] - ty, p[2]], view.az), view.el);
  const proj = (p) => { const q = eye(p); return [view.cx + q[0] * view.zoom, view.cy - q[1] * view.zoom, q[2]]; };
  const ndc = (q) => [(view.cx + q[0] * view.zoom) / w * 2 - 1, 1 - (view.cy - q[1] * view.zoom) / h * 2, -q[2] / near];

  // 三角形と輪郭線を集める (頂点ごとに x,y,z,r,g,b,a)
  const opaque = [], trans = [], lines = [];
  const shadeOf = (wa, wb, wc) => {
    const n = v3dNormal(wa, wb, wc);
    return 0.45 + 0.55 * Math.max(0, n[0] * V3D_LIGHT[0] + n[1] * V3D_LIGHT[1] + n[2] * V3D_LIGHT[2]);
  };
  const addTri = (it, wa, wb, wc, ea, eb, ec) => {
    const alpha = it.alpha == null ? 1 : it.alpha;
    if (alpha < 1 && v3dNormal(ea, eb, ec)[2] < -0.02) return;     // 半透明は手前を向いた面だけ (裏の面と重ねない)
    const s = shadeOf(wa, wb, wc), col = it.color.map(c => Math.min(255, c * s + 12) / 255);
    (alpha < 1 ? trans : opaque).push({ e: [ea, eb, ec], col, alpha, depth: (ea[2] + eb[2] + ec[2]) / 3 });
  };
  const addLine = (ea, eb, alpha) => lines.push(ea, eb, alpha);
  for (const it of items) {
    const xf = it.xf || ((p) => p), alpha = it.alpha == null ? 1 : it.alpha;
    if (it.mesh) {
      const { v, t, sharp } = it.mesh, W = [], E = [];
      for (let i = 0; i < v.length; i += 3) { const p = tf(xf([v[i], v[i + 1], v[i + 2]])); W.push(p); E.push(eye(p)); }
      for (let k = 0; k < t.length; k += 3) {
        const a = t[k], b = t[k + 1], c = t[k + 2], sm = sharp[k / 3];
        addTri(it, W[a], W[b], W[c], E[a], E[b], E[c]);
        if (sm & 1) addLine(E[a], E[b], 0.55 * alpha);
        if (sm & 2) addLine(E[b], E[c], 0.55 * alpha);
        if (sm & 4) addLine(E[c], E[a], 0.55 * alpha);
      }
      continue;
    }
    for (const face of it.faces) {
      const W = face.map(p => tf(xf(p))), E = W.map(eye);
      for (let i = 1; i + 1 < W.length; i++) addTri(it, W[0], W[i], W[i + 1], E[0], E[i], E[i + 1]);
      for (let i = 0; i < E.length; i++) addLine(E[i], E[(i + 1) % E.length], 0.35 * alpha);
    }
  }

  if (!v3dGL) v3dInit();
  const { cv, gl } = v3dGL;
  if (cv.width !== ctx.canvas.width || cv.height !== ctx.canvas.height) { cv.width = ctx.canvas.width; cv.height = ctx.canvas.height; }
  gl.viewport(0, 0, cv.width, cv.height);
  gl.clearColor(0, 0, 0, 0); gl.clearDepth(1);
  gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
  gl.enable(gl.DEPTH_TEST); gl.depthFunc(gl.LEQUAL);
  gl.enable(gl.BLEND); gl.blendFuncSeparate(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA, gl.ONE, gl.ONE_MINUS_SRC_ALPHA);  // 色はアルファを掛けて溜まるので premultipliedAlpha: true と組む
  const nTri = Math.max(opaque.length, trans.length) * 3, data = new Float32Array(Math.max(nTri, lines.length / 3 * 2) * 7);
  const fill = (tris) => {
    let o = 0;
    for (const tr of tris) for (const e of tr.e) { data.set(ndc(e), o); data.set(tr.col, o + 3); data[o + 6] = tr.alpha; o += 7; }
    return tris.length * 3;
  };
  gl.enable(gl.POLYGON_OFFSET_FILL); gl.polygonOffset(1, 1);                // 輪郭線が面に埋もれないよう、面を少し奥へ
  gl.depthMask(true); v3dDraw(gl, data, fill(opaque), gl.TRIANGLES);
  // 輪郭線 (面より手前で、隠れた線は描かない)
  let o = 0;
  for (let i = 0; i < lines.length; i += 3) {
    for (const e of [lines[i], lines[i + 1]]) { data.set(ndc(e), o); data.set([0.24, 0.27, 0.31, lines[i + 2]], o + 3); o += 7; }
  }
  gl.depthMask(false); v3dDraw(gl, data, o / 7, gl.LINES);
  trans.sort((a, b) => a.depth - b.depth);
  v3dDraw(gl, data, fill(trans), gl.TRIANGLES);
  gl.depthMask(true); gl.disable(gl.POLYGON_OFFSET_FILL);

  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = "#f4f4f2"; ctx.fillRect(0, 0, w, h);
  if (ground) {
    ctx.strokeStyle = "#dddddd"; ctx.lineWidth = 1; ctx.beginPath();
    for (let g = -140; g <= 140; g += 20) {
      let a = proj([g, 0, -140]), b = proj([g, 0, 140]);
      ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]);
      a = proj([-140, 0, g]); b = proj([140, 0, g]);
      ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]);
    }
    ctx.stroke();
  }
  ctx.save(); ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.drawImage(cv, 0, 0); ctx.restore();
  return proj;
}
