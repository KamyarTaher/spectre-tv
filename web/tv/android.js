/* The Android TV app plays the film itself, under this page. Here its player answers like the <video> of player.js:
   same properties, same events. The app only takes orders and says where it is. Nothing happens in a browser. */
(() => {
  'use strict';
  const app = window.spectreAndroidApp;
  if (!app) return;
  const send = message => app.postMessage(JSON.stringify(message));
  let listen = null;
  let wanted = null;        // The soundtrack to start with, by its number in the file.
  let switchTo = null;
  const android = window.spectreAndroid = {
    abilities: null,
    exit: () => send({do: 'exit'}),
    changeServer: () => send({do: 'server'}),
    expect(track) { wanted = track; },
    track: (i, count) => !!switchTo && switchTo(i, count),
    adopt,
  };
  app.onmessage = event => {
    const message = JSON.parse(event.data);
    if (message.abilities) android.abilities = message.abilities;
    if (message.key) {
      const {code, repeat} = message.key;
      document.dispatchEvent(new KeyboardEvent('keydown', {keyCode: code, which: code, repeat, bubbles: true, cancelable: true}));
    }
    if (message.film && listen) listen(message.film);
  };

  // WebView does not say that a key is held: a held OK would pause and play in turn, a held arrow never go faster.
  // A held key comes back after half a second at most, then every 50 ms. The keyboard of the television keeps the keyup
  // of the press that opened it: after a longer silence the key was let go.
  const down = new Map();
  document.addEventListener('keydown', e => {
    if (!e.isTrusted) return;       // One of ours, from the message above.
    if (e.timeStamp - down.get(e.keyCode) < 1000) Object.defineProperty(e, 'repeat', {value: true});
    down.set(e.keyCode, e.timeStamp);
  }, true);
  document.addEventListener('keyup', e => down.delete(e.keyCode), true);
  window.addEventListener('blur', () => down.clear());
  document.addEventListener('visibilitychange', () => down.clear());

  function adopt(video) {
    const none = {ready: false, playing: false, waiting: false, ended: false, play: false,
      at: 0, until: 0, width: 0, height: 0, tracks: [], track: -1, error: 0};
    let sent = 0, src = '', film = none, heard = 0, place = 0;
    let loaded = false, paused = true, seeking = false, error = null;
    let begun = 0, shown = false;       // Events already sent for this film: an order in the middle must not lose the rest.
    const fire = name => video.dispatchEvent(new Event(name));
    const order = (what, more) => send({do: what, n: ++sent, ...more});
    const now = () => seeking || !film.ready ? place : film.at + (film.playing ? (performance.now() - heard) / 1000 : 0);
    function reset() {
      film = none;
      seeking = shown = false;
      begun = 0;
      error = null;
      place = 0;
      paused = true;
    }
    const shadow = {
      src: {get: () => src, set(value) {
        const [url, start] = String(value).split('#t=');
        reset();
        src = new URL(url, location.href).href;
        place = Number(start) || 0;
        loaded = true;
        document.documentElement.classList.add('native-video');
        order('load', {url: src, at: place, track: wanted});
      }},
      currentTime: {get: now, set(value) {
        place = Math.max(0, Number(value) || 0);
        if (!src) return;
        seeking = true;
        order('seek', {at: place});
        fire('seeking');
      }},
      paused: {get: () => paused},
      ended: {get: () => film.ended},
      seeking: {get: () => seeking},
      error: {get: () => error},
      readyState: {get: () => !film.ready ? 0 : film.waiting || seeking ? 1 : 4},
      videoWidth: {get: () => film.width},
      videoHeight: {get: () => film.height},
      buffered: {get: () => ({length: film.ready && !seeking ? 1 : 0, start: () => film.at, end: () => film.until})},
    };
    for (const name of Object.keys(shadow)) shadow[name].configurable = true;
    Object.defineProperties(video, shadow);
    video.play = () => {
      paused = false;
      order('play');
      return Promise.resolve();
    };
    video.pause = () => {
      if (paused) return;
      paused = true;
      shown = false;
      film = {...film, at: now(), playing: false};
      order('pause');
      Promise.resolve().then(() => fire('pause'));
    };
    video.removeAttribute = name => { if (name === 'src') src = ''; else Element.prototype.removeAttribute.call(video, name); };
    video.load = () => {
      if (src || !loaded) return;
      loaded = false;
      reset();
      document.documentElement.classList.remove('native-video');
      order('stop');
    };
    switchTo = (i, count) => {
      // The numbers agree only when the app sees every soundtrack the server saw.
      if (film.tracks.length !== count || !film.tracks[i]) return false;
      if (film.track !== i) order('track', {track: i});
      return true;
    };
    listen = next => {
      if (next.n !== sent || !src || error) return;     // Said before our last order reached the app.
      const before = film;
      film = next;
      heard = performance.now();
      if (!next.playing) shown = false;
      if (next.error) {
        error = {code: next.error};
        return fire('error');
      }
      while (next.ready && begun < 3) {
        fire(['loadedmetadata', 'loadeddata', 'canplay'][begun++]);
        if (next.n !== sent) return;
      }
      if (seeking && next.ready && !next.waiting) {
        seeking = false;
        fire('seeked');
      }
      if (next.ended && !before.ended) {
        paused = true;
        return fire('ended');
      }
      // Another app took the sound, or the headphones were unplugged.
      if (next.play === paused && !next.ended) {
        paused = !next.play;
        if (paused) fire('pause');
      }
      if (next.playing && !shown) {
        shown = true;
        fire('playing');
      }
      if (next.waiting && !before.waiting && !paused) fire('waiting');
      if (next.ready) fire('timeupdate');
    };
  }
  send({do: 'hello'});
})();
