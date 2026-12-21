import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import {episode, icon, nextFocus, playLabel, time} from '../web/tv/ui.js';
import {nativeHls} from '../web/tv/player.js';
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

test('English play labels and episode numbers', () => {
  assert.equal(playLabel({position: 0}), 'Play');
  assert.equal(playLabel({position: 3661}), 'Resume at 1:01:01');
  assert.equal(playLabel({position: 10, ended: true}), 'Play again');
  assert.equal(time(-3), '0:00');
  assert.equal(episode({season: 0, episode: 3}), 'S00 · E03');
  assert.equal(episode({}), '');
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
