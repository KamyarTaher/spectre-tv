// Only this dedicated module worker imports creative code. The host owns time,
// DOM, input and audio. Layer handles are bounded, write-only paint commands.
export {};
const port = /** @type {any} */ (self);
let scene, actor, frame, resize, ctx, running = false, count = 0;
const lifetime = new AbortController();
let changes = [];

function fail() {
  port.postMessage({type: 'failed'});
}
port.onunhandledrejection = fail;

async function start(data) {
  const {base, revision, maxLayers, canvas, size, manifest, item, isTV, isMobile,
         surface = 'home', overCanvas = null, overSize = null} = data;
  const heroEl = {...size};
  const root = {
    layer(className, options = null) {
      if (count >= maxLayers || !/^[a-z][\w-]{0,47}$/.test(className)) throw Error('Layer limit or name');
      const id = count++;
      changes.push({id, className, parent: options?.id, over: !!overCanvas && options?.over === true});
      return {
        id,
        update({transform, opacity}) {
          if (changes.length > 2 * maxLayers) throw Error('Too many layer updates');
          changes.push({id, transform, opacity});
        },
      };
    },
  };
  ctx = {
    ...size, heroEl, root, canvas, overCanvas, overSize, surface, pointer: {x: 0, y: 0},
    manifest, item, isTV, webos: isTV, isMobile, reducedMotion: false,
    signal: lifetime.signal, audio: {muted: true},
    onFrame(fn) { frame = fn; },
    onResize(fn) { resize = fn; },
    asset(name) {
      if (!/^assets\/[a-z0-9][a-z0-9_-]*\.[a-f0-9]{8,64}\.(png|webp|jpe?g)$/.test(name)) throw Error('Asset path');
      return new URL(base + name, port.location.origin).href;
    },
  };
  for (const target of [canvas, overCanvas]) {
    target?.addEventListener('contextlost', fail);
    target?.addEventListener('webglcontextlost', fail);
  }
  scene = await import(base + 'scene.js?v=' + revision);
  if (typeof scene.dispose !== 'function') throw Error('Missing cleanup');
  actor = await scene.mount(ctx);
  if (!['pause', 'resume', 'dispose'].every(key => typeof actor?.[key] === 'function')) throw Error('Lifecycle');
  actor.pause();
  port.postMessage({type: 'ready', changes, resizable: !!resize});
  changes = [];
}

port.onmessage = async ({data}) => {
  try {
    switch (data.type) {
      case 'start': await start(data); break;
      case 'pause': running = false; actor.pause(); break;
      case 'resume': running = true; actor.resume(); break;
      case 'mute':
        ctx.audio.muted = data.muted;
        actor.setMuted?.(data.muted);
        break;
      case 'resize':
        if (data.surface) {
          ctx.surface = data.surface;
          ctx.item = data.item;
          ctx.manifest = data.manifest;
        }
        Object.assign(ctx, data.size);
        Object.assign(ctx.heroEl, data.size);
        if (ctx.overCanvas) Object.assign(ctx.overSize, data.overSize);
        // Setting either dimension clears the bitmap, even if it didn't change.
        for (const [target, size] of [[ctx.canvas, ctx], [ctx.overCanvas, ctx.overSize]]) {
          if (!target) continue;
          if (target.width !== size.width) target.width = size.width;
          if (target.height !== size.height) target.height = size.height;
        }
        resize?.(data.size, ctx.overSize);
        break;
      case 'frame':
        if (data.pointer && !ctx.isTV && !ctx.isMobile) Object.assign(ctx.pointer, data.pointer);
        if (running) frame?.(data.time, data.delta);
        port.postMessage({type: 'paint', changes});
        changes = [];
        break;
      case 'dispose':
        lifetime.abort();
        actor?.dispose();
        scene?.dispose();
        port.postMessage({type: 'disposed'});
        port.close();
        break;
    }
  } catch (_) { fail(); }
};
