const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {test} = require('node:test');
const {runInNewContext} = require('node:vm');

function launcher(saved = '') {
  const timers = new Map(), images = [], opened = [], writes = [], listeners = {};
  const field = () => ({focus() { this.focused = true; }});
  const address = field(), button = field(), status = {}, connect = {};
  runInNewContext(readFileSync(join(__dirname, '../webos/launcher.js'), 'utf8'), {
    document: {
      getElementById: id => ({address, status, connect})[id],
      querySelector: () => button,
      addEventListener: (key, fn) => { listeners[key] = fn; },
    },
    Image: class { constructor() { images.push(this); } },
    URL, window: {}, location: {replace: url => opened.push(url)},
    localStorage: {getItem: () => saved, setItem: (k, v) => writes.push([k, v])},
    setTimeout(fn, ms) { timers.set(fn, ms); return fn; },
    clearTimeout(fn) { timers.delete(fn); },
  });
  return {address, button, status, images, opened, writes, timers,
    submit(value) { address.value = value; connect.onsubmit({preventDefault() {}}); },
    key(key) { listeners.keydown({key}); },
    fire(ms) {
      const [fn] = [...timers].find(([,delay]) => delay === ms);
      timers.delete(fn);
      fn();
    }};
}

test('first launch waits for a valid address and remembers only a reachable origin', () => {
  const f = launcher();
  assert(f.address.focused);
  assert.equal(f.images.length, 0);
  for (const value of ['file:///tmp/', 'https://user@example.org/', 'https://example.org/other', 'http://example.org/?x']) {
    f.submit(value);
    assert.match(f.status.textContent, /Enter the HTTP/);
  }
  assert.equal(f.images.length, 0);
  f.submit('example.org:8092/tv/');
  assert.match(f.images[0].src, /^http:\/\/example.org:8092\/tv\/brand-icon\.png\?t=/);
  assert.deepEqual(f.writes, []);
  f.images[0].onload();
  assert.deepEqual(f.writes, [['spectre.server', 'http://example.org:8092']]);
  assert.deepEqual(f.opened, ['http://example.org:8092/tv/']);
});

test('a saved server launches after the edit window and the remote can interrupt it', () => {
  const f = launcher('https://example.org');
  assert(f.button.focused);
  f.fire(3000);
  assert.equal(f.images.length, 1);
  f.key('ArrowUp');
  assert(f.address.focused);
  f.images[0].onload();
  assert.deepEqual(f.opened, []);
  const g = launcher('https://example.org');
  g.key('ArrowDown');
  assert.equal(g.timers.size, 0);
  assert(g.button.focused);
});

test('timeouts, failures and late answers cannot override the latest choice', () => {
  const f = launcher();
  f.submit('example.org');
  f.fire(5000);
  assert.match(f.status.textContent, /Could not reach/);
  f.images[0].onload();
  f.submit('example.org');
  f.images[1].onerror();
  assert.deepEqual(f.writes, []);
  f.submit('https://example.com');
  f.images[1].onload();
  f.images[2].onload();
  f.images[2].onload();
  assert.deepEqual(f.opened, ['https://example.com/tv/']);
  assert.equal(f.timers.size, 0);
});
