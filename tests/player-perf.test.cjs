/* Exercise the production player with independent network, media and timer clocks. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../web/tv/player.js'), 'utf8');

const flush = () => new Promise(resolve => setImmediate(resolve));
function fixture({desktop = false, segments = {}, t0 = 0, progressive = true, withHls = true, setup} = {}) {
  const play = {mode: 'B', url: '/movie.m3u8', start: t0, t0, duration: 1800, progressive, segments,
    audio: [], audio_sel: 2, subs: [], sub_sel: -1};
  const ready = () => ({sid: 's', phase: 'ready', extent_t: progressive ? 600 : 1800, play: {...play}});
  const replies = {open: ready, status: ready, beat: ready, select: () => ({phase: 'buffering'})};
  const requests = [], timers = new Set(), nodes = new Map(), adapters = [], downloads = [], scripts = [];
  let now = 1000000, tickFn = null;
  const keepers = [];
  const tick = ms => { now += ms; };
  const document = {addEventListener(name, fn) { this[name] = fn; }, getElementById: element,
    createElement: tag => Object.assign(element(Symbol(tag)), {tag, hidden: false}), head: {appendChild: script => {
      scripts.push(script);
      if (withHls && script.onload) script.onload();
    }}};
  function element(id) {
    if (!nodes.has(id)) {
      const classes = new Set();
      nodes.set(id, {
        hidden: true, style: {}, textContent: '', children: [], attrs: {},
        setAttribute(k, v) { this.attrs[k] = String(v); },
        appendChild(child) { this.children.push(child); if (child.id) nodes.set(child.id, child); },
        querySelector() { return null; },
        classList: {add: (...names) => names.forEach(c => classes.add(c)), remove: (...names) => names.forEach(c => classes.delete(c)), contains: c => classes.has(c),
          toggle: (c, on) => on ? classes.add(c) : classes.delete(c)},
        focus() { document.activeElement = this; }, insertAdjacentHTML() {},
        addEventListener(name, fn) { this[['pause', 'ended', 'seeking'].includes(name) ? 'on' + name : name] = fn; },
      });
    }
    return nodes.get(id);
  }
  document.body = element('body');
  const video = Object.assign(element('screen'), {
    currentTime: 0, buffered: {length: 0}, videoWidth: 1920, canPlayType: () => 'maybe',
    removeAttribute() {}, load() {}, paused: true, volume: 1, play() { this.paused = false; return Promise.resolve(); },
    pause() { this.paused = true; this.onpause?.(); },
  });
  // Every address the video element is given, null when it is unloaded.
  const sources = [];
  let src = '';
  Object.defineProperty(video, 'src', {get: () => src, set(value) { src = value; sources.push(value); }});
  video.removeAttribute = name => { if (name === 'src' && src) { src = ''; sources.push(null); } };
  class Hls {
    static isSupported() { return true; }
    static Events = {ERROR: 'error', MANIFEST_PARSED: 'parsed', MEDIA_ATTACHED: 'attached'};
    constructor(options) { adapters.push(options); }
    on(event, callback) { this[event] = callback; }
    loadSource() {} attachMedia() { Hls.active = this; } destroy() {}
  }
  const window = {addEventListener(name, fn) { this[name] = fn; }, MediaSource: {}};
  if (withHls) window.Hls = Hls;
  const network = {load: async () => { tick(1000); return {byteLength: 1250000}; }};
  const stops = [], restored = [];
  const navigator = {userAgent: desktop ? 'Chrome' : 'Web0S Chrome', sendBeacon: (_, body) => { stops.push(JSON.parse(body)); return true; }};
  if (setup) setup({window, document, video, navigator, network, play});
  vm.runInNewContext(source, {window, document, AbortController, navigator,
    requestAnimationFrame: fn => { const t = {fn, ms: 16}; timers.add(t); return t; },
    cancelAnimationFrame: t => timers.delete(t),
    crypto: require('node:crypto').webcrypto, performance: {now: () => now},
    Date: class extends Date { static now() { return now; } },
    async fetch(url, options) {
      downloads.push({url, ...options});
      if (network.fetch) return network.fetch(url, options);
      return {ok: true, arrayBuffer: network.load};
    },
    setInterval(fn, ms) { if (ms < 1000) { keepers.push(fn); return fn; } tickFn = fn; return 1; },
    clearInterval(t) { if (typeof t === 'function') keepers.splice(keepers.indexOf(t), 1); else tickFn = null; },
    setTimeout(fn, ms) { const timer = {fn, ms}; timers.add(timer); return timer; },
    clearTimeout: timer => timers.delete(timer),
  });
  const player = window.createSpectrePlayer({icon: () => '', restore(s, payload) { restored.push({advancing: !!s.advancing, payload}); }, toast() {},
    async api(url, {body, method = 'GET', ...options} = {}) {
      const action = url.split('?')[0].split('/').pop();
      requests.push({action, method, body, ...options});
      if (action === 'keys.json' && !replies[action]) return {ok: false, data: {}};
      const data = await replies[action]();
      return data.ok === false ? data : {ok: true, data};
    },
  });
  const open = () => player.open({id: 7, title: 'Series', media_type: 'tv'}, {}, {});
  const pending = ms => [...timers].filter(t => t.ms === ms);
  function fire(ms) {
    const found = pending(ms);
    assert.equal(found.length, 1, 'expected one timer at ' + ms);
    timers.delete(found[0]);
    return found[0].fn();
  }
  function buffer(...ranges) {
    video.buffered = {length: ranges.length, start: i => ranges[i][0], end: i => ranges[i][1]};
  }
  function at(t) { video.currentTime = t; video.timeupdate(); }
  const key = keyCode => player.onKey({...(typeof keyCode === 'string' ? {key: keyCode} : {keyCode}), preventDefault() {}});
  async function start() { await open(); video.loadedmetadata(); video.playing(); }
  return {open, start, play, replies, requests, pending, fire, buffer, at, key, video, element, adapters, timers, stops, restored, recover: () => video.error(),
    downloads, scripts, window, Hls, network, tick, keepers, sources, runTick: () => tickFn && tickFn(), document, player, nodes};
}

test('startup polls serially at 200 ms, then sends only 3 s heartbeats', async () => {
  const f = fixture();
  f.replies.open = () => ({phase: 'probing', sid: 's'});
  const ready = f.replies.status;
  let finish;
  f.replies.status = () => new Promise(resolve => { finish = resolve; });
  await f.open();
  const pending = f.fire(200);
  assert.equal(f.pending(200).length, 0);
  finish({phase: 'buffering'});
  await pending;
  f.replies.status = ready;
  await f.fire(200);
  assert.equal(f.pending(200).length, 0);
  await f.fire(3000);
  assert.deepEqual(f.requests.map(r => r.method + ' ' + r.action),
    ['POST open', 'GET status', 'GET status', 'POST beat']);
  f.key(461);
  assert.equal(f.pending(3000).length, 0);
});

test('all four seek keys use local ranges and release the target even without seeked', async () => {
  const f = fixture({t0: 100});
  await f.start();
  f.buffer([0, 11], [19, 20.1], [50, 52]);
  f.at(10);
  for (const [key, dest] of [[39, 20], [417, 50], [412, 20], [37, 10]]) {
    f.key(key);
    f.fire(600);
    assert.equal(f.video.currentTime, dest);
    assert(f.element('p-bubble').hidden);
    f.at(dest + .25);
    await f.fire(3000);
    assert.equal(f.requests.at(-1).body.pos, 100 + dest + .25);
    f.at(dest);
  }
  assert(!f.requests.some(r => r.action === 'select'));
});

test('the actual buffer beats a stale extent estimate and forward never jumps back', async () => {
  const f = fixture({t0: 580, segments: {intro: {start: 590, end: 603}}});
  await f.start();
  f.buffer([0, 25]);
  f.at(12);
  f.key(13);
  assert.equal(f.video.currentTime, 23);
  f.video.seeked();
  f.key(39);
  assert.equal(f.pending(600).length, 0);
  assert.equal(f.video.currentTime, 23);
  f.key(37);
  f.fire(600);
  assert.equal(f.video.currentTime, 13);
  assert.equal(f.requests.length, 1);
});

test('a rejected native jump falls back to one selection at the absolute time', async () => {
  const f = fixture({t0: 90});
  await f.start();
  f.buffer([0, 30]);
  Object.defineProperty(f.video, 'currentTime', {
    get: () => 10, set() { throw new Error('range evicted'); },
  });
  f.key(39);
  await f.fire(600);
  assert.equal(f.requests.length, 2);
  assert.equal(f.requests[1].action, 'select');
  assert.equal(f.requests[1].body.pos, 110);
  assert(f.element('p-bubble').hidden);
  assert.equal(f.pending(200).length, 1);
});

test('late media events keep the selected clock steady until the native seek settles', async () => {
  const f = fixture({t0: 120});
  await f.start();
  f.buffer([0, 50]);
  f.key(417);
  f.video.seeking = true;
  f.fire(600);
  f.at(.25); // Previous frame.
  f.video.seeked();
  assert.equal(f.element('p-pos').textContent, '02:30');
  await f.fire(3000);
  assert(!('pos' in f.requests.at(-1).body));
  f.video.seeking = false;
  f.at(30.5);
  await f.fire(3000);
  assert.equal(f.requests.at(-1).body.pos, 150.5);
});

test('scrub commit in a hole supersedes a slow beat and selects one new window', async () => {
  const f = fixture({t0: 100});
  await f.start();
  f.buffer([0, 20], [22, 40]);
  f.at(10);
  let finish;
  f.replies.beat = () => new Promise(resolve => { finish = resolve; });
  const oldBeat = f.fire(3000);
  f.key(39);
  f.key(39);
  f.key(37);
  await f.key(13); // Exactly on the exclusive end of the first range.
  assert(f.element('p-bubble').hidden);
  assert.equal(f.pending(600).length, 0);
  const {method, action, body} = f.requests.at(-1);
  assert.deepEqual([method, action, body.pos, body.lane, body.audio], ['POST', 'select', 120, 'B', 2]);
  f.play.t0 = f.play.start = 121;
  await f.fire(200);
  finish({error: 'stale beat'});
  await oldBeat;
  f.video.currentTime = 0;
  f.video.loadedmetadata();
  f.video.playing();
  assert.equal(f.element('p-pos').textContent, '02:01');
  assert.equal(f.pending(3000).length, 1);
  assert.equal(f.requests.filter(r => r.action === 'select').length, 1);
});

test('OK and click suppress the skipped marker at the boundary, rewinding rearms it', async () => {
  const f = fixture({segments: {recap: {start: 0, end: 15}, intro: {start: 15, end: 30}}});
  await f.start();
  const pill = f.element('p-skip');
  f.buffer([0, 31]);
  f.key(13);
  assert(pill.hidden);
  assert.equal(f.video.currentTime, 15);
  f.video.seeked();
  f.at(15);
  assert(pill.hidden);
  f.at(15.2);
  assert(!pill.hidden);
  pill.onclick();
  assert(pill.hidden);
  assert.equal(f.video.currentTime, 30);
  f.video.currentTime = 29;
  f.video.seeked();
  assert(pill.hidden);
  f.at(30);
  f.key(37);
  f.key(13);
  f.video.seeked();
  assert(!pill.hidden);
  assert.equal(f.requests.length, 1);
});

test('a scrub takes precedence over the skip pill, and Back cancels the pending jump', async () => {
  const f = fixture({segments: {intro: {start: 0, end: 90}}});
  await f.start();
  f.buffer([0, 21]);
  f.key(39);
  assert(f.element('p-skip').hidden);
  f.key(461);
  assert(f.player.active);
  assert.equal(f.pending(600).length, 0);
  assert(!f.element('p-skip').hidden);
  f.key(39);
  f.key(13);
  assert.equal(f.video.currentTime, 10);
  assert.equal(f.requests.length, 1);
});

test('unbuffered skip on complete HLS posts once and never seeks the discarded source', async () => {
  const f = fixture({progressive: false, segments: {intro: {start: 0, end: 90}}});
  await f.start();
  f.buffer([0, 15], [100, 115]);
  f.element('p-skip').onclick();
  f.element('p-skip').onclick();
  assert(f.element('p-skip').hidden);
  assert.equal(f.video.currentTime, 0);
  assert.equal(f.requests.length, 2);
  assert.equal(f.requests[1].action, 'select');
  assert.equal(f.requests[1].body.skip_intro, true);
  assert.equal(f.requests[1].body.pos, 90);
});

test('v56 HEVC and E-AC-3 caps require native Apple HLS on both open and select', async () => {
  for (const [ua, native, hevc, eac3, apple] of [
    ['Web0S Chrome/132 Safari/537.36', true, true, true, false],
    ['Macintosh Chrome/132 Safari/537.36', true, true, true, false],
    ['iPhone CriOS/132 Safari/605.1', true, true, true, false],
    ['Macintosh Version/18 Safari/605.1', false, true, true, false],
    ['iPhone Safari/605.1', true, true, false, true],
    ['iPad Safari/605.1', true, false, true, true],
    ['Macintosh Safari/605.1', true, true, true, true],
    ['AppleWebKit SpectreTVMac/1.0', true, true, true, true],
  ]) {
    const f = fixture({desktop: true, setup({navigator, video, window}) {
      navigator.userAgent = ua;
      video.canPlayType = mime => (mime.includes('mpegurl') ? native :
        mime.includes('hvc1') ? hevc : mime.includes('ec-3') && eac3) ? 'probably' : '';
      if (ua.includes('iPhone')) delete window.MediaSource;
    }});
    await f.start();
    f.key(39);
    await f.fire(600);
    assert.equal(f.requests.at(-1).action, 'select');
    for (const {body} of [f.requests[0], f.requests.at(-1)]) {
      assert.equal(body.caps.webos, ua.includes('Web0S'));
      assert.equal(body.caps.hevc_fmp4, apple ? hevc : undefined, ua);
      assert.equal(body.caps.eac3, apple ? eac3 : undefined, ua);
    }
    f.player.close();
  }
});

test('v56 codec failures after first playback immediately request C at the current position', async () => {
  for (const code of [3, 4]) {
    const f = fixture({desktop: true, setup({navigator, play}) {
      navigator.userAgent = 'Macintosh Safari/605.1';
      play.container = 'fmp4';
      play.t0 = 8;
      play.start = 9.5;
    }});
    await f.start();
    assert.equal(f.video.currentTime, 1.5);
    assert.match(f.video.src, /#t=1\.500$/);
    f.at(12);
    f.video.error.code = code;
    f.video.error();
    await flush();
    const {action, body} = f.requests.at(-1);
    assert.deepEqual([action, body.lane, body.pos, body.recover], ['select', 'C', 20, true]);
    assert.equal(f.requests.filter(r => r.action === 'select').length, 1);
  }
});

test('v56 repeated seeks abort pending selections and only the latest generation attaches', async () => {
  for (const paused of [true, false]) {
    const f = fixture({desktop: true, setup({navigator, play}) {
      navigator.userAgent = 'iPhone Safari';
      play.random_seek = true;
    }});
    await f.start();
    if (paused) f.video.pause();
    const finish = [];
    f.replies.select = () => new Promise(resolve => finish.push(resolve));
    f.key('2');
    f.key('4');
    f.key('ArrowRight');
    const requests = f.requests.filter(r => r.action === 'select');
    assert.deepEqual(requests.map(r => [r.body.gen, r.body.pos, r.signal.aborted]),
      [[1, 360, true], [2, 720, true], [3, 730, false]]);
    finish[2]({phase: 'buffering'});
    await flush();
    assert.equal(f.pending(200).length, 1);
    f.key('6');
    assert.equal(f.pending(200).length, 0);
    assert.equal(f.requests.at(-1).body.pos, 1080);
    assert.equal(f.requests.at(-1).body.gen, 4);
    finish[3]({phase: 'ready', play: {...f.play, start: 1080, t0: 1080, url: '/latest.m3u8'}});
    await flush();
    finish[1]({phase: 'ready', play: {...f.play, url: '/stale.m3u8'}});
    finish[0]({ok: false, status: 410, data: {error: 'stale'}});
    await flush();
    assert.equal(f.video.src, '/latest.m3u8');
    assert.equal(f.element('p-error').hidden, true);
    assert.equal(f.video.paused, paused);
    assert.equal(f.pending(3000).length, 1);
  }
});

test('only desktop MSE prefetches full HLS fragments', async () => {
  for (const desktop of [true, false]) {
    const f = fixture({desktop, t0: 40});
    f.play.start = 45;
    await f.start();
    if (desktop) {
      assert.equal(f.adapters[0].startPosition, 5);
      assert.equal(f.adapters[0].startFragPrefetch, true);
      assert.equal(f.adapters[0].lowLatencyMode, false);
    } else {
      assert.equal(f.adapters.length, 0);
      assert.equal(f.video.src, '/movie.m3u8#t=5.000');
    }
  }
});

test('slow probes preserve a good link until it expires, then supply the newer rate', async () => {
  const f = fixture();
  await f.fire(5500); // 10 Mbps
  f.network.load = async () => { f.tick(5000); return {byteLength: 1250000}; };
  for (let i = 0; i < 4; i++) {
    await f.fire(i ? 5000 : 30000);
    await f.open();
    assert.equal(f.requests.at(-1).body.caps.mbps, 10);
    f.key(461);
  }
  f.tick(30 * 60000 - 20000);
  await f.open();
  assert.equal(f.requests.at(-1).body.caps.mbps, 2);
});

// A direct film on the disk, saved at 600 s, whose nearest indexed picture is at 598.5.
const direct = {setup: ({play}) => Object.assign(play, {mode: 'A', url: '/m/s/v1/file.mkv', start: 598.5, t0: 0, progressive: false})};
const series = {id: 7, title: 'Series', media_type: 'tv'};

test('a title waiting on its page is started silently, held, and OK only releases it', async () => {
  const f = fixture(direct);
  f.player.hold(series);
  await flush();
  assert.deepEqual([f.requests[0].action, f.requests[0].body.hold], ['open', true]);
  assert.deepEqual(f.sources, ['/m/s/v1/file.mkv#t=598.500']);
  assert.deepEqual([f.video.muted, f.video.paused, f.player.active], [true, false, false]);
  f.player.hold(series);
  assert.equal(f.requests.length, 1, 'the same title is not started twice');
  // The buffer fills: nothing moves yet. Then the first image does, and is held.
  Object.assign(f.video, {readyState: 2, currentTime: 598.5});
  f.keepers[0]();
  assert.equal(f.video.paused, false);
  f.video.currentTime = 598.7;
  f.keepers[0]();
  assert.equal(f.video.paused, true);
  await f.open();
  assert.equal(f.requests[1].body.client, f.requests[0].body.client, 'the server turns the held session into the viewing');
  assert.equal(f.requests[1].body.hold, undefined);
  assert.deepEqual(f.sources, ['/m/s/v1/file.mkv#t=598.500'], 'its source is left alone');
  assert.deepEqual([f.video.muted, f.video.paused, f.keepers.length, f.stops.length], [false, false, 0, 0]);
  f.video.playing();
  f.at(599);
  f.player.close(false);
  assert.equal(f.stops.at(-1).pos, 599);
});

test('OK before the first image takes over the start already under way', async () => {
  const f = fixture(direct);
  f.player.hold(series);
  await flush();
  await f.open();
  assert.equal(f.sources.length, 1);
  assert.deepEqual([f.video.muted, f.video.paused], [false, false]);
  Object.assign(f.video, {readyState: 1, currentTime: 598.5});
  f.video.loadedmetadata();
  f.video.playing();
  assert.equal(f.video.currentTime, 598.5);
  // Or before the server answered at all: an ordinary start.
  const early = fixture(direct);
  early.player.hold(series);
  await early.open();
  assert.deepEqual([early.sources, early.stops, early.video.muted], [['/m/s/v1/file.mkv#t=598.500'], [], false]);
});

// A set that has its own mind about a jump: it goes on from the place it lands on, whatever was asked for.
async function ownMind(change, late = false) {
  const asked = [];
  let clock = 0;
  const f = fixture({setup: ({play, video, network}) => {
    Object.assign(play, {mode: 'A', url: '/m/s/v1/file.mkv', start: 870.069, t0: 0, progressive: false,
      subs: [{i: 4, label: 'English'}], sub_sel: 4, sub_url: '/sub/'}, change);
    network.fetch = async () => ({ok: true, text: async () => 'WEBVTT\n\n'});
    Object.defineProperty(video, 'currentTime', {get: () => video.seeking ? asked.at(-1) ?? play.start - play.t0 : clock,
      set(t) { asked.push(t); video.seeking = true; }});
  }});
  await f.open();
  if (!late) {
    f.video.seeking = true;       // "#t=" has begun its jump.
    f.video.loadedmetadata();
  }
  return {...f, asked,
    land(t) { clock = t; f.video.seeking = false; f.video.seeked(); },
    falls(t) { clock = t; },      // Not an event yet.
    runs(t) { clock = t; f.video.timeupdate(); },
    beat: async () => { await f.fire(3000); return f.requests.at(-1).body.pos; }};
}

test('a set that drops the jump to the start place is asked for it once more, and no beat says another one', async () => {
  const f = await ownMind();
  f.land(.2);
  assert.deepEqual([f.asked, f.element('p-pos').textContent], [[], '14:30'], 'nothing plays yet');
  f.video.playing();
  assert.deepEqual([f.asked, f.element('p-pos').textContent], [[870.069], '14:30']);
  assert.equal(await f.beat(), undefined);
  f.land(870.069);
  f.video.playing();
  f.runs(873);
  assert.equal(await f.beat(), 873);
  assert.equal(f.asked.length, 1);
  // Later the person goes back to the beginning, and stays there.
  f.key(37);
  f.fire(600);
  f.land(2);
  f.video.playing();
  assert.equal(f.asked.length, 2);
  assert.equal(await f.beat(), 2);
  // Leaving in the middle keeps the place too.
  const left = await ownMind();
  left.land(.2);
  left.video.playing();
  left.player.close(false);
  assert.equal(left.stops.at(-1).pos, 870.069);
});

test('a jump to the start place that is dropped twice is left at that, and the subtitles follow', async () => {
  for (const silent of [false, true]) {
    const f = await ownMind();
    f.land(.2);
    if (silent) Object.defineProperty(f.video, 'currentTime', {get: () => 1.4, set(t) { f.asked.push(t); }});    // Not even an event.
    f.video.playing();
    if (!silent) {
      f.land(1.4);
      f.video.playing();
    }
    f.tick(1000);
    f.runTick();
    await flush();
    assert.deepEqual(f.asked, [870.069]);
    assert.equal(await f.beat(), 1.4);
    assert.equal(f.downloads.at(-1).url, '/sub/4.vtt?after=-1&pos=1');
  }
});

test('a clock that repeats the start place for a moment does not hide a dropped jump', async () => {
  const f = await ownMind();
  f.land(870.069);
  f.video.playing();
  f.runs(870.3);
  assert.deepEqual([f.asked, await f.beat()], [[], 870.3]);
  f.falls(.3);
  assert.equal(await f.beat(), 870.069, 'before the page has noticed');
  f.video.timeupdate();
  assert.deepEqual([f.asked, f.element('p-pos').textContent, f.element('p-busy').hidden], [[870.069], '14:30', false]);
  assert.equal(await f.beat(), undefined);
  // The second time it is left at that, and the subtitles follow.
  f.land(870.069);
  f.video.playing();
  f.runs(.3);
  f.runs(3);
  f.tick(1000);
  f.runTick();
  await flush();
  assert.deepEqual([f.asked, await f.beat()], [[870.069], 3]);
  assert.equal(f.downloads.at(-1).url, '/sub/4.vtt?after=-1&pos=3');
  // Once the film has gone on from there, the clock is believed.
  const good = await ownMind();
  good.land(870.069);
  good.video.playing();
  good.runs(871.2);
  good.runs(60);
  assert.deepEqual([good.asked, await good.beat()], [[], 60]);
  // A film held ahead has already moved a little when OK comes.
  const held = fixture(direct);
  held.player.hold(series);
  await flush();
  Object.assign(held.video, {readyState: 2, currentTime: 598.7});
  held.keepers[0]();
  await held.open();
  held.video.playing();
  held.at(.3);
  assert.equal(held.video.currentTime, 598.5);
});

test('a set that plays before its jump is over is not hurried', async () => {
  for (const [lands, asked] of [[870.069, []], [868, []], [.4, [870.069]]]) {
    const f = await ownMind();
    f.video.playing();
    f.video.timeupdate();
    assert.deepEqual(f.asked, []);
    f.land(lands);
    assert.deepEqual(f.asked, asked);
  }
});

test('the start place is asked for again unless the clock starts near it, and not once the person went elsewhere', async () => {
  for (const mode of ['B', 'C']) {
    // A film that is converted while it arrives starts at t0, a finished one at its beginning.
    for (const [t0, asked, pos] of [[866, 0, 866], [0, 1, undefined]]) {
      const f = await ownMind({mode, t0});
      const before = f.asked.length;
      f.land(0);
      f.video.playing();
      f.video.timeupdate();
      assert.equal(f.asked.length, before + asked, mode + t0);
      assert.equal(await f.beat(), pos, mode + t0);
    }
  }
  const f = await ownMind();
  f.land(870.069);
  f.element('p-scrub').getBoundingClientRect = () => ({left: 0, width: 1800});
  f.element('p-scrub').onclick({clientX: 300});
  f.land(300);
  f.video.playing();
  f.video.timeupdate();
  assert.deepEqual(f.asked, [300]);
  assert.equal(await f.beat(), 300);
});

test('the start place is not given up before the jump to it can begin', async () => {
  // It says that it plays before it knows the film.
  let f = await ownMind();
  f.video.readyState = 0;
  f.video.seeking = false;
  f.video.playing();
  assert.deepEqual([f.asked, await f.beat()], [[], undefined]);
  f.video.readyState = 4;
  f.runs(.2);
  assert.deepEqual([f.asked, await f.beat()], [[870.069], undefined]);
  // The jump begins a moment after it was asked for, or is refused.
  for (const refused of [false, true]) {
    f = await ownMind();
    f.land(.2);
    Object.defineProperty(f.video, 'currentTime', {get: () => .2, set(t) { f.asked.push(t); if (refused) throw new Error('InvalidStateError'); }});
    f.video.playing();
    f.video.timeupdate();
    assert.deepEqual([f.asked, f.element('p-prep').hidden, f.element('p-busy').hidden], [[870.069], true, false]);
    f.player.close(false);
    assert.equal(f.stops.at(-1).pos, 870.069);
  }
  // It is still looked for on the screen when the film had already begun at the right place.
  f = await ownMind();
  f.land(870.069);
  f.video.playing();
  f.runs(870.3);
  Object.defineProperty(f.video, 'currentTime', {get: () => .3, set(t) { f.asked.push(t); }});
  f.video.timeupdate();
  assert.deepEqual([f.asked, f.element('p-busy').hidden], [[870.069], false]);
});

test('a film that plays before its data was announced keeps the second jump in reserve', async () => {
  const f = await ownMind({}, true);
  f.land(.2);
  f.video.readyState = 2;
  f.video.playing();
  f.video.loadedmetadata();
  assert.deepEqual(f.asked, [870.069]);
  f.land(.2);
  f.video.timeupdate();
  assert.deepEqual(f.asked, [870.069, 870.069]);
});

test('a paused film that lands near its place is there, wherever it is moved from then on', async () => {
  for (const [lands, again] of [[298, []], [.2, [300]]]) {
    const f = await ownMind({mode: 'B', url: '/movie.m3u8'});
    f.land(870.069);
    f.video.playing();
    f.runs(872);
    f.video.pause();
    f.replies.select = () => ({phase: 'ready', play: {...f.play, start: 300}});
    f.element('p-scrub').getBoundingClientRect = () => ({left: 0, width: 1800});
    f.element('p-scrub').onclick({clientX: 300});
    await flush();
    f.video.loadedmetadata();
    assert.deepEqual([f.requests.at(-1).action, f.video.paused, f.asked.splice(0)], ['select', true, [300]]);
    f.land(lands);
    f.falls(60);      // The controls of a phone do not ask here.
    f.video.playing();
    f.video.timeupdate();
    assert.deepEqual(f.asked, again);
  }
});

test('a second jump to the start place that never ends is not waited for', async () => {
  const f = await ownMind();
  f.replies.select = () => ({phase: 'buffering'});
  f.land(.2);
  f.video.playing();
  f.tick(19000);
  f.runTick();
  assert.equal(f.requests.some(r => r.action === 'select'), false);
  f.tick(2000);
  f.runTick();
  await flush();
  assert.deepEqual(f.requests.filter(r => r.action === 'select').map(r => r.body.pos), [870.069]);
  // Not while it is paused, and not when it has arrived.
  for (const arrived of [false, true]) {
    const paused = await ownMind();
    paused.land(.2);
    paused.video.playing();
    if (arrived) {
      paused.land(870.069);
      paused.runs(870.2);
      paused.tick(21000);
      paused.video.seeking = true;
    } else {
      paused.video.pause();
      paused.tick(21000);
    }
    paused.runTick();
    assert.equal(paused.requests.some(r => r.action === 'select'), false);
  }
});

test('the controls of a phone may go back right after the start, a television has none', async () => {
  for (const desktop of [true, false]) {
    const f = fixture({desktop, setup: ({play}) => Object.assign(play, {mode: 'A', start: 870, t0: 0, progressive: false})});
    await f.start();
    f.at(870.4);
    f.video.onseeking();
    f.at(60);
    assert.equal(f.video.currentTime, desktop ? 60 : 870);
  }
});

test('leaving before the server answers unloads a held film and gives the sound back', async () => {
  const f = fixture(direct);
  f.player.hold(series);
  await flush();
  const opening = f.open();
  f.player.close(false);
  await opening;
  assert.deepEqual([f.sources.at(-1), f.video.muted, f.video.paused, f.keepers.length], [null, false, true, 0]);
  assert.equal(f.stops.at(-1).sid, 's');
});

test('a held title gives way to another one, a hidden page, time and a refusal', async () => {
  const held = async () => { const f = fixture(direct); f.player.hold(series); await flush(); return f; };
  const gone = f => assert.deepEqual([f.sources.at(-1), f.video.muted, f.keepers.length, f.stops.at(-1).sid], [null, false, 0, 's']);
  let f = await held();
  f.player.hold({...series, id: 8});
  gone({...f, keepers: []});
  f = await held();
  f.document.hidden = true;
  f.document.visibilitychange();
  gone(f);
  f = await held();
  f.tick(20001);
  f.keepers[0]();
  gone(f);
  f = await held();
  f.player.release();
  gone(f);
  // A film the TV cannot play as it is, or nothing on the disk: nothing is loaded.
  for (const reply of [() => ({sid: 's', phase: 'ready', play: {mode: 'C', url: '/x.m3u8', start: 0, t0: 0, audio: []}}), () => ({ok: false, status: 409, data: {}})]) {
    f = fixture(direct);
    f.replies.open = reply;
    f.player.hold(series);
    await flush();
    assert.deepEqual([f.sources, f.keepers.length], [[], 0]);
  }
  // Only the television needs it.
  f = fixture({...direct, desktop: true});
  f.player.hold(series);
  assert.equal(f.requests.length, 0);
});

test('a held title says it is still there, and leaves after three minutes', async () => {
  const f = fixture(direct);
  f.player.hold(series);
  await flush();
  Object.assign(f.video, {readyState: 4, currentTime: 598.7});
  f.keepers[0]();
  f.tick(21000);
  f.keepers[0]();
  assert.deepEqual([f.requests.at(-1).action, f.requests.at(-1).body.paused], ['beat', true]);
  f.tick(160000);
  f.keepers[0]();
  assert.equal(f.keepers.length, 0);
  assert.equal(f.stops.length, 1);
});

test('jumps in a direct film land on an indexed picture and never go the wrong way', async () => {
  const f = fixture(direct);
  f.replies['keys.json'] = () => [590, 592, 594, 596, 598.5, 604, 606, 616, 640, 700];
  await f.open();
  f.video.readyState = 4;
  f.video.loadedmetadata();
  f.video.playing();
  await flush();
  const jump = (from, keyCode) => {
    f.at(from);
    f.key(keyCode);
    f.fire(600);
    return f.video.currentTime;
  };
  assert.equal(jump(598.7, 39), 606);         // Ten seconds on, 608.7: the picture just before.
  assert.equal(jump(606.2, 39), 616);
  assert.equal(jump(616.5, 39), 626.5);       // The next one is far: keep the exact place.
  assert.equal(jump(606.4, 37), 596);
  assert.equal(jump(612, 37), 598.5);
  assert.equal(jump(595, 37), 585);           // Before the first one listed.
});

test('one outstanding link probe, cancelled on playback even if it ends after Back', async () => {
  const f = fixture();
  let finish;
  f.network.load = () => new Promise(resolve => { finish = resolve; });
  const late = f.fire(5500);
  await f.fire(30000);
  assert.equal(f.downloads.length, 1);
  await f.open();
  assert(f.downloads[0].signal.aborted);
  f.key(461);
  f.tick(200);
  finish({byteLength: 1000000});
  await late;
  await f.open();
  assert.equal(f.requests.at(-1).body.caps.mbps, undefined);
});

test('a hidden or timed-out probe cannot poison the next measurement', async () => {
  for (const reason of ['hidden', 'timeout']) {
    const f = fixture();
    const normal = f.network.load;
    let finish;
    f.network.load = () => new Promise(resolve => { finish = resolve; });
    const slow = f.fire(5500);
    await new Promise(resolve => setImmediate(resolve)); // Let fetch start reading the body.
    if (reason === 'hidden') {
      f.document.hidden = true;
      f.document.visibilitychange();
      f.document.hidden = false;
    } else f.fire(15000);
    assert(f.downloads[0].signal.aborted);
    f.network.load = normal;
    await f.fire(30000);
    finish({byteLength: 8000000});
    await slow;
    await f.open();
    assert.equal(f.requests.at(-1).body.caps.mbps, 10);
  }
});

test('completed direct files seek natively without reloading and paused remux seeks stay paused', async () => {
  // M6: Mode A completed file seeks natively even beyond the currently buffered TimeRange.
  const direct = fixture({progressive: false});
  direct.play.mode = 'A';
  direct.play.url = '/movie.mp4';
  direct.play.variant = 1;
  await direct.start();
  direct.buffer([0, 15]);
  direct.at(10);
  direct.video.paused = true;
  direct.key(39);
  direct.fire(600);
  assert.equal(direct.video.currentTime, 20);
  assert.equal(direct.video.paused, true);
  assert.equal(direct.requests.filter(r => r.action === 'select').length, 0);

  // M5 + M6: Beat sends variant, and a paused remux seek preserves paused state, keeps #p-busy until loadeddata/seeked, and never leaves #p-toast visible.
  const remux = fixture({progressive: true});
  remux.play.variant = 2;
  await remux.start();
  remux.at(12);
  await remux.fire(3000);
  assert.equal(remux.requests.at(-1).body.variant, 2);
  remux.video.paused = true;
  remux.video.readyState = 0;
  remux.replies.select = () => ({phase: 'ready', play: {...remux.play, start: 90, t0: 90, variant: 3}});
  remux.key(39);
  await remux.fire(600);
  assert.equal(remux.video.paused, true);
  assert.equal(remux.element('p-toast').hidden, true, 'paused remux seek must never leave loading toast visible');
  assert.equal(remux.element('p-busy').hidden, false, 'paused remux seek keeps #p-busy until seek frame loads');
  remux.video.loadedmetadata();
  assert.equal(remux.element('p-busy').hidden, false, 'loadedmetadata alone does not hide #p-busy before frame decode');
  remux.video.loadeddata();
  assert.equal(remux.element('p-busy').hidden, true, 'loadeddata clears #p-busy on paused remux seek');

  // Second paused seek clears on seeked, and readyState >= 2 clears immediately on attach.
  remux.replies.select = () => ({phase: 'ready', play: {...remux.play, start: 120, t0: 120, variant: 4}});
  remux.key(39);
  await remux.fire(600);
  assert.equal(remux.element('p-busy').hidden, false);
  remux.video.loadedmetadata();
  remux.video.seeked();
  assert.equal(remux.element('p-busy').hidden, true);
  assert.equal(remux.element('p-toast').hidden, true);

  remux.video.readyState = 2;
  remux.replies.select = () => ({phase: 'ready', play: {...remux.play, start: 150, t0: 150, variant: 5}});
  remux.key(39);
  await remux.fire(600);
  assert.equal(remux.element('p-busy').hidden, true, 'readyState >= 2 clears #p-busy immediately on paused attach');
  assert.equal(remux.element('p-toast').hidden, true);
});

test('progressive Lane C local_window enables native seek without /select and resets on attach', async () => {
  const f = fixture({t0: 100, progressive: true});
  f.play.mode = 'C';
  await f.start();
  f.at(20);
  // Beat reports FFmpeg has segments covering local [0, 90] relative to t0=100.
  f.replies.beat = () => ({sid: 's', phase: 'ready', extent_t: 600, local_window: [0, 90]});
  await f.fire(3000);
  // +30 s jump -> local 50 (inside [0.5, 89.5]) seeks natively without POST /select!
  f.key(417);
  f.fire(600);
  assert.equal(f.video.currentTime, 50);
  assert.equal(f.requests.filter(r => r.action === 'select').length, 0);

  // Jump outside local_window (local 110 > 89.5) triggers /select and attach resets localWindow.
  f.at(85);
  f.replies.select = () => ({phase: 'ready', play: {...f.play, start: 215, t0: 215}});
  f.key(417);
  await f.fire(600);
  assert.equal(f.requests.filter(r => r.action === 'select').length, 1);
  f.video.loadedmetadata();
  f.video.playing();
  // Without a new local_window beat, +10 s triggers /select instead of reusing stale window.
  f.at(10);
  f.key(39);
  await f.fire(600);
  assert.equal(f.requests.filter(r => r.action === 'select').length, 2);
});

test('retry budget resets on lane switch and after 30 s of continuous playback', async () => {
  // 1. After 5 Lane B retries, 6th error degrades to Lane C, whose attach resets retries to 0.
  const f = fixture({progressive: true});
  f.play.mode = 'B';
  f.replies.select = () => ({phase: 'ready', play: {...f.play}});
  await f.start();
  for (let i = 0; i < 5; i++) {
    f.video.error();
    await new Promise(r => setImmediate(r));
    assert.equal(f.requests.at(-1).body.lane, 'B');
  }
  // 6th error exhausts Lane B retries and switches to Lane C.
  f.replies.select = () => ({phase: 'ready', play: {...f.play, mode: 'C'}});
  f.video.error();
  await new Promise(r => setImmediate(r));
  assert.equal(f.requests.at(-1).body.lane, 'C');
  // Lane C gets a fresh retry budget (does NOT fail immediately on its 1st error).
  f.video.error();
  await new Promise(r => setImmediate(r));
  assert.equal(f.element('p-error').hidden, true);
  assert.equal(f.requests.at(-1).body.lane, 'C');

  // 2. After 30 s of continuous playback, tick() resets retries so 5 new retries are available.
  const g = fixture({progressive: true});
  g.play.mode = 'B';
  g.replies.select = () => ({phase: 'ready', play: {...g.play}});
  await g.start();
  for (let i = 0; i < 4; i++) {
    g.video.error();
    await new Promise(r => setImmediate(r));
    assert.equal(g.requests.at(-1).body.lane, 'B');
  }
  g.video.loadedmetadata();
  g.video.playing();
  g.tick(31000);
  g.runTick();
  // With retries reset to 0, 5 more errors stay on Lane B without degrading to C.
  for (let i = 0; i < 5; i++) {
    g.video.error();
    await new Promise(r => setImmediate(r));
    assert.equal(g.requests.at(-1).body.lane, 'B');
  }
});

test('desktop open() preloads hls.js in parallel with /open while webOS skips preload', async () => {
  let finishOpen;
  const desk = fixture({desktop: true, withHls: false});
  desk.replies.open = () => new Promise(resolve => { finishOpen = resolve; });
  const opening = desk.open();
  // Script tag must already be injected before POST /open even finishes!
  assert.equal(desk.scripts.length, 1);
  assert.match(desk.scripts[0].src, /^\/tv\/vendor\/hls\.light\.min\.js\?v=/);
  desk.window.Hls = desk.Hls;
  desk.scripts[0].onload();
  finishOpen({sid: 's', phase: 'ready', extent_t: 600, play: {...desk.play}});
  await opening;
  assert.equal(desk.adapters.length, 1);
  assert.equal(desk.scripts.length, 1, 'attach reuses preloaded hls.js without a second script tag');

  const tv = fixture({desktop: false, withHls: false});
  await tv.open();
  assert.equal(tv.scripts.length, 0, 'webOS must never preload hls.js');
});

test('mid-playback waiting debounces #p-busy at 350 ms without toast and dead-swarm stalled >= 10 s shows actionable toast', async () => {
  const f = fixture({progressive: true});
  await f.start();
  f.at(20);

  // Brief waiting resolved before 350 ms never flashes #p-busy or shows any toast.
  f.video.waiting();
  assert.equal(f.element('p-busy').hidden, true);
  assert.equal(f.pending(350).length, 1);
  f.video.canplay();
  assert.equal(f.pending(350).length, 0);
  assert.equal(f.element('p-busy').hidden, true);
  assert.equal(f.element('p-toast').hidden, true);

  // Sustained waiting >= 350 ms shows #p-busy with zero toast; position advance clears it.
  f.video.waiting();
  f.fire(350);
  assert.equal(f.element('p-busy').hidden, false);
  assert.equal(f.element('p-toast').hidden, true);
  f.at(21);
  assert.equal(f.element('p-busy').hidden, true);

  // Playing also clears #p-busy cleanly.
  f.video.waiting();
  f.fire(350);
  assert.equal(f.element('p-busy').hidden, false);
  f.video.playing();
  assert.equal(f.element('p-busy').hidden, true);

  // Mid-playback server seek: buffering pct never triggers toast; stalled >= 10 s shows non-% fallback toast, then clears on recovery.
  f.replies.select = () => ({phase: 'buffering', pct: 42});
  f.replies.status = () => ({phase: 'buffering', pct: 68});
  f.key(39);
  await f.fire(600);
  assert.equal(f.element('p-busy').hidden, false);
  assert.equal(f.element('p-toast').hidden, true);
  await f.fire(200);
  assert.equal(f.element('p-busy').hidden, false);
  assert.equal(f.element('p-toast').hidden, true);

  // Stall starts at t0; after 9 s still silent spinner, at 10.5 s shows actionable fallback toast.
  f.replies.status = () => ({phase: 'stalled'});
  await f.fire(200);
  f.tick(9000);
  await f.fire(200);
  assert.equal(f.element('p-busy').hidden, false);
  assert.equal(f.element('p-toast').hidden, true);
  f.tick(1500);
  await f.fire(200);
  assert.equal(f.element('p-busy').hidden, false);
  assert.equal(f.element('p-toast').hidden, false);
  assert.equal(f.element('p-toast').textContent, 'The stream is slow. Waiting for more video…');
  assert.doesNotMatch(f.element('p-toast').textContent, /%/);

  // Recovery back to buffering hides stalled toast and resets stalledAt; ready + playing hides #p-busy.
  f.replies.status = () => ({phase: 'buffering', pct: 80});
  await f.fire(200);
  assert.equal(f.element('p-toast').hidden, true);
  assert.equal(f.element('p-busy').hidden, false);
  f.replies.status = () => ({phase: 'ready', play: {...f.play, start: 30, t0: 30}});
  await f.fire(200);
  f.video.loadedmetadata();
  f.video.playing();
  assert.equal(f.element('p-busy').hidden, true);
  assert.equal(f.element('p-toast').hidden, true);
});

test('server-side seek watchdog prevents infinite #p-busy spinner with 25s toast, 45s fail, and transient /status retries', async () => {
  // 1. Endless buffering (even without phase=stalled): silent before 25s, toast at 25s, clean fail at 45s.
  const f = fixture({progressive: true});
  await f.start();
  f.at(20);
  f.replies.select = () => ({phase: 'buffering', pct: 50});
  f.replies.status = () => ({phase: 'buffering', pct: 50});
  f.key(39);
  await f.fire(600);
  assert.equal(f.element('p-busy').hidden, false);
  assert.equal(f.element('p-toast').hidden, true);
  assert.equal(f.element('p-error').hidden, true);

  // At 24s: still pure spinner, no toast, no error.
  f.tick(24000);
  await f.fire(200);
  assert.equal(f.element('p-busy').hidden, false);
  assert.equal(f.element('p-toast').hidden, true);
  assert.equal(f.element('p-error').hidden, true);

  // At 25.5s: shows non-% slow-stream toast while continuing to poll.
  f.tick(1500);
  await f.fire(200);
  assert.equal(f.element('p-busy').hidden, false);
  assert.equal(f.element('p-toast').hidden, false);
  assert.equal(f.element('p-toast').textContent, 'The stream is slow. Waiting for more video…');
  assert.doesNotMatch(f.element('p-toast').textContent, /%/);
  assert.equal(f.element('p-error').hidden, true);
  assert.equal(f.pending(200).length, 1);

  // At 45.5s: clean fail() clears #p-busy, stops polling, and exposes #p-error.
  f.tick(20000);
  await f.fire(200);
  assert.equal(f.element('p-busy').hidden, true);
  assert.equal(f.element('p-toast').hidden, true);
  assert.equal(f.element('p-error').hidden, false);
  assert.equal(f.element('p-stats').textContent, 'The stream took too long to respond.');
  assert.equal(f.pending(200).length, 0);

});

test('status and beat use a 5s timeout without internal retries, status rides out fifteen seconds of network trouble', async () => {
  const f = fixture();
  await f.start();
  await f.fire(3000);
  f.key(39);
  await f.fire(600);
  const glitch = status => ({ok: false, status, data: {error: 'Service unavailable'}});
  const waits = [], next = () => [...f.timers].find(t => t.ms !== 3500 && String(t.fn).includes('poll(s)'));
  async function poll(status) {
    f.replies.status = () => status === 200 ? {phase: 'buffering'} : glitch(status);
    const timer = next();
    waits.push(timer.ms);
    f.timers.delete(timer);
    await timer.fn();
  }
  for (const status of [undefined, 502, 200]) await poll(status);
  assert.deepEqual(waits, [200, 200, 400]);
  for (const status of [undefined, 503, 504, ...Array(9).fill(502)]) {
    await poll(status);
    assert.equal(f.element('p-error').hidden, true);
  }
  assert.deepEqual(waits.slice(3), [200, 200, 400, 600, 800, 1000, 1200, 1400, 1600, 1800, 2000, 2000]);
  await poll(503);
  assert.equal(f.element('p-error').hidden, false);
  assert.equal(f.element('p-stats').textContent, 'Service unavailable');
  assert.equal(next(), undefined);
  const polls = f.requests.filter(r => ['beat', 'status'].includes(r.action));
  assert.equal(polls.length, 17);
  for (const r of polls) assert.deepEqual([r.timeout, r.retry], [5000, false]);
});

test('a pending select shares the 25s warning and 45s hard deadline, aborts on close and ignores late replies', async () => {
  for (const timeout of [true, false]) {
    const f = fixture();
    await f.start();
    let finish;
    f.replies.select = () => new Promise(resolve => { finish = resolve; });
    f.key(39);
    const selection = f.fire(600);
    const request = f.requests.at(-1);
    assert.equal(request.action, 'select');
    assert.equal(request.signal.aborted, false);
    f.tick(25000);
    f.runTick();
    assert.equal(f.element('p-toast').textContent, 'The stream is slow. Waiting for more video…');
    if (timeout) {
      f.tick(20000);
      f.runTick();
    } else f.player.close();
    assert.equal(request.signal.aborted, true);
    finish({play: {...f.play, start: 10, url: '/stale.m3u8'}});
    await selection;
    assert.equal(f.element('p-error').hidden, !timeout);
    assert.equal(f.element('p-busy').hidden, true);
    assert.equal(f.pending(3000).length + f.pending(200).length, 0);
    assert.doesNotMatch(f.video.src, /stale/);
  }
});

test('a timed out select retries once without restarting the deadline', async () => {
  const f = fixture();
  await f.start();
  f.replies.select = () => { f.tick(20000); return {ok: false, data: {error: 'Network unavailable'}}; };
  f.key(417);
  await f.fire(600);
  const attempts = f.requests.filter(r => r.action === 'select');
  assert.deepEqual(attempts.map(r => [r.timeout, r.body.pos]), [[20000, 30], [25000, 30]]);
  assert.equal(f.element('p-error').hidden, false);
});

test('waiting before each first frame leaves recovery to the attach watchdog', async () => {
  const f = fixture();
  await f.open();
  function waitForFirstFrame() {
    const count = f.requests.length;
    f.video.waiting();
    assert.equal(f.pending(7000).length + f.pending(22000).length, 0);
    f.tick(7000);
    f.runTick();
    assert.equal(f.requests.length, count);
  }
  waitForFirstFrame();
  f.video.loadedmetadata();
  f.video.playing();
  f.replies.select = () => ({phase: 'ready', extent_t: 600, play: {...f.play, start: 30, t0: 30}});
  f.key(417);
  await f.fire(600);
  assert.equal(f.requests.at(-1).body.recover, undefined);
  waitForFirstFrame();
  f.tick(13001);
  await f.runTick();
  f.video.loadedmetadata();
  f.video.playing();
  f.at(0.02);
  f.video.waiting();
  assert.equal(f.pending(7000).length, 0);
  f.fire(22000);
  const selections = f.requests.filter(r => r.action === 'select');
  assert.deepEqual(selections.map(r => [r.body.pos, r.body.recover]),
    [[30, undefined], [30, true], [30, true]]);
});

test('recovery after a local rewind keeps the new position across a lane switch', async () => {
  const f = fixture({progressive: false});
  Object.assign(f.play, {mode: 'A', start: 120});
  await f.start();
  f.at(125);
  f.at(60);
  f.video.paused = true;
  f.replies.select = () => ({phase: 'ready', play: {...f.play, mode: 'B', start: 60}});
  f.video.error();
  await flush();
  assert.equal(f.requests.at(-1).body.pos, 60);
  assert.equal(f.video.paused, false);
});

test('Lane B requires a buffered destination even with a local window, waiting only recovers with sufficient extent', async () => {
  const f = fixture();
  Object.assign(f.play, {random_seek: true, local_window: [0, 700]});
  await f.start();
  f.at(585);
  f.video.waiting();
  f.fire(22000);
  assert.equal(f.requests.length, 1);
  f.buffer([580, 600]);
  f.key(39);
  f.fire(600);
  assert.equal(f.video.currentTime, 595);
  f.key(39);
  await f.fire(600);
  assert.equal(f.requests.at(-1).action, 'select');
  assert.equal(f.requests.at(-1).body.pos, 605);
  const g = fixture();
  await g.start();
  g.at(584);
  g.video.waiting();
  g.fire(22000);
  assert.equal(g.requests.at(-1).action, 'select');
  assert.equal(g.requests.at(-1).body.pos, 584);
  assert.equal(g.requests.at(-1).body.recover, true);
});

test('HLS waits for the adapter before play and native Safari skips the preload', async () => {
  const f = fixture({desktop: true});
  let plays = 0;
  f.video.play = () => { plays++; f.video.paused = false; };
  await f.open();
  assert.equal(plays, 0);
  f.Hls.active.parsed();
  assert.equal(plays, 1);
  f.video.canplay();
  assert.equal(plays, 1);
  const safari = fixture({desktop: true, withHls: false, setup({navigator}) { navigator.userAgent = 'iPhone Safari'; }});
  await safari.open();
  assert.equal(safari.scripts.length, 0);
  assert.equal(safari.video.src, '/movie.m3u8');
  assert.equal(safari.video.paused, false);
});

test('stalled subtitle body is aborted after 10s, and a late response cannot overwrite the retry', async () => {
  const f = fixture();
  Object.assign(f.play, {sub_url: '/subs/', sub_sel: 1});
  let finish;
  f.network.fetch = () => ({ok: true, text: () => new Promise(resolve => { finish = resolve; })});
  await f.start();
  await flush();
  f.runTick();
  assert.equal(f.downloads.length, 1);
  f.fire(10000);
  assert.equal(f.downloads[0].signal.aborted, true);
  f.network.fetch = () => ({ok: true, text: () => '00:00:00.000 --> 00:00:05.000\nAnswer'});
  f.runTick();
  await flush();
  finish('00:00:00.000 --> 00:00:05.000\nStale');
  await flush();
  assert.equal(f.element('p-subs').textContent, 'Answer');
  assert.equal(f.pending(10000).length, 0);
});

test('a paused jump that loads a new source asks for its line once the first picture is there', async () => {
  const f = fixture({progressive: false});
  Object.assign(f.play, {sub_url: '/subs/', sub_sel: 1});
  f.network.fetch = () => ({ok: true, text: () => 'WEBVTT\n\n00:10:04.000 --> 00:10:09.000\nHere'});
  await f.start();
  await flush();
  f.video.pause();
  f.replies.select = () => ({sid: 's', phase: 'ready', extent_t: 1800, play: {...f.play, start: 605, t0: 600}});
  f.at(595);
  f.key(39);
  await f.fire(600);
  await flush();
  assert.equal(f.requests.at(-1).action, 'select');
  const before = f.downloads.length;
  f.video.readyState = 1;
  f.video.loadedmetadata();
  f.runTick();
  assert.equal(f.downloads.length, before, 'the picture comes first');
  f.video.readyState = 2;
  f.runTick();
  await flush();
  assert.equal(f.video.paused, true);
  assert.equal(f.downloads.at(-1).url, '/subs/1.vtt?after=545&pos=605');
  assert.equal(f.element('p-subs').textContent, 'Here');
});

test('webOS closes on hide, handheld and desktop sessions retain playback and check for a reaped session on return', async () => {
  for (const desktop of [true, false]) {
    const f = fixture({desktop});
    await f.start();
    f.document.hidden = true;
    f.document.visibilitychange();
    assert.equal(f.player.active, desktop);
    if (!desktop) continue;
    f.tick(65000);
    f.replies.beat = () => ({ok: false, status: 410, data: {code: 'taken'}});
    f.document.hidden = false;
    f.document.visibilitychange();
    await flush();
    assert.equal(f.requests.at(-1).action, 'beat');
    assert.equal(f.player.active, false);
  }
  const opening = fixture({desktop: true});
  opening.replies.open = () => ({sid: 's', phase: 'probing'});
  await opening.open();
  opening.document.hidden = true;
  opening.document.visibilitychange();
  opening.document.hidden = false;
  opening.document.visibilitychange();
  assert.equal(opening.requests.at(-1).action, 'status');
  await opening.window.pagehide();
  assert.equal(opening.player.active, false);
});

test('Mac bridge tracks playback, delegates fullscreen and shuts down once with a keepalive promise', async () => {
  const states = [];
  let fullscreen = false, finish, sent = false;
  const f = fixture({desktop: true, setup({window, network, play}) {
    play.mode = 'A';
    window.spectreMac = {
      isApp: true, get fullscreen() { return fullscreen; },
      toggleFullscreen() { fullscreen = !fullscreen; },
      setPlayback(state) { states.push(state); },
    };
    network.fetch = () => new Promise(resolve => { finish = resolve; });
  }});
  await f.start();
  assert.deepEqual(states.map(s => [s.active, s.playing]), [[true, false], [true, true]]);
  assert.equal(states.at(-1).title, 'Series');
  assert.match(states.at(-1).subtitle, /S01 · E01/);
  f.key('f');
  f.window['spectremac:fullscreen']();
  assert.equal(fullscreen, true);
  assert.equal(f.element('p-fullscreen').attrs['aria-pressed'], 'true');
  f.key('k');
  assert.equal(states.at(-1).playing, false);
  f.at(33);
  const stopping = f.window.spectrePlayerShutdown();
  assert.equal(stopping, f.player.shutdown());
  stopping.then(() => { sent = true; });
  await flush();
  assert.equal(sent, false);
  assert.equal(states.at(-1).active, false);
  assert.equal(fullscreen, true);
  assert.equal(f.downloads.length, 1);
  const request = f.downloads[0];
  assert.deepEqual([request.url, request.method, request.keepalive, JSON.parse(request.body).pos],
    ['/api/tv/stream/stop', 'POST', true, 33]);
  finish({ok: true});
  await stopping;
  assert.equal(sent, true);
});

test('shutdown falls back to a beacon when keepalive fails and failure clears native playback', async () => {
  const beacons = [], states = [];
  const f = fixture({desktop: true, setup({window, navigator, network}) {
    window.spectreMac = {isApp: true, setPlayback: state => states.push(state)};
    network.fetch = () => { throw new Error('unavailable'); };
    navigator.sendBeacon = (url, body) => { beacons.push([url, JSON.parse(body)]); return true; };
  }});
  await f.start();
  await f.player.shutdown();
  await f.player.shutdown();
  assert.equal(beacons.length, 1);
  assert.equal(beacons[0][1].sid, 's');
  f.replies.open = () => ({ok: false, data: {error: 'Unavailable'}});
  await f.open();
  assert.equal(states.at(-1).active, false);
});

test('Media Session actions use the absolute clock and cleanup, wake lock follows pause, hide and close', async () => {
  const handlers = {}, positions = [], locks = [];
  const media = {setActionHandler(k, fn) { handlers[k] = fn; }, setPositionState(value) { positions.push(value); }};
  const f = fixture({desktop: true, t0: 90, progressive: false, setup({window, navigator, play}) {
    play.mode = 'A';
    play.next = {season: 2, episode: 4};
    window.MediaMetadata = function (fields) { Object.assign(this, fields); };
    navigator.mediaSession = media;
    navigator.wakeLock = {async request(type) {
      const lock = {type, async release() { lock.released = true; }};
      locks.push(lock);
      return lock;
    }};
  }});
  await f.player.open({title: 'Up next', media_type: 'tv', poster: '/cover.jpg'}, {season: 2, episode: 3});
  f.video.loadedmetadata();
  f.video.playing();
  await flush();
  assert.deepEqual([media.metadata.title, media.metadata.album, media.metadata.artist, media.metadata.artwork[0].src],
    ['Up next', 'Spectre TV', 'S02 · E03', '/cover.jpg']);
  assert.equal(locks[0].type, 'screen');
  f.at(22);
  assert.equal(positions.at(-1).position, 112);
  assert.equal(positions.at(-1).duration, 1800);
  handlers.seekforward({seekOffset: 15});
  assert.equal(f.video.currentTime, 37);
  handlers.seekbackward({});
  assert.equal(f.video.currentTime, 27);
  handlers.seekto({seekTime: 250});
  assert.equal(f.video.currentTime, 160);
  handlers.pause();
  assert.equal(media.playbackState, 'paused');
  assert.equal(locks[0].released, true);
  handlers.play();
  f.video.playing();
  await flush();
  assert.equal(media.playbackState, 'playing');
  f.document.hidden = true;
  f.document.visibilitychange();
  assert.equal(locks[1].released, true);
  f.document.hidden = false;
  f.document.visibilitychange();
  await flush();
  handlers.nexttrack();
  assert.equal(locks[2].released, true);
  assert.equal(f.requests.at(-1).body.episode, 4);
  f.player.close();
  assert.equal(media.playbackState, 'none');
  assert.equal(media.metadata, null);
  assert.equal(positions.at(-1), undefined);
  assert.ok(Object.values(handlers).every(fn => fn === null));
});

test('PiP and AirPlay are capability gated and target availability changes update the controls', async () => {
  let pip = 0, airplay = 0;
  const setup = ({document, window, video, play}) => {
    play.mode = 'A';
    document.pictureInPictureEnabled = true;
    window.WebKitPlaybackTargetAvailabilityEvent = function () {};
    video.requestPictureInPicture = async () => { pip++; document.pictureInPictureElement = video; video.enterpictureinpicture(); };
    document.exitPictureInPicture = async () => { pip--; document.pictureInPictureElement = null; video.leavepictureinpicture(); };
    video.webkitShowPlaybackTargetPicker = () => { airplay++; };
  };
  for (const f of [fixture({desktop: true}), fixture({setup})]) {
    assert.equal(f.nodes.has('p-pip'), false);
    assert.equal(f.nodes.has('p-airplay'), false);
  }
  const f = fixture({desktop: true, setup});
  await f.start();
  const router = f.nodes.get('p-airplay');
  assert.equal(router.hidden, true);
  f.video.webkitplaybacktargetavailabilitychanged({availability: 'available'});
  assert.equal(router.hidden, false);
  router.onclick();
  assert.equal(airplay, 1);
  f.video.webkitplaybacktargetavailabilitychanged({availability: 'not-available'});
  assert.equal(router.hidden, true);
  await f.key('P');
  assert.equal(pip, 1);
  assert.equal(f.nodes.get('p-pip').attrs['aria-pressed'], 'true');
  await f.key('p');
  assert.equal(pip, 0);
});

test('WebKit mirrors one owned, offset-corrected VTT track only in native fullscreen or PiP', async () => {
  const native = {kind: 'captions', mode: 'showing'};
  const tracks = Object.assign([native], {addEventListener(k, fn) { this[k] = fn; }});
  const modes = [], orientations = [];
  const f = fixture({desktop: true, t0: 90, setup({window, video, navigator, play, network}) {
    navigator.userAgent = 'iPhone Safari';
    navigator.maxTouchPoints = 5;
    Object.defineProperty(video, 'volume', {value: 1, writable: false});
    video.webkitSetPresentationMode = mode => {
      modes.push(mode);
      video.webkitPresentationMode = mode;
      video.webkitpresentationmodechanged();
    };
    window.screen = {orientation: {
      async lock(orientation) { orientations.push(orientation); },
      unlock() { orientations.push('unlock'); },
    }};
    window.VTTCue = function (startTime, endTime, text) { Object.assign(this, {startTime, endTime, text}); };
    video.textTracks = tracks;
    video.addTextTrack = (kind, label, language) => {
      const track = {kind, label, language, cues: [],
        addCue(cue) { this.cues.push(cue); }, removeCue(cue) { this.cues.splice(this.cues.indexOf(cue), 1); }};
      tracks.push(track);
      return track;
    };
    Object.assign(play, {sub_url: '/subs/', sub_sel: 0});
    network.fetch = () => ({ok: true, text: () =>
      'WEBVTT\n\n00:01:29.000 --> 00:01:32.000\nAlready\n\n00:01:35.000 --> 00:01:37.000\n<i>Then</i>'});
  }});
  await f.start();
  await flush();
  assert.equal(f.element('p-controls').children.some(el => el.className === 'p-vol-wrap'), false);
  const track = tracks[1];
  assert.equal(native.mode, 'disabled');
  assert.equal(track.mode, 'disabled');
  assert.equal(f.element('p-subs').textContent, 'Already');
  assert.deepEqual([track.kind, track.label, track.language], ['subtitles', 'Subtitles', '']);
  assert.deepEqual(track.cues.map(c => [c.startTime, c.endTime, c.text]), [[0, 2, 'Already'], [5, 7, 'Then']]);
  f.video.webkitbeginfullscreen();
  tracks.addtrack();
  assert.equal(track.mode, 'showing');
  assert.equal(f.element('p-subs').hidden, true);
  f.key(']');
  assert.equal(track.cues[1].startTime, 5.25);
  assert.equal(track.cues.length, 2);
  f.video.webkitendfullscreen();
  assert.equal(track.mode, 'disabled');
  assert.equal(f.element('p-subs').hidden, false);
  assert.deepEqual(orientations, ['landscape', 'unlock']);
  await f.key('p');
  assert.equal(track.mode, 'showing');
  await f.key('p');
  assert.equal(track.mode, 'disabled');
  assert.deepEqual(modes, ['picture-in-picture', 'inline']);
  f.player.close();
  assert.equal(track.cues.length, 0);
  assert.equal(tracks.length, 2);
});

test('pointer drag previews once per frame, respects the seek limit and cancels without a second click', async () => {
  const f = fixture({desktop: true});
  f.play.mode = 'A';
  await f.start();
  const bar = f.element('p-scrub'), capture = [];
  bar.getBoundingClientRect = () => ({left: 20, width: 180});
  bar.setPointerCapture = id => capture.push(id);
  bar.releasePointerCapture = id => capture.push(-id);
  const event = clientX => ({pointerId: 3, button: 0, clientX, preventDefault() {}});
  f.buffer([0, 300]);
  bar.pointerdown(event(20));
  bar.pointermove(event(30));
  bar.pointermove(event(40));
  assert.equal(f.pending(16).length, 1);
  f.fire(16);
  assert.equal(f.element('p-bubble').textContent, '03:20');
  assert.equal(f.video.currentTime, 0);
  bar.pointercancel(event(40));
  assert.equal(f.element('p-bubble').hidden, true);
  assert.equal(f.video.currentTime, 0);
  bar.pointerdown(event(20));
  bar.pointerup(event(40));
  bar.onclick(event(30));
  assert.equal(f.video.currentTime, 200);
  assert.deepEqual(capture, [3, -3, 3, -3]);
  bar.pointerdown(event(20));
  bar.pointerup(event(200));
  await flush();
  assert.equal(f.requests.at(-1).body.pos, 590);
  assert.equal(f.pending(16).length, 0);
  assert.equal(f.pending(600).length, 0);
});

test('touch taps toggle controls immediately on center tap, a second side tap jumps ten seconds, a mouse still toggles playback', async () => {
  const f = fixture({desktop: true, progressive: false});
  f.play.mode = 'A';
  await f.start();
  f.video.getBoundingClientRect = () => ({left: 0, width: 300});
  const tap = clientX => {
    const e = {clientX, clientY: 30, pointerId: 5, pointerType: 'touch'};
    f.video.pointerdown(e);
    f.video.pointerup(e);
    f.video.onclick(e);
  };
  tap(150);
  assert.equal(f.pending(280).length, 0);
  assert.equal(f.element('player').classList.contains('osd-on'), false);
  assert.equal(f.video.paused, false);
  tap(280);
  assert.equal(f.pending(280).length, 1);
  tap(280);
  assert.equal(f.video.currentTime, 10);
  assert.equal(f.element('p-toast').textContent, '+10 s');
  tap(20); tap(20);
  assert.equal(f.video.currentTime, 0);
  assert.equal(f.video.paused, false);
  f.tick(700);
  f.video.onclick({pointerType: 'mouse'});
  assert.equal(f.video.paused, true);
});

test('desktop keyboard seeks, adjusts volume and opens tracks outside inputs, autoplay denial focuses Play', async () => {
  const f = fixture({desktop: true, progressive: false});
  f.play.mode = 'A';
  await f.start();
  f.key('9');
  assert.equal(f.video.currentTime, 1620);
  f.key('j');
  assert.equal(f.video.currentTime, 1610);
  f.key('L');
  assert.equal(f.video.currentTime, 1620);
  f.key('0');
  assert.equal(f.video.currentTime, 0);
  f.key('ArrowDown');
  assert.equal(f.video.volume, .95);
  f.key('ArrowUp');
  assert.equal(f.video.volume, 1);
  f.player.onKey({target: {tagName: 'INPUT'}, key: 'k', preventDefault: assert.fail});
  assert.equal(f.video.paused, false);
  f.key('c');
  assert.equal(f.element('p-drawer').hidden, false);
  f.key('j');
  assert.equal(f.video.currentTime, 0);

  const blocked = fixture({desktop: true});
  blocked.play.mode = 'A';
  blocked.video.play = async () => { throw Object.assign(new Error('gesture'), {name: 'NotAllowedError'}); };
  await blocked.open();
  await flush();
  assert.equal(blocked.document.activeElement, blocked.element('p-toggle'));
  assert.equal(blocked.element('p-error').hidden, true);
  assert.equal(blocked.element('p-prep').hidden, true);
});

test('v50 player fluidity: single reset on unbuffered seek, fast buffering poll after long-poll, trackpad horizontal/ctrl wheel ignored, desktop ±10s commits in 180 ms', async () => {
  const f = fixture({desktop: true, progressive: true});
  await f.start();
  let loads = 0, pauses = 0;
  const origLoad = f.video.load.bind(f.video);
  const origPause = f.video.pause.bind(f.video);
  f.video.load = () => { loads++; return origLoad(); };
  f.video.pause = () => { pauses++; return origPause(); };
  // Horizontal trackpad scroll and ctrl+wheel (pinch zoom) must never alter volume.
  f.video.volume = 0.5;
  const root = f.element('player');
  root.wheel({deltaX: 40, deltaY: 10, ctrlKey: false, preventDefault() {}});
  root.wheel({deltaX: 0, deltaY: -40, ctrlKey: true, preventDefault() {}});
  assert.equal(f.video.volume, 0.5);
  // Desktop ±10s button uses 180 ms coalescing instead of 600 ms.
  f.element('p-forward').onclick();
  assert.equal(f.pending(180).length, 1);
  assert.equal(f.pending(600).length, 0);
  f.fire(180);
  await flush();
  // Unbuffered select -> immediate ready attach must only tear down <video> once, not twice.
  assert.equal(loads, 1);
  assert.equal(pauses, 1);
});

test('Mac app exits native fullscreen on video close only if entered during playback', async () => {
  const f = fixture({desktop: true, progressive: false});
  let toggles = 0;
  f.window.spectreMac = {
    isApp: true, fullscreen: false,
    setPlayback() {},
    toggleFullscreen() { toggles++; this.fullscreen = !this.fullscreen; },
  };
  await f.start();
  // Enter fullscreen from player -> close() must restore windowed mode.
  f.key('f');
  assert.equal(f.window.spectreMac.fullscreen, true);
  assert.equal(toggles, 1);
  f.player.close(false);
  assert.equal(f.window.spectreMac.fullscreen, false);
  assert.equal(toggles, 2);

  // Already fullscreen before opening video -> close() must keep the app fullscreen.
  f.window.spectreMac.fullscreen = true;
  await f.start();
  f.player.close(false);
  assert.equal(f.window.spectreMac.fullscreen, true);
  assert.equal(toggles, 2);
});

test('changing the audio track never loses the position, whatever happens before the new stream', async () => {
  for (const leave of ['back', 'fail']) {
    const f = fixture({progressive: false, setup: ({play}) => { play.audio = [{i: 2, language: 'es', label: 'Spanish'}, {i: 3, label: 'English (Original)'}]; }});
    await f.start();
    f.at(301);
    let finish;
    f.replies.preferences = () => ({});
    f.replies.select = () => new Promise(resolve => { finish = resolve; });
    f.element('p-tracks').onclick();
    const other = [...f.nodes.values()].find(n => n.tag === 'button' && /Original/.test(n.textContent || n.innerHTML || ''));
    assert(other, 'the drawer lists the other audio track');
    other.onclick();
    f.video.currentTime = 0;                 // resetVideo() empties the element while the server switches.
    if (leave === 'back') { f.key(461); f.key(461); f.key(461); }
    else { finish({ok: false, status: 503, data: {error: 'Stream unavailable.'}}); await flush(); }
    assert.equal(f.stops.at(-1).pos, 301, leave);
  }
});

test('keys pressed before the first image neither pause nor cancel the start', async () => {
  const f = fixture();
  await f.open();
  assert.equal(f.element('p-prep').hidden, false);
  assert.equal(f.document.activeElement, f.element('p-prep'), 'Back is one arrow away, not under OK');
  for (const code of [13, 19, 179, 13]) f.key(code);
  assert(f.player.active);
  f.video.loadedmetadata();
  assert.equal(f.video.paused, false);
  f.key(37);
  assert.equal(f.document.activeElement, f.element('p-prep-back'));
  f.key(13);
  assert.equal(f.player.active, false);
});

test('holding a key or clicking the end of the timeline stops short of the credits', async () => {
  const f = fixture({progressive: false});
  await f.start();
  f.buffer([0, 1800]);
  f.at(63);
  f.key(39);
  for (let i = 0; i < 80; i++) f.player.onKey({keyCode: 39, repeat: true, preventDefault() {}});
  f.fire(600);
  assert.equal(f.video.currentTime, 1785);
  f.at(1790);
  f.element('p-scrub').getBoundingClientRect = () => ({left: 0, width: 1800});
  f.element('p-scrub').onclick({clientX: 1800});
  assert.equal(f.video.currentTime, 1790, 'and never moves back from the last seconds');
  assert(f.player.active);
});

test('the on-screen ten second buttons keep working from the remote', async () => {
  const f = fixture({progressive: false});
  await f.start();
  f.buffer([0, 1800]);
  f.at(100);
  for (const id of ['p-back', 'p-rewind', 'p-toggle', 'p-forward', 'p-tracks']) f.element(id).hidden = false;
  f.key(40);
  f.key(39);
  assert.equal(f.document.activeElement, f.element('p-forward'));
  for (let i = 0; i < 4; i++) f.key(13);
  assert.equal(f.video.paused, false);
  f.fire(600);
  assert.equal(f.video.currentTime, 140);
});

test('a key held while a seek loads asks the server once, on release', async () => {
  const f = fixture({progressive: false});
  await f.start();
  f.at(300);
  f.key(39);
  await f.fire(600);
  const selects = () => f.requests.filter(r => r.action === 'select').length;
  assert.equal(selects(), 1);
  f.key(39);
  await flush();
  assert.equal(selects(), 2, 'a single press redirects the pending seek at once');
  for (let i = 0; i < 26; i++) f.player.onKey({keyCode: 39, repeat: true, preventDefault() {}});
  assert.equal(selects(), 2);
  await f.fire(600);
  assert.equal(selects(), 3);
  assert(f.requests.at(-1).body.pos > 320 + 26 * 10, 'and the held key accelerates');
});

test('a session dropped by the server reopens once where it was, a takeover never does', async () => {
  const f = fixture();
  await f.start();
  f.at(700);
  const gone = data => ({ok: false, status: 410, data});
  f.replies.beat = () => gone({error: 'Session ended'});
  await f.fire(3000);
  await flush();
  const opens = () => f.requests.filter(r => r.action === 'open').length;
  assert.deepEqual([opens(), f.player.active], [2, true]);
  assert.deepEqual(f.restored.map(r => r.advancing), [true]);
  f.video.loadedmetadata();
  f.video.playing();
  await f.fire(3000);
  await flush();
  assert.deepEqual([opens(), f.player.active], [2, false]);
  const other = fixture();
  await other.start();
  other.replies.beat = () => gone({code: 'taken', error: 'Playback resumed on another device'});
  await other.fire(3000);
  assert.deepEqual([other.requests.filter(r => r.action === 'open').length, other.player.active], [1, false]);
});

test('the error screen can retry in place and keeps the resume position for the page behind', async () => {
  const f = fixture();
  await f.start();
  f.at(420);
  f.replies.select = () => ({ok: false, status: 502, data: {error: 'HTTP 502'}});
  f.key(39);
  await f.fire(600);
  assert.equal(f.element('p-stats').textContent, 'Spectre isn’t responding.');
  assert.equal(f.document.activeElement, f.element('p-retry'));
  f.element('p-retry').onclick();
  await flush();
  assert.equal(f.requests.at(-1).action, 'open');
  assert.deepEqual([f.player.active, f.element('p-error').hidden], [true, true]);
  assert.deepEqual(f.restored, [{advancing: true, payload: f.restored[0].payload}]);
  assert.equal(f.restored[0].payload.pos, 430);
});

test('a complete film being transcoded gets two more tries before the error screen', async () => {
  const f = fixture({progressive: false, setup: ({play}) => { play.mode = 'C'; }});
  await f.start();
  f.replies.select = () => ({phase: 'ready', play: {...f.play}});
  for (const at of [500, 501]) {
    f.at(at);
    f.recover();
    await flush();
    assert.deepEqual([f.requests.at(-1).action, f.requests.at(-1).body.lane, f.requests.at(-1).body.pos], ['select', 'C', at]);
    assert.equal(f.element('p-error').hidden, true);
    f.video.loadedmetadata();
    f.video.playing();
  }
  f.recover();
  assert.equal(f.element('p-error').hidden, false);
  assert.equal(f.element('p-stats').textContent, 'Playback stopped unexpectedly.');
});

test('a track with few cues stops asking every second, and a seek asks at once', async () => {
  let asked = 0;
  const f = fixture({progressive: false, setup: ({play, network}) => {
    Object.assign(play, {subs: [{i: 4, forced: true, label: 'Spanish forced'}], sub_sel: 4, sub_url: '/sub/'});
    network.fetch = async () => { asked++; return {ok: true, text: async () => 'WEBVTT\n\n'}; };
  }});
  await f.start();
  asked = 0;
  for (let i = 0; i < 60; i++) { f.tick(1000); f.at(100 + i); f.runTick(); await flush(); }
  assert(asked < 20, 'asked ' + asked + ' times in a minute');
  f.buffer([0, 1800]);
  f.key(39);
  f.fire(600);
  const before = asked;
  f.tick(1000);
  f.runTick();
  await flush();
  assert.equal(asked, before + 1);
});
