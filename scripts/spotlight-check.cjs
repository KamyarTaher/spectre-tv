// Bounded ES module smoke test. No application DOM, filesystem, network or clock.
'use strict';
const vm = require('node:vm');
const fs = require('node:fs');

async function check() {
  const {source, manifest, assets} = JSON.parse(fs.readFileSync(0, 'utf8'));
  const context = vm.createContext({}, {codeGeneration: {strings: false, wasm: false}});
  const mod = new vm.SourceTextModule(source, {context});
  await mod.link(() => { throw Error('Campaign imports are forbidden'); });
  await mod.evaluate({timeout: 500});
  context.scene = mod.namespace;
  context.json = JSON.stringify({manifest, assets});
  await vm.runInContext(`(async () => {
    const {manifest, assets} = JSON.parse(json);
    if (typeof scene.mount !== 'function' || typeof scene.dispose !== 'function') throw Error('exports');
    globalThis.fetch = async name => {
      if (!assets.includes(name)) throw Error('asset');
      return {ok: true, blob: async () => ({}), arrayBuffer: async () => new ArrayBuffer(1)};
    };
    globalThis.createImageBitmap = async () => ({width: 1, height: 1, close() {}});
    const profiles = [
      {width: 960, height: 540, foreground: 640, maxLayers: 4, isTV: true, isMobile: false},
      {width: 1600, height: 900, foreground: 1080, maxLayers: 6, isTV: false, isMobile: false},
      {width: 720, height: 405, foreground: 480, maxLayers: 3, isTV: false, isMobile: true},
    ];
    for (const profile of profiles) for (const surface of ['home', 'detail']) {
      const {width, height, foreground, maxLayers, isTV, isMobile} = profile;
      const desktop = !isTV && !isMobile;
      const size = {width, height, dpr: desktop ? 1.5 : 1, maxFps: desktop ? 60 : 30};
      const overSize = {...size, height: surface === 'home' ? foreground : height};
      const pointer = {x: 0, y: 0};
      const signal = {aborted: false, addEventListener() {}, removeEventListener() {}};
      let layers = 0, drew = false;
      const root = {layer(name, options) {
        if (++layers > maxLayers || !/^[a-z][a-zA-Z0-9_-]{0,47}$/.test(name)) throw Error('layer');
        if (options?.over !== undefined && typeof options.over !== 'boolean') throw Error('over');
        return {update() {}};
      }};
      const noop = () => {};
      const canvas = ({width, height}) => {
        const brush = new Proxy({}, {get: () => () => brush});
        return {width, height, getContext: () => { drew = true; return brush; },
                addEventListener: noop, removeEventListener: noop};
      };
      let frame, resize;
      const actor = await scene.mount({
        manifest, item: {id: manifest.tmdb_id, media_type: manifest.media_type}, signal,
        isTV, webos: isTV, reducedMotion: false, isMobile,
        canvas: canvas(size), overCanvas: canvas(overSize), overSize, surface, pointer,
        root, heroEl: {...size}, audio: {muted: true}, ...size,
        asset(name) { if (!assets.includes(name)) throw Error('asset'); return name; },
        onFrame(fn) { frame = fn; }, onResize(fn) { resize = fn; },
      });
      if (typeof actor.dispose !== 'function') throw Error('dispose');
      for (let i = 0; i < 3; i++) {
        actor.resume(); actor.setMuted?.(!!i);
        resize?.(size, overSize);
        if (desktop) Object.assign(pointer, {x: i - 1, y: 1 - i});
        frame?.(i * 40, 40);
        actor.pause();
      }
      if (manifest.enabled && !layers && !drew) throw Error('empty scene');
      signal.aborted = true;
      actor.dispose(); scene.dispose(); actor.dispose();
    }
  })()`, context, {timeout: 750});
}

let complete = false;
process.on('beforeExit', () => { if (!complete) process.exitCode = 1; });
check().then(() => { complete = true; }, () => { process.exitCode = 1; });
