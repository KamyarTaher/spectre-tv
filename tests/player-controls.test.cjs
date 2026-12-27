/* Drive the shipping player with a deterministic video clock, no network or media. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

async function playerFixture({segments = {}, next = null, extent = 1800, dl = null, type = 'tv', download = null, clock = null, userAgent = 'fixture', Image, thumbs, filler, next_story} = {}) {
  const nodes = new Map(), requests = [], timers = [];
  const document = {addEventListener() {}, getElementById: element, activeElement: null};
  function element(id) {
    if (!nodes.has(id)) {
      const classes = new Set(), events = {};
      const node = {
        hidden: true, children: [], style: {}, textContent: '', currentTime: 0,
        videoWidth: 1920, paused: false, buffered: {length: 0}, seekable: {length: 0},
        classList: {
          add: k => classes.add(k), remove: k => classes.delete(k),
          contains: k => classes.has(k), toggle: (k, v) => v ? classes.add(k) : classes.delete(k),
        },
        focus() { document.activeElement = node; },
        addEventListener(k, f) { events[k] = f; },
        dispatch(k) { events[k](); },
        querySelector(k) { return element(id + k); },
        insertAdjacentHTML() {}, removeAttribute() {}, load() {}, canPlayType() { return ''; },
        play() { node.paused = false; }, pause() { node.paused = true; },
      };
      nodes.set(id, node);
    }
    return nodes.get(id);
  }
  document.body = element('body');
  const window = {addEventListener() {}};
  const sandbox = {window, document, navigator: {userAgent, sendBeacon: () => true},
    crypto: require('node:crypto').webcrypto, clearTimeout() {}, clearInterval() {}, setInterval() {}, Image,
    setTimeout(fn, delay) { timers.push({fn, delay}); }};
  if (clock) {
    sandbox.Date = class extends Date { static now() { return clock.now; } };
    sandbox.requestAnimationFrame = fn => { clock.frame = fn; return 1; };
    sandbox.cancelAnimationFrame = () => { clock.frame = null; };
  }
  if (download) {
    // One timed download of the published package: bytes over seconds is the screen's link.
    let clock = 0;
    sandbox.performance = {now: () => clock};
    sandbox.fetch = async url => {
      requests.push({url});
      clock += 400;       // Waiting for the first byte is not the speed of the link.
      return {ok: true, arrayBuffer: async () => { clock += download.seconds * 1000; return {byteLength: download.bytes}; }};
    };
  }
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../web/tv/player.js'), 'utf8'), sandbox);
  const play = {duration: 1800, segments, next, filler, next_story, mode: 'A', start: 0, t0: 0, url: '/test.mp4',
    audio: [], subs: [], audio_sel: -1, sub_sel: -1, progressive: extent < 1800, thumbs};
  let answer = play;
  const api = async (url, {body}) => {
    requests.push({url, body});
    return {ok: true, data: {sid: 'session', phase: 'ready', extent_t: extent, dl, play: answer}};
  };
  const player = window.createSpectrePlayer({api, speed: () => '', icon: () => '', title() {}, restore() {}});
  const video = element('screen');
  if (download) {
    timers.find(t => t.delay === 5500).fn();
    await new Promise(resolve => setImmediate(resolve));
  }
  await player.open({id: 1, media_type: type, title: 'Fixture'}, {season: 1, episode: 1}, {});
  video.dispatch('loadedmetadata');
  video.dispatch('playing');
  function at(t) { video.currentTime = t; video.dispatch('timeupdate'); }
  function key(keyCode) { player.onKey({keyCode, preventDefault() {}}); }
  function hideOSD() { timers.filter(t => t.delay === 4000).at(-1).fn(); }
  async function beat(change) {
    answer = {...play, ...change};
    await timers.filter(t => t.delay === 3000).at(-1).fn();
  }
  return {player, video, at, key, hideOSD, beat, requests, element, document, timers, play};
}

test('recap and intro inclusive windows, one OK, no accidental skip beyond end minus one', async () => {
  const f = await playerFixture({segments: {recap: {start: 0, end: 22}, intro: {start: 42, end: 105}}});
  const button = f.element('p-skip');
  f.at(21);
  f.hideOSD();
  assert.equal(f.document.activeElement, button);
  assert.equal(button.textContent, 'Skip recap');
  f.key(13);
  assert.equal(f.video.currentTime, 22);
  f.video.dispatch('seeked');
  f.at(21.1);
  assert(button.hidden);
  f.at(42);
  f.hideOSD();
  assert.equal(button.textContent, 'Skip intro');
  f.key(13);
  assert.equal(f.video.currentTime, 105);
  f.video.dispatch('seeked');
  assert(button.hidden);
});

const NEXT_STORY = {filler: 'full', next: {season: 3, episode: 2, filler: 'full'}, next_story: {season: 3, episode: 4, name: 'The story'}};

test('a filler episode offers the next one of the story, on OK for half a minute in all and then in the controls', async () => {
  const f = await playerFixture({...NEXT_STORY, segments: {intro: {start: 10, end: 100}}});
  const pill = f.element('p-skip'), control = f.element('p-filler');
  f.at(1);
  f.hideOSD();
  assert.match(f.element('p-episode').textContent, /^S01 · E01 · Filler/);
  assert.equal(pill.textContent, 'Filler episode · Go to S03 · E04');
  assert(!control.hidden);
  f.at(12);
  assert.equal(pill.textContent, 'Skip intro', 'the intro still has its own button');
  f.key(13);
  assert.equal(f.video.currentTime, 100);
  f.video.dispatch('seeked');
  f.at(101);
  assert.equal(pill.textContent, 'Filler episode · Go to S03 · E04', 'skipping the intro does not lose the offer');
  assert(!pill.hidden);
  f.at(125);
  f.at(140);
  f.at(141);
  assert(pill.hidden, 'OK pauses again');
  f.at(3);
  assert(pill.hidden, 'going back does not bring it up again');
  control.onclick();
  assert.equal(f.requests.at(-1).body.season, 3);
  assert.equal(f.requests.at(-1).body.episode, 4);
});

test('system seeks do not spend the offer, and a new scene has its own thirty seconds', async () => {
  const f = await playerFixture(NEXT_STORY);
  f.at(0);
  f.video.dispatch('seeking');
  f.video.currentTime = 132;
  f.video.dispatch('seeked');
  f.at(161);
  assert(!f.element('p-skip').hidden);
  f.at(162);
  assert(f.element('p-skip').hidden);
  const g = await playerFixture({filler: 'half', segments: {fillers: [{start: 4, end: 100}, {start: 120, end: 200}]}});
  g.at(10);
  g.at(121);
  assert(!g.element('p-skip').hidden);
  g.at(150);
  assert(!g.element('p-skip').hidden);
  g.at(151);
  assert(g.element('p-skip').hidden);
});

test('a filler episode resumed in the middle leaves OK alone', async () => {
  const f = await playerFixture(NEXT_STORY);
  f.at(700);
  f.hideOSD();
  assert(f.element('p-skip').hidden);
  assert(!f.element('p-filler').hidden);
});

test('a button that goes away hands the focus to the one beside it', async () => {
  const f = await playerFixture({filler: 'half', segments: {fillers: [{start: 200, end: 500}]}});
  f.at(250);
  f.element('p-filler').focus();
  f.at(500);
  assert(f.element('p-filler').hidden);
  assert.equal(f.document.activeElement, f.element('p-toggle'));
});

test('OK on the filler button opens the next episode of the story', async () => {
  const f = await playerFixture({filler: 'full', next_story: {season: 2, episode: 1}});
  f.at(2);
  f.hideOSD();
  f.key(13);
  assert.equal(f.requests.at(-1).body.season, 2);
});

test('nothing is offered without an episode to go to, nor for a half filler without marked scenes', async () => {
  for (const options of [{filler: 'full', next_story: null}, {filler: 'half', next_story: null}, {}]) {
    const f = await playerFixture(options);
    f.at(5);
    assert(f.element('p-skip').hidden);
    assert(f.element('p-filler').hidden);
  }
});

test('each filler scene of a half filler can be skipped, one after the other', async () => {
  const f = await playerFixture({filler: 'half', segments: {fillers: [{start: 200, end: 500}, {start: 900, end: 1200}]}});
  const pill = f.element('p-skip'), control = f.element('p-filler');
  f.at(150);
  f.hideOSD();
  assert(pill.hidden && control.hidden);
  f.at(201);
  assert.equal(pill.textContent, 'Skip filler scene');
  f.key(13);
  assert.equal(f.video.currentTime, 500);
  f.video.dispatch('seeked');
  f.at(501);
  assert(pill.hidden && control.hidden);
  f.at(900);
  assert(!pill.hidden);
  f.at(931);
  f.at(940);
  assert(pill.hidden && !control.hidden, 'later on only the controls keep it');
  await f.beat({segments: {fillers: [{start: 200, end: 500}, {start: 900, end: 1200}]}});
  f.at(945);
  assert(pill.hidden, 'a beat of the server does not bring it back');
  control.onclick();
  assert.equal(f.video.currentTime, 1200);
});

const twoScenes = {outro: {start: 1600, end: 1800}, post_credit_scenes: [
  {seek_from: 1600, start: 1660, end: 1690}, {seek_from: 1690, start: 1740, end: 1770},
]};

test('credits lead to each scene and only then to the next episode', async () => {
  const f = await playerFixture({segments: twoScenes, next: {season: 2, episode: 4}});
  const card = f.element('p-countdown'), title = f.element('p-next-title');
  f.at(1600);
  assert.match(f.element('p-up').textContent, /1\/2.*5 s/);
  assert.equal(title.textContent, 'Post-credits scene');
  assert.equal(f.document.activeElement, f.element('p-play-next'));
  f.at(1604.99);
  assert.equal(f.video.currentTime, 1604.99);
  f.at(1605);
  assert.equal(f.video.currentTime, 1660);
  assert(card.hidden);
  f.video.dispatch('seeked');
  f.at(1675);
  assert(card.hidden);
  f.at(1690);
  assert.match(f.element('p-up').textContent, /2\/2/);
  f.key(13);
  assert.equal(f.video.currentTime, 1740);
  f.video.dispatch('seeked');
  f.at(1769.9);
  assert(card.hidden);
  assert.equal(f.requests.length, 1);
  f.at(1770);
  assert.equal(f.element('p-play-next-label').textContent, 'Next episode');
  f.at(1779.9);
  assert.equal(f.requests.length, 1);
  f.at(1780);
  assert.equal(f.requests[1].body.episode, 4);
});

test('a movie offers the scene instead of Finish, even without a next episode', async () => {
  const f = await playerFixture({type: 'movie', segments: twoScenes});
  f.at(1600);
  assert(f.element('p-skip').hidden);
  f.element('p-play-next').onclick();
  assert.equal(f.video.currentTime, 1660);
  f.video.dispatch('seeked');
  f.at(1690);
  f.at(1695);
  assert.equal(f.video.currentTime, 1740);
  f.video.dispatch('seeked');
  f.at(1755);
  assert(f.element('p-skip').hidden);
  f.at(1770);
  assert(!f.element('p-skip').hidden);
  assert(f.player.active);
});

test('stay and Back keep all of the credits, and a partial buffer cannot trigger a shorter jump', async () => {
  for (const cancel of [f => f.key(461), f => { f.key(40); f.key(13); }]) {
    const f = await playerFixture({segments: twoScenes, next: {season: 1, episode: 2}});
    f.at(1600);
    cancel(f);
    for (const t of [1606, 1680, 1690, 1742, 1790]) {
      f.at(t);
      assert.equal(f.video.currentTime, t);
      assert(f.element('p-countdown').hidden);
    }
    assert.equal(f.requests.length, 1);
  }
  const short = await playerFixture({segments: twoScenes, extent: 1630, next: {season: 1, episode: 2}});
  short.at(1600);
  short.at(1612);
  assert(short.element('p-countdown').hidden);
  assert.equal(short.requests.length, 1);
  const paused = await playerFixture({segments: twoScenes});
  paused.at(1600);
  paused.video.paused = true;
  paused.at(1605);
  assert.equal(paused.video.currentTime, 1605);
});

test('a late scene replaces an existing countdown and protects the ending even after a stream interruption', async () => {
  const f = await playerFixture({segments: {outro: twoScenes.outro}, next: {season: 1, episode: 3}});
  f.at(1600);
  await f.beat({segments: twoScenes});
  f.at(1609);
  f.at(1610);
  assert.equal(f.video.currentTime, 1610);
  f.at(1614);
  assert.equal(f.video.currentTime, 1660);
  f.video.dispatch('seeked');
  f.at(1752);
  f.video.dispatch('ended');
  assert.equal(f.requests.at(-1).body.pos, 1752);
  assert(f.requests.at(-1).url.endsWith('select'));
});

test('a scene plays up to the preview, then the next episode opens without playing the preview', async () => {
  const segments = {...twoScenes, preview: {start: 1770, end: 1800}};
  const f = await playerFixture({segments, next: {season: 1, episode: 2}});
  f.at(1768);
  assert(f.element('p-countdown').hidden);
  f.at(1769.7);
  assert.equal(f.requests.length, 1);
  f.video.currentTime = 1769.91;
  f.timers.find(t => t.delay === 1900).fn();
  assert.equal(f.requests[1].body.episode, 2);
  assert.equal(f.requests[1].body.close_prev.ended, true);
  const last = await playerFixture({segments});
  last.at(1770);
  assert(!last.player.active, 'no episode follows, so return to the title');
  const stay = await playerFixture({segments, next: {season: 1, episode: 2}});
  stay.at(1600);
  stay.key(461);
  stay.at(1770);
  assert(!stay.player.active, 'staying through the credits still stops before spoilers');
});

test('a preview timer follows the video clock, and a scene after a preview is preserved', async () => {
  const f = await playerFixture({segments: {preview: {start: 1700, end: 1720}}});
  f.at(1698);
  f.video.paused = true;
  f.video.currentTime = 1699.95;
  f.timers.find(t => t.delay === 1900).fn();
  assert.equal(f.video.currentTime, 1699.95);
  f.video.paused = false;
  f.at(1700);
  assert.equal(f.video.currentTime, 1720);
  assert(f.player.active);
});

test('an unknown tail only skips marked credits, never guessed credits or the rest of the story', async () => {
  const next = {season: 1, episode: 2};
  const tail = {start: 1730, end: 1800, tail: true, seek_from: 1650};
  for (const guess of [true, false]) {
    const f = await playerFixture({segments: {outro: {start: 1650, end: 1730, guess}, post_credit_scenes: [tail]}, next});
    f.at(1650);
    if (!guess) assert.equal(f.element('p-play-next-label').textContent, 'Watch the rest');
    f.at(1655);
    assert.equal(f.video.currentTime, guess ? 1655 : 1730);
    f.video.dispatch('seeked');
    f.at(1770);
    assert(f.element('p-countdown').hidden);
    assert.equal(f.requests.length, 1);
    f.at(1800);
    f.video.dispatch('ended');
    assert.equal(f.requests[1].body.episode, 2);
  }
});

test('the card at the end says that the next episode is filler', async () => {
  const f = await playerFixture({segments: {outro: {start: 1690, end: 1800}}, next: {season: 1, episode: 2, filler: 'full'}});
  f.at(1690);
  assert.match(f.element('p-up').textContent, /^S01 · E02 · Filler/);
});

test('after Back hides the controls, a trembling Magic Remote leaves them hidden and a sweep shows them', async () => {
  const clock = {now: 1_000_000, frame: null};
  const f = await playerFixture({clock, userAgent: 'Web0S; Linux/SmartTV'});
  const root = f.element('player');
  const shown = () => root.classList.contains('osd-on');
  const move = (x, y, ms = 16) => {
    clock.now += ms;
    root.onmousemove({clientX: x, clientY: y});
    const frame = clock.frame;
    clock.frame = null;
    frame?.();
  };
  assert(shown());
  // A move already queued when Back arrives must not reopen the controls either.
  move(900, 500);
  clock.now += 16;
  root.onmousemove({clientX: 930, clientY: 500});
  assert(clock.frame);
  f.key(461);
  assert.equal(clock.frame, null);
  assert(!shown());
  for (let i = 0; i < 40; i++) move(900 + (i % 2) * 90, 500);   // the jolt of the key press
  assert(!shown(), 'the jolt right after Back is ignored whatever its size');
  clock.now += 900;
  for (let i = 0; i < 200; i++) move(900 + (i % 5) * 4, 500 - (i % 3) * 3);
  assert(!shown(), 'tremor never adds up to a sweep');
  for (let i = 0; i < 60; i++) move(900 + i * 2, 500, 40);
  assert(!shown(), 'neither does a slow drift');
  for (let i = 0; i < 6; i++) move(1000 + i * 20, 500);
  assert(shown(), 'a deliberate sweep brings the controls back');
  f.key(461);
  assert(!shown());
  assert(f.player.active);
  f.key(461);
  assert(!f.player.active, 'the second Back leaves the player');
});

test('progressive skip stops five seconds before extent', async () => {
  const f = await playerFixture({segments: {intro: {start: 20, end: 120}}, extent: 80});
  f.at(25);
  f.hideOSD();
  f.key(13);
  assert.equal(f.requests.at(-1).body.pos, 75);
});

test('end credits honor real boundaries, ten seconds of playback and staying on credits', async () => {
  const options = {segments: {outro: {start: 1690, end: 1800}}, next: {season: 1, episode: 2, ready: true, name: 'Two'}};
  const f = await playerFixture(options);
  f.at(1689);
  assert(f.element('p-countdown').hidden);
  f.at(1690);
  assert.equal(f.document.activeElement, f.element('p-play-next'));
  assert.equal(f.element('p-next-title').textContent, 'Two');
  assert(!f.element('p-ready').hidden);
  f.at(1699);
  assert.equal(f.requests.length, 1);
  f.at(1700);
  assert.equal(f.requests[1].body.episode, 2);
  const stay = await playerFixture(options);
  stay.at(1690);
  stay.key(40);
  stay.key(13);
  stay.at(1710);
  assert(stay.element('p-countdown').hidden);
  assert.equal(stay.requests.length, 1);
});

test('a next episode that turns out to be nowhere is not announced', async () => {
  const f = await playerFixture({segments: {outro: {start: 1690, end: 1800}}, next: {season: 1, episode: 6, ready: false}});
  assert(!f.element('p-next').hidden);
  await f.beat({next: null});
  assert(f.element('p-next').hidden);
  f.at(1695);
  assert(f.element('p-countdown').hidden);
  f.at(1800);
  f.video.dispatch('ended');
  assert.equal(f.requests.filter(r => r.url.endsWith('open')).length, 1, 'back to the page, which says it');
});

test('without a marker of its own, an episode plays to its last second', async () => {
  const next = {season: 1, episode: 2, ready: true, name: 'Two'};
  // South Park S04E05: no marker, a card one minute before the end and the next episode ten seconds later.
  const f = await playerFixture({next});
  f.at(1789);
  assert(f.element('p-countdown').hidden);
  f.at(1790);
  assert(!f.element('p-countdown').hidden);
  assert.match(f.element('p-up').textContent, /in 10 s/);
  f.at(1799.9);
  assert.equal(f.requests.length, 1, 'the ending is not cut');
  f.at(1800);
  assert.equal(f.requests.length, 1);
  f.video.dispatch('ended');
  assert.equal(f.requests[1].body.episode, 2, 'the next episode follows the last image');
  // The picture may stop a little before the length the file announces.
  const short = await playerFixture({next});
  short.at(1785);
  short.video.dispatch('ended');
  assert.equal(short.requests[1].body.episode, 2);
  // Credits as long as those of the episode before: the card comes with them, and still waits for the end.
  const guess = await playerFixture({next, segments: {outro: {start: 1770, end: 1800, confidence: 0, guess: true}}});
  guess.at(1770);
  assert.match(guess.element('p-up').textContent, /in 30 s/);
  guess.at(1795);
  assert.equal(guess.requests.length, 1);
  guess.key(13);
  assert.equal(guess.requests[1].body.episode, 2, 'OK leaves the credits at once');
});

test('a guessed card leaves the keys to the film until the last ten seconds', async () => {
  const options = {next: {season: 1, episode: 2, ready: true}, segments: {outro: {start: 1650, end: 1800, confidence: 0, guess: true}}};
  const f = await playerFixture(options);
  const card = f.element('p-countdown'), play = f.element('p-play-next');
  f.at(1650);
  assert(!card.hidden);
  assert.notEqual(f.document.activeElement, play, 'the story may still be running');
  f.key(13);
  assert(f.video.paused, 'OK pauses, it does not skip the ending');
  assert.equal(f.requests.length, 1);
  f.key(13);
  assert(!f.video.paused);
  f.key(40);
  assert.equal(f.document.activeElement, play, 'Down reaches the card');
  f.key(40);
  assert.equal(f.document.activeElement, f.element('p-stay'));
  f.at(1791);
  assert.equal(f.document.activeElement, f.element('p-stay'), 'a choice already made is kept');
  const last = await playerFixture(options);
  last.at(1650);
  last.at(1790);
  assert.equal(last.document.activeElement, last.element('p-play-next'));
  last.key(13);
  assert.equal(last.requests[1].body.episode, 2);
});

test('"Still watching?" counts its ten seconds from the answer', async () => {
  const f = await playerFixture({segments: {outro: {start: 1690, end: 1800}}, next: {season: 1, episode: 2, ready: true}});
  const opened = () => f.requests.filter(r => r.url.endsWith('open')).length;
  for (let i = 0; i < 3; i++) {
    f.at(1690);
    f.at(1700);
    await new Promise(resolve => setImmediate(resolve));
    f.video.dispatch('loadedmetadata');
    f.video.dispatch('playing');
  }
  assert.equal(opened(), 4);
  f.at(1690);
  assert.equal(f.element('p-up').textContent, 'Still watching?');
  f.at(1715);
  f.key(39);
  assert.equal(f.document.activeElement, f.element('p-stay'));
  f.at(1716);
  f.at(1725);
  assert.equal(opened(), 4, 'reaching "Watch credits" does not start the next episode');
  f.at(1726);
  assert.equal(opened(), 5);
});

test('a stream that stops early carries on from there, the title is not finished', async () => {
  const f = await playerFixture({next: {season: 1, episode: 2, ready: true}});
  f.at(600);
  f.video.dispatch('ended');
  assert(f.player.active);
  assert.deepEqual(f.requests.map(r => r.url.split('/').pop()), ['open', 'select']);
  assert.equal(f.requests[1].body.pos, 600);
});

test('a jump asked while the stream comes back is not lost', async () => {
  const f = await playerFixture({extent: 900, clock: {now: 1_000_000, frame: null}});
  const jump = async () => { f.timers.filter(t => t.delay === 600).at(-1).fn(); await new Promise(resolve => setImmediate(resolve)); };
  f.play.start = 110;
  f.at(100);
  f.key(39);
  await jump();
  assert.equal(f.requests.at(-1).body.pos, 110);
  // The new stream is attached, its first data has not arrived yet.
  f.video.paused = true;
  f.key(39);
  assert.equal(f.element('p-bubble').textContent, '02:00');
  await jump();
  assert.equal(f.requests.at(-1).body.pos, 120);
  assert.equal(f.video.paused, false, 'and the film plays on');
});

test('while scrubbing, the picture of that moment shows above its time once its sheet is there', async () => {
  const sheets = [];
  class Image { constructor() { this.naturalWidth = 0; sheets.push(this); } arrive() { this.complete = true; this.naturalWidth = 3200; this.onload(); } }
  const thumbs = {url: '/tv/thumbs/ab-1/', count: 181, every: 10, cols: 10, rows: 10, width: 320, height: 134};
  const f = await playerFixture({Image, thumbs});
  const shot = f.element('p-shot'), bar = f.element('p-scrub');
  bar.getBoundingClientRect = () => ({left: 0, width: 1000});
  shot.offsetWidth = 320;
  f.at(900);
  f.key(39);
  assert.deepEqual([sheets.length, sheets[0].src, shot.hidden], [1, '/tv/thumbs/ab-1/001.jpg', true]);
  sheets[0].arrive();
  assert.equal(shot.hidden, false);
  // 910 s is the 92nd picture: tenth line, second column.
  assert.equal(shot.style.backgroundPosition, `${1 / 9 * 100}% 100%`);
  assert.equal(shot.style.backgroundImage, 'url(/tv/thumbs/ab-1/001.jpg)');
  assert.equal(shot.style.transform, 'translate3d(345.6px,0,0)');
  assert.equal(shot.style.aspectRatio, '320/134');
  for (let i = 0; i < 10; i++) f.key(39);
  assert.deepEqual([sheets.at(-1).src, shot.hidden], ['/tv/thumbs/ab-1/002.jpg', true], 'never the picture of another moment');
  sheets.at(-1).arrive();
  assert.equal(shot.hidden, false);
  f.key(461);
  assert.equal(shot.hidden, true);
  bar.onmousemove({clientX: 2});
  assert.equal(shot.style.transform, 'translate3d(0.0px,0,0)', 'whole at the edge of the screen');
  bar.onmouseleave();
  assert.equal(shot.hidden, true);
});

test('a short wait for data does not bring the controls back', async () => {
  const f = await playerFixture();
  const shown = () => f.element('player').classList.contains('osd-on');
  assert(shown(), 'the first picture comes with them');
  f.video.dispatch('playing');
  assert(shown());
  f.key(461);
  f.video.dispatch('waiting');
  f.video.dispatch('playing');
  assert(!shown());
});

test('after OK on +10, Right moves to the next button and the jump stays ten seconds', async () => {
  const f = await playerFixture();
  f.at(100);
  f.element('p-tracks').hidden = f.element('p-forward').hidden = f.element('p-toggle').hidden = false;
  f.key(40);
  f.element('p-forward').focus();
  f.key(13);
  assert.equal(f.element('p-bubble').textContent, '01:50');
  f.key(39);
  assert.equal(f.element('p-bubble').textContent, '01:50');
  assert.equal(f.document.activeElement, f.element('p-tracks'));
});

test('direct OK on the next episode and optional movie exit', async () => {
  const f = await playerFixture({next: {season: 1, episode: 2}});
  f.at(1790);
  f.key(13);
  assert.equal(f.requests[1].body.episode, 2);
  const film = await playerFixture({type: 'movie'});
  film.at(1799);
  assert(film.player.active);
  assert.equal(film.element('p-skip').textContent, 'Finish · Back');
  film.hideOSD();
  film.key(13);
  assert(!film.player.active);
});

test('the player reports what its link really carries, and nothing when it could not measure', async () => {
  const tv = await playerFixture({download: {bytes: 1228960, seconds: 1.07}});
  assert.match(tv.requests[0].url, /^\/tv\/brand-intro\.mp4\?probe=\d+$/);
  assert.equal(tv.requests[1].body.caps.mbps, 9.2);          // the owner's TV Wi-Fi, 18 Dec 2026
  const none = await playerFixture();
  assert.equal(none.requests[0].body.caps.mbps, undefined);
  assert(!('mbps' in JSON.parse(JSON.stringify(none.requests[0].body.caps))));
});

test('a growing film gets a fresh keyframe window for every jump, never a native seek', async () => {
  const f = await playerFixture({extent: 600});
  f.at(100);
  f.key(39);                                                   // right: +10 s, inside what is buffered
  f.timers.filter(t => t.delay === 600).at(-1).fn();
  assert.equal(f.video.currentTime, 100);                      // the TV stalls inside a cut without a keyframe
  assert.deepEqual([f.requests.at(-1).url, f.requests.at(-1).body.pos, f.requests.at(-1).body.lane],
    ['/api/tv/stream/select', 110, 'A']);
});

test('on a growing film the place pointed at is announced before the jump, once', async () => {
  const f = await playerFixture({extent: 600});
  const fire = () => f.timers.filter(t => t.delay === 120).at(-1).fn();
  const asked = () => f.requests.filter(r => r.url.endsWith('/aim')).map(r => r.body.pos);
  f.at(100);
  f.key(39);
  f.key(39);
  fire();
  assert.deepEqual(asked(), [120]);
  const jump = f.timers.filter(t => t.delay === 600).at(-1);
  jump.fn();
  assert.equal(f.requests.at(-1).url.split('/').pop(), 'select');
  fire();
  assert.deepEqual(asked(), [120], 'nothing more once the jump is asked');
  const done = await playerFixture();
  done.at(100);
  done.key(39);
  assert(!done.timers.some(t => t.delay === 120), 'a finished file has everything already');
});

test('the end of an intro not downloaded yet is fetched while its button shows', async () => {
  const f = await playerFixture({segments: {intro: {start: 20, end: 120}}, extent: 300});
  f.at(25);
  f.at(26);
  const timers = f.timers.filter(t => t.delay === 120);
  assert.equal(timers.length, 1);
  timers[0].fn();
  const {pos, exact} = f.requests.at(-1).body;
  assert.deepEqual([pos, exact], [120, true]);
});

test('a clock that is not a film position is never sent', async () => {
  const f = await playerFixture();
  f.at(50);
  f.video.currentTime = NaN;
  await f.timers.filter(t => t.delay === 3000).at(-1).fn();
  assert.equal(f.requests.at(-1).url, '/api/tv/stream/beat');
  assert(!('pos' in f.requests.at(-1).body));
  f.key(461);                                                  // 1st Back hides visible HUD
  assert(f.player.active);
  assert(!f.element('player').classList.contains('osd-on'));
  f.key(461);                                                  // 2nd Back closes without a position
  assert(!f.player.active);
});

test('a starved growing film primes the same lane again instead of degrading it', async () => {
  const f = await playerFixture({extent: 80});
  f.at(70);
  f.video.dispatch('error');
  assert.deepEqual([f.requests.at(-1).body.lane, f.requests.at(-1).body.pos], ['A', 70]);
  const local = await playerFixture();
  local.at(70);
  local.video.dispatch('error');
  assert.equal(local.requests.at(-1).body.lane, 'B');          // a complete file that fails is a format problem
});

test('the hidden timeline skips updates and catches up on the first press', async () => {
  const f = await playerFixture();
  f.at(90);
  assert.equal(f.element('p-pos').textContent, '01:30');
  f.hideOSD();
  f.at(900);
  assert.equal(f.element('p-pos').textContent, '01:30');
  f.key(38);
  assert.equal(f.element('p-pos').textContent, '15:00');
  assert.equal(f.element('p-played').style.transform, 'scaleX(0.5)');
  assert.equal(f.element('p-head').style.transform, 'translate3d(50%,0,0)');
});

test('a failed playback shows recovery outside preparation and Back returns to the catalog', async () => {
  const f = await playerFixture();
  f.play.mode = 'C';
  f.video.dispatch('error');
  await new Promise(resolve => setImmediate(resolve));
  assert(f.element('p-prep').hidden);
  assert(!f.element('p-error').hidden);
  assert.equal(f.document.activeElement, f.element('p-retry'));
  f.element('p-retry').hidden = f.element('p-cancel').hidden = false;
  f.key(39);
  assert.equal(f.document.activeElement, f.element('p-cancel'));
  f.key(461);
  assert(!f.player.active);
  assert(f.element('p-error').hidden);
});

test('the first frame gets twenty seconds on a slow link before the lane is doubted', () => {
  const source = fs.readFileSync(path.join(__dirname, '../web/tv/player.js'), 'utf8');
  assert.match(source, /Date\.now\(\)-s\.attachedAt > 20000\) return recover\(\)/);
  assert.doesNotMatch(source, /\? 5000 : 15000/);
});

test('an answer too small to be timed says nothing about the link', async () => {
  const tiny = await playerFixture({download: {bytes: 2048, seconds: 0.01}});
  assert.equal(tiny.requests[1].body.caps.mbps, undefined);
});

test('LG media keys work and a failed open shows the server message', async () => {
  const f = await playerFixture();
  f.key(179);                                                  // MediaPlayPause toggles pause
  assert(f.video.paused);
  f.key(179);
  assert(!f.video.paused);
  f.element('p-error').hidden = true;
  // Trigger an error while opening a stream.
  const openFail = await (async () => {
    const nodes = new Map();
    const document = {addEventListener() {}, getElementById(id) {
      if (!nodes.has(id)) nodes.set(id, {hidden: true, style: {}, textContent: '', classList: {add(){}, remove(){}, toggle(){}, contains(){return false;}},
        focus(){}, addEventListener(){}, insertAdjacentHTML(){}, removeAttribute(){}, load(){}, pause(){}, querySelector(){return this;}});
      return nodes.get(id);
    }};
    document.body = document.getElementById('body');
    const sandbox = {window: {addEventListener(){}}, document, navigator: {userAgent: 'fixture', sendBeacon: () => true},
      crypto: require('node:crypto').webcrypto, clearTimeout(){}, clearInterval(){}, setInterval(){}, setTimeout(){}};
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../web/tv/player.js'), 'utf8'), sandbox);
    const p = sandbox.window.createSpectrePlayer({
      api: async () => ({ok: false, data: {error: 'This movie is missing.'}}),
      icon: () => '', restore() {}, toast() {},
    });
    await p.open({id: 1, media_type: 'movie', title: 'Test'}, {}, {});
    return nodes.get('p-stats').textContent;
  })();
  assert.equal(openFail, 'This movie is missing.');
});

test('skip intro uses instant native seek when destination is already buffered and works on opening OSD', async () => {
  const f = await playerFixture({segments: {intro: {start: 0, end: 13}}, extent: 400});
  f.video.buffered = {length: 1, start: () => 0, end: () => 24};
  f.at(2);
  // Opening OSD is still on, yet p-skip received focus so pressing OK passes the intro immediately.
  assert.equal(f.document.activeElement, f.element('p-skip'));
  const beforeCalls = f.requests.length;
  f.key(13);
  assert.equal(f.video.currentTime, 13);
  assert.equal(f.requests.length, beforeCalls); // Zero POST /select reload!
});

test('2-row OSD D-pad nav, immediate pointer scrub seek and atomic close_prev on next()', async () => {
  const f = await playerFixture({segments: {outro: {start: 1690, end: 1800}}, next: {season: 1, episode: 2, ready: true, name: 'Two'}});
  f.element('p-back').hidden = f.element('p-rewind').hidden = f.element('p-toggle').hidden = f.element('p-forward').hidden = f.element('p-tracks').hidden = false;
  f.at(100);
  f.key(40); // Down enters #p-controls on p-toggle
  assert.equal(f.document.activeElement, f.element('p-toggle'));
  f.key(39); // Right -> p-forward
  assert.equal(f.document.activeElement, f.element('p-forward'));
  f.key(38); // Up returns to timeline scrub mode
  assert.equal(f.document.activeElement, f.video);
  // Pointer click on #p-scrub seeks immediately (0 ms debounce).
  f.element('p-scrub').getBoundingClientRect = () => ({left: 0, width: 1800});
  f.element('p-scrub').onclick({clientX: 450});
  assert.equal(f.video.currentTime, 450);
  // Next episode passes close_prev with ended=true atomically inside POST /open.
  f.at(1690);
  f.key(13);
  const nextReq = f.requests.at(-1);
  assert.equal(nextReq.body.episode, 2);
  assert.equal(nextReq.body.close_prev.ended, true);
  assert.equal(nextReq.body.close_prev.sid, 'session');
});

test('stable device id is sent on open and 410 taken closes cleanly with clear message without redundant stop', async () => {
  const vm = require('node:vm'), fs = require('node:fs'), path = require('node:path');
  const toasts = [], calls = [], beacons = [];
  const store = new Map();
  const nodes = new Map();
  const make = id => ({
    id, hidden: false, textContent: '', innerHTML: '', value: '',
    style: {setProperty(){}}, dataset: {},
    classList: {add(){}, remove(){}, toggle(){}, contains: () => false},
    setAttribute(){}, removeAttribute(){}, focus(){}, insertAdjacentHTML(){},
    addEventListener(){}, removeEventListener(){}, querySelector: () => null, querySelectorAll: () => [],
    getBoundingClientRect: () => ({left: 0, width: 100}),
  });
  const document = {
    activeElement: null, hidden: false, addEventListener(){},
    getElementById(id) { if (!nodes.has(id)) nodes.set(id, make(id)); return nodes.get(id); },
  };
  document.body = document.getElementById('body');
  const video = document.getElementById('screen');
  video.canPlayType = () => 'probably';
  video.play = () => Promise.resolve();
  video.pause = () => {};
  video.load = () => {};
  video.buffered = {length: 0};
  video.paused = false;
  let scheduledPoll = null;
  const sandbox = {
    window: {
      addEventListener(){},
      sessionStorage: {getItem: k => store.get(k) || null, setItem: (k, v) => store.set(k, String(v))},
    },
    document,
    navigator: {userAgent: 'fixture', sendBeacon: (url, body) => { beacons.push({url, body}); return true; }},
    crypto: require('node:crypto').webcrypto,
    clearTimeout(){}, clearInterval(){}, setInterval: () => 1,
    setTimeout: (fn, ms) => { if (ms === 3000) scheduledPoll = fn; return 1; },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../web/tv/player.js'), 'utf8'), sandbox);
  let beatTaken = false;
  const p = sandbox.window.createSpectrePlayer({
    api: async (url, opts) => {
      calls.push({url, body: opts && opts.body});
      if (url.endsWith('/open')) {
        return {ok: true, status: 200, data: {sid: 's1', phase: 'ready', play: {mode: 'A', url: '/m/s1/v1/file.mp4', duration: 120, start: 0, t0: 0, audio_sel: 0, sub_sel: -1, audio: [], subs: []}}};
      }
      if (url.endsWith('/beat') && beatTaken) {
        return {ok: false, status: 410, data: {ok: false, code: 'taken', error: 'Playback resumed on another device.'}};
      }
      return {ok: true, status: 200, data: {sid: 's1', phase: 'ready'}};
    },
    icon: () => '', restore() {}, toast(msg, kind, dur) { toasts.push({msg, kind, dur}); },
  });
  await p.open({id: 10, media_type: 'movie', title: 'Film'}, {}, {});
  assert.ok(calls[0].body.device && calls[0].body.device.startsWith('web-'));
  beatTaken = true;
  assert.ok(scheduledPoll);
  await scheduledPoll();
  assert.equal(p.active, false);
  assert.equal(beacons.length, 0);
  assert.equal(toasts.at(-1).msg, 'Playback resumed on another device.');
  assert.equal(toasts.at(-1).dur, 8000);
});

async function domPlayerFixture({webos = false, app = null, userAgent = null, vtt = null, savedVolume = null,
    audio = [], subs = [], audio_sel = 0, sub_sel = -1, Image = class { complete = true; naturalWidth = 1; }} = {}) {
  const byId = new Map(), requests = [], docEvents = {}, localStore = new Map();
  if (savedVolume != null) localStore.set('spectre_volume', String(savedVolume));
  function makeNode(tag = 'div', id = '') {
    const classes = new Set(), attrs = new Map(), events = {};
    const node = {
      tagName: tag.toUpperCase(), _id: id, hidden: false, children: [], textContent: '', value: '',
      currentTime: 0, videoWidth: 1920, paused: false, volume: 1, muted: false,
      buffered: {length: 0}, seekable: {length: 0},
      style: {props: {}, setProperty(k, v) { this.props[k] = v; }},
      classList: {
        add: k => classes.add(k), remove: k => classes.delete(k),
        contains: k => classes.has(k), toggle: (k, v) => v ? classes.add(k) : classes.delete(k),
      },
      get id() { return node._id; },
      set id(val) { node._id = val; if (val) byId.set(val, node); },
      setAttribute(k, v) { attrs.set(k, String(v)); },
      getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
      appendChild(child) {
        node.children.push(child);
        if (child._id) byId.set(child._id, child);
        return child;
      },
      focus() { document.activeElement = node; },
      click() { if (typeof node.onclick === 'function') node.onclick(); },
      addEventListener(k, f) { (events[k] = events[k] || []).push(f); },
      dispatch(k, ev) { for (const f of (events[k] || [])) f(ev); },
      insertAdjacentHTML() {}, removeAttribute() {}, load() {}, canPlayType() { return ''; },
      play() { node.paused = false; }, pause() { node.paused = true; },
      querySelector(sel) {
        if (sel === '[aria-pressed=true]') return findIn(node, n => n.getAttribute('aria-pressed') === 'true');
        if (sel.startsWith('#')) return findIn(node, n => n._id === sel.slice(1));
        if (sel.startsWith('.')) return findIn(node, n => (n.className || '').split(/\s+/).includes(sel.slice(1)));
        const attrMatch = sel.match(/^\[([^=\]]+)="([^"]*)"\]$/);
        if (attrMatch) return findIn(node, n => n.getAttribute(attrMatch[1]) === attrMatch[2]);
        return node._slots && node._slots[sel] || null;
      },
    };
    if (id) byId.set(id, node);
    return node;
  }
  function findIn(rootNode, pred) {
    for (const c of rootNode.children) {
      if (pred(c)) return c;
      const found = findIn(c, pred);
      if (found) return found;
    }
    return null;
  }
  const baseIds = [
    'body', 'player', 'screen', 'p-subs', 'p-pics', 'p-pics-high', 'p-pics-low', 'p-osd', 'p-controls', 'p-back', 'p-rewind', 'p-toggle',
    'p-forward', 'p-tracks', 'p-next', 'p-filler', 'p-filler-label', 'p-prep', 'p-prep-title', 'p-prep-ep', 'p-prep-back', 'p-busy',
    'p-error', 'p-retry', 'p-stats', 'p-cancel', 'p-skip', 'p-countdown',
    'p-play-next', 'p-stay', 'p-up', 'p-next-title', 'p-ready', 'p-toast', 'p-drawer', 'p-scrub',
    'p-bubble', 'p-shot', 'p-buffered', 'p-played', 'p-head', 'p-pos', 'p-remaining', 'p-duration', 'p-title',
    'p-episode', 'p-badges', 'p-ends', 'p-clock',
  ];
  for (const id of baseIds) makeNode('div', id);
  for (const id of ['player', 'p-prep', 'p-busy', 'p-error', 'p-skip', 'p-countdown', 'p-ready', 'p-toast', 'p-drawer', 'p-bubble', 'p-next']) {
    byId.get(id).hidden = true;
  }
  const painted = [], canvases = [byId.get('p-pics-high'), byId.get('p-pics-low')];
  for (const canvas of canvases) {
    canvas.getContext = () => ({drawImage: (image, ...box) => painted.push([canvas.id, image.src.split(',')[1], ...box.map(Math.round)])});
  }
  const drawer = byId.get('p-drawer');
  Object.defineProperty(drawer, 'innerHTML', {
    get() { return drawer._html || ''; },
    set(html) {
      drawer._html = html;
      drawer.children = [];
      drawer._slots = {};
      if (!html) return;
      const closeBtn = makeNode('button');
      closeBtn.className = 'p-drawer-close';
      const colAudio = makeNode('div'); colAudio.setAttribute('data-col', 'audio');
      const colSubs = makeNode('div'); colSubs.setAttribute('data-col', 'subs');
      const foot = makeNode('div'); foot.className = 'p-drawer-foot';
      const rowSize = makeNode('div'); rowSize.setAttribute('data-row', 'size');
      const rowSync = makeNode('div'); rowSync.setAttribute('data-row', 'sync');
      foot.appendChild(rowSize);
      foot.appendChild(rowSync);
      drawer.appendChild(closeBtn);
      drawer.appendChild(colAudio);
      drawer.appendChild(colSubs);
      drawer.appendChild(foot);
      drawer._slots = {
        '.p-drawer-close': closeBtn, '[data-col="audio"]': colAudio, '[data-col="subs"]': colSubs,
        '.p-drawer-foot': foot, '[data-row="size"]': rowSize, '[data-row="sync"]': rowSync,
      };
    },
  });
  let fsEl = null, fsRequests = 0, fsExits = 0;
  const root = byId.get('player');
  root.requestFullscreen = () => {
    fsRequests++;
    fsEl = root;
    for (const f of (docEvents.fullscreenchange || [])) f();
    return Promise.resolve();
  };
  const document = {
    body: byId.get('body'),
    activeElement: null,
    get fullscreenElement() { return fsEl; },
    exitFullscreen() {
      fsExits++;
      fsEl = null;
      for (const f of (docEvents.fullscreenchange || [])) f();
      return Promise.resolve();
    },
    addEventListener(k, f) { (docEvents[k] = docEvents[k] || []).push(f); },
    getElementById: id => byId.get(id) || null,
    createElement: tag => makeNode(tag),
  };
  const window = {
    addEventListener() {},
    localStorage: {
      getItem: k => localStore.has(k) ? localStore.get(k) : null,
      setItem: (k, v) => { localStore.set(k, String(v)); },
    },
  };
  if (webos) window.webOSSystem = {};
  if (app) window.spectreAndroidApp = app;
  const sandbox = {
    window, document,
    navigator: {userAgent: userAgent || (webos ? 'Web0S' : 'Mozilla/5.0 Macintosh Chrome'), sendBeacon: () => true},
    crypto: require('node:crypto').webcrypto,
    Image,
    clearTimeout() {}, clearInterval() {}, setInterval() {}, setTimeout() {},
    fetch: async url => {
      requests.push({url});
      if (vtt != null && url.includes('.vtt')) return {ok: true, text: async () => vtt};
      return {ok: false, text: async () => ''};
    },
  };
  vm.createContext(sandbox);
  if (app) {
    document.documentElement = makeNode('html');
    const screen = byId.get('screen');
    screen.dispatchEvent = event => screen.dispatch(event.type, event);
    Object.assign(sandbox, {URL, Event, Element: class {}, location: {href: 'http://media:8092/tv/'}, performance: {now: () => app.clock}});
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../web/tv/android.js'), 'utf8'), sandbox);
  }
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../web/tv/player.js'), 'utf8'), sandbox);
  const play = {
    duration: 1800, segments: {}, next: null, mode: 'A', start: 0, t0: 0, url: '/test.mp4',
    sub_url: '/subs/', audio, subs, audio_sel, sub_sel, progressive: false, native_audio: !!app,
  };
  const player = window.createSpectrePlayer({
    api: async (url, {body} = {}) => {
      requests.push({url, body});
      return {ok: true, data: {sid: 'session', phase: 'ready', extent_t: 1800, play}};
    },
    icon: () => '', title() {}, restore() {}, toast() {},
  });
  const video = byId.get('screen');
  async function openAndStart(id = 1) {
    await player.open({id, media_type: 'tv', title: 'Fixture'}, {season: 1, episode: id}, {});
    video.dispatch('loadedmetadata');
    video.dispatch('playing');
    await new Promise(resolve => setImmediate(resolve));
  }
  function at(t) { video.currentTime = t; video.dispatch('timeupdate'); }
  function press(ev) {
    let prevented = false;
    player.onKey({preventDefault() { prevented = true; }, ...ev});
    return prevented;
  }
  return {
    player, video, root, byId, document, docEvents, requests, localStore, play, openAndStart, at, press, painted, window,
    get sizes() { return canvases.map(c => [c.width, c.height]); },
    get fsRequests() { return fsRequests; },
    get fsExits() { return fsExits; },
  };
}

test('subtitle offset (+0.5s / -0.5s) shifts rendered cue timing immediately without /select and resets on new episode', async () => {
  const vtt = [
    'WEBVTT',
    '',
    '00:00:10.000 --> 00:00:12.000',
    'Hello',
    '',
    '00:00:13.000 --> 00:00:15.000',
    'Hi',
  ].join('\n');
  const f = await domPlayerFixture({
    vtt,
    audio: [{i: 0, language: 'en', label: 'English', title: 'Original', sub_sel: 0}],
    subs: [{i: 0, label: 'Spanish'}],
    audio_sel: 0,
    sub_sel: 0,
  });
  await f.openAndStart(1);
  f.at(10.2);
  assert.equal(f.byId.get('p-subs').textContent, 'Hello');

  // Open drawer and navigate via D-pad to +0.25 s inside .p-drawer-foot
  f.press({keyCode: 460});
  assert.equal(f.byId.get('p-drawer').hidden, false);
  const minusBtn = f.byId.get('p-sub-minus');
  const resetBtn = f.byId.get('p-sub-offset');
  const plusBtn = f.byId.get('p-sub-plus');
  assert.ok(minusBtn && resetBtn && plusBtn);
  assert.equal(resetBtn.textContent, '0.00 s');

  // D-pad Down from audio -> footRow[0] (Normal), Right x4 -> +0.25 s
  f.press({keyCode: 40});
  f.press({keyCode: 39});
  f.press({keyCode: 39});
  assert.equal(f.document.activeElement, minusBtn);
  f.press({keyCode: 39});
  assert.equal(f.document.activeElement, resetBtn);
  f.press({keyCode: 39});
  assert.equal(f.document.activeElement, plusBtn);

  // Apply +0.5s via two Enter presses on +0.25 s (drawer stays open)
  f.press({keyCode: 13});
  f.press({keyCode: 13});
  assert.equal(f.byId.get('p-drawer').hidden, false);
  assert.equal(resetBtn.textContent, '+0.50 s');
  // Cue [10.0..12.0] delayed by +0.5s -> now [10.5..12.5], so hidden at 10.2 and visible at 10.6 & 12.3
  assert.equal(f.byId.get('p-subs').textContent, '');
  f.at(10.6);
  assert.equal(f.byId.get('p-subs').textContent, 'Hello');
  f.at(12.3);
  assert.equal(f.byId.get('p-subs').textContent, 'Hello');

  // Close drawer and advance subtitles to -0.5s with '[' shortcut (4 x -0.25s)
  f.press({keyCode: 27});
  assert.equal(f.byId.get('p-drawer').hidden, true);
  for (let i = 0; i < 4; i++) f.press({key: '['});
  assert.equal(f.byId.get('p-toast').textContent, 'Subtitle delay −0.50 s');
  // Cue [13.0..15.0] advanced by -0.5s -> now [12.5..14.5], so visible immediately at 12.7
  f.at(12.7);
  assert.equal(f.byId.get('p-subs').textContent, 'Hi');

  // Clicking offset readout resets to 0 immediately
  f.press({keyCode: 460});
  f.byId.get('p-sub-offset').click();
  assert.equal(f.byId.get('p-sub-offset').textContent, '0.00 s');
  assert.equal(f.byId.get('p-subs').textContent, '');

  // ']' shortcut also delays live with toast and clamps at +3.00 s
  f.press({keyCode: 27});
  for (let i = 0; i < 16; i++) f.press({key: ']'});
  assert.equal(f.byId.get('p-toast').textContent, 'Subtitle delay +3.00 s');

  // Zero /select calls issued during all subtitle sync adjustments
  assert.equal(f.requests.some(r => r.url && r.url.endsWith('/select')), false);

  // Opening a new episode resets subOffset back to 0 (1st Back hides HUD, 2nd Back closes)
  f.press({keyCode: 461});
  f.press({keyCode: 461});
  await f.openAndStart(2);
  f.press({keyCode: 460});
  assert.equal(f.byId.get('p-sub-offset').textContent, '0.00 s');
});

test('desktop (!webos) injects volume/fullscreen controls and shortcuts while webOS omits them', async () => {
  const desk = await domPlayerFixture({webos: false, savedVolume: '0.6'});
  const controls = desk.byId.get('p-controls');
  const mute = desk.byId.get('p-mute');
  const vol = desk.byId.get('p-vol');
  const fsBtn = desk.byId.get('p-fullscreen');
  assert.ok(mute && vol && fsBtn, 'desktop must inject #p-mute, #p-vol and #p-fullscreen');
  assert.ok(controls.querySelector('#p-mute') === mute);
  assert.ok(controls.querySelector('#p-vol') === vol);
  assert.ok(controls.querySelector('#p-fullscreen') === fsBtn);
  assert.equal(desk.video.volume, 0.6);
  assert.equal(vol.value, '60');

  await desk.openAndStart(1);

  // Space toggles play/pause cleanly with preventDefault
  assert.equal(desk.video.paused, false);
  const prevented = desk.press({key: ' '});
  assert.equal(prevented, true);
  assert.equal(desk.video.paused, true);
  desk.press({keyCode: 32});
  assert.equal(desk.video.paused, false);

  // 'm' / 'M' toggles mute with toast
  desk.press({key: 'm'});
  assert.equal(desk.video.muted, true);
  assert.equal(desk.byId.get('p-toast').textContent, 'Muted');
  desk.press({key: 'M'});
  assert.equal(desk.video.muted, false);
  assert.equal(desk.byId.get('p-toast').textContent, 'Sound on');

  // Volume slider input persists volume safely to localStorage['spectre_volume']
  vol.value = '75';
  vol.oninput();
  assert.equal(desk.video.volume, 0.75);
  assert.equal(desk.localStore.get('spectre_volume'), '0.75');

  // '+' / '-' and wheel adjust volume by ±5% with toast
  desk.press({key: '+'});
  assert.equal(desk.video.volume, 0.8);
  assert.equal(desk.byId.get('p-toast').textContent, 'Volume 80%');
  desk.press({key: '-'});
  assert.equal(desk.video.volume, 0.75);
  assert.equal(desk.byId.get('p-toast').textContent, 'Volume 75%');
  desk.root.dispatch('wheel', {deltaY: 100, preventDefault() {}});
  assert.equal(desk.video.volume, 0.7);
  assert.equal(desk.byId.get('p-toast').textContent, 'Volume 70%');

  // 'f' and double-click on <video> toggle fullscreen on #player
  desk.press({key: 'f'});
  assert.equal(desk.fsRequests, 1);
  assert.equal(desk.document.fullscreenElement, desk.root);
  desk.video.dispatch('dblclick', {preventDefault() {}});
  assert.equal(desk.fsExits, 1);
  assert.equal(desk.document.fullscreenElement, null);

  // ArrowDown / ArrowUp stay dedicated to 2-row OSD nav and never alter volume
  const volBeforeArrows = desk.video.volume;
  desk.press({keyCode: 40});
  assert.equal(desk.document.activeElement, desk.byId.get('p-toggle'));
  desk.press({keyCode: 38});
  assert.equal(desk.document.activeElement, desk.video);
  assert.equal(desk.video.volume, volBeforeArrows);

  // LG webOS (webos: true) omits desktop-only volume/fullscreen chrome and shortcuts
  const tv = await domPlayerFixture({webos: true, savedVolume: '0.4'});
  assert.equal(tv.document.getElementById('p-mute'), null);
  assert.equal(tv.document.getElementById('p-vol'), null);
  assert.equal(tv.document.getElementById('p-fullscreen'), null);
  assert.equal(tv.video.volume, 1);
  await tv.openAndStart(1);
  tv.press({key: 'm'});
  tv.press({key: 'f'});
  tv.press({key: '-'});
  assert.equal(tv.video.muted, false);
  assert.equal(tv.video.volume, 1);
  assert.equal(tv.fsRequests, 0);
});

test('LG webOS native audio matching prevents reordered audioTracks from swapping Main and Original', async () => {
  const tv = await domPlayerFixture({
    webos: true,
    audio_sel: 1,
    sub_sel: -1,
    audio: [
      {i: 1, label: 'Spanish (Main) · 5.1', title: 'Main', language: 'es', codec: 'eac3', native_default: true, sub_sel: -1},
      {i: 0, label: 'English (Original) · 5.1', title: 'Original', language: 'en', codec: 'eac3', native_default: false, sub_sel: 1},
    ],
    subs: [{i: 1, label: 'Spanish', language: 'es', forced: false}],
  });
  tv.play.native_audio = true;
  // Exact LG webOS MKV reordering: default=1 (Main) placed at audioTracks[0], Original at [1], Commentary at [2], labels stripped.
  tv.video.audioTracks = [
    {language: 'spa', label: '', enabled: true},
    {language: 'eng', label: '', enabled: false},
    {language: 'spa', label: '', enabled: false},
  ];
  await tv.openAndStart(1);
  const selectCalls = () => tv.requests.filter(r => r.url && r.url.endsWith('/select')).map(r => r.body);
  // 1. Initial load must keep audioTracks[0] (Main) enabled, NEVER flip to [1] (Original)!
  assert.equal(tv.video.audioTracks[0].enabled, true);
  assert.equal(tv.video.audioTracks[1].enabled, false);
  assert.equal(selectCalls().length, 0);

  // 2. Open track drawer and switch to Original (i=0): unique language 'eng' enables audioTracks[1].
  tv.byId.get('p-tracks').onclick();
  const audioBtns = tv.byId.get('p-drawer')._slots['[data-col="audio"]'].children;
  const englishBtn = audioBtns.find(b => b.textContent && b.textContent.startsWith('English'));
  assert.ok(englishBtn);
  englishBtn.onclick();
  assert.equal(tv.video.audioTracks[0].enabled, false);
  assert.equal(tv.video.audioTracks[1].enabled, true);
  assert.equal(selectCalls().length, 0);

  // 3. Switch back to Main (i=1): two unlabeled 'spa' tracks exist -> must NOT guess; falls back to Lane B remux!
  tv.byId.get('p-tracks').onclick();
  const spanishBtn = tv.byId.get('p-drawer')._slots['[data-col="audio"]'].children.find(b => b.textContent && b.textContent.startsWith('Spanish (Main)'));
  assert.ok(spanishBtn);
  spanishBtn.onclick();
  await new Promise(r => setImmediate(r));
  const calls = selectCalls();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].lane, 'B');
  assert.equal(calls[0].audio, 1);
});

test('random_seek unlocks forward timeline click and Skip Intro beyond downloaded prefix', async () => {
  const tv = await domPlayerFixture({webos: true});
  tv.video.canPlayType = () => 'probably';
  tv.play.mode = 'B';
  tv.play.progressive = true;
  tv.play.random_seek = true;
  tv.play.duration = 3600;
  tv.play.segments = {intro: {start: 5, end: 95}};
  await tv.openAndStart(1);
  // Simulate only 40s downloaded so far (extent_t = 40), while intro ends at 95s.
  tv.video.currentTime = 10;
  tv.video.dispatch('timeupdate');
  const skipBtn = tv.byId.get('p-skip');
  assert.equal(skipBtn.hidden, false);
  skipBtn.onclick();
  await new Promise(r => setImmediate(r));
  const calls = tv.requests.filter(r => r.url && r.url.endsWith('/select')).map(r => r.body);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].pos, 95);
});

test('server-side random seek updates timeline UI immediately and shows #p-busy spinner without loading toast', async () => {
  const tv = await domPlayerFixture({webos: false});
  tv.video.canPlayType = () => 'probably';
  tv.play.mode = 'C';
  tv.play.progressive = true;
  tv.play.random_seek = true;
  tv.play.duration = 2571;
  await tv.openAndStart(1);
  tv.video.currentTime = 20;
  tv.video.dispatch('timeupdate');
  assert.equal(tv.byId.get('p-pos').textContent, '00:20');
  assert.equal(tv.byId.get('p-busy').hidden, true);

  // Click at 15:00 (900 / 2571): UI jumps to 15:00 immediately and shows clean #p-busy spinner with zero Video loaded toast!
  const scrub = tv.byId.get('p-scrub');
  scrub.getBoundingClientRect = () => ({left: 0, width: 2571});
  scrub.onclick({clientX: 900});
  assert.equal(tv.byId.get('p-pos').textContent, '15:00');
  assert.equal(tv.byId.get('p-busy').hidden, false);
  assert.equal(tv.byId.get('p-toast').hidden, true);
  assert.doesNotMatch(tv.byId.get('p-toast').textContent, /Video loaded/i);

  // A transient progressive Lane C error (even with extent >= pos + 20) must retry /select, never fail immediately!
  const selectBefore = tv.requests.filter(r => r.url && r.url.endsWith('/select')).length;
  tv.play.t0 = 900;
  tv.play.start = 900;
  await new Promise(r => setImmediate(r));
  tv.video.dispatch('playing');
  assert.equal(tv.byId.get('p-busy').hidden, true);
  tv.video.dispatch('error');
  await new Promise(r => setImmediate(r));
  assert.equal(tv.byId.get('p-error').hidden, true);
  assert.ok(tv.requests.filter(r => r.url && r.url.endsWith('/select')).length > selectBefore);

  // loadeddata hides #p-busy cleanly, fail() hides #p-busy cleanly.
  tv.video.dispatch('loadedmetadata');
  tv.video.dispatch('loadeddata');
  assert.equal(tv.byId.get('p-busy').hidden, true);
  scrub.onclick({clientX: 1200});
  assert.equal(tv.byId.get('p-busy').hidden, false);
  await new Promise(r => setImmediate(r));
  tv.play.progressive = false;
  for (let i = 0; i < 3 && tv.byId.get('p-error').hidden; i++) { // Lane C, complete file: two more tries, then fail()
    tv.video.dispatch('error');
    await new Promise(r => setImmediate(r));
  }
  assert.equal(tv.byId.get('p-error').hidden, false);
  assert.equal(tv.byId.get('p-busy').hidden, true);
});

test('#p-busy replaces track-switch toast, never doubles with #p-prep, and clears on pause/close/autoplay NotAllowedError', async () => {
  const tv = await domPlayerFixture({
    webos: true,
    audio_sel: 0,
    audio: [
      {i: 0, language: 'es', label: 'Spanish', title: 'Main', codec: 'aac', sub_sel: -1},
      {i: 1, language: 'en', label: 'English', title: 'Original', codec: 'aac', sub_sel: -1},
    ],
  });
  tv.video.canPlayType = () => 'probably';
  tv.play.mode = 'B';
  tv.play.progressive = true;
  // Before playback starts (#p-prep visible), a Lane B -> Lane C fallback must NOT show #p-busy (no double spinner).
  await tv.player.open({id: 9, media_type: 'movie', title: 'Spinner Gate'}, {}, {});
  tv.video.error = {code: 3};
  tv.video.dispatch('error');
  assert.equal(tv.byId.get('p-prep').hidden, false);
  assert.equal(tv.byId.get('p-busy').hidden, true);
  await new Promise(r => setImmediate(r));
  tv.video.error = null;
  tv.video.dispatch('loadedmetadata');
  tv.video.dispatch('playing');
  assert.equal(tv.byId.get('p-prep').hidden, true);
  assert.equal(tv.byId.get('p-busy').hidden, true);

  // Mid-playback audio switch shows #p-busy with zero "Switching tracks…" toast.
  tv.byId.get('p-tracks').onclick();
  const englishBtn = tv.byId.get('p-drawer')._slots['[data-col="audio"]'].children
    .find(b => b.textContent && b.textContent.startsWith('English'));
  assert.ok(englishBtn);
  englishBtn.onclick();
  assert.equal(tv.byId.get('p-busy').hidden, false);
  assert.equal(tv.byId.get('p-toast').hidden, true);
  assert.doesNotMatch(tv.byId.get('p-toast').textContent, /Switching/i);

  // Autoplay block (NotAllowedError) clears #p-busy and surfaces the OK prompt.
  tv.video.play = () => Promise.reject(Object.assign(new Error('blocked'), {name: 'NotAllowedError'}));
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  assert.equal(tv.byId.get('p-busy').hidden, true);
  assert.equal(tv.byId.get('p-toast').hidden, false);
  assert.match(tv.byId.get('p-toast').textContent, /OK to play/);

  // Pause clears #p-busy cleanly (e.g. user pauses while buffering).
  tv.video.play = () => { tv.video.paused = false; };
  tv.video.paused = false;
  tv.byId.get('p-tracks').onclick();
  const englishBtn2 = tv.byId.get('p-drawer')._slots['[data-col="audio"]'].children
    .find(b => b.textContent && b.textContent.startsWith('English'));
  englishBtn2.onclick();
  assert.equal(tv.byId.get('p-busy').hidden, false);
  await new Promise(r => setImmediate(r));
  tv.video.paused = true;
  tv.video.dispatch('pause');
  assert.equal(tv.byId.get('p-busy').hidden, true);

  // Close hides #p-busy cleanly even if a track switch/seek was in progress.
  tv.video.paused = false;
  tv.byId.get('p-tracks').onclick();
  const englishBtn3 = tv.byId.get('p-drawer')._slots['[data-col="audio"]'].children
    .find(b => b.textContent && b.textContent.startsWith('English'));
  englishBtn3.onclick();
  assert.equal(tv.byId.get('p-busy').hidden, false);
  tv.byId.get('p-back').onclick();
  assert.equal(tv.player.active, false);
  assert.equal(tv.byId.get('p-busy').hidden, true);
});

test('hard Lane B decode error before playback starts degrades immediately to Lane C', async () => {
  const tv = await domPlayerFixture({webos: true});
  tv.video.canPlayType = () => 'probably';
  tv.play.mode = 'B';
  tv.play.progressive = true;
  await tv.player.open({id: 5, media_type: 'movie', title: 'Decode Fail'}, {}, {});
  // Do NOT dispatch playing (started === false); simulate MEDIA_ERR_DECODE (code 3).
  tv.video.error = {code: 3};
  tv.video.dispatch('error');
  await new Promise(r => setImmediate(r));
  const selects = tv.requests.filter(r => r.url && r.url.endsWith('/select')).map(r => r.body);
  assert.equal(selects.length, 1);
  assert.equal(selects[0].lane, 'C');
});

test('closeDrawer syncs focus with osdNav=false, scrub clears osdNav, and LG Pause key (19) pauses cleanly', async () => {
  const f = await domPlayerFixture({
    webos: true,
    audio: [{i: 0, language: 'es', label: 'Spanish', title: 'Main'}],
    subs: [],
  });
  await f.openAndStart(1);
  // Enter OSD nav (Down), then scrub (not possible while osdNav unless scrub called via rewind btn)
  f.press({keyCode: 40});
  assert.equal(f.document.activeElement, f.byId.get('p-toggle'));
  // Click rewind button while osdNav was true -> scrub() clears osdNav so subsequent Left/Right scrub instead of navigating OSD
  f.byId.get('p-rewind').onclick();
  assert.equal(f.byId.get('p-bubble').hidden, false);
  f.press({keyCode: 27}); // cancel scrub
  // Open drawer and close via Back -> focus returns to <video> so osdNav=false matches activeElement
  f.press({keyCode: 460});
  assert.equal(f.byId.get('p-drawer').hidden, false);
  f.press({keyCode: 461});
  assert.equal(f.byId.get('p-drawer').hidden, true);
  assert.equal(f.document.activeElement, f.video);
  // LG Pause key (19) pauses cleanly
  assert.equal(f.video.paused, false);
  f.press({keyCode: 19});
  assert.equal(f.video.paused, true);
});

test('SDH cleaner strips [sound cues], speaker brackets, and parentheticals on SDH tracks without harming dialogue', async () => {
  const vtt = [
    'WEBVTT',
    '',
    '00:00:01.000 --> 00:00:03.000',
    '[upbeat music]',
    '',
    '00:00:04.000 --> 00:00:06.000',
    '[recording]: The girl left.',
    '',
    '00:00:07.000 --> 00:00:09.000',
    '(sigh)',
    '',
    '00:00:10.000 --> 00:00:12.000',
    '- [sigh]',
    '- Shall we go?',
    '',
    '00:00:13.000 --> 00:00:15.000',
    '- Are you coming?',
    '- Yes, right away.',
    '',
    '00:00:16.000 --> 00:00:18.000',
    '♪ ♫',
  ].join('\n');

  const f = await domPlayerFixture({
    webos: true,
    audio: [{i: 0, language: 'en', label: 'English', title: 'Original', sub_sel: 0}],
    subs: [{i: 0, language: 'es', sdh: true, forced: false, label: 'Spanish · SDH'}],
    audio_sel: 0,
    sub_sel: 0,
    vtt,
  });
  await f.openAndStart(1);
  const rendered = [];
  for (const t of [2, 5, 8, 11, 14, 17]) {
    f.at(t);
    rendered.push(f.byId.get('p-subs').textContent);
  }
  assert.deepEqual(rendered, [
    '',
    'The girl left.',
    '',
    'Shall we go?',
    '- Are you coming?\n- Yes, right away.',
    '',
  ]);
});

test('subtitle cleaning keeps signs, places and ordinary brackets', () => {
  const source = fs.readFileSync(path.join(__dirname, '../web/tv/player.js'), 'utf8');
  const slice = (from, to) => source.slice(source.indexOf(from), source.indexOf(to));
  const clean = new Function('localStorage', slice('function stripSdhEnabled()', 'function trackKind(') +
    slice('function cleanCue(', 'async function subtitles(') + 'return cleanCue;')({getItem: () => null});
  const full = {}, sdh = {sdh: true}, forced = {forced: true};
  for (const [kind, raw, expected] of [
    [forced, '[EMERGENCY EXIT]', '[EMERGENCY EXIT]'],
    [full, '[London, 1945]', '[London, 1945]'],
    [full, 'MAYA [off] : Hello', 'MAYA : Hello'],
    [full, '[in Czech]\nWhere is he?', 'Where is he?'],
    [full, '- No.\n- [He laughs]', 'No.'],
    [full, 'The (real) culprit', 'The (real) culprit'],
    [sdh, 'The (real) culprit', 'The (real) culprit'],
    [sdh, '[OMINOUS\nMUSIC]', ''],
    [sdh, '- (She laughs)\n- Stop.', 'Stop.'],
    [sdh, 'I don’t know. (sigh)', 'I don’t know.'],
    [sdh, '(Soft music)\nMAYA : Come here!', 'MAYA : Come here!'],
  ]) assert.equal(clean(raw, kind), expected, raw);
});

test('two tracks that read the same are told apart by the name their file gives them', async () => {
  const tv = await domPlayerFixture({
    webos: true, audio_sel: 0, sub_sel: -1,
    audio: [{i: 0, language: 'es', label: 'Spanish (Main) · 5.1', title: 'ES Main DDP 5.1', codec: 'eac3', sub_sel: -1},
      {i: 1, language: 'en', label: 'English (Original) · 5.1', title: 'ENG Original AC3 5.1', codec: 'ac3', sub_sel: 0}],
    subs: [{i: 0, language: 'es', label: 'Spanish', title: 'Full'}, {i: 1, language: 'es', label: 'Spanish', title: 'Dub'},
      {i: 2, language: 'es', forced: true, label: 'Spanish · Forced', title: 'ES Forced SRT'}],
  });
  await tv.openAndStart(1);
  tv.byId.get('p-tracks').onclick();
  const column = name => tv.byId.get('p-drawer')._slots['[data-col="' + name + '"]'].children.map(b => b.textContent).filter(Boolean);
  assert.deepEqual(column('audio'), ['Spanish (Main) · 5.1', 'English (Original) · 5.1']);
  assert.deepEqual(column('subs'), ['Off', 'Spanish · Full', 'Spanish · Dub', 'Spanish · Forced']);
});

test('subtitles kept as pictures are painted once in their place, and leave when they end', async () => {
  const vtt = ['WEBVTT', '00:00:00.000 --> 00:00:02.000\n560 900 800 100 1920 1080 ONE',
    '00:00:04.000 --> 00:00:09.000\n460 60 1000 60 1920 1080 TOP', '00:00:06.000 --> 00:00:08.000\n100 900 200 50 1920 1080 LEFT',
    '00:00:06.000 --> 00:00:08.000\n1500 60 200 50 1920 1080 RIGHT', '00:00:20.000 --> 00:00:22.000\n0 400 720 40 720 576 DVD', ''].join('\n\n');
  const f = await domPlayerFixture({webos: true, vtt, sub_sel: 0, subs: [{i: 0, label: 'English', picture: true}]});
  f.video.videoHeight = 800;
  await f.openAndStart();
  f.at(.5); f.at(1);
  assert.deepEqual(f.painted.splice(0), [['p-pics-low', 'ONE', 560, 900, 800, 100]]);
  assert.deepEqual(f.sizes, [[0, 0], [1920, 1080]]);
  assert.equal(f.byId.get('p-subs').textContent, '');
  f.at(3);
  assert.deepEqual(f.sizes, [[0, 0], [0, 0]]);
  f.at(4.5);
  assert.deepEqual(f.painted.splice(0), [['p-pics-high', 'TOP', 460, 60, 1000, 60]]);
  assert.deepEqual(f.sizes, [[1920, 1080], [0, 0]]);
  f.at(6.5);                                                     // Both of one start, and not the one before.
  assert.deepEqual(f.painted.splice(0), [['p-pics-low', 'LEFT', 100, 900, 200, 50], ['p-pics-high', 'RIGHT', 1500, 60, 200, 50]]);
  assert.deepEqual(f.sizes, [[1920, 1080], [1920, 1080]]);
  f.at(21);                                                      // A wide film: 720 stored columns fill 1024.
  assert.deepEqual([f.sizes[1], f.painted.splice(0)], [[1024, 576], [['p-pics-low', 'DVD', 0, 400, 1024, 40]]]);
  assert.equal(f.byId.get('p-pics').style.props['--shape'], String(16 / 9));
});

test('the controls move the pictures of the lower half only, and less by what is free below the frame', () => {
  const css = fs.readFileSync(path.join(__dirname, '../web/tv/player.css'), 'utf8');
  const moves = css.match(/[^{}]*#p-pics[^{}]*\{[^{}]*transform: translateY[^{}]*\}/g);
  assert.equal(moves.length, 3);
  for (const rule of moves) assert.match(rule, /#p-pics-low \{/);
  const by = moves[2].match(/translateY\((min\(.*\))\);/)[1];
  const shift = (width, height, shape, content) => vm.runInNewContext(by.replace(/var\(--shape, [\d.]+\)/, shape)
    .replace('var(--content-bottom)', content).replace('var(--extra-space)', '0').replace('100%', height).replace('100vw', width)
    .replaceAll('0px', '0').replace(/\b(min|max)\(/g, 'Math.$1('), {Math});
  assert.equal(shift(1920, 1080, 16 / 9, 200), -200);                 // The frame fills the screen.
  assert.equal(Math.round(shift(1440, 900, 16 / 9, 200)), -155);      // 45 px are free below it.
  assert.equal(shift(390, 844, 16 / 9, 200), 0);                      // 312 px are: the controls cover none of it.
  assert.equal(shift(844, 390, 4 / 3, 150), -150);                    // Bars at the sides change nothing.
});

test('a picture that arrives while the film is paused is painted at once, and one without a frame is left out', async () => {
  const images = [];
  class Image { constructor() { this.complete = false; this.naturalWidth = 1; images.push(this); } }
  const f = await domPlayerFixture({webos: true, Image, sub_sel: 0, subs: [{i: 0, picture: true}],
    vtt: 'WEBVTT\n\n00:00:00.000 --> 00:00:02.000\n0 0 10 10 0 0 NONE\n\n00:00:00.000 --> 00:00:02.000\n560 900 800 100 1920 1080 ONE\n\n'});
  await f.openAndStart();
  f.at(1);
  assert.deepEqual(f.painted, []);
  images.at(-1).complete = true;
  images.at(-1).onload();
  assert.deepEqual(f.painted, [['p-pics-low', 'ONE', 560, 900, 800, 100]]);
});

test('on a phone held sideways picture subtitles leave the room of the skip button and the next-episode card', () => {
  const css = fs.readFileSync(path.join(__dirname, '../web/tv/player.css'), 'utf8');
  const sideways = css.slice(css.indexOf('@media (max-height: 500px) and (orientation: landscape)'));
  assert(css.lastIndexOf('#p-pics { width: 100%; }') < css.indexOf(sideways), 'the later rule wins');
  assert.match(sideways, /#player\.countdown-on #p-pics \{ width: calc\(100% - 20rem\); \}/);
  assert.match(sideways, /#player\.skip-on #p-pics \{ width: calc\(100% - 16rem\); \}/);
});

test('large subtitles enlarge a picture from its lower edge and keep it on the screen', async () => {
  const f = await domPlayerFixture({webos: true, sub_sel: 0, subs: [{i: 0, picture: true}],
    vtt: 'WEBVTT\n\n00:00:00.000 --> 00:00:02.000\n560 900 800 100 1920 1080 ONE\n\n00:00:03.000 --> 00:00:05.000\n60 900 1800 100 1920 1080 WIDE\n\n'});
  f.play.subtitle_size = 'large';
  await f.openAndStart();
  f.at(1); f.at(4);
  assert.deepEqual(f.painted, [['p-pics-low', 'ONE', 440, 870, 1040, 130], ['p-pics-low', 'WIDE', 38, 898, 1843, 102]]);
});

test('a picture track is told apart only from a text track that reads the same', async () => {
  const tv = await domPlayerFixture({webos: true, subs: [
    {i: 0, language: 'en', label: 'English', picture: false}, {i: 1, language: 'en', label: 'English', picture: true},
    {i: 2, language: 'fr', label: 'French', picture: true}]});
  await tv.openAndStart();
  tv.byId.get('p-tracks').onclick();
  assert.deepEqual(tv.byId.get('p-drawer')._slots['[data-col="subs"]'].children.map(b => b.textContent).filter(Boolean),
    ['Off', 'English', 'English · Image', 'French']);
  tv.at(1000);
  const asked = n => { tv.byId.get('p-drawer')._slots['[data-col="subs"]'].children.filter(b => b.textContent)[n].onclick(); return tv.requests.at(-1).url; };
  assert.equal(asked(1), '/subs/0.vtt?after=940&pos=1000');
  assert.equal(asked(2), '/subs/1.vtt?after=940&pos=1000');       // A line that began a minute before still shows.
});

test('growing playback reports the available percentage independently of seek extent', async () => {
  const f = await playerFixture({extent: 20, dl: {progress: .413}});
  assert.equal(f.element('p-badges').textContent, '41% ready');
});

test('the drawer keeps every track and native selection distinguishes descriptions in the same language', async () => {
  const tv = await domPlayerFixture({webos: true, audio_sel: 0, sub_sel: 3,
    audio: [
      {i: 0, language: 'ja', label: 'Japanese', codec: 'aac', native_default: true, sub_sel: -1},
      {i: 1, language: 'ja', ad: true, label: 'Japanese · Audio description', codec: 'aac', sub_sel: -1},
      {i: 2, language: 'ko', label: 'Korean', codec: 'aac', sub_sel: 3},
    ],
    subs: [{i: 2, language: 'de', forced: true, label: 'German'}, {i: 3, language: 'it', sdh: true, label: 'Italian'}]});
  tv.play.native_audio = true;
  tv.video.audioTracks = [
    {language: 'jpn', kind: 'descriptions', label: '', enabled: false},
    {language: 'ja-JP', kind: 'main', label: '', enabled: true},
    {language: 'kor', label: '', enabled: false},
  ];
  await tv.openAndStart();
  tv.byId.get('p-tracks').onclick();
  const buttons = name => tv.byId.get('p-drawer')._slots['[data-col="' + name + '"]'].children.filter(b => b.textContent);
  assert.deepEqual(buttons('audio').map(b => b.textContent), ['Japanese', 'Japanese · Audio description', 'Korean']);
  assert.deepEqual(buttons('subs').map(b => b.textContent), ['Off', 'German · Forced', 'Italian · SDH']);
  buttons('audio')[1].onclick();
  assert.deepEqual(tv.video.audioTracks.map(track => track.enabled), [true, false, false]);
  assert.equal(tv.requests.some(req => req.url.endsWith('/select')), false);
  assert.equal(tv.byId.get('p-badges').textContent, 'JA AD');
});

function androidApp() {
  const app = {
    said: [], clock: 0, n: 0,
    postMessage(text) {
      const m = JSON.parse(text);
      app.said.push(m);
      if (m.n) app.n = m.n;
    },
    tell(film) {
      app.onmessage({data: JSON.stringify({film: {n: app.n, ready: true, playing: true, waiting: false, ended: false,
        play: true, at: 0, until: 30, width: 3840, height: 1600, tracks: [true, true], track: 0, error: 0, ...film}})});
    },
    orders: () => app.said.splice(0).map(m => m.do),
  };
  return app;
}
const sounds = [{i: 0, codec: 'truehd', label: 'English', sub_sel: -1}, {i: 1, codec: 'ac3', label: 'French', sub_sel: -1}];

test('the Android app plays the film and the page keeps its controls', async () => {
  const app = androidApp();
  const tv = await domPlayerFixture({app, audio: sounds, audio_sel: 1});
  assert.deepEqual(app.orders(), ['hello']);
  app.onmessage({data: JSON.stringify({abilities: {video: {hevc10: 3840}, audio: ['ac3', 'truehd'], dolby: []}})});
  await tv.player.open({id: 1, media_type: 'movie', title: 'Film'}, {}, {});
  await new Promise(resolve => setImmediate(resolve));
  const open = tv.requests.find(r => r.url.endsWith('open'));
  assert.deepEqual({...open.body.caps.android.video}, {hevc10: 3840});
  assert.equal(open.body.caps.webos, false);
  const load = app.said.find(m => m.do === 'load');
  assert.equal(load.url, 'http://media:8092/test.mp4');
  assert.equal(load.track, 1);
  assert.deepEqual(app.orders(), ['load', 'play']);
  assert.equal(tv.byId.get('p-prep').hidden, false);
  app.tell({playing: false, waiting: true, ready: false, tracks: [], track: -1});
  app.tell({track: 1});
  assert.equal(tv.byId.get('p-prep').hidden, true, 'the first picture uncovers the film');
  assert.deepEqual(app.orders(), [], 'the right soundtrack plays already');
  app.clock = 2000;
  assert.equal(tv.video.currentTime, 2);
  tv.press({keyCode: 13, key: 'Enter'});
  assert(tv.video.paused);
  app.clock = 9000;
  assert.equal(tv.video.currentTime, 2, 'a paused film stands still');
  assert.deepEqual(app.orders(), ['pause']);
});

test('a key held on the remote counts once in the Android app, whose WebView never says "repeat"', async () => {
  const app = androidApp();
  const tv = await domPlayerFixture({app, audio: sounds, audio_sel: 0});
  await tv.player.open({id: 1, media_type: 'movie', title: 'Film'}, {}, {});
  await new Promise(resolve => setImmediate(resolve));
  app.tell({track: 0});
  app.orders();
  const key = (name, timeStamp) => {
    const e = {keyCode: 13, key: 'Enter', isTrusted: true, repeat: false, timeStamp};
    for (const f of tv.docEvents[name]) f(e);
    if (name === 'keydown') tv.press(e);
  };
  for (const at of [1000, 1500, 1550, 1600, 1650]) key('keydown', at);
  assert(tv.video.paused);
  assert.deepEqual(app.orders(), ['pause']);
  key('keyup', 1700);
  key('keydown', 1800);
  assert.deepEqual(app.orders(), ['play']);
  // The keyboard of the television opened on that press and kept its keyup.
  key('keydown', 9000);
  assert.deepEqual(app.orders(), ['pause'], 'a key let go unseen is a new press');
});

test('an answer that left before our last order is not believed', async () => {
  const app = androidApp();
  const tv = await domPlayerFixture({app, audio: sounds, audio_sel: 0});
  await tv.player.open({id: 1, media_type: 'movie', title: 'Film'}, {}, {});
  await new Promise(resolve => setImmediate(resolve));
  app.tell({at: 10, track: 0});
  tv.video.currentTime = 600;
  assert.equal(tv.video.currentTime, 600);
  app.tell({n: app.n - 1, at: 10.2});
  assert.equal(tv.video.currentTime, 600);
  assert(tv.video.seeking);
  app.tell({at: 600, playing: false, waiting: true});
  assert(tv.video.seeking);
  app.tell({at: 600});
  assert(!tv.video.seeking);
});

test('a film the app cannot show is asked for again another way', async () => {
  const app = androidApp();
  const tv = await domPlayerFixture({app, audio: sounds, audio_sel: 0});
  await tv.player.open({id: 1, media_type: 'movie', title: 'Film'}, {}, {});
  await new Promise(resolve => setImmediate(resolve));
  app.tell({ready: false, playing: false, error: 4});
  await new Promise(resolve => setImmediate(resolve));
  const select = tv.requests.find(r => r.url.endsWith('select'));
  assert.equal(select.body.lane, 'B');
});

test('leaving stops the player of the app', async () => {
  const app = androidApp();
  const tv = await domPlayerFixture({app, audio: sounds, audio_sel: 0});
  await tv.player.open({id: 1, media_type: 'movie', title: 'Film'}, {}, {});
  await new Promise(resolve => setImmediate(resolve));
  app.tell({at: 42, track: 0});
  app.orders();
  const payload = tv.player.close();
  assert.equal(payload.pos, 42);
  assert.deepEqual(app.orders(), ['pause', 'stop']);
});

test('the film of the app is uncovered even when its start asks for another place or soundtrack', async () => {
  for (const [why, first, order] of [['track', {at: 0, track: 0}, 'track'], ['resume', {at: 0, track: 1}, 'seek']]) {
    const app = androidApp();
    const tv = await domPlayerFixture({app, audio: sounds, audio_sel: 1});
    if (why === 'resume') tv.play.start = 600;
    await tv.player.open({id: 1, media_type: 'movie', title: 'Film'}, {}, {});
    await new Promise(resolve => setImmediate(resolve));
    app.orders();
    const came = [];
    for (const name of ['loadeddata', 'canplay']) tv.video.addEventListener(name, () => came.push(name));
    app.tell(first);
    assert.deepEqual(app.orders(), [order], why);
    assert.equal(tv.byId.get('p-prep').hidden, false, why);
    app.tell({at: why === 'resume' ? 600 : 0, track: 1});
    assert.equal(tv.byId.get('p-prep').hidden, true, why + ': the film plays behind the black screen');
    assert.deepEqual(app.orders(), [], why);
    assert.deepEqual(came, ['loadeddata', 'canplay'], why + ': the order in the middle loses no event');
  }
});

test('the place the app starts from is not asked for twice', async () => {
  const app = androidApp();
  const tv = await domPlayerFixture({app, audio: sounds, audio_sel: 1});
  tv.play.start = 600;
  await tv.player.open({id: 1, media_type: 'movie', title: 'Film'}, {}, {});
  await new Promise(resolve => setImmediate(resolve));
  app.tell({at: 600, track: 1, playing: false});
  app.orders();
  app.tell({at: 590, track: 1});
  assert.equal(tv.byId.get('p-prep').hidden, true);
  assert.deepEqual(app.orders(), []);
});

test('a soundtrack the page does not list leaves the numbers of the others right', async () => {
  const app = androidApp();
  const tv = await domPlayerFixture({app, audio: sounds, audio_sel: 1});
  tv.play.audio_count = 3;
  await tv.player.open({id: 1, media_type: 'movie', title: 'Film'}, {}, {});
  await new Promise(resolve => setImmediate(resolve));
  app.tell({track: 1, tracks: [true, true, true]});
  assert.equal(tv.requests.find(r => r.url.endsWith('select')), undefined, 'the file plays as it is');
  // One of the three is of a kind the app does not see: its numbers can no longer be trusted.
  app.tell({track: 1, tracks: [true, true]});
  assert.equal(tv.window.spectreAndroid.track(1, tv.play.audio_count), false);
});

test('a film asked for again names what the device plays now', async () => {
  const app = androidApp();
  const tv = await domPlayerFixture({app, audio: sounds, audio_sel: 0});
  await tv.player.open({id: 1, media_type: 'movie', title: 'Film'}, {}, {});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(tv.requests.find(r => r.url.endsWith('open')).body.caps.android, null);
  app.onmessage({data: JSON.stringify({abilities: {video: {h264: 1920}, audio: ['eac3'], dolby: []}})});
  app.tell({ready: false, playing: false, error: 4});
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual([...tv.requests.find(r => r.url.endsWith('select')).body.caps.android.audio], ['eac3']);
});

test('the page over the film is transparent for the oldest WebView the app accepts', () => {
  const css = fs.readFileSync(path.join(__dirname, '../web/tv/player.css'), 'utf8');
  const rule = css.split('\n').find(line => line.startsWith('html.native-video'));
  // Chromium knows :is() from 88 on, and drops a whole rule that names it before. The app runs from 83.
  assert.deepEqual(rule.split('{')[0].trim().split(/,\s*/),
    ['html.native-video', 'html.native-video body', 'html.native-video #player', 'html.native-video #screen']);
});
