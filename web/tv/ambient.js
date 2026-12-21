/* Original 3D OffscreenCanvas cinema stage: aurora ribbons + parallax bokeh. */
export const AMBIENT_STORAGE_KEY = 'spectre_ambient_spotlight';
const clamp = v => v < -1 ? -1 : v > 1 ? 1 : v;
const ls = () => { try { return localStorage; } catch (_) {} };
export const prefersReducedMotion = () =>
  typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches;
export function getAmbientPref(st = ls(), red = prefersReducedMotion()) {
  try { const v = st?.getItem?.(AMBIENT_STORAGE_KEY); if (v === '0' || v === '1') return v === '1'; } catch (_) {}
  return !red;
}
export function setAmbientPref(on, st = ls()) {
  try { st?.setItem?.(AMBIENT_STORAGE_KEY, on ? '1' : '0'); } catch (_) {}
}
export const shouldRunAmbient = (st = ls(), red = prefersReducedMotion()) => !red && getAmbientPref(st, red);

function renderer(cv, w0, h0, low) {
  const g = cv.getContext('2d', {alpha: true});
  if (!g) return null;
  const {sin, cos, min, max, exp, pow, PI} = Math;
  let w = max(1, w0 | 0), h = max(1, h0 | 0), sd = 1397769539, cx0 = 0, cy0 = 0;
  cv.width = w; cv.height = h;
  const stp = low ? 18 : 24, cnt = low ? 22 : 40;
  const rnd = () => ((sd = sd * 16807 % 2147483647) - 1) / 2147483646;
  const grad = (gr, cs) => (cs.forEach((c, i) => gr.addColorStop(i / (cs.length - 1), c)), gr);
  const dot = (x, y, r, c, a) => { g.globalAlpha = a; g.fillStyle = c; g.beginPath(); g.arc(x, y, r, 0, 6.283); g.fill(); };
  const rc = ['#ff32492e', '#da245424', '#ff705c1c', '#8a224e1a'];
  const rm = ['#ff849426', '#ff68841f', '#ffac9218', '#d878a214'];
  const bc = ['#ff445c', '#e0608a', '#d4e0fa'];
  const pts = Array.from({length: cnt}, () => [
    (rnd() - .35) * 3.1, (rnd() - .5) * 2.1, .42 + pow(rnd(), 1.25) * 2.25, .018 + rnd() * .038, rnd() * 6.283, .65 + rnd() * 1.4,
  ]);
  function render(ms, dms, px, py) {
    const t = ms * .001, dt = min(.1, max(0, dms * .001)), e = 1 - exp(-dt * 4.5) || .08;
    cx0 += (px * .75 + sin(t * .17) * .08 - cx0) * e; cy0 += (py * .55 + cos(t * .13) * .05 - cy0) * e;
    g.globalCompositeOperation = 'source-over'; g.globalAlpha = 1; g.clearRect(0, 0, w, h);
    const gx = w * (.76 + cx0 * .07), gy = h * (.36 + cy0 * .06);
    g.fillStyle = grad(g.createRadialGradient(gx, gy, 0, gx, gy, max(w, h) * (.56 + sin(t * .26) * .04)), ['#ff32492b', '#7a163414', '#0c0d1000']);
    g.fillRect(0, 0, w, h);
    g.globalCompositeOperation = 'lighter';
    const cx = w * .58, cy = h * .48, fov = 1.45, sc = min(w, h) * .72;
    for (let r = 0; r < 4; r++) {
      const z0 = 1.18 + r * .43, y0 = (r % 2 ? .14 : -.16) * (1 + r * .24), ph = r * 1.65 + .4;
      const f1 = 1.5 + r % 3 * .35, s1 = (r % 2 ? -1 : 1) * (.32 - r * .05), lo = [];
      g.beginPath();
      for (let i = 0; i <= stp; i++) {
        const f = i / stp, u = f * 2.5 - 1.25;
        const wy = y0 + sin(u * f1 + t * s1 + ph) * (.24 - r * .028) + cos(u * (f1 + 1.1) - t * (.22 - r * .03) + ph * .6) * (.09 - r * .01);
        const p = fov / max(.45, z0 + cos(u * 1.55 + t * .22 + ph) * .26);
        const sx = cx + (u * 1.48 - cx0 * .36) * p * sc, sy = cy + (wy - cy0 * .22) * p * sc;
        const hf = (.23 + r * .045) * p * sc * .34 * (.25 + .75 * sin(f * PI));
        i ? g.lineTo(sx, sy - hf) : g.moveTo(sx, sy - hf);
        lo.push(sx, sy + hf);
      }
      for (let i = lo.length - 2; i >= 0; i -= 2) g.lineTo(lo[i], lo[i + 1]);
      g.closePath();
      g.fillStyle = grad(g.createLinearGradient(0, cy - sc * .68, 0, cy + sc * .68), ['#ff324900', rc[r], rm[r], '#4a122e12', '#0c0d1000']);
      g.fill();
    }
    for (let i = 0; i < cnt; i++) {
      const p = pts[i], sw = .35 + i % 7 * .1;
      p[1] -= p[3] * dt; p[0] += sin(t * sw + p[4]) * .014 * dt;
      if (p[1] < -1.18) p[1] = 1.18;
      if (p[0] < -1.75) p[0] = 1.75; else if (p[0] > 1.75) p[0] = -1.75;
      const pr = fov / p[2], sx = cx + (p[0] - cx0 * .55) * pr * sc * .78, sy = cy + (p[1] - cy0 * .34) * pr * sc * .78;
      const rad = max(1.8, p[5] * pr * (low ? 5.5 : 7.5));
      if (sx + rad < 0 || sx - rad > w || sy + rad < 0 || sy - rad > h) continue;
      const a = (.45 + .55 * sin(t * (1.1 + sw) + p[4])) * min(1, max(.22, 1.35 - p[2] * .38)) * (sx < w * .3 ? .35 + .65 * max(0, sx / (w * .3)) : 1);
      dot(sx, sy, rad, bc[i % 5 ? i % 2 : 2], a * .22);
      dot(sx, sy, max(.9, rad * .28), '#fff2f6', a * .68);
    }
    g.globalAlpha = 1;
  }
  return {resize(nw, nh) { if ((nw |= 0) > 0 && (nh |= 0) > 0 && (nw !== w || nh !== h)) { cv.width = w = nw; cv.height = h = nh; } }, render};
}

const wSrc = () => `const f=${renderer};let e;onmessage=({data:d})=>{` +
  `if(!d[0]){e=f(d[1],d[2],d[3],d[4]);e?.render(0,16,0,0);postMessage(1);}` +
  `else if(d[0]<2)e?.resize(d[1],d[2]);else if(d[0]<3&&e){e.render(d[1],d[2],d[3],d[4]);postMessage(2);}` +
  `else{e=0;close();}};`;

/** @returns {SpectreSpotlightController} */
export function mountAmbient({root, heroEl, isTV = false, isMobile = false, reducedMotion = false}) {
  if (reducedMotion || !root || !heroEl) return {pause() {}, resume() {}, interact() {}, setFocus() {}, dispose() {}};
  const {min, max, round} = Math, low = isTV || isMobile;
  const mw = isTV ? 960 : isMobile ? 640 : 1280, mh = isTV ? 540 : isMobile ? 360 : 720;
  const dpr = low ? 1 : min(globalThis.devicePixelRatio || 1, 1.5), step = 1000 / (low ? 20 : 30);
  const cv = document.createElement('canvas');
  cv.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;pointer-events:none';
  root.appendChild(cv);
  let wkr, blob = '', eng, ro, raf = 0, run = false, dead = false, rdy = false, busy = false;
  let ms = 0, last = 0, next = 0, defer = 0, px = 0, py = 0, lw = 0, lh = 0;
  const size = () => {
    const rw = heroEl.clientWidth || mw, rh = heroEl.clientHeight || mh, s = min(dpr, mw / rw, mh / rh);
    return [max(1, round(rw * s)), max(1, round(rh * s))];
  };
  const stop = () => { run = false; cancelAnimationFrame(raf); last = next = 0; root.classList.remove('visible'); };
  const drop = () => {
    if (wkr) { wkr.onmessage = wkr.onerror = null; try { wkr.postMessage([3]); } catch (_) {} wkr.terminate(); wkr = null; }
    if (blob) { URL.revokeObjectURL(blob); blob = ''; }
  };
  const onPtr = e => { if (run && innerWidth && innerHeight) { px = clamp(2 * e.clientX / innerWidth - 1); py = clamp(2 * e.clientY / innerHeight - 1); } };
  const tick = now => {
    if (!run || dead) return;
    raf = requestAnimationFrame(tick);
    if (!rdy || now < defer || now + 1.5 < next || busy) return;
    const dt = last ? min(100, now - last) : step;
    last = now; ms += dt; next = now + step;
    wkr ? (busy = true, wkr.postMessage([2, ms, dt, px, py])) : eng?.render(ms, dt, px, py);
  };
  const [w0, h0] = size(); lw = w0; lh = h0;
  if (globalThis.Worker && globalThis.Blob && URL?.createObjectURL && cv.transferControlToOffscreen) {
    try {
      const c = cv.transferControlToOffscreen();
      blob = URL.createObjectURL(new Blob([wSrc()], {type: 'text/javascript'}));
      wkr = new Worker(blob);
      wkr.onmessage = ({data}) => { if (!dead) data === 1 ? (rdy = true) : (busy = false); };
      wkr.onerror = dispose;
      wkr.postMessage([0, c, w0, h0, low], [c]);
    } catch (_) { drop(); }
  }
  if (!wkr && (eng = renderer(cv, w0, h0, low))) { eng.render(0, 16, 0, 0); rdy = true; }
  if (globalThis.ResizeObserver) (ro = new ResizeObserver(() => {
    const [w, h] = size();
    if (w !== lw || h !== lh) { lw = w; lh = h; wkr ? wkr.postMessage([1, w, h]) : eng?.resize(w, h); }
  })).observe(heroEl);
  if (!low) globalThis.addEventListener?.('pointermove', onPtr, {passive: true});
  function dispose() {
    if (dead) return;
    dead = true; stop(); ro?.disconnect();
    if (!low) globalThis.removeEventListener?.('pointermove', onPtr);
    drop(); eng = ro = null; cv.remove();
  }
  return {
    pause() { if (!dead) stop(); },
    resume() { if (!dead) { root.classList.add('visible'); if (!run) { run = true; last = next = 0; raf = requestAnimationFrame(tick); } } },
    interact(now) { if (isTV && run) { defer = now + 260; last = next = 0; } },
    setFocus(x, y) { if (!dead) { px = clamp(x); py = clamp(y); } },
    dispose,
  };
}
