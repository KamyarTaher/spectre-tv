/* Persistent video surface. Native HLS on TV and WebKit, local HLS.js on Chromium. */
import {
  api, byId, controls, episode, icon, isTV, moveFocus,
  remainingTime, resolveSkipMarker, shouldShowNextEpisode, time,
} from './ui.js';

export function nativeHls(video) {
  if (!isTV() && window.MediaSource && /Chrome|Chromium|Edg\//.test(navigator.userAgent)) return false;
  return !!(video.canPlayType('application/vnd.apple.mpegurl') || video.canPlayType('application/x-mpegURL'));
}

function nextPlayable(current) {
  const next = current?.play?.next_episode || current?.item?.next_episode;
  if (!next || typeof next !== 'object') return null;
  const playId = next.play_id || next.id;
  if (!playId) return null;
  return {
    ...current.item,
    ...next,
    id: next.series_id || current.item.id,
    play_id: playId,
    title: next.title || current.item.title,
    position: 0,
    ended: false,
    next_episode: next.next_episode || null,
  };
}

const LOADING = 'Loading…';

export function createPlayer(onClose) {
  const root = byId('player');
  const video = /** @type {HTMLVideoElement} */ (byId('screen'));
  const scrub = /** @type {HTMLInputElement} */ (byId('scrub'));
  const audio = /** @type {HTMLSelectElement} */ (byId('audio'));
  const toggle = byId('toggle'), status = byId('status');
  const skip = byId('skip'), nextEp = byId('next-ep');
  const full = byId('full');
  let current, idle, preview, seekTimer, stalled, travel, generation = 0;

  function message(text = '') {
    status.textContent = text;
    status.hidden = !text;
  }

  function wake() {
    root.classList.remove('quiet');
    clearTimeout(idle);
    idle = setTimeout(() => {
      if (current && !video.paused && !video.seeking && preview == null) root.classList.add('quiet');
    }, 3500);
  }

  // A hand that holds a pointer remote always trembles. The distance counts, not the event.
  function pointerMoved({clientX: x, clientY: y, timeStamp: at}) {
    if (!travel || at - travel.at > 600) travel = {x, y, at};
    const quiet = root.classList.contains('quiet');
    if (Math.hypot(x - travel.x, y - travel.y) < (isTV() ? quiet ? 60 : 24 : quiet ? 12 : 8)) return;
    travel = null;
    wake();
  }

  // Most stalls end before anybody notices them.
  function stall() {
    clearTimeout(stalled);
    stalled = setTimeout(() => {
      if (current && !current.switching && !video.paused) message(LOADING);
    }, 300);
  }

  function flow() {
    clearTimeout(stalled);
    if (status.textContent === LOADING) message();
  }

  function syncMac() {
    window.spectreMac?.setPlayback({
      active: !!current, playing: !!current && !video.paused && !video.ended,
      title: current?.item.title || '', subtitle: current ? episode(current.item) : '',
    });
  }

  function position() {
    if (!current?.play) return 0;
    const {start, duration, t0} = current.play;
    return Math.min(duration, preview ?? (current.ready ? video.currentTime + t0 : start));
  }

  function toggleFullscreen() {
    if (window.spectreMac) window.spectreMac.toggleFullscreen();
    else if (document.fullscreenElement) void document.exitFullscreen();
    else void root.requestFullscreen();
  }

  function draw() {
    if (!current?.play) return;
    const pos = position(), {duration, segments} = current.play;
    scrub.max = String(duration);
    scrub.value = String(pos);
    byId('elapsed').textContent = time(pos);
    byId('remaining').textContent = remainingTime(pos, duration);
    byId('duration').textContent = time(duration);
    scrub.setAttribute('aria-valuetext', time(pos) + ' of ' + time(duration));

    const marker = resolveSkipMarker(pos, segments);
    skip.hidden = !marker;
    if (marker) {
      skip.textContent = marker.label;
      skip.onclick = () => seek(marker.end);
    }

    const next = nextPlayable(current);
    const showNext = shouldShowNextEpisode(pos, duration, segments, next);
    nextEp.hidden = !showNext;
    if (showNext) {
      const tag = episode(next);
      const label = tag ? 'Next Episode · ' + tag : 'Next Episode';
      if (typeof nextEp.replaceChildren === 'function') nextEp.replaceChildren(icon('next'), label);
      else nextEp.textContent = label;
      nextEp.onclick = () => void playNext();
    }
  }

  function save(ended = false) {
    if (!current?.ready || !current.play) return Promise.resolve();
    const {duration} = current.play;
    const payload = {id: current.item.play_id, position: ended ? duration : position(), duration, ended};
    return api('progress', payload).catch(() => message('Could not save your place.'));
  }

  function detach() {
    clearTimeout(stalled);
    if (current) {
      current.ready = false;
      current.hls?.destroy();
      current.hls = null;
    }
    video.pause();
    video.removeAttribute('src');
    video.load();
  }

  async function playNext() {
    const next = nextPlayable(current);
    if (!current || !next) return;
    const state = current;
    const token = ++generation;
    clearTimeout(seekTimer);
    clearInterval(state.heartbeat);
    clearTimeout(idle);
    preview = null;
    skip.hidden = nextEp.hidden = true;
    message('Starting next episode…');
    const saved = save(true);
    detach();
    current = null;
    await Promise.all([saved, state.play && api(`stream/${state.play.sid}/stop`, {}).catch(() => {})]);
    if (token !== generation || root.hidden) return;
    open(next);
  }

  async function close(ended = false, refresh = true) {
    if (!current) return;
    const state = current;
    ++generation;
    clearTimeout(seekTimer);
    clearInterval(state.heartbeat);
    clearTimeout(idle);
    preview = null;
    skip.hidden = nextEp.hidden = true;
    const saved = save(ended);
    detach();
    current = null;
    root.hidden = true;
    byId('app').hidden = false;
    syncMac();
    await Promise.all([saved, state.play && api(`stream/${state.play.sid}/stop`, {}).catch(() => {})]);
    if (refresh && !current) onClose(state.item);
  }

  function startVideo() {
    if (!current) return;
    video.play().catch(error => {
      if (current && error.name === 'NotAllowedError') {
        message('Press Play to start.');
        wake();
      }
    });
  }

  function failed() {
    if (!current?.play || current.switching) return;
    if (current.play.mode !== 'transcode' && !current.retried) {
      current.retried = true;
      void select(position(), 'transcode', current.play.audio_sel);
      return;
    }
    message('Could not play this file. Check the server’s FFmpeg settings.');
    wake();
  }

  function attach(play) {
    const state = current;
    state.play = play;
    state.switching = false;
    audio.replaceChildren();
    for (const track of play.audio) {
      const label = track.label === 'UND' ? 'Track ' + (track.i + 1) : track.label;
      audio.add(new Option(label + ' · ' + track.codec.toUpperCase(), String(track.i), false,
                           track.i === play.audio_sel));
    }
    audio.hidden = play.audio.length < 2;
    draw();
    const offset = Math.max(0, play.start - play.t0);
    if (play.mode === 'direct' || nativeHls(video)) {
      video.src = play.url + (offset > .01 ? '#t=' + offset.toFixed(3) : '');
    } else {
      const Hls = window.Hls;
      if (!Hls?.isSupported()) return message('This device does not support HLS playback.');
      const hls = state.hls = new Hls({
        enableWorker: !isTV() && typeof Worker === 'function', startPosition: offset,
        lowLatencyMode: false, startFragPrefetch: true, maxBufferLength: 18,
        maxMaxBufferLength: 24, backBufferLength: 12, maxBufferSize: 48000000,
      });
      hls.on(Hls.Events.ERROR, (_, data) => {
        if (current === state && state.hls === hls && data.fatal) failed();
      });
      hls.attachMedia(video);
      hls.loadSource(play.url);
    }
    startVideo();
  }

  async function select(pos, format = 'auto', track = undefined) {
    const state = current, token = ++generation;
    const sid = state.play?.sid;
    state.switching = true;
    preview = null;
    detach();
    message('Starting playback…');
    try {
      const {play} = await api(sid ? `stream/${sid}/select` : 'stream/open', {
        id: state.item.play_id, position: pos, format, audio: track,
        hevc: !!(nativeHls(video) && video.canPlayType('video/mp4; codecs="hvc1"')),
      });
      if (token !== generation) {
        if (!sid) await api(`stream/${play.sid}/stop`, {});
        return;
      }
      attach(play);
    } catch (error) {
      if (token !== generation) return;
      if (error.status === 404 && sid) {
        // The server let this session go while the computer slept. Open it again at the same place.
        state.play = null;
        return select(pos, format, track);
      }
      state.switching = false;
      message(error.message);
      byId('back').focus();
    }
  }

  function seek(target) {
    clearTimeout(seekTimer);
    if (!current?.play || current.switching) return;
    const play = current.play;
    const pos = Math.max(0, Math.min(target, play.duration - .1));
    preview = null;
    wake();
    // An fMP4 presentation starts at a cue. Reopen it for seeks beyond the buffered window.
    const local = pos - play.t0;
    if (play.container === 'fmp4' &&
        !Array.from({length: video.buffered.length}, (_, i) => i)
          .some(i => video.buffered.start(i) <= local && local < video.buffered.end(i))) {
      void select(pos, 'fmp4', play.audio_sel);
    } else {
      video.currentTime = Math.max(0, local);
      draw();
    }
  }

  function step(delta) {
    if (!current?.play || current.switching) return;
    preview = Math.max(0, Math.min(position() + delta, current.play.duration - .1));
    draw();
    clearTimeout(seekTimer);
    seekTimer = setTimeout(() => seek(preview), 180);
  }

  function togglePlayback() {
    if (video.paused) startVideo();
    else video.pause();
  }

  function key(event) {
    const {key, keyCode} = event;
    const wasQuiet = root.classList.contains('quiet');
    wake();
    if (key === 'Escape' || keyCode === 461 || keyCode === 413) {
      event.preventDefault();
      void close();
    } else if (event.target === audio) {
      return;
    } else if ((key === 'f' || key === 'F') && !full.hidden) {
      event.preventDefault();
      toggleFullscreen();
    } else if (key === ' ' || key === 'MediaPlayPause' || (key === 'Enter' && wasQuiet)) {
      event.preventDefault();
      togglePlayback();
    } else if (keyCode === 415) startVideo();
    else if (keyCode === 19) video.pause();
    else if (keyCode === 412 || keyCode === 417) step(keyCode === 412 ? -10 : 10);
    else if (key.startsWith('Arrow')) {
      event.preventDefault();
      if ((wasQuiet || event.target === scrub) && (key === 'ArrowLeft' || key === 'ArrowRight')) {
        scrub.focus();
        step(key === 'ArrowLeft' ? -10 : 10);
      } else moveFocus(root, key);
    } else if (key === 'Tab') {
      event.preventDefault();
      const nodes = Array.from(root.querySelectorAll(controls)).filter(n => n.getClientRects().length);
      const i = nodes.indexOf(document.activeElement);
      /** @type {HTMLElement} */ (nodes[(i + (event.shiftKey ? -1 : 1) + nodes.length) % nodes.length])?.focus();
    }
  }

  function open(item) {
    if (current) return;
    current = {item, heartbeat: 0};
    byId('app').hidden = true;
    root.hidden = false;
    audio.hidden = skip.hidden = nextEp.hidden = true;
    byId('elapsed').textContent = byId('duration').textContent = '0:00';
    byId('remaining').textContent = '-0:00';
    scrub.value = '0';
    byId('playing').textContent = [item.title, episode(item)].filter(Boolean).join('  ·  ');
    toggle.focus();
    wake();
    current.heartbeat = setInterval(() => {
      if (!current?.play) return;
      void api(`stream/${current.play.sid}/beat`, {}).catch(() => message('Lost contact with the server.'));
      void save();
    }, 10000);
    void select(item.position || 0);
  }

  byId('back').onclick = () => void close();
  byId('rewind').onclick = () => step(-10);
  byId('forward').onclick = () => step(10);
  toggle.onclick = togglePlayback;
  video.onclick = () => { wake(); togglePlayback(); };
  audio.onchange = () => void select(position(), 'auto', Number(audio.value));
  scrub.oninput = () => { preview = Number(scrub.value); draw(); };
  scrub.onchange = () => seek(Number(scrub.value));
  full.hidden = !window.spectreMac && !document.fullscreenEnabled;
  full.onclick = toggleFullscreen;
  root.onpointermove = pointerMoved;
  root.onpointerdown = wake;
  video.onwaiting = video.onseeking = stall;
  video.oncanplay = video.onseeked = flow;
  video.ontimeupdate = draw;
  video.onloadedmetadata = () => {
    if (!current?.play || current.switching) return;
    const offset = Math.max(0, current.play.start - current.play.t0);
    if (!current.hls && Math.abs(video.currentTime - offset) > .05) video.currentTime = offset;
  };
  video.onplaying = () => {
    if (!current || current.switching) return;
    clearTimeout(stalled);
    const first = !current.ready;
    current.ready = true;
    message();
    toggle.textContent = 'Pause';
    syncMac();
    // Picking up after a stall must not bring hidden controls back.
    if (first || !root.classList.contains('quiet')) wake();
  };
  video.onpause = () => {
    toggle.textContent = 'Play';
    syncMac();
    wake();
  };
  video.onended = () => {
    // A stream can stop long before the film does. Only the real end marks the title as watched.
    if (current?.play && position() < current.play.duration * .9) failed();
    else void close(true);
  };
  video.onerror = failed;
  window.spectrePlayerShutdown = () => close(false, false);
  window.addEventListener('pagehide', () => void close(false, false));
  return {
    get active() { return !!current; },
    key,
    open,
  };
}
