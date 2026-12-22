/* Deterministic media events and compositor clock for the shipping TV intro. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

function fixture({sound, play, callbacks = true} = {}) {
  const calls = [], plays = [], timers = new Map(), classes = new Set(['booting']);
  let frame, paint, animation, finishes = 0;
  const classList = {add: c => classes.add(c), remove: (...names) => names.forEach(c => classes.delete(c))};
  function animate(values, timing) {
    animation = {
      target: this, values, timing, playState: 'running',
      play() { this.playState = 'running'; },
      pause() { this.playState = 'paused'; },
      cancel() { this.playState = 'idle'; },
      finish() { this.playState = 'finished'; this.onfinish(); },
    };
    return animation;
  }
  const video = {
    readyState: 0, currentTime: 0, ended: false, paused: false,
    play() { plays.push(this.muted); return play?.(this); },
    pause() { calls.push('pause'); this.paused = true; },
    removeAttribute(key) { calls.push('clear ' + key); delete this[key]; },
    load() { calls.push('load'); },
    remove() { calls.push('remove'); },
  };
  if (callbacks) {
    video.requestVideoFrameCallback = fn => { frame = fn; return 1; };
    video.cancelVideoFrameCallback = () => { frame = null; };
  }
  const launch = {classList, animate, prepend: node => assert.equal(node, video)};
  const app = {animate};
  const context = {
    window: {}, document: {body: {classList}, createElement: () => video, getElementById: () => app},
    localStorage: {getItem: key => key === 'spectre_intro_sound' ? sound : null},
    requestAnimationFrame(fn) { paint = fn; },
    setTimeout(fn, ms) { timers.set(fn, ms); return fn; },
    clearTimeout(fn) { timers.delete(fn); },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../web/tv/intro.js'), 'utf8'), context);
  const scene = context.window.createSpectreIntro(launch, () => { finishes++; scene.dispose(); });
  return {
    video, scene, app, launch, classes, plays, calls, timers,
    get animation() { return animation; },
    get finishes() { return finishes; },
    frame(t) { video.currentTime = t; frame(0, {mediaTime: t}); },
    paint() { paint(); },
    end() { video.currentTime = 4.2; video.ended = true; video.onended(); },
    fire(ms) {
      const timer = [...timers].find(([, delay]) => Math.abs(delay - ms) < 1);
      assert(timer, 'missing timer at ' + ms);
      timers.delete(timer[0]);
      timer[0]();
    },
  };
}

const released = ['pause', 'clear src', 'load', 'remove'];

test('hold frame zero, warm Home behind the intro, follow media stalls and wait for the audio tail', () => {
  const f = fixture();
  f.scene.ready();
  f.frame(0);
  assert(!f.classes.has('projecting'));
  f.frame(.1);
  assert(f.classes.has('projecting'));
  assert(f.classes.has('booting'));
  f.video.currentTime = 2.8;
  f.fire(2700);
  assert(!f.classes.has('booting'));
  assert.equal(f.animation.target, f.app);
  assert.equal(f.animation.timing.delay, 410);
  assert.equal(f.animation.timing.duration, 990);
  f.video.onwaiting();
  assert.equal(f.animation.playState, 'paused');
  f.video.onplaying();
  assert.equal(f.animation.playState, 'running');
  f.animation.finish();
  assert.equal(f.finishes, 0);
  f.end();
  assert.equal(f.finishes, 1);
  assert.deepEqual(f.calls, released);
  assert.equal(f.timers.size, 0);
});

test('a slow catalogue prevents premature reveal even after natural media end', () => {
  const f = fixture();
  f.frame(3.7);
  f.video.ontimeupdate();
  f.end();
  assert(f.classes.has('booting') && f.classes.has('holding'));
  assert.equal(f.finishes, 0);
  f.scene.ready();
  assert.equal(f.animation.target, f.app);
  assert.equal(f.animation.timing.delay, 350);
  f.animation.finish();
  assert.equal(f.finishes, 1);
});

test('muted preference and engines without frame callbacks still wait for a painted frame', () => {
  const f = fixture({sound: '0', callbacks: false});
  assert.deepEqual(f.plays, [true]);
  f.video.onplaying();
  f.paint();
  assert(!f.classes.has('projecting'));
  f.video.readyState = 3;
  f.video.currentTime = .02;
  f.paint();
  assert(f.classes.has('projecting'));
  f.scene.dispose();
  assert.deepEqual(f.calls, released);
});

test('autoplay denial retries muted once, then uses the static splash until Home is ready', async () => {
  const f = fixture({play: () => Promise.reject({name: 'NotAllowedError'})});
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(f.plays, [false, true]);
  assert.deepEqual(f.calls, released);
  assert(!f.animation);
  f.scene.ready();
  assert.equal(f.animation.target, f.launch);
  f.animation.finish();
  assert.equal(f.finishes, 1);
  assert.deepEqual(f.calls, released);
});

test('a pending autoplay rejection cannot restart the decoder after an early player open', async () => {
  let reject;
  const f = fixture({play: () => new Promise((_, fail) => { reject = fail; })});
  f.scene.dispose();
  reject({name: 'NotAllowedError'});
  await new Promise(resolve => setImmediate(resolve));
  f.scene.dispose();
  assert.deepEqual(f.plays, [false]);
  assert.deepEqual(f.calls, released);
  assert.equal(f.timers.size, 0);
});

test('the watchdog covers stalled playback even with repeated identical time updates', () => {
  const f = fixture();
  f.scene.ready();
  f.frame(.5);
  f.video.ontimeupdate();
  f.video.ontimeupdate();
  f.fire(3000);
  assert.deepEqual(f.calls, released);
  assert(!f.classes.has('projecting'));
  assert.equal(f.animation.target, f.launch);
  f.animation.finish();
  assert.equal(f.finishes, 1);
});
