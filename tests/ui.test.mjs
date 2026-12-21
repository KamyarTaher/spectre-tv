import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import {
  cardBadge, defaultSeason, episode, formatRuntime, groupSeasons, icon,
  nextFocus, playLabel, remainingTime, resolveSkipMarker, shouldShowNextEpisode,
  specPills, time,
} from '../web/tv/ui.js';
import {
  AMBIENT_STORAGE_KEY, getAmbientPref, mountAmbient, setAmbientPref, shouldRunAmbient,
} from '../web/tv/ambient.js';
import {createPlayer, nativeHls} from '../web/tv/player.js';
import {mount} from '../web/tv/spotlights/runtime.js';

const read = name => readFileSync(new URL('../' + name, import.meta.url), 'utf8');

function globals(t, values) {
  for (const [name, value] of Object.entries(values)) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, {configurable: true, value});
    t.after(() => {
      if (previous) Object.defineProperty(globalThis, name, previous);
      else delete globalThis[name];
    });
  }
}

test('only built-in icons supply SVG markup', t => {
  globals(t, {document: {createElementNS: () => ({setAttribute() {}, innerHTML: ''})}});
  assert.match(icon('play').innerHTML, /<path/);
  assert.match(icon('next').innerHTML, /<path/);
  for (const key of ['constructor', 'toString', '__proto__', 'unknown']) {
    assert.equal(icon(key).innerHTML, '');
  }
});

test('card focus restoration escapes IDs and fails safely on older TVs', async t => {
  const selectors = [];
  const main = {
    replaceChildren() {}, append() {},
    querySelector(selector) {
      if (selector.startsWith('[data-id=')) selectors.push(selector);
      return {focus() {}, scrollIntoView() {}};
    },
  };
  const active = {dataset: {id: 'a"] b'}};
  const css = {escape: value => value === active.dataset.id ? 'escaped' : 'wrong'};
  globals(t, {
    document: {
      activeElement: active, addEventListener() {},
      getElementById: id => !id ? null : id === 'main' ? main : {hidden: true},
      querySelector: () => ({querySelectorAll: () => []}),
      createElement: () => ({append() {}}),
    },
    window: {CSS: css, addEventListener() {}}, CSS: css, Image: class {}, setInterval() {},
    fetch: async () => ({ok: true, json: async () => ({ok: true, count: 0})}),
  });
  async function load(name) {
    await import('../web/tv/tv.js?' + name);
    await new Promise(resolve => setImmediate(resolve));
    return selectors.splice(0);
  }
  assert.deepEqual(await load('escaped'), ['[data-id="escaped"]']);
  delete window.CSS;
  assert.deepEqual(await load('unsupported'), []);
  active.dataset.id = '123abc';
  assert.deepEqual(await load('simple'), ['[data-id="123abc"]']);
});

test('Spotlight rejects invalid colors and layer messages before applying them', t => {
  const palette = {base: '#000000', ambient: '#AaBbCc', highlight: '#ffffff'};
  const manifest = {slug: 'fixture', revision: 'a'.repeat(12), fallback_palette: palette};
  for (const bad of ['#abc', 'red', 'url(image)', ['#ffffff']]) {
    assert.throws(() => mount({manifest: {...manifest, fallback_palette: {...palette, base: bad}}}),
                  /Invalid campaign/);
  }
  let worker, link;
  class Worker {
    constructor() { worker = this; }
    postMessage({type}) { if (type === 'dispose') this.onmessage({data: {type: 'disposed'}}); }
    terminate() { this.terminated = true; }
  }
  globals(t, {
    Worker, window: {Worker, addEventListener() {}, removeEventListener() {}}, cancelAnimationFrame() {},
    document: {createElement: () => ({style: {}, transferControlToOffscreen() {}, appendChild() {}})},
  });
  function render(...changes) {
    const shadow = {replaceChildren(sheet) { link = sheet; }, appendChild() {}};
    const root = {style: {}, classList: {add() {}, remove() {}}, attachShadow: () => shadow};
    const controller = mount({root, heroEl: root, prewarm: true, manifest, onMute() {}});
    try {
      link.onload();
      worker.onmessage({data: {type: 'ready', changes}});
      return !worker.terminated;
    } finally {
      controller.dispose();
    }
  }
  const first = {id: 0, className: 'orb_1-a'};
  assert.ok(render(first, {id: 1, parent: 0, className: 'dot'}, {id: 1, opacity: .5, color: '#112233'}));
  for (const className of ['', 'two classes', 'x'.repeat(49), ['dot'], '1dot']) {
    assert.equal(render({id: 0, className}), false);
  }
  for (const id of [-1, .5, '0', 1, 6, '__proto__']) assert.equal(render(first, {id}), false);
  assert.equal(render(first, {id: 1, className: 'dot', parent: '0'}), false);
  assert.equal(render(first, {id: 0, color: 'red'}), false);
});

test('English play labels, runtime formatting, and episode numbers', () => {
  assert.equal(playLabel({position: 0}), 'Play');
  assert.equal(playLabel({position: 3661}), 'Resume at 1:01:01');
  assert.equal(playLabel({position: 10, ended: true}), 'Play again');
  assert.equal(time(-3), '0:00');
  assert.equal(formatRuntime(8040), '2h 14m');
  assert.equal(formatRuntime(3600), '1h');
  assert.equal(formatRuntime(2700), '45m');
  assert.equal(formatRuntime(25), '1m');
  assert.equal(formatRuntime(0), '');
  assert.equal(remainingTime(0, 2535), '-42:15');
  assert.equal(remainingTime(100, 120), '-0:20');
  assert.equal(remainingTime(150, 120), '-0:00');
  assert.equal(episode({season: 0, episode: 3}), 'S00 · E03');
  assert.equal(episode({}), '');
});

test('spec pills and card badges format media specs gracefully when present or absent', () => {
  assert.deepEqual(specPills({}), []);
  assert.deepEqual(specPills({specs: null}), []);
  // Exact Track 1 Probe.specs() payload shape
  assert.deepEqual(specPills({
    specs: {resolution: '4K', video: 'HEVC', audio: '5.1', duration: 8040},
  }), ['4K', 'HEVC', '5.1', '2h 14m']);
  assert.deepEqual(specPills({
    specs: {resolution: '2160p', video_codec: 'h265', channels: 6, duration: 8040},
  }), ['4K', 'HEVC', '5.1', '2h 14m']);
  assert.deepEqual(specPills({
    specs: {height: 1080, codec: 'avc1', audio: 'Stereo', runtime: '1h 48m'},
  }), ['1080p', 'H.264', 'Stereo', '1h 48m']);
  assert.deepEqual(specPills({specs: ['4K', 'HDR10', 'HEVC', '5.1', '4k']}), ['4K', 'HDR10', 'HEVC', '5.1']);

  assert.deepEqual(cardBadge({position: 600, duration: 2040, ended: false}), {label: '24m left', tone: 'resume'});
  assert.deepEqual(cardBadge({media_type: 'tv', count: 12, position: 0, ended: false}), {label: '12 ep.', tone: 'series'});
  assert.deepEqual(cardBadge({media_type: 'movie', specs: {resolution: '4K'}}), {label: '4K', tone: 'spec'});
  assert.equal(cardBadge({media_type: 'movie', position: 0}), null);
});

test('series episodes group into sorted seasons with watched counts and smart default', () => {
  const episodes = [
    {id: 'e3', season: 2, episode: 1, progress: null},
    {id: 'e1', season: 1, episode: 1, progress: {ended: true}},
    {id: 'e2', season: 1, episode: 2, progress: {position: 400, duration: 2400, ended: false}},
  ];
  const seasons = groupSeasons(episodes);
  assert.equal(seasons.length, 2);
  assert.equal(seasons[0].season, 1);
  assert.equal(seasons[0].total, 2);
  assert.equal(seasons[0].watched, 1);
  assert.equal(seasons[1].season, 2);
  assert.equal(seasons[1].total, 1);
  assert.equal(seasons[1].watched, 0);
  assert.equal(defaultSeason(seasons, {season: 2}), 2);
  assert.equal(defaultSeason(seasons, {season: 9}), 1);
  assert.deepEqual(groupSeasons([]), []);
});

test('skip markers and next-episode prompts trigger on intro, recap, credits, and final 20 seconds', () => {
  const segments = {
    recap: {start: 0, end: 30},
    intro: {start: 40, end: 95},
    outro: {start: 2300, end: 2400},
  };
  assert.deepEqual(resolveSkipMarker(12, segments), {kind: 'recap', label: 'Skip Recap', end: 30});
  assert.deepEqual(resolveSkipMarker(60, segments), {kind: 'intro', label: 'Skip Intro', end: 95});
  assert.deepEqual(resolveSkipMarker(2320, segments), {kind: 'credits', label: 'Skip Credits', end: 2400});
  assert.equal(resolveSkipMarker(500, segments), null);

  const next = {play_id: 'ep2', season: 1, episode: 2};
  assert.equal(shouldShowNextEpisode(500, 2400, segments, next), false);
  assert.equal(shouldShowNextEpisode(2310, 2400, segments, next), true);
  assert.equal(shouldShowNextEpisode(2385, 2400, {}, next), true);
  assert.equal(shouldShowNextEpisode(2370, 2400, {}, next), false);
  assert.equal(shouldShowNextEpisode(2395, 2400, segments, null), false);
});

test('ambient 3D showcase stays under 8 KB, respects preferences and reduced motion', () => {
  const bytes = Buffer.byteLength(read('web/tv/ambient.js'), 'utf8');
  assert.ok(bytes < 8192, `ambient.js is ${bytes} bytes (must be < 8192)`);

  const bag = new Map();
  const storage = {getItem: k => bag.get(k) ?? null, setItem: (k, v) => bag.set(k, v)};
  assert.equal(getAmbientPref(storage, false), true);
  assert.equal(shouldRunAmbient(storage, false), true);
  assert.equal(getAmbientPref(storage, true), false);
  assert.equal(shouldRunAmbient(storage, true), false);
  setAmbientPref(false, storage);
  assert.equal(bag.get(AMBIENT_STORAGE_KEY), '0');
  assert.equal(getAmbientPref(storage, false), false);
  assert.equal(shouldRunAmbient(storage, false), false);
  setAmbientPref(true, storage);
  assert.equal(shouldRunAmbient(storage, false), true);
  assert.equal(shouldRunAmbient(storage, true), false);

  // Reduced motion mount returns a safe no-op controller without touching DOM.
  const noop = mountAmbient({root: null, heroEl: null, reducedMotion: true});
  noop.resume();
  noop.pause();
  noop.dispose();
});

test('ambient 3D showcase runs OffscreenCanvas blob worker and falls back cleanly to 2D canvas', t => {
  // 1. Blob Worker + OffscreenCanvas path
  const messages = [];
  let createdBlob = '', revoked = '', terminated = false, rafCb = null;
  class MockWorker {
    constructor(url) { createdBlob = url; }
    postMessage(msg) { messages.push(msg); }
    terminate() { terminated = true; }
  }
  const origCreate = URL.createObjectURL, origRevoke = URL.revokeObjectURL;
  URL.createObjectURL = () => 'blob:spectre-ambient-test';
  URL.revokeObjectURL = url => { revoked = url; };
  t.after(() => { URL.createObjectURL = origCreate; URL.revokeObjectURL = origRevoke; });

  const classes = new Set();
  let removed = false;
  const root = {
    appendChild() {},
    classList: {add: c => classes.add(c), remove: c => classes.delete(c)},
  };
  const heroEl = {clientWidth: 1280, clientHeight: 720};
  const canvas = {
    style: {},
    transferControlToOffscreen: () => ({width: 0, height: 0}),
    remove() { removed = true; },
  };
  globals(t, {
    Worker: MockWorker,
    document: {createElement: () => canvas},
    requestAnimationFrame: fn => { rafCb = fn; return 1; },
    cancelAnimationFrame() {},
  });
  const ctrl = mountAmbient({root, heroEl, isTV: true});
  assert.equal(createdBlob, 'blob:spectre-ambient-test');
  assert.equal(messages[0][0], 0);
  ctrl.resume();
  assert.ok(classes.has('visible'));
  ctrl.setFocus(.4, -.3);
  ctrl.dispose();
  assert.equal(terminated, true);
  assert.equal(revoked, 'blob:spectre-ambient-test');
  assert.equal(removed, true);
  assert.ok(!classes.has('visible'));

  // 2. Direct 2D canvas fallback renders without errors
  let draws = 0;
  const gradStub = {addColorStop() {}};
  const ctx2d = {
    clearRect() {}, fillRect() { draws++; }, beginPath() {}, moveTo() {}, lineTo() {},
    closePath() {}, fill() { draws++; }, arc() {},
    createRadialGradient: () => gradStub,
    createLinearGradient: () => gradStub,
  };
  const fallbackCanvas = {style: {}, getContext: () => ctx2d, remove() {}};
  globals(t, {
    Worker: undefined,
    document: {createElement: () => fallbackCanvas},
    requestAnimationFrame: fn => { rafCb = fn; return 2; },
    cancelAnimationFrame() {},
  });
  const fallback = mountAmbient({root, heroEl, isTV: false});
  assert.ok(draws > 0);
  const before = draws;
  fallback.resume();
  rafCb?.(100);
  assert.ok(draws > before);
  fallback.pause();
  fallback.dispose();
});

test('remote focus stays in rows and respects boundaries', () => {
  const boxes = [[0, 0], [160, 0], [0, 90], [160, 90]].map(([left, top]) => ({left, top, width: 120, height: 66}));
  assert.equal(nextFocus(boxes, 0, 'ArrowRight'), 1);
  assert.equal(nextFocus(boxes, 1, 'ArrowDown'), 3);
  assert.equal(nextFocus(boxes, 3, 'ArrowLeft'), 2);
  assert.equal(nextFocus(boxes, 2, 'ArrowUp'), 0);
  assert.equal(nextFocus(boxes, 2, 'ArrowLeft'), -1);
  assert.equal(nextFocus([], -1, 'ArrowDown'), -1);
});

test('Chromium chooses MSE, webOS chooses native HLS', () => {
  const oldWindow = globalThis.window;
  const oldNavigator = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  try {
    Object.defineProperty(globalThis, 'navigator', {configurable: true, value: {userAgent: 'Chromium/130'}});
    globalThis.window = {MediaSource: {}};
    const video = {canPlayType: () => 'maybe'};
    assert.equal(nativeHls(video), false);
    globalThis.window.webOSSystem = {};
    assert.equal(nativeHls(video), true);
  } finally {
    if (oldWindow === undefined) delete globalThis.window;
    else globalThis.window = oldWindow;
    if (oldNavigator) Object.defineProperty(globalThis, 'navigator', oldNavigator);
    else delete globalThis.navigator;
  }
});

test('TV shell links local scripts and labels every destination', () => {
  const html = read('web/tv/index.html');
  for (const name of ['Home', 'Movies', 'Series', 'Search', 'My List', 'Settings']) {
    assert.ok(html.includes('>' + name + '</button>'));
  }
  assert.ok(html.includes('vendor/hls.light.min.js'));
  assert.match(read('web/tv/vendor/hls.LICENSE'), /Apache License/);
  assert.ok(read('web/tv/vendor/hls.light.min.js').length > 100000);
  const ids = [...html.matchAll(/\sid="([^"]+)"/g)].map(match => match[1]);
  assert.equal(ids.length, new Set(ids).size);
  for (const file of ['web/tv/tv.js', 'web/tv/player.js']) {
    for (const match of read(file).matchAll(/\bbyId\('(.+?)'\)/g)) assert.ok(ids.includes(match[1]), match[1]);
  }
});

test('styles animate only compositor properties', () => {
  const css = ['web/tv/tv.css', 'web/tv/player.css', 'webos/index.html'].map(read).join('\n');
  assert.doesNotMatch(css, /backdrop-filter|:has\s*\(/i);
  const rules = [...css.matchAll(/transition(?:-property)?\s*:\s*([^;}]+)/gi)];
  assert.ok(rules.length);
  for (const [, list] of rules) {
    for (const part of list.split(',')) assert.match(part.trim(), /^(?:transform|opacity|none)\b/);
  }
  assert.doesNotMatch(css, /@(?:-webkit-)?keyframes/i);
});

test('launcher saves the chosen server only after it answers', () => {
  const address = {value: '', focus() {}}, status = {}, form = {};
  let image, chosen, destination;
  const context = {
    URL, setTimeout, clearTimeout,
    document: {
      addEventListener() {}, querySelector() { return {}; },
      getElementById(id) { return {address, status, connect: form}[id]; },
    },
    Image: class { constructor() { image = this; } },
    localStorage: {getItem() {}, setItem(_, value) { chosen = value; }},
    location: {replace(value) { destination = value; }},
  };
  runInNewContext(read('webos/launcher.js'), context);
  const submit = () => form.onsubmit({preventDefault() {}});
  address.value = 'file:///example';
  submit();
  assert.equal(image, undefined);
  address.value = 'http://media:8092/tv/';
  submit();
  assert.equal(chosen, undefined);
  assert.match(image.src, /^http:\/\/media:8092\/tv\/brand-icon\.png/);
  image.onload();
  assert.equal(chosen, 'http://media:8092');
  assert.equal(destination, chosen + '/tv/');
});

function playerFixture(t, {tv = false} = {}) {
  const nodes = {}, requests = [], timers = new Map();
  let timer = 0, sessions = 0;
  const node = id => nodes[id] ||= {
    id, hidden: false, textContent: '', value: '', style: {}, classes: new Set(),
    classList: {
      add: name => nodes[id].classes.add(name), remove: name => nodes[id].classes.delete(name),
      contains: name => nodes[id].classes.has(name),
    },
    focus() {}, setAttribute() {}, removeAttribute() {}, replaceChildren() {}, add() {}, append() {},
    querySelectorAll: () => [], getClientRects: () => [1],
  };
  const video = Object.assign(node('screen'), {
    paused: false, currentTime: 0, buffered: {length: 0}, canPlayType: () => 'maybe',
    play: async () => {}, pause() {}, load() {},
  });
  const f = {nodes, requests, video, gone: false, run(ms) {
    for (const [id, [fn, delay]] of [...timers]) if (delay <= ms) { timers.delete(id); fn(); }
  }};
  globals(t, {
    document: {getElementById: node, activeElement: null, createElementNS: () => ({setAttribute() {}, innerHTML: ''})},
    window: {addEventListener() {}, ...(tv ? {webOSSystem: {}} : {})},
    navigator: {userAgent: tv ? 'Web0S' : 'Safari'}, Option: class {},
    setTimeout: (fn, delay) => { timers.set(++timer, [fn, delay]); return timer; },
    clearTimeout: id => timers.delete(id), setInterval: () => 0, clearInterval() {},
    fetch: async (url, {body}) => {
      requests.push([url.replace('/api/tv/', ''), JSON.parse(body)]);
      if (f.gone && url.endsWith('/select')) return {ok: false, status: 404, json: async () => ({ok: false, error: 'Gone'})};
      const play = {sid: 's' + ++sessions, url: '/v.m3u8', mode: 'hls', start: 0, t0: 0, duration: 1800, audio: [], segments: {}};
      return {ok: true, status: 200, json: async () => ({ok: true, play})};
    },
  });
  f.settle = async () => { for (let i = 0; i < 12; i++) await new Promise(setImmediate); };
  f.player = createPlayer(() => {});
  return f;
}

test('a session dropped while the computer slept opens again at the same place', async t => {
  const f = playerFixture(t);
  f.player.open({id: 'a', play_id: 'a1', title: 'Film', position: 600});
  await f.settle();
  f.video.onplaying();
  f.video.currentTime = 900;
  f.gone = true;
  f.video.onerror();
  await f.settle();
  assert.deepEqual(f.requests.map(([path, body]) => [path, body.position]),
    [['stream/open', 600], ['stream/s1/select', 900], ['stream/open', 900]]);
  assert.equal(f.player.active, true);
});

test('a trembling pointer remote leaves the controls hidden and a real move brings them back', async t => {
  const f = playerFixture(t, {tv: true}), root = f.nodes.player;
  f.player.open({id: 'a', play_id: 'a1', title: 'Film'});
  await f.settle();
  root.classList.add('quiet');
  for (let i = 0; i < 40; i++) root.onpointermove({clientX: 500 + i % 3, clientY: 300, timeStamp: i * 16});
  assert(root.classList.contains('quiet'));
  for (let i = 0; i < 8; i++) root.onpointermove({clientX: 500 + i * 12, clientY: 300, timeStamp: 700 + i * 16});
  assert(!root.classList.contains('quiet'));
});

test('a stream that stops early carries on, and only the real end marks the title as watched', async t => {
  const f = playerFixture(t);
  f.player.open({id: 'a', play_id: 'a1', title: 'Film'});
  await f.settle();
  f.video.onplaying();
  f.video.currentTime = 600;
  f.video.onended();
  await f.settle();
  assert.deepEqual(f.requests.at(-1), ['stream/s1/select', {id: 'a1', position: 600, format: 'transcode', hevc: true}]);
  assert.equal(f.player.active, true);
  f.video.onplaying();
  f.video.currentTime = 1795;
  f.video.onended();
  await f.settle();
  assert.equal(f.player.active, false);
  assert.equal(f.requests.find(([path]) => path === 'progress')[1].ended, true);
});

test('picking up after a stall leaves hidden controls hidden', async t => {
  const f = playerFixture(t), root = f.nodes.player;
  f.player.open({id: 'a', play_id: 'a1', title: 'Film'});
  await f.settle();
  f.video.onplaying();
  f.run(3500);
  assert(root.classList.contains('quiet'));
  f.video.onwaiting();
  f.video.onplaying();
  assert(root.classList.contains('quiet'));
});

test('a stall says so after 300 ms and only then', async t => {
  const f = playerFixture(t), status = f.nodes.status;
  f.player.open({id: 'a', play_id: 'a1', title: 'Film'});
  await f.settle();
  f.video.onplaying();
  f.video.onwaiting();
  f.video.oncanplay();
  f.run(300);
  assert.equal(status.hidden, true);
  f.video.onwaiting();
  f.run(300);
  assert.equal(status.textContent, 'Loading…');
  f.video.oncanplay();
  assert.equal(status.hidden, true);
});
