// Lazy Home and Detail host. Scene modules never run on the navigation thread.
function safe(fn) {
  try { fn(); } catch (_) { /* Detached or closed resources are already silent. */ }
}

function hexColor(value) {
  return typeof value === 'string' && /^#[0-9a-f]{6}$/i.test(value);
}

function soundtrack({manifest, base, autoplay, isTV = false, prewarm = false, signal, changed}) {
  let context, gain, buffer, decoding, source, started, fade, unlock;
  let paused = true, blocked = !autoplay, master = false, localMute = false;
  let offset = 0, loopEnd = 0, generation = 0, busy = false;
  const theme = manifest.audio;
  const streaming = theme && theme.loop_samples / theme.sample_rate > 35;
  /** @type {HTMLAudioElement | undefined} */
  let media;
  let mediaDetached = false;
  let audioUnsupported = false;

  function ensureMedia() {
    if (!streaming || audioUnsupported) return undefined;
    if (media) {
      if (mediaDetached) {
        safe(() => { media.src = base + theme.src; });
        mediaDetached = false;
      }
      return media;
    }
    safe(() => {
      const audio = document.createElement('audio');
      if (typeof audio.play !== 'function' || typeof audio.pause !== 'function') {
        audioUnsupported = true;
        return;
      }
      audio.loop = true;
      audio.volume = 0;
      audio.preload = 'auto';
      audio.src = base + theme.src;
      media = audio;
      mediaDetached = false;
    });
    return media;
  }

  function releaseMedia(destroy = false) {
    if (!media) return;
    const node = media;
    if (destroy) media = undefined;
    if (mediaDetached) return;
    mediaDetached = true;
    safe(() => { node.volume = 0; });
    safe(() => node.pause());
    safe(() => node.removeAttribute('src'));
    safe(() => node.load());
  }

  // Leave long suites compressed. On desktop/mobile preload before reveal;
  // on single-decoder TVs (LG webOS), defer <audio> allocation until resume().
  if (streaming && !(isTV && prewarm)) ensureMedia();
  try { localMute = localStorage.getItem('spectre_spotlight_muted') === '1'; } catch (_) {}
  const muted = () => !master || localMute || blocked || !theme || (streaming ? audioUnsupported : !window.AudioContext);

  function stop(hard = false) {
    clearTimeout(fade);
    if (media) {
      if (hard && isTV) releaseMedia();
      else {
        safe(() => { media.volume = 0; });
        safe(() => media.pause());
      }
      return;
    }
    if (!source) return;
    // The decoder may retain MP3 padding beyond the authored loop. Resume
    // at the start if the cursor is within 10 ms of the seam.
    offset = Math.max(0, offset + context.currentTime - started) % loopEnd;
    if (offset >= Math.max(0, loopEnd - .01)) offset = 0;
    safe(() => gain.gain.cancelScheduledValues(0));
    safe(() => gain.gain.setValueAtTime(0, context.currentTime));
    safe(() => source.stop());
    safe(() => source.disconnect());
    source = null;
  }

  // The media element owns the playback position. Use a short wall-clock
  // ramp so a hidden page can finish the fade even with RAF suspended.
  function rampVolume(target, seconds) {
    clearTimeout(fade);
    const from = media.volume, start = performance.now(), duration = seconds * 1000;
    function step() {
      const elapsed = Math.min(duration, performance.now() - start);
      safe(() => { media.volume = from + (target - from) * elapsed / duration; });
      if (elapsed < duration) fade = setTimeout(step, Math.min(30, Math.ceil(duration - elapsed)));
      else if (!target) stop();
    }
    step();
  }

  function silence(seconds) {
    ++generation;
    clearTimeout(unlock);
    busy = false;
    if (media && seconds && media.volume > 0) return rampVolume(0, seconds);
    if (source && seconds) {
      clearTimeout(fade);
      const now = context.currentTime;
      try {
        gain.gain.cancelScheduledValues(now);
        gain.gain.setValueAtTime(gain.gain.value, now);
        gain.gain.linearRampToValueAtTime(0, now + seconds);
        fade = setTimeout(stop, seconds * 1000);
        return;
      } catch (_) {}
    }
    stop(!seconds);
  }

  function denied(id) {
    if (id !== generation || signal.aborted) return;
    blocked = true;
    silence(0);
    changed(true);
  }

  async function play() {
    if (paused || muted() || busy || signal.aborted) return;
    clearTimeout(fade);
    const id = ++generation;
    busy = true;
    try {
      if (streaming) {
        const node = ensureMedia();
        if (!node) return denied(id);
        const needsPlay = node.paused !== false;
        if (needsPlay) await node.play();
        if (id !== generation || signal.aborted || paused || muted()) return;
        rampVolume(theme.gain, needsPlay ? .9 : .18);
        changed(false);
        return;
      }
      if (!context) {
        context = new window.AudioContext({sampleRate: 48000});
        gain = context.createGain();
        gain.connect(context.destination);
      }
      if (context.state !== 'running') {
        // Some WebKit versions leave resume pending until a trusted gesture.
        unlock = setTimeout(() => denied(id), 1200);
        await context.resume();
        if (id !== generation) return;
        clearTimeout(unlock);
        if (context.state !== 'running') return denied(id);
      }
      if (!buffer) {
        decoding ||= fetch(base + theme.src, {signal, credentials: 'same-origin'})
          .then(response => {
            if (!response.ok) throw Error('Theme unavailable');
            return response.arrayBuffer();
          }).then(data => context.decodeAudioData(data));
        const decoded = await decoding;
        if (id !== generation || signal.aborted) return;
        if (decoded.length * decoded.numberOfChannels * 4 > 60 * 1024 ** 2) throw Error('Theme too large');
        loopEnd = Math.min(decoded.duration, theme.loop_samples / theme.sample_rate);
        if (!Number.isFinite(loopEnd) || loopEnd <= 0) throw Error('Invalid loop');
        buffer = decoded;
      }
      if (id !== generation || signal.aborted || paused || muted()) return;
      if (source) {
        // A rapid return during fade-out can keep the original loop in phase.
        const now = context.currentTime;
        gain.gain.cancelScheduledValues(now);
        gain.gain.setValueAtTime(gain.gain.value, now);
        gain.gain.linearRampToValueAtTime(theme.gain, now + .18);
        changed(false);
        return;
      }
      source = context.createBufferSource();
      source.buffer = buffer;
      source.loop = true;
      source.loopStart = 0;
      source.loopEnd = loopEnd;
      source.connect(gain);
      started = context.currentTime;
      gain.gain.setValueAtTime(0, started);
      gain.gain.linearRampToValueAtTime(theme.gain, started + .9);
      source.start(started, offset);
      changed(false);
    } catch (_) {
      decoding = null;
      denied(id);
    } finally {
      if (id === generation) busy = false;
    }
  }

  // Keep one set of listeners per shared track, including during a surface swap.
  const gestures = ['keydown', 'pointerdown', 'click'];
  function retry(event) {
    if (!event.isTrusted || !blocked || paused || !master || localMute || signal.aborted) return;
    // The mute button itself handles this gesture. Let its click toggle once.
    if (event.target?.closest?.('#hero-spotlight-mute, #detail-spotlight-mute')) return;
    blocked = false;
    void play();
  }
  for (const type of gestures) window.addEventListener(type, retry, true);

  return {
    resume(enabled) {
      if (!paused && master === enabled) return;
      clearTimeout(fade);
      paused = false;
      master = enabled;
      changed(muted());
      if (muted()) silence(media ? .18 : 0);
      else void play();
    },
    pause(seconds) { paused = true; silence(seconds); },
    setMuted(value) {
      if (!master || paused || signal.aborted) return;
      localMute = value;
      blocked = false;
      try { localStorage.setItem('spectre_spotlight_muted', value ? '1' : '0'); } catch (_) {}
      changed(muted());
      if (value) silence(.18);
      else void play();
    },
    dispose() {
      paused = true;
      for (const type of gestures) window.removeEventListener(type, retry, true);
      silence(0);
      releaseMedia(true);
      safe(() => gain?.disconnect());
      safe(() => context?.close().catch(() => {}));
      context = gain = buffer = decoding = null;
    },
  };
}

// Mount the incoming surface before disposing the outgoing one. The audio
// lifetime spans that overlap, even if the first fetch or decode is pending.
const soundtracks = new Map();
function claimSoundtrack(manifest, base, autoplay, sharedAudio, changed, {isTV = false, prewarm = false} = {}) {
  const key = manifest.slug + ':' + manifest.revision;
  let entry = sharedAudio && soundtracks.get(key);
  if (!entry) {
    const lifetime = new AbortController();
    const listeners = new Set();
    entry = {lifetime, listeners, muted: true, track: soundtrack({
      manifest, base, autoplay, isTV, prewarm, signal: lifetime.signal,
      changed(value) {
        entry.muted = value;
        for (const listener of listeners) listener(value);
      },
    })};
    if (sharedAudio) soundtracks.set(key, entry);
  }
  entry.listeners.add(changed);
  changed(entry.muted);
  return {
    resume: entry.track.resume,
    pause: entry.track.pause,
    setMuted: entry.track.setMuted,
    dispose() {
      if (!entry.listeners.delete(changed) || entry.listeners.size) return;
      if (sharedAudio) soundtracks.delete(key);
      entry.lifetime.abort();
      entry.track.dispose();
    },
  };
}

/** @param {SpectreSpotlightMount} options @returns {SpectreSpotlightController} */
export function mount({root, overRoot = null, heroEl, overEl = overRoot, surface = 'home', item, manifest,
                       isTV, isMobile, reducedMotion, autoplay, onMute, sharedAudio = true, prewarm = false}) {
  const {slug, revision, fallback_palette: colors} = manifest;
  if (!colors || ![colors.base, colors.ambient, colors.highlight].every(hexColor) ||
      !/^[a-z0-9-]+$/.test(slug) || !/^[a-f0-9]{12}$/.test(revision) ||
      !['home', 'detail'].includes(surface)) throw Error('Invalid campaign');
  const base = '/tv/spotlights/' + slug + '/';
  const lifetime = new AbortController();
  const signal = lifetime.signal;
  const [maxWidth, maxHeight, maxLayers] = isTV ? [1024, 576, 4] : isMobile ? [720, 405, 3] : [1600, 900, 6];
  const maxOverHeight = isTV ? 640 : isMobile ? 480 : 1080;
  const dpr = Math.min(window.devicePixelRatio || 1, isTV || isMobile ? 1 : 1.5);
  const rates = isTV ? [24, 20, 15] : isMobile ? [30, 24, 15] : [60, 30, 24, 15];
  let fps = rates[0], slowWindows = 0;
  let worker, observer, watchdog, raf, ready = false, running = false, pending = false;
  let last = 0, nextFrame = 0, elapsed = 0, frames = 0, late = 0, sample = 0, visualFailed = false, muted = true;
  const layers = [], stages = [];
  const pointer = {x: 0, y: 0};
  let pointerEvent, pointerTime = 0, deferUntil = 0;
  let animations = [], stylesheetReady = false, firstPaint;
  let resizable = false, lastSize, lastOverSize;
  const audio = claimSoundtrack(manifest, base, autoplay, sharedAudio, value => {
    muted = value;
    if (ready) send({type: 'mute', muted});
    onMute(value);
  }, {isTV, prewarm});

  function moved(event) {
    if (running) pointerEvent = event;
  }

  function send(data) {
    try { worker?.postMessage(data); } catch (_) { visualFallback(); }
  }

  function cancel() {
    cancelAnimationFrame(raf);
    pointerEvent = null;
    pointer.x = pointer.y = pointerTime = 0;
    deferUntil = nextFrame = last = sample = frames = late = slowWindows = 0;
  }

  function release() {
    cancel();
    clearTimeout(watchdog);
    observer?.disconnect();
    observer = null;
    if (!isTV && !isMobile) window.removeEventListener('pointermove', moved);
    for (const {link, shadow} of stages) {
      link.onload = link.onerror = null;
      shadow.replaceChildren();
    }
    stages.length = 0;
    firstPaint = null;
    animations = [];
    const isolated = worker;
    worker = null;
    if (isolated) {
      isolated.onmessage = isolated.onerror = isolated.onmessageerror = null;
      if (ready && !visualFailed) {
        // Give cooperative cleanup one turn. A stuck scene cannot block navigation.
        const finish = () => {
          clearTimeout(timer);
          isolated.onmessage = null;
          isolated.terminate();
        };
        const timer = setTimeout(finish, 200);
        isolated.onmessage = event => { if (event.data.type === 'disposed') finish(); };
        try { isolated.postMessage({type: 'dispose'}); } catch (_) { finish(); }
      } else isolated.terminate();
    }
    ready = pending = stylesheetReady = false;
    layers.length = 0;
  }

  function visualFallback() {
    if (signal.aborted || visualFailed) return;
    visualFailed = true;
    release();
  }

  function size(el, limit) {
    const width = el.clientWidth || maxWidth;
    const height = el.clientHeight || limit;
    if (isTV && limit === maxOverHeight) {
      // Home covers only 88vh. Sample both axes up to their own caps, and
      // preserve the display aspect for the scene's projection.
      return {width: Math.min(width, maxWidth), height: Math.min(height, limit),
              aspect: width / height, dpr, maxFps: fps};
    }
    const scale = Math.min(dpr, maxWidth / width, limit / height);
    return {width: Math.round(width * scale), height: Math.round(height * scale), dpr, maxFps: fps};
  }

  function sameSize(a, b) {
    return a?.width === b?.width && a?.height === b?.height && a?.aspect === b?.aspect && a?.maxFps === b?.maxFps;
  }

  function resize(retarget = false) {
    const current = size(heroEl, maxHeight);
    const over = overRoot ? size(overEl, maxOverHeight) : null;
    // ResizeObserver also fires on first observation. Don't redraw the warm bitmap.
    if (!retarget && sameSize(current, lastSize) && sameSize(over, lastOverSize)) return;
    lastSize = current;
    lastOverSize = over;
    send({type: 'resize', size: current, overSize: over, ...(retarget && {surface, manifest, item})});
  }

  function paint(changes) {
    if (changes.length > maxLayers * 3) throw Error('Layer budget');
    const before = layers.length;
    for (const {id, className, parent, over, opacity, transform, color} of changes) {
      if (!Number.isInteger(id) || id < 0 || id >= maxLayers) throw Error('Layer ID');
      if (color !== undefined && !hexColor(color)) throw Error('Layer color');
      if (className !== undefined) {
        if (id !== layers.length || typeof className !== 'string' || !/^[a-z][\w-]{0,47}$/.test(className))
          throw Error('Layer name or order');
        if (parent !== undefined && (!Number.isInteger(parent) || parent < 0 || parent >= id))
          throw Error('Layer parent');
        const layer = document.createElement('div');
        layer.className = className;
        const container = parent === undefined ? stages[over && overRoot ? 1 : 0].shadow : layers[parent];
        container.appendChild(layer);
        layers.push(layer);
      } else {
        if (id >= layers.length) throw Error('Unknown layer');
        if (opacity != null) layers[id].style.opacity = String(Math.min(1, Math.max(0, opacity)));
        if (transform != null && typeof transform === 'string' && transform.length <= 512) {
          layers[id].style.transform = transform;
        }
      }
    }
    // Drive CSS keyframes from the same capped clock, even on a 120 Hz panel.
    if (!frames || before !== layers.length) {
      animations = stages.flatMap(({shadow}) => shadow.getAnimations?.() || []);
      for (const animation of animations) animation.pause();
    }
    for (const animation of animations) animation.currentTime = elapsed;
  }

  function tick(time) {
    if (!running || !ready || signal.aborted) return;
    raf = requestAnimationFrame(tick);
    // A slightly late display callback must not push the next deadline out
    // by a whole refresh. Drop missed slots instead of catching up in bursts.
    if (time < deferUntil || time + 2 < nextFrame) return;
    sample ||= time;
    frames++;
    if (pending || (last && time - last > 1500 / fps + 2)) late++;
    if (time - sample >= (isTV ? 3000 : 2000)) {
      slowWindows = late > frames * .2 ? slowWindows + 1 : 0;
      if (slowWindows >= (isTV ? 2 : 1)) {
        slowWindows = 0;
        const next = rates[rates.indexOf(fps) + 1];
        if (!next) return visualFallback();
        fps = next;
        resize();
      }
      frames = late = 0;
      sample = time;
    }
    const interval = 1000 / fps;
    nextFrame = (nextFrame && time - nextFrame < interval / 2 ? nextFrame : time) + interval;
    if (pending) return;
    const delta = last ? Math.min(100, time - last) : 0;
    last = time;
    elapsed += delta;
    pending = true;
    watchdog = setTimeout(visualFallback, 1500);
    if (pointerEvent && (!pointerTime || time - pointerTime >= 1000 / 30)) {
      pointer.x = Math.max(-1, Math.min(1, 2 * pointerEvent.clientX / window.innerWidth - 1));
      pointer.y = Math.max(-1, Math.min(1, 2 * pointerEvent.clientY / window.innerHeight - 1));
      pointerTime = time;
      pointerEvent = null;
    }
    send({type: 'frame', time: elapsed, delta, pointer});
  }

  function start() {
    if (!observer) {
      try {
        observer = new ResizeObserver(() => resize());
        observer.observe(heroEl);
        if (overRoot) observer.observe(overEl);
        if (!isTV && !isMobile) window.addEventListener('pointermove', moved, {passive: true});
      } catch (_) { return visualFallback(); }
    }
    if (pending) watchdog = setTimeout(visualFallback, 1500);
    send({type: 'resume'});
    send({type: 'mute', muted});
    raf = requestAnimationFrame(tick);
  }

  // Moving a <link> to a new shadow root starts another request. Keep
  // self-contained TV rules with the stage. Asset URLs need the original base.
  function keepStyles() {
    const sheet = stages[0].link.sheet;
    if (!sheet) return;
    const css = Array.from(sheet.cssRules, rule => rule.cssText).join('\n');
    if (!css || /url\(/i.test(css)) return;
    for (const {link, control} of stages) {
      control.textContent = css + '\n' + control.textContent;
      link.remove();
    }
  }

  function paintInitial() {
    if (!stylesheetReady || !firstPaint) return;
    clearTimeout(watchdog);
    try {
      // The scene draws its initial bitmap in mount(). Apply the matching
      // CSS layers at time zero while the worker's actor is still paused.
      if (isTV && resizable && overRoot) safe(keepStyles);
      paint(firstPaint);
      firstPaint = null;
      ready = true;
      if (running) start();
    } catch (_) { visualFallback(); }
  }

  function motion() {
    if (signal.aborted || visualFailed || (!running && !prewarm) || worker) return;
    clearTimeout(watchdog);
    watchdog = setTimeout(visualFallback, 6000);
    try {
      const initial = lastSize = size(heroEl, maxHeight);
      const overSize = lastOverSize = overRoot ? size(overEl, maxOverHeight) : null;
      const [backCanvas, overCanvas] = stages.map(({canvas}, index) => {
        if (!canvas) return null;
        const dimensions = index ? overSize : initial;
        canvas.width = dimensions.width;
        canvas.height = dimensions.height;
        return canvas.transferControlToOffscreen();
      });
      worker = new Worker('/tv/spotlights/worker.js', {type: 'module'});
      worker.onerror = worker.onmessageerror = visualFallback;
      worker.onmessage = ({data}) => {
        if (signal.aborted || visualFailed) return;
        try {
          if (!Array.isArray(data.changes)) return visualFallback();
          if (data.type === 'ready' && !ready && !firstPaint) {
            firstPaint = data.changes;
            resizable = data.resizable;
            paintInitial();
          } else if (data.type === 'paint' && pending) {
            clearTimeout(watchdog);
            pending = false;
            if (running && (!isTV || data.changes.length !== 0 || animations.length)) paint(data.changes);
          } else visualFallback();
        } catch (_) { visualFallback(); }
      };
      worker.postMessage({type: 'start', base, revision, maxLayers, surface, canvas: backCanvas,
                          overCanvas: overCanvas || null, size: initial, overSize, manifest, item, isTV, isMobile},
                         [backCanvas, overCanvas].filter(Boolean));
    } catch (_) { visualFallback(); }
  }

  // Older webOS engines support eight-digit hex colors but lack color-mix().
  const tint = (name, strength) => isTV
    ? colors[name] + Math.round(255 * strength / 100).toString(16).padStart(2, '0')
    : `color-mix(in srgb, var(--spot-${name}, ${colors[name]}) ${strength}%, transparent)`;
  root.style.background = `radial-gradient(ellipse at 79% 34%, ${tint('highlight', 15)}, ${tint('ambient', 25)} 28%, transparent 62%),
    linear-gradient(90deg, transparent 45%, ${tint('base', 25)})`;
  function prepareMotion() {
    if (reducedMotion || !window.Worker || !root.attachShadow) return;
    visualFailed = false;
    fps = rates[0];
    try {
      const hosts = overRoot ? [root, overRoot] : [root];
      let waiting = hosts.length;
      for (const host of hosts) {
        // On webOS the back stage is CSS-only. The worker still receives
        // both layout sizes, but only the foreground owns a bitmap.
        const canvas = isTV && overRoot && host === root ? null : document.createElement('canvas');
        if (canvas && !canvas.transferControlToOffscreen) return visualFallback();
        const shadow = host.shadowRoot || host.attachShadow({mode: 'open'});
        if (canvas) canvas.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;pointer-events:none';
        const link = document.createElement('link');
        link.rel = 'stylesheet';
        link.href = base + 'scene.css?v=' + revision;
        link.onload = () => {
          if (signal.aborted || visualFailed || --waiting) return;
          stylesheetReady = true;
          if (worker) paintInitial();
          else {
            clearTimeout(watchdog);
            motion();
          }
        };
        link.onerror = visualFallback;
        // Hold keyframes until paint() advances their timeline. This also
        // freezes autonomous CSS on engines without ShadowRoot.getAnimations.
        const control = document.createElement('style');
        control.textContent = '*,*::before,*::after{pointer-events:none!important;animation-play-state:paused!important}' +
          (isTV ? '*,*::before,*::after{transition:none!important}' : '');
        stages.push({link, control, shadow, canvas});
        shadow.replaceChildren(link, control);
        if (canvas) shadow.appendChild(canvas);
      }
      // Load the module and its scene in parallel with both stylesheets.
      if (prewarm) motion();
      else if (stages.length) watchdog = setTimeout(visualFallback, 6000);
    } catch (_) { visualFallback(); }
  }
  function show() {
    root.classList.add('visible');
    overRoot?.classList.add('visible');
  }
  // Avoid a redundant opacity transition on initial reveal while leaving later
  // pause/resume fades intact.
  function finishPrewarm() {
    if (!prewarm) return;
    prewarm = false;
    root.style.transition = '';
    if (overRoot) overRoot.style.transition = '';
  }
  if (prewarm) {
    root.style.transition = 'none';
    if (overRoot) overRoot.style.transition = 'none';
    show();
  }
  prepareMotion();
  return {
    resume(master) {
      if (signal.aborted) return;
      finishPrewarm();
      show();
      if (!running) {
        running = true;
        if (visualFailed) prepareMotion();
        if (ready) start();
        else if (stylesheetReady) motion();
      }
      audio.resume(master);
    },
    pause(seconds = .18) {
      if (signal.aborted) return;
      finishPrewarm();
      root.classList.remove('visible');
      overRoot?.classList.remove('visible');
      if (running && ready) send({type: 'pause'});
      if (pending) clearTimeout(watchdog);
      cancel();
      running = false;
      audio.pause(seconds);
    },
    interact(now) {
      if (!isTV || !running) return;
      // Ignore the intentional gap in both the simulation and the FPS budget.
      deferUntil = now + 280;
      last = nextFrame = 0;
    },
    retarget(next) {
      // Move the existing canvas and static layers together. The TV scene
      // reframes its live objects on resize, keeping its worker and sprite kit.
      if (!isTV || !running || !ready || !resizable || animations.length || !overRoot || !next.overRoot ||
          next.manifest.slug !== slug || next.manifest.revision !== revision) return false;
      try {
        const targets = [next.root, next.overRoot].map(host => host.shadowRoot || host.attachShadow({mode: 'open'}));
        observer.disconnect();
        stages.forEach((stage, i) => {
          stage.link.onload = null;
          targets[i].replaceChildren(...stage.shadow.children);
          stage.shadow = targets[i];
        });
        root.classList.remove('visible');
        overRoot.classList.remove('visible');
        next.root.style.background = root.style.background;
        root.style.background = '';
        ({root, overRoot, heroEl, overEl = overRoot, surface, manifest, item} = next);
        observer.observe(heroEl);
        observer.observe(overEl);
        resize(true);
        return true;
      } catch (_) {
        visualFallback();
        return false;
      }
    },
    setMuted(value) { if (!signal.aborted) audio.setMuted(value); },
    dispose() {
      if (signal.aborted) return;
      finishPrewarm();
      lifetime.abort();
      running = false;
      audio.dispose();
      release();
      root.classList.remove('visible');
      overRoot?.classList.remove('visible');
      root.style.background = '';
    },
  };
}
