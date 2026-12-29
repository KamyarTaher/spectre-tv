/* Persistent webOS video surface. Native HLS on TV and Safari, local MSE adapter on Chromium. */
window.createSpectrePlayer = function (ui) {
  'use strict';
  const $ = id => document.getElementById(id);
  const root = $('player'), prep = $('p-prep'), drawer = $('p-drawer');
  const video = /** @type {HTMLVideoElement} */ ($('screen'));
  const elBack = $('p-back'), elCancel = $('p-cancel'), elRewind = $('p-rewind'), elForward = $('p-forward'),
    elTracks = $('p-tracks'), elNext = $('p-next'), elFiller = $('p-filler'), elFillerLabel = $('p-filler-label'), elToggle = $('p-toggle'), elControls = $('p-controls'),
    elBadges = $('p-badges'), elEnds = $('p-ends'), elClock = $('p-clock'), elToast = $('p-toast'), elBusy = $('p-busy'),
    elPos = $('p-pos'), elRemaining = $('p-remaining'), elDuration = $('p-duration'),
    elBuffered = $('p-buffered'), elPlayed = $('p-played'), elHead = $('p-head'), elSubs = $('p-subs'), elPics = $('p-pics'),
    elPicsHigh = /** @type {HTMLCanvasElement} */ ($('p-pics-high')), elPicsLow = /** @type {HTMLCanvasElement} */ ($('p-pics-low')),
    elSkip = $('p-skip'), elCountdown = $('p-countdown'), elPlayNext = $('p-play-next'), elStay = $('p-stay'),
    elUp = $('p-up'), elNextTitle = $('p-next-title'), elReady = $('p-ready'), elBubble = $('p-bubble'), elShot = $('p-shot'),
    elError = $('p-error'), elRetry = $('p-retry'), elStats = $('p-stats'),
    elPrepTitle = $('p-prep-title'), elPrepEp = $('p-prep-ep'), elPrepBack = $('p-prep-back'),
    elTitle = $('p-title'), elEpisode = $('p-episode'), elScrub = $('p-scrub');
  const countdownBar = elCountdown && elCountdown.querySelector ? elCountdown.querySelector('i') : null;
  const elPlayNextLabel = $('p-play-next-label');
  const base = '/api/tv/stream/';
  const webos = !!window.webOSSystem || /Web0S|webOS/i.test(navigator.userAgent);
  const android = window.spectreAndroid;
  const television = webos || !!android;      // A television: its remote, its own volume, nobody touches the picture.
  android?.adopt(video);
  const macApp = () => window.spectreMac?.isApp ? window.spectreMac : null;
  const touch = () => window.matchMedia?.('(pointer: coarse)').matches || navigator.maxTouchPoints > 0;
  function nativeHls() {
    if (android) return true;
    // Chromium can report "maybe" despite needing the MSE adapter.
    if (!webos && window.MediaSource && /Chrome|Chromium|Edg\//.test(navigator.userAgent)) return false;
    return video.canPlayType?.('application/vnd.apple.mpegurl') || video.canPlayType?.('application/x-mpegURL');
  }
  function capabilities() {
    const caps = {webos, mbps: link()};
    const ua = navigator.userAgent;
    const apple = macApp() || /SpectreTVMac/i.test(ua) ||
      (/Macintosh|iPhone|iPad|iPod/i.test(ua) && /Safari/i.test(ua) && !/Chrome|Chromium|CriOS|Edg|Firefox|FxiOS|OPR/i.test(ua));
    if (android) return {...caps, android: android.abilities};
    if (webos || !apple || !nativeHls() || !video.canPlayType?.('application/vnd.apple.mpegurl')) return caps;
    const hevc = ['hvc1.1.6.L93.B0', 'hvc1.2.4.L153.B0', 'hvc1'].some(codec => {
      const mime = 'video/mp4; codecs="' + codec + '"';
      return video.canPlayType(mime) || window.MediaSource?.isTypeSupported?.(mime);
    });
    return {...caps, hevc_fmp4: hevc, eac3: !!video.canPlayType('audio/mp4; codecs="ec-3"')};
  }
  const clockFmt = typeof Intl === 'object' && Intl.DateTimeFormat
    ? new Intl.DateTimeFormat('en-US', {hour: '2-digit', minute: '2-digit', hourCycle: 'h23'}) : null;
  const formatClock = d => clockFmt ? clockFmt.format(d) : d.toLocaleTimeString('en-US', {hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
  const deviceId = (() => {
    const key = 'spectre_device_id';
    try {
      const saved = window.sessionStorage && window.sessionStorage.getItem(key);
      if (saved) return saved;
    } catch (_) {}
    const id = (television ? 'tv-' : 'web-') + Array.from(crypto.getRandomValues(new Uint32Array(3)), n => n.toString(16)).join('');
    try { if (window.sessionStorage) window.sessionStorage.setItem(key, id); } catch (_) {}
    return id;
  })();
  const svg = body => '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true">' + body + '</svg>';
  const pause = svg('<path stroke-width="4" d="M8 5v14m8-14v14"/>');
  const turn = svg('<path d="M4.4 7a9.2 9.2 0 1 1-1.2 8M4 2v5h5"/>').replace('class="icon"', 'class="icon p-turn"');
  elBack.innerHTML = ui.icon('back');
  if (elPrepBack) elPrepBack.innerHTML = ui.icon('back') + 'Back';
  elCancel.insertAdjacentHTML('afterbegin', ui.icon('back'));
  elPlayNext.insertAdjacentHTML('afterbegin', ui.icon('play'));
  elReady.insertAdjacentHTML('afterbegin', ui.icon('check'));
  elRewind.innerHTML = elForward.innerHTML = turn + '<span class="p-sec">10</span>';
  elTracks.insertAdjacentHTML('afterbegin', svg('<rect x="2" y="4" width="20" height="14" rx="3"/><path d="M7 18v3l5-3M6 10h4m4 0h4M6 14h12"/>'));
  elFiller.insertAdjacentHTML('afterbegin', svg('<path fill="currentColor" d="M3 5l9 7-9 7zM12 5l9 7-9 7z"/>'));
  elNext.insertAdjacentHTML('afterbegin', svg('<path fill="currentColor" d="M4 5l12 7-12 7z"/><path d="M19 5v14"/>'));
  const iconVolOn = svg('<path d="M11 5L6 9H2v6h4l5 4V5z"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/><path d="M19 5a9.5 9.5 0 0 1 0 14"/>');
  const iconVolLow = svg('<path d="M11 5L6 9H2v6h4l5 4V5z"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/>');
  const iconVolMute = svg('<path d="M11 5L6 9H2v6h4l5 4V5z"/><path d="M22 9l-6 6m0-6l6 6"/>');
  const iconFsEnter = svg('<path d="M8 3H5a2 2 0 0 0-2 2v3m18 0V5a2 2 0 0 0-2-2h-3m0 18h3a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2h3"/>');
  const iconFsExit = svg('<path d="M4 14h4v4m12-4h-4v4M4 10h4V6m12 4h-4V6"/>');
  let muteBtn = null, volInput = null, fsBtn = null, lastVolume = 1, wheelAccum = 0, wheelAt = 0;
  let pipBtn, airplayBtn, nativeFullscreen = false, inPip = false, landscape = false, volumeWritable = true;
  function loadVolume() {
    try {
      const raw = window.localStorage && window.localStorage.getItem('spectre_volume');
      if (raw == null) return 1;
      const parsed = Number(raw);
      if (isFinite(parsed)) return Math.max(0, Math.min(1, parsed > 1 ? parsed / 100 : parsed));
    } catch (_) {}
    return 1;
  }
  function saveVolume(v) {
    try {
      if (window.localStorage) window.localStorage.setItem('spectre_volume', String(Math.round(v * 100) / 100));
    } catch (_) {}
  }
  function syncVolumeUI() {
    const vol = typeof video.volume === 'number' && isFinite(video.volume) ? Math.max(0, Math.min(1, video.volume)) : 1;
    const muted = !!video.muted || vol === 0;
    const pct = muted ? 0 : Math.round(vol * 100);
    if (muteBtn) {
      muteBtn.innerHTML = muted ? iconVolMute : pct < 50 ? iconVolLow : iconVolOn;
      if (muteBtn.setAttribute) {
        muteBtn.setAttribute('aria-label', muted ? 'Unmute' : 'Mute');
        muteBtn.setAttribute('aria-pressed', String(muted));
      }
    }
    if (volInput) {
      volInput.value = String(pct);
      if (volInput.setAttribute) volInput.setAttribute('aria-valuetext', pct + '%');
      if (volInput.style && volInput.style.setProperty) volInput.style.setProperty('--vol', pct + '%');
    }
  }
  function setVolume(nextVol, notify) {
    const clamped = Math.round(Math.max(0, Math.min(1, nextVol)) * 100) / 100;
    if (clamped > 0) lastVolume = clamped;
    try {
      video.volume = clamped;
      video.muted = clamped === 0;
    } catch (_) {}
    saveVolume(clamped);
    syncVolumeUI();
    if (notify) toast(clamped === 0 ? 'Muted' : 'Volume ' + Math.round(clamped * 100) + '%');
  }
  function toggleMute(notify) {
    const isMuted = !!video.muted || video.volume === 0;
    if (isMuted) {
      const target = lastVolume > 0 ? lastVolume : 1;
      try {
        video.muted = false;
        video.volume = target;
      } catch (_) {}
      saveVolume(target);
      syncVolumeUI();
      if (notify) toast('Sound on');
    } else {
      if (typeof video.volume === 'number' && video.volume > 0) lastVolume = video.volume;
      try { video.muted = true; } catch (_) {}
      syncVolumeUI();
      if (notify) toast('Muted');
    }
  }
  function stepVolume(delta) {
    if (!volumeWritable) return;
    const baseVol = video.muted ? 0 : (typeof video.volume === 'number' && isFinite(video.volume) ? video.volume : 1);
    setVolume(baseVol + delta, true);
    osd();
  }
  function isFullscreen() {
    if (macApp()) return !!macApp().fullscreen;
    return nativeFullscreen || !!(document.fullscreenElement || document.webkitFullscreenElement);
  }
  function syncFullscreenUI() {
    if (!fsBtn) return;
    const active = isFullscreen();
    fsBtn.innerHTML = active ? iconFsExit : iconFsEnter;
    if (fsBtn.setAttribute) {
      fsBtn.setAttribute('aria-label', active ? 'Exit full screen' : 'Full screen');
      fsBtn.setAttribute('aria-pressed', String(active));
    }
  }
  function exitFullscreenSafe() {
    try {
      if (macApp()) {
        if (macApp().fullscreen) macApp().toggleFullscreen();
        return;
      }
      if (nativeFullscreen) return video.webkitExitFullscreen?.();
      const exit = document.exitFullscreen || document.webkitExitFullscreen;
      if (typeof exit === 'function') {
        const p = exit.call(document);
        if (p && typeof p.catch === 'function') p.catch(() => {});
      }
    } catch (_) {}
  }
  function toggleFullscreen() {
    try {
      if (macApp()) {
        const entering = !macApp().fullscreen;
        if (session) session.enteredMacFs = entering;
        macApp().toggleFullscreen();
      } else if (isFullscreen()) {
        exitFullscreenSafe();
      } else if (document.fullscreenEnabled === false && typeof video.webkitEnterFullscreen === 'function') {
        video.webkitEnterFullscreen();
      } else {
        const req = root.requestFullscreen || root.webkitRequestFullscreen;
        if (typeof req === 'function') {
          const p = req.call(root);
          if (p && typeof p.catch === 'function') p.catch(() => {});
        } else if (typeof video.webkitEnterFullscreen === 'function') {
          video.webkitEnterFullscreen();
        }
      }
    } catch (_) {}
    syncFullscreenUI();
    osd();
  }
  function fullscreenChanged() {
    syncFullscreenUI();
    syncPresentation();
    if (macApp() || !window.screen?.orientation) return;
    const orientation = window.screen.orientation;
    const shouldLock = !!session && touch() && isFullscreen();
    if (landscape === shouldLock) return;
    landscape = shouldLock;
    try {
      if (landscape) orientation.lock?.('landscape').catch(() => {});
      else orientation.unlock?.();
    } catch (_) {}
  }
  function syncPresentation() {
    const native = nativeFullscreen || inPip;
    elSubs.hidden = elPics.hidden = native;
    if (pipBtn) pipBtn.setAttribute('aria-pressed', String(inPip));
    if (ownedTrack) ownedTrack.mode = native && session?.sub >= 0 ? 'showing' : 'disabled';
  }
  async function togglePip() {
    if (!pipBtn || !session?.play || session.failed) return;
    try {
      if (document.pictureInPictureElement === video) await document.exitPictureInPicture();
      else if (document.pictureInPictureEnabled && video.requestPictureInPicture) await video.requestPictureInPicture();
      else video.webkitSetPresentationMode(inPip ? 'inline' : 'picture-in-picture');
    } catch (_) { toast('Picture in Picture unavailable.'); }
  }
  function outputButton(id, label, shape, action) {
    const control = document.createElement('button');
    control.id = id;
    control.type = 'button';
    control.title = label;
    control.setAttribute('aria-label', label);
    control.innerHTML = svg(shape);
    control.onclick = () => { autoAdvances = 0; action(); };
    elControls.appendChild(control);
    return control;
  }
  let ownedTrack = null;
  const nativeCues = [];
  function mirrorCues(s) {
    if (television || !window.VTTCue || !video.addTextTrack) return;
    if (!ownedTrack && !s.cues.length) return;
    try {
      if (!ownedTrack) ownedTrack = video.addTextTrack('subtitles', 'Subtitles', '');
      // A disabled track may expose a null .cues list in WebKit.
      while (nativeCues.length) {
        try { ownedTrack.removeCue(nativeCues.pop()); } catch (_) {}
      }
      for (const cue of s.cues) {
        if (cue.image) continue;        // The system's own player only takes text.
        const start = Math.max(0, cue.start + s.subOffset - s.play.t0);
        const end = Math.max(0, cue.end + s.subOffset - s.play.t0);
        if (!(end > start)) continue;
        const text = cue.value.replace(/&/g, '&amp;').replace(/</g, '&lt;');
        const entry = new window.VTTCue(start, end, text);
        ownedTrack.addCue(entry);
        nativeCues.push(entry);
      }
      syncPresentation();
    } catch (_) { /* DOM cues remain available on partial TextTrack implementations. */ }
  }
  if (!television) {
    const savedVol = loadVolume();
    lastVolume = savedVol > 0 ? savedVol : 1;
    try {
      video.volume = .5;
      volumeWritable = video.volume === .5;
      if (volumeWritable) video.volume = savedVol;
    } catch (_) { volumeWritable = false; }
    video.muted = savedVol === 0;
    const controls = elControls;
    if (controls && typeof document.createElement === 'function' && typeof controls.appendChild === 'function') {
      const volWrap = document.createElement('div');
      volWrap.className = 'p-vol-wrap';
      muteBtn = document.createElement('button');
      muteBtn.id = 'p-mute';
      muteBtn.type = 'button';
      volInput = document.createElement('input');
      volInput.id = 'p-vol';
      volInput.type = 'range';
      volInput.min = '0';
      volInput.max = '100';
      volInput.step = '1';
      if (volInput.setAttribute) volInput.setAttribute('aria-label', 'Volume');
      volWrap.appendChild(muteBtn);
      volWrap.appendChild(volInput);
      if (volumeWritable) controls.appendChild(volWrap);
      else controls.appendChild(muteBtn);
      const canWebkitPip = typeof video.webkitSupportsPresentationMode === 'function'
        ? video.webkitSupportsPresentationMode('picture-in-picture')
        : typeof video.webkitSetPresentationMode === 'function';
      if (document.pictureInPictureEnabled || canWebkitPip) {
        pipBtn = outputButton('p-pip', 'Picture in Picture',
          '<rect x="2" y="4" width="20" height="16" rx="2"/><rect x="11" y="11" width="8" height="6" rx="1" fill="currentColor"/>', togglePip);
      }
      if (typeof video.webkitShowPlaybackTargetPicker === 'function') {
        airplayBtn = outputButton('p-airplay', 'AirPlay',
          '<path d="M5 17H3V4h18v13h-2M12 14l6 7H6z"/>', () => video.webkitShowPlaybackTargetPicker());
        airplayBtn.hidden = !!window.WebKitPlaybackTargetAvailabilityEvent;
        video.addEventListener('webkitplaybacktargetavailabilitychanged', e => {
          airplayBtn.hidden = e.availability !== 'available';
        });
      }
      fsBtn = document.createElement('button');
      fsBtn.id = 'p-fullscreen';
      fsBtn.type = 'button';
      controls.appendChild(fsBtn);
      muteBtn.onclick = () => { autoAdvances = 0; toggleMute(true); osd(); };
      volInput.oninput = () => { autoAdvances = 0; setVolume(Number(volInput.value) / 100, false); osd(); };
      volInput.onchange = () => { volInput.blur(); osd(); };
      fsBtn.onclick = () => { autoAdvances = 0; toggleFullscreen(); };
      syncVolumeUI();
      syncFullscreenUI();
    }
    video.addEventListener('volumechange', syncVolumeUI);
    document.addEventListener('fullscreenchange', fullscreenChanged);
    document.addEventListener('webkitfullscreenchange', fullscreenChanged);
    window.addEventListener('spectremac:fullscreen', syncFullscreenUI);
    video.addEventListener('webkitbeginfullscreen', () => { nativeFullscreen = true; fullscreenChanged(); });
    video.addEventListener('webkitendfullscreen', () => { nativeFullscreen = false; fullscreenChanged(); });
    video.addEventListener('enterpictureinpicture', () => { inPip = true; syncPresentation(); });
    video.addEventListener('leavepictureinpicture', () => { inPip = false; syncPresentation(); });
    video.addEventListener('webkitpresentationmodechanged', () => {
      inPip = video.webkitPresentationMode === 'picture-in-picture';
      nativeFullscreen = video.webkitPresentationMode === 'fullscreen';
      fullscreenChanged();
    });
    video.addEventListener('dblclick', e => {
      if (Date.now() < ignoreMouseUntil || !session || !session.play || session.failed || !drawer.hidden) return;
      if (e && e.preventDefault) e.preventDefault();
      autoAdvances = 0;
      toggleFullscreen();
    });
    root.addEventListener('wheel', e => {
      if (!session || !session.play || !session.started || session.failed || !drawer.hidden) return;
      if (!e || !e.deltaY || e.ctrlKey || Math.abs(e.deltaX || 0) > Math.abs(e.deltaY)) return;
      if (e.preventDefault) e.preventDefault();
      autoAdvances = 0;
      const now = Date.now();
      if (e.deltaMode === 0 && Math.abs(e.deltaY) < 24) {
        if (now - wheelAt > 300 || (wheelAccum && Math.sign(wheelAccum) !== Math.sign(e.deltaY))) wheelAccum = 0;
        wheelAt = now;
        wheelAccum += e.deltaY;
        if (Math.abs(wheelAccum) < 24) return;
        const dir = wheelAccum < 0 ? 0.05 : -0.05;
        wheelAccum = 0;
        return stepVolume(dir);
      }
      stepVolume(e.deltaY < 0 ? 0.05 : -0.05);
    }, {passive: false});
    // Reserve the actual height of the controls as devices rotate and optional
    // output buttons appear. No layout reads in the playback clock.
    if (typeof ResizeObserver === 'function') {
      const footer = root.querySelector('#p-osd footer');
      const sizes = new ResizeObserver(entries => {
        for (const entry of entries) {
          const height = entry.borderBoxSize?.[0]?.blockSize || entry.target.getBoundingClientRect().height;
          if (height) root.style.setProperty('--' + (entry.target === footer ? 'footer' : entry.target.id) + '-height', height + 'px');
        }
      });
      for (const node of [footer, elSkip, elCountdown]) sizes.observe(node);
    }
  }
  let session = null, hlsLibrary, hideTimer, seekTimer, aimTimer, aimed = null, toastTimer, tickTimer, stallTimer, busyTimer, measureTimer, autoAdvances = 0;
  let scrubRect = null, scrubHoverFrame = 0, scrubHoverX = 0;
  let dragId = null, ignoreScrubClickUntil = 0, ignoreMouseUntil = 0, tapStart = null, tapTimer, tapSide, tapUntil = 0;
  let wakeAfter = 0, wakeFrom = null;
  const post = (path, body, options = {}) => ui.api(base + path, {method: 'POST', body, ...options});
  // What this screen's link really carries. The server fits the bit rate to it: a TV on a
  // 9 Mbit/s Wi-Fi link can never play a 26 Mbit/s original, however it is packaged.
  const linkLifetime = 30 * 60 * 1000;
  let links = [], measuring = null;
  function link() {
    const now = Date.now();
    const best = links.find(m => now - m.at < linkLifetime);
    return best && best.mbps;
  }
  function cancelMeasure() {
    clearTimeout(measureTimer);
    if (measuring && measuring.controller) measuring.controller.abort();
    measuring = null;
  }
  async function measure() {
    if (measuring || session || held || document.hidden || typeof fetch !== 'function' || typeof performance !== 'object') return;
    const delay = typeof ui.linkProbeDelay === 'function' ? Number(ui.linkProbeDelay()) : 0;
    if (delay > 0 && isFinite(delay)) {
      clearTimeout(measureTimer);
      measureTimer = setTimeout(measure, Math.min(delay, 30000));
      return;
    }
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    const probe = measuring = {controller};
    const timeout = setTimeout(() => { if (measuring === probe) cancelMeasure(); }, 15000);
    try {
      // 1.6 MB, counted from the first byte. A tenth of that, waiting included, made 11 Mbit/s of a 40 Mbit/s
      // link: the TV then got a film encoded again instead of the film.
      const response = await fetch('/tv/brand-intro.mp4?probe=' + Date.now(),
        {cache: 'no-store', signal: controller ? controller.signal : undefined});
      if (!response.ok || measuring !== probe) return;
      const began = performance.now();
      const data = await response.arrayBuffer();
      const elapsed = performance.now() - began;
      if (measuring !== probe || document.hidden || data.byteLength < 100000 || !(elapsed > 0)) return;
      const mbps = Math.round(data.byteLength * 8 / elapsed / 100) / 10;
      if (!(mbps >= .5 && mbps <= 10000)) return; // Same bounds as the streamer.
      const at = Date.now();
      // A slower probe can take over when the faster sample expires. It
      // must neither evict the good reading nor extend its lifetime.
      links = links.filter(m => at - m.at < linkLifetime && m.mbps > mbps);
      links.push({mbps, at});
    } catch (_) { /* Keep the last good reading on timeout or cancellation. */ }
    finally {
      clearTimeout(timeout);
      if (measuring === probe) measuring = null;
    }
  }
  setTimeout(measure, 5500);
  setTimeout(measure, 30000);
  const finite = n => typeof n === 'number' && isFinite(n) && n >= 0;
  const pad = n => String(n).padStart(2, '0');
  const setText = (el, str) => { if (el && el.textContent !== str) el.textContent = str; };
  function trackTag(track) {
    return normAudioLang(track.language).toUpperCase() || (track.label || track.title || '').split(' · ')[0];
  }
  const time = seconds => {
    const t = Math.max(0, Math.floor(seconds || 0));
    return (t >= 3600 ? Math.floor(t / 3600) + ':' : '') + pad(Math.floor(t / 60) % 60) + ':' + pad(t % 60);
  };
  const FILLER = {full: ' · Filler', half: ' · Half filler'};
  const number = ({season, episode, filler}) => 'S' + pad(season) + ' · E' + pad(episode) + (FILLER[filler] || '');
  const episode = s => s.body.media_type === 'bonus' ? 'Extra · ' + s.body.film : s.body.media_type === 'tv' ? number({season: s.body.season, episode: s.body.episode, filler: s.play?.filler})
    + (s.options.name ? '   ' + s.options.name : '') : '';
  const current = s => s.seekingTo != null ? s.seekingTo : dropped(s) ? s.startAt : video.currentTime + (s.play ? s.play.t0 : 0);
  const media = !television && navigator.mediaSession;
  let wakeRequest = null;
  function releaseWake() {
    const lock = wakeRequest?.lock;
    wakeRequest = null;
    if (lock) {
      try { lock.release()?.catch(() => {}); } catch (_) {}
    }
  }
  async function acquireWake() {
    if (television || !navigator.wakeLock || wakeRequest || document.hidden || video.paused ||
        !session?.started || session.loading || session.failed) return;
    const request = wakeRequest = {lock: null};
    try {
      const lock = await navigator.wakeLock.request('screen');
      if (request !== wakeRequest) return await lock.release();
      request.lock = lock;
      lock.addEventListener?.('release', () => { if (wakeRequest === request) wakeRequest = null; });
    } catch (_) { if (wakeRequest === request) wakeRequest = null; }
  }
  function playbackState(s, playing) {
    if (television) return;
    if (playing) acquireWake();
    else releaseWake();
    try {
      macApp()?.setPlayback({active: !!s, playing, title: s ? s.item.title : '',
        subtitle: s ? episode(s) || String(s.item.year || '') : ''});
    } catch (_) {}
    if (media) {
      try { media.playbackState = !s ? 'none' : playing ? 'playing' : 'paused'; } catch (_) {}
    }
  }
  function publishPosition(s) {
    if (!media?.setPositionState || !s.play) return;
    const duration = s.play.duration, position = current(s);
    if (!finite(duration) || !duration || !Number.isFinite(position)) return;
    const second = Math.floor(position);
    if (s.mediaSecond === second && s.mediaRate === video.playbackRate) return;
    s.mediaSecond = second;
    s.mediaRate = video.playbackRate;
    try {
      media.setPositionState({duration, position: Math.min(duration, Math.max(0, position)),
        playbackRate: video.playbackRate > 0 ? video.playbackRate : 1});
    } catch (_) {}
  }
  function bindMediaSession(s) {
    if (!media) return;
    const src = s && (s.item.poster || s.item.backdrop || s.item.backdrop_hd);
    try {
      media.metadata = s && window.MediaMetadata ? new window.MediaMetadata({
        title: s.item.title, artist: episode(s) || String(s.item.year || ''), album: 'Spectre TV',
        artwork: src ? [{src}] : [],
      }) : null;
      if (!s) media.setPositionState?.();
    } catch (_) {}
    const actions = {
      play: resume,
      pause: () => { session.wantResume = false; video.pause(); },
      seekbackward: e => seekAbsolute(current(s) - (e.seekOffset || 10)),
      seekforward: e => seekAbsolute(current(s) + (e.seekOffset || 10)),
      seekto: e => seekAbsolute(e.seekTime),
      nexttrack: () => next(false),
    };
    for (const [name, action] of Object.entries(actions)) {
      try {
        media.setActionHandler(/** @type {MediaSessionAction} */ (name), s ? e => {
          if (s !== session || !s.play || s.failed || (s.loading && !(s.seekWaitSince && name.startsWith('seek')))) return;
          autoAdvances = 0;
          action(e);
        } : null);
      } catch (_) { /* Some platforms only implement transport controls. */ }
    }
  }
  function osdButtons() {
    const btns = [elBack, elRewind, elToggle, elForward, elFiller, elTracks, elNext];
    if (!television) btns.push(muteBtn, pipBtn, airplayBtn, fsBtn);
    return btns.filter(el => el && !el.hidden);
  }
  function formatSubOffset(val) {
    const v = Math.round((val || 0) * 4) / 4 || 0;
    const sign = v > 0 ? '+' : v < 0 ? '−' : '';
    return sign + Math.abs(v).toFixed(2) + ' s';
  }
  function updateSubOffsetUI(s) {
    if (!s) return;
    const el = s.subOffsetBtn || $('p-sub-offset');
    if (!el) return;
    const label = formatSubOffset(s.subOffset);
    setText(el, label);
    if (el.setAttribute) el.setAttribute('aria-label', 'Reset subtitle timing (' + label + ')');
    if (el.classList) el.classList.toggle('active', !!s.subOffset);
  }
  function setSubOffset(nextVal, notify) {
    const s = session;
    if (!s || !s.play) return;
    const clamped = Math.round(Math.max(-3, Math.min(3, nextVal)) * 4) / 4 || 0;
    s.subOffset = clamped;
    mirrorCues(s);
    updateSubOffsetUI(s);
    updateBadges(s);
    draw();
    if (notify) toast('Subtitle delay ' + formatSubOffset(clamped));
  }
  function stepSubOffset(delta, notify) {
    const s = session;
    if (!s || !s.play) return;
    setSubOffset((s.subOffset || 0) + delta, notify);
  }
  function updateBadges(s) {
    if (!elBadges || !s || !s.play) return;
    const pills = [];
    const a = (s.play.audio || []).find(t => t.i === s.play.audio_sel);
    if (s.download != null && s.download < 100) pills.push(s.download + '% ready');
    if (a) pills.push((trackTag(a) || 'Audio') + (a.ad ? ' AD' : ''));
    if (s.sub >= 0) {
      const sub = (s.play.subs || []).find(t => t.i === s.sub);
      if (sub) {
        const off = s.subOffset ? ' (' + formatSubOffset(s.subOffset) + ')' : '';
        pills.push(['CC', trackTag(sub), sub.forced ? 'forced' : '', sub.sdh ? 'SDH' : ''].filter(Boolean).join(' ') + off);
      }
    }
    setText(elBadges, pills.join(' · '));
  }
  function updateEndsAt(s, pos) {
    if (!s || !s.play || !finite(s.play.duration)) {
      if (s) s.endsMinute = null;
      return setText(elEnds, '');
    }
    const leftSec = Math.max(0, s.play.duration - pos);
    const endMs = Date.now() + leftSec * 1000;
    const endMinute = Math.floor(endMs / 60000);
    if (s.endsMinute === endMinute) return;
    s.endsMinute = endMinute;
    setText(elEnds, 'Ends at ' + formatClock(new Date(endMs)));
  }
  function toast(msg, sticky) {
    clearTimeout(toastTimer);
    setText(elToast, msg);
    elToast.hidden = false;
    if (!sticky) toastTimer = setTimeout(() => { elToast.hidden = true; }, 3500);
  }
  function setBusy(on) {
    clearTimeout(busyTimer);
    if (!elBusy) return;
    elBusy.hidden = !(on && prep.hidden && elError.hidden);
  }
  function osd() {
    if (!session) return;
    const opening = !root.classList.contains('osd-on');
    root.classList.add('osd-on');
    if (opening && session.play) {
      draw();
      if (session.play.thumbs) sheet(current(session), session.play.thumbs);     // Here before the first jump.
    }
    if (session.showPlay !== video.paused) {
      session.showPlay = video.paused;
      elToggle.innerHTML = video.paused ? ui.icon('play') : pause;
    }
    clearTimeout(hideTimer);
    if (!video.paused && drawer.hidden && session.scrub == null && !session.switching && !session.loading) {
      hideTimer = setTimeout(() => {
        root.classList.remove('osd-on');
        if (session) {
          session.osdNav = false;
          markers(session);
        }
      }, 4000);
    }
  }
  // timeupdate can be a quarter second late. Recheck the video clock at the cut, even if the controls are open.
  function skipPreview(s, pos) {
    const preview = s.play.segments?.preview;
    if (!preview || s.body.media_type !== 'tv' || !s.started || s.loading || s.switching || s.failed ||
        video.paused || video.seeking || s.seekingTo != null || pos >= preview.end || pos < preview.start - 2) return false;
    if (pos < preview.start - .12) {
      if (!s.previewTimer) {
        s.previewTimer = setTimeout(() => {
          s.previewTimer = null;
          if (session === s) draw();
        }, Math.max(40, (preview.start - pos - .1) * 1000 / (video.playbackRate || 1)));
      }
      return false;
    }
    if (preview.end < s.play.duration - 1) {
      // A chapter after the preview may still be part of the story.
      s.skippedTo = preview.end;
      performSeek(preview.end, true);
    } else if (s.play.next && !s.cancelNext && autoAdvances < 3) {
      next(true);
    } else {
      close(true);
    }
    return true;
  }
  function draw() {
    const s = session;
    if (!s || !s.play || (s.loading && !s.seekWaitSince)) return;
    if (s.startAt != null) settle(s);
    // A cached jump can update the native clock without firing seeked.
    if (s.initialized && !s.switching && s.seekingTo != null && !video.seeking &&
        Math.abs(video.currentTime + s.play.t0 - s.seekingTo) < 1) s.seekingTo = null;
    const duration = s.play.duration;
    const pos = current(s);
    if (skipPreview(s, pos)) return;
    publishPosition(s);
    if (s.lastPos != null && Math.abs(pos - s.lastPos) > 0.1) {
      clearTimeout(stallTimer);
      if (!video.paused && !video.seeking && !s.switching && s.seekingTo == null) setBusy(false);
    }
    s.lastPos = pos;
    markers(s);
    if (root.classList.contains('osd-on')) {
      const shown = s.scrub != null ? s.scrub : pos;
      const shownSec = Math.floor(Math.max(0, shown));
      if (s.drawnSec !== shownSec) {
        s.drawnSec = shownSec;
        setText(elPos, time(shown));
        setText(elRemaining, '−' + time(Math.max(0, duration - shown)));
      }
      updateEndsAt(s, shown);
      const ranges = video.buffered;
      let buffered = 0;
      for (let i = 0; i < ranges.length; i++) {
        if (ranges.start(i) <= video.currentTime + .3) buffered = ranges.end(i) + s.play.t0;
      }
      const ratio = v => duration > 0 ? Math.min(1, Math.max(0, v / duration)) : 0;
      elBuffered.style.transform = 'scaleX(' + ratio(buffered) + ')';
      elPlayed.style.transform = 'scaleX(' + ratio(shown) + ')';
      elHead.style.transform = 'translate3d(' + ratio(shown) * 100 + '%,0,0)';
    }
    if (s.sub >= 0) {
      const subPos = pos - (s.subOffset || 0);
      while (s.cues.length && s.cues[0].end < pos - 4) s.cues.shift();
      const lines = [];
      let pictures = [];
      for (let i = 0; i < s.cues.length; i++) {
        const cue = s.cues[i];
        if (cue.start > subPos) break;
        if (cue.end < subPos) continue;
        // A new picture takes the place of the one before. Those of one start belong together.
        if (cue.image) pictures = pictures.filter(p => p.start === cue.start).concat(cue);
        else if (cue.value) lines.push(cue.value);
      }
      setText(elSubs, lines.join('\n'));
      showPictures(pictures);
    }
  }

  let picturesShown = '';
  /** @param {SpectrePlayerSession['cues']} cues */
  function showPictures(cues) {
    const large = root.classList.contains('subs-large');
    const key = cues.length ? cues[0].start + '/' + cues.length + '/' + large : '';
    if (key === picturesShown || !cues.every(c => c.image.complete)) return;
    picturesShown = key;
    for (const canvas of [elPicsHigh, elPicsLow]) canvas.width = canvas.height = 0;
    if (!cues.length) return;
    const [frameW, frameH] = cues[0].box.slice(4);
    // A DVD frame is stored narrower or wider than it is shown: 4:3, or 16:9 for a wide film.
    const shape = frameH > 576 || frameW < 700 ? frameW / frameH : video.videoWidth > 1.5 * video.videoHeight ? 16 / 9 : 4 / 3;
    const height = Math.min(1080, frameH), width = Math.round(height * shape), stretch = width / frameW, scale = height / frameH;
    elPics.style.setProperty('--shape', String(shape));
    for (const {image, box: [x, y, w, h]} of cues) {
      const wide = w * stretch, below = y + h / 2 > frameH / 2;
      const canvas = below ? elPicsLow : elPicsHigh;
      if (!canvas.width) Object.assign(canvas, {width, height});
      const zoom = large ? Math.max(1, Math.min(1.3, .96 * width / wide)) : 1;
      const left = (x + w / 2) * stretch - wide * zoom / 2, tall = h * scale * zoom;
      if (image.naturalWidth) canvas.getContext('2d').drawImage(image, Math.max(0, Math.min(width - wide * zoom, left)), below ? (y + h) * scale - tall : y * scale, wide * zoom, tall);
    }
  }
  function hideMarkers() {
    elSkip.hidden = elCountdown.hidden = true;
    root.classList.remove('skip-on', 'countdown-on');
    if (session) session.fillerAt = null;
    if (!session?.fillerScene) return;
    session.fillerScene = null;      // During a jump nobody knows which scene comes next.
    showFiller('');
  }
  function showFiller(label) {
    const focused = document.activeElement === elFiller;
    elFiller.hidden = !label;
    if (label) {
      setText(elFillerLabel, label);
      elFiller.title = label;
    } else if (focused) elToggle.focus({preventScroll: true});
  }
  // A seek stops short of the end: the credits card and 'Finish' finish a title, a held key never does.
  const lastStop = s => Math.max(current(s), s.play.duration - 15);
  function seekLimit(s, dest, margin) {
    if (s.play && s.play.random_seek) return s.play.duration;
    if (s.extent >= s.play.duration) return s.play.duration;
    // extent_t is a bitrate estimate from the last beat. A buffered range
    // can already extend beyond it, especially in a variable-bitrate file.
    const limit = Math.max(0, s.extent - margin);
    return dest > limit && canSeekLocally(s.play, dest - s.play.t0, s) ? s.play.duration : limit;
  }
  function skipEnd(s, marker) {
    return Math.min(marker.end, seekLimit(s, marker.end, 5));
  }
  function creditScenes(segments) {
    if (segments?.post_credit_scenes) return segments.post_credit_scenes;
    // A server that reports a single scene can still protect it from autoplay.
    if (!segments?.post_credits) return [];
    return [{...segments.post_credits, seek_from: segments.outro?.start}];
  }
  function markers(s) {
    const pill = elSkip, card = elCountdown;
    if (!s.started || s.loading || !s.play || s.scrub != null || s.seekingTo != null ||
        video.seeking || !drawer.hidden || s.switching || s.failed) {
      return hideMarkers();
    }
    const pos = current(s), segments = s.play.segments || {};
    // A keyframe may land just before the cut, or exactly on the next marker.
    if (s.skippedTo != null && pos <= s.skippedTo) return hideMarkers();
    s.skippedTo = null;
    const kind = ['recap', 'intro'].find(k => {
      const m = segments[k];
      return m && pos >= m.start && pos <= m.end - 1 && skipEnd(s, m) > pos;
    });
    // Without a marker of this very episode nobody knows where the story ends. The card then counts
    // down to the last second of the file: starting the next episode sooner would cut the ending.
    const marked = !!segments.outro && !segments.outro.guess;
    const credits = segments.outro ? segments.outro.start
      : Math.max(0, s.play.duration - (s.body.media_type === 'movie' ? 60 : 10));
    const scenes = creditScenes(segments);
    const pending = scenes.find(m => pos < m.end);
    const inCredits = !kind && pos >= credits;
    const outro = inCredits && !pending;
    // Wait for the entire jump to be possible. A short buffer must never turn into a partial skip.
    const jump = inCredits && marked && pending && pos >= pending.seek_from && pos < pending.start - 1 &&
      pending.start <= seekLimit(s, pending.start, 5) ? pending : null;
    if (!inCredits) {
      s.countFrom = null;
      s.cancelNext = false;
    }
    s.skip = kind ? segments[kind] : null;
    // A filler scene can last ten minutes: the button takes OK for its first half minute, then stays with the controls.
    const scene = (segments.fillers || []).find(m => pos >= m.start && pos <= m.end - 1 && skipEnd(s, m) > pos);
    const whole = s.play.filler === 'full' && !!s.play.next_story;
    const filler = whole ? 'episode' : scene && !inCredits ? scene.start : null;
    s.fillerScene = whole || filler == null ? null : scene;
    showFiller(filler == null ? '' : whole ? 'Skip filler' : 'Skip filler scene');
    // Half a minute in all for each: whoever lets it pass, resumes later or goes back gets OK as pause again.
    const spent = s.fillerSpent ||= new Map();
    if (s.fillerAt && s.fillerAt.key === filler) {
      spent.set(filler, (spent.get(filler) || 0) + Math.abs(pos - s.fillerAt.pos));
    }
    const offered = !kind && !inCredits && filler != null && (spent.get(filler) || 0) < 30 && (!whole || pos < 300);
    s.fillerAt = offered ? {key: filler, pos} : null;
    if (offered && !whole) s.skip = s.fillerScene;
    if (s.skip) aim(skipEnd(s, s.skip), true);
    pill.hidden = !kind && !offered && !(outro && s.body.media_type === 'movie');
    root.classList.toggle('skip-on', !pill.hidden);
    if (!pill.hidden) {
      setText(elSkip, kind === 'recap' ? 'Skip recap' : kind ? 'Skip intro' : !offered ? 'Finish · Back'
        : !whole ? 'Skip filler scene' : 'Filler episode · Go to ' + number(s.play.next_story));
      const openingOsd = root.classList.contains('osd-on') && !video.paused && Date.now() - s.playingAt < 5000;
      if ((!root.classList.contains('osd-on') || (openingOsd && !s.osdNav)) && document.activeElement !== pill) {
        pill.focus({preventScroll: true});
      }
    }
    const target = s.play.next;
    if ((!jump && (!outro || !target)) || s.cancelNext) {
      if (!card.hidden && (document.activeElement === elPlayNext || document.activeElement === elStay)) {
        video.focus({preventScroll: true});
      }
      card.hidden = true;
      root.classList.remove('countdown-on');
      return;
    }
    if (card.hidden || s.creditDest !== jump?.start) {
      card.hidden = false;
      s.creditDest = jump?.start;
      setText(elPlayNextLabel, !jump ? 'Next episode' : jump.tail ? 'Watch the rest' : 'Watch scene');
      s.countFrom = pos;
      s.cardHeld = false;
      root.classList.add('countdown-on');
    }
    // A guessed marker can fall inside the story: until the last seconds the keys still belong to the film.
    if (!s.cardHeld && (marked || pos >= s.play.duration - 10)) {
      s.cardHeld = true;
      if (!video.paused) root.classList.remove('osd-on');
      s.osdNav = false;
      if (document.activeElement !== elStay) elPlayNext.focus({preventScroll: true});
    }
    const bar = countdownBar || (card.querySelector && card.querySelector('i'));
    if (jump) {
      if (s.countFrom == null || pos < s.countFrom) s.countFrom = pos;
      const wait = Math.min(5, jump.start - s.countFrom);
      const remaining = Math.max(0, wait - (pos - s.countFrom));
      const count = scenes.length > 1 ? ' ' + (scenes.indexOf(jump) + 1) + '/' + scenes.length : '';
      setText(elUp, 'After the credits' + count + ' · in ' + Math.ceil(remaining) + ' s');
      setText(elNextTitle, jump.tail ? 'Playback resumes at ' + time(jump.start) : 'Post-credits scene');
      elReady.hidden = true;
      if (bar) bar.style.transform = 'scaleX(' + (1 - remaining / wait) + ')';
      aim(jump.start, true);
      if (!remaining && !video.paused && !video.seeking) acceptCountdown();
      return;
    }
    if (autoAdvances >= 3) {
      setText(elUp, 'Still watching?');
      setText(elNextTitle, number(target) + (target.name ? ' · ' + target.name : ''));
      elReady.hidden = !target.ready;
      if (bar) bar.style.transform = 'scaleX(0)';
      s.countFrom = null;     // The count starts with the answer, not before it.
      return;
    }
    if (s.countFrom == null || pos < s.countFrom) s.countFrom = pos;
    const wait = marked ? 10 : Math.max(1, s.play.duration - s.countFrom);
    const remaining = Math.max(0, wait - (pos - s.countFrom));
    setText(elUp, number(target) + '   in ' + Math.ceil(remaining) + ' s');
    setText(elNextTitle, target.name || 'Episode ' + target.episode);
    elReady.hidden = !target.ready;
    if (bar) bar.style.transform = 'scaleX(' + (1 - remaining / wait) + ')';
    if (marked && !remaining && !video.paused && !video.seeking) next(true);   // Otherwise 'ended' does it.
  }
  function acceptCountdown() {
    const s = session;
    if (!s?.play || elCountdown.hidden) return;
    const dest = s.creditDest;
    if (dest == null) return next(false);
    if (dest <= current(s) || dest > seekLimit(s, dest, 5)) return;
    hideMarkers();
    video.focus({preventScroll: true});
    s.skippedTo = dest;
    performSeek(dest, true);
  }
  function stay() {
    if (!session) return;
    session.cancelNext = true;
    elCountdown.hidden = true;
    root.classList.remove('countdown-on');
    video.focus({preventScroll: true});
  }
  function skipMarker() {
    const s = session;
    if (!s || !s.play || elSkip.hidden) return;
    elSkip.hidden = true;
    root.classList.remove('skip-on');
    if (!s.skip) return s.play.filler === 'full' && s.play.next_story ? skipFiller() : close(true);
    leap(s, s.skip);
  }
  function skipFiller() {
    const s = session;
    if (!s?.play) return;
    if (s.fillerScene) leap(s, s.fillerScene);
    else if (s.play.filler === 'full') next(false, s.play.next_story);
  }
  function leap(s, marker) {
    const dest = skipEnd(s, marker);
    s.skip = null;
    if (dest <= current(s)) return toast('Still loading.');
    s.skippedTo = dest;
    performSeek(dest);
  }
  function clearScrub(s) {
    clearTimeout(seekTimer);
    clearTimeout(aimTimer);
    aimed = null;
    if (dragId != null) {
      const id = dragId;
      dragId = null;
      try { elScrub.releasePointerCapture?.(id); } catch (_) {}
      if (scrubHoverFrame) cancelAnimationFrame(scrubHoverFrame);
      scrubHoverFrame = 0;
    }
    s.scrub = null;
    s.repeats = 0;
    hideBubble();
    root.classList.remove('scrubbing');
  }

  function resetVideo(s) {
    clearScrub(s);
    clearTimeout(tapTimer);
    tapTimer = tapStart = null;
    hideMarkers();
    clearTimeout(hideTimer);
    s.loading = true;
    s.initialized = false;
    s.playingAt = 0;
    s.lastPos = null;
    s.mediaSecond = null;
    if (s === session && s.started && !s.failed) playbackState(s, false);
    clearTimeout(stallTimer);
    clearTimeout(busyTimer);
    if (s.hls) { s.hls.destroy(); s.hls = null; }
    if (!s.videoDetached) {
      video.pause();
      video.removeAttribute('src');
      video.load();
      s.videoDetached = true;
    }
    resetCues(s);
  }
  let stopping = Promise.resolve();
  function stop(data, keepalive = false) {
    const body = JSON.stringify(data);
    const beacon = () => {
      try { return navigator.sendBeacon && navigator.sendBeacon(base + 'stop', body); }
      catch (_) { return false; }
    };
    if (!keepalive && beacon()) return Promise.resolve();
    try {
      return fetch(base + 'stop', {method: 'POST', headers: {'Content-Type': 'application/json'}, body, keepalive: true})
        .then(r => { if (!r.ok) beacon(); }, () => { beacon(); });
    } catch (_) {
      beacon();
      return Promise.resolve();
    }
  }
  function shutdown() {
    cancelMeasure();
    release();
    if (session) close(false, true);
    return stopping;
  }
  function cancelSelection(s) {
    if (s.selection?.controller) s.selection.controller.abort();
    s.selection = null;
    s.switching = false;
    s.seekWaitSince = 0;
  }
  function close(ended = false, shuttingDown = false) {
    const s = session;
    if (!s) return;
    session = null;
    playbackState(null, false);
    bindMediaSession(null);
    const payload = {sid: s.sid, client: s.body.client, ended: !!ended};
    const pos = s.play && (ended ? s.play.duration : s.failed ? s.failedAt : current(s));
    if (s.started && s.play && finite(pos)) payload.pos = pos;
    clearInterval(tickTimer);
    clearTimeout(s.previewTimer);
    clearTimeout(s.poll);
    cancelSelection(s);
    s.statusErrors = 0;
    [hideTimer, toastTimer, stallTimer, busyTimer, measureTimer].forEach(clearTimeout);
    scrubRect = null;
    if (scrubHoverFrame && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(scrubHoverFrame);
    scrubHoverFrame = 0;
    if (!s.advancing && document.pictureInPictureElement === video) document.exitPictureInPicture().catch(() => {});
    resetVideo(s);
    setBusy(false);
    if (!s.endedExternally && !s.stopSent) stopping = stop(payload, shuttingDown);
    root.hidden = elFiller.hidden = true;
    root.classList.remove('osd-on', 'scrubbing', 'drawer-open', 'skip-on', 'countdown-on');
    drawer.hidden = true;
    drawer.innerHTML = '';
    elToast.hidden = true;
    s.subOffsetBtn = null;
    if (!television && !s.advancing) {
      if (macApp()) {
        if (!shuttingDown && s.enteredMacFs && macApp().fullscreen) exitFullscreenSafe();
      } else if (isFullscreen()) {
        exitFullscreenSafe();
      }
      if (landscape) fullscreenChanged();
    }
    elError.hidden = true;
    if (elPrepTitle.replaceChildren) elPrepTitle.replaceChildren();
    else elPrepTitle.textContent = '';
    document.body.classList.remove('watching');
    ui.restore(s, payload);
    if (!shuttingDown && !s.advancing && !document.hidden) measureTimer = setTimeout(measure, 5000);
    return payload;
  }
  function fail(message) {
    if (!session) return;
    session.failed = true;
    playbackState(null, false);
    bindMediaSession(null);
    cancelSelection(session);
    session.statusErrors = 0;
    clearTimeout(session.poll);
    clearTimeout(toastTimer);
    elToast.hidden = true;
    setBusy(false);
    if (session.sid) {
      const body = {sid: session.sid};
      if (session.started && finite(current(session))) body.pos = session.failedAt = current(session);
      session.stopSent = true;
      stopping = stop(body);
      session.sid = null;
    }
    resetVideo(session);
    prep.hidden = true;
    drawer.hidden = true;
    root.classList.remove('drawer-open');
    showError(message || 'Playback unavailable.');
  }
  function endSession(s, r) {
    if (s !== session) return;
    s.sid = null;
    s.endedExternally = true;
    const data = (r && r.data) || {};
    const taken = data.code === 'taken' || /another device/i.test(data.error || '');
    // The server drops a session after a minute of silence (sleeping Mac, locked phone). Pick the title up
    // where it was, once. Another device that took over keeps it.
    const again = !taken && s.started && !s.options._reopened, paused = video.paused;
    s.advancing = again;
    close(false);
    if (again) {
      open(s.item, {...s.options, season: s.body.season, episode: s.body.episode, _reopened: true, _closePrev: undefined}, s.origin);
      session.keepPaused = paused;
      return;
    }
    ui.toast(taken ? 'Playback resumed on another device.' : (data.error || 'Playback session ended.'),
      'info', taken ? 8000 : 4000);
  }
  function showError(message) {
    setBusy(false);
    elError.hidden = false;
    const msg = /^HTTP \d/.test(message) ? 'Spectre isn’t responding.' : message;
    setText(elStats, msg);
    elRetry.focus();
  }
  function progress(s, data) {
    s.source = data.source || s.source;
    if (data.dl?.progress != null || data.source === 'disk') {
      s.download = data.source === 'disk' ? null : Math.min(100, Math.max(0, Math.round(data.dl.progress * 100)));
      updateBadges(s);
    }
    if (data.extent_t != null) s.extent = data.extent_t;
    if (Array.isArray(data.local_window) && data.local_window.length >= 2) s.localWindow = data.local_window;
    if (s.play && data.play) {
      s.play.segments = data.play.segments || data.segments || s.play.segments;
      s.play.thumbs = data.play.thumbs || s.play.thumbs;     // Ready a few minutes after the download.
      s.play.filler = data.play.filler;
      s.play.next_story = data.play.next_story;
      setText(elEpisode, episode(s));
    }
    // The next episode can also turn out to be nowhere: then nothing is announced at the end of this one.
    if (s.play && data.play && data.play.next !== undefined) {
      s.play.next = data.play.next;
      elNext.hidden = !data.play.next;
    }
    if (s.started) {
      if ((!s.play || s.seekWaitSince) && !data.play) {
        const waited = s.seekWaitSince ? (Date.now() - s.seekWaitSince) : 0;
        if (data.phase === 'stalled' || waited >= 25000) {
          if (waited >= 45000) return fail('The stream took too long to respond.');
          setBusy(true);
          s.stalledAt = s.stalledAt || Date.now();
          if ((Date.now() - s.stalledAt >= 10000 || waited >= 25000) && !s.stalledToast) {
            s.stalledToast = true;
            toast('The stream is slow. Waiting for more video…', true);
          }
        } else {
          s.stalledAt = 0;
          if (s.stalledToast) {
            s.stalledToast = false;
            clearTimeout(toastTimer);
            elToast.hidden = true;
          }
          if (data.phase === 'buffering') setBusy(true);
        }
      } else {
        s.stalledAt = 0;
        if (s.stalledToast) {
          s.stalledToast = false;
          clearTimeout(toastTimer);
          elToast.hidden = true;
        }
      }
      return;
    }
    const stalled = Date.now() - s.opened > 30000 && data.phase === 'stalled';
    if (stalled && elError.hidden) {
      prep.hidden = true;
      showError('Playback is taking longer than expected…');
    } else if (!stalled && !elError.hidden) {
      elError.hidden = true;
      prep.hidden = false;
      prep.focus({preventScroll: true});
    }
  }
  function hls() {
    if (window.Hls) return Promise.resolve(window.Hls);
    if (typeof document.createElement !== 'function' || !document.head || typeof document.head.appendChild !== 'function') {
      return Promise.reject(new Error('Document head unavailable'));
    }
    if (!hlsLibrary) {
      let failed = false;
      const promise = new Promise((resolve, reject) => {
        const script = document.createElement('script');
        script.src = '/tv/vendor/hls.light.min.js?v=1.6.15';
        script.onload = () => resolve(window.Hls);
        script.onerror = err => { failed = true; hlsLibrary = null; reject(err); };
        document.head.appendChild(script);
      });
      if (!failed) hlsLibrary = promise;
      else return promise;
    }
    return hlsLibrary;
  }
  async function resume() {
    const s = session;
    if (!s || s.loading || s.failed || !s.play) return;
    const play = s.play;
    try {
      await video.play();
    } catch (e) {
      if (s !== session || s.loading || s.play !== play || e.name === 'AbortError') return;
      if (e.name === 'NotAllowedError') {
        s.wantResume = false;
        prep.hidden = true;
        setBusy(false);
        osd();
        elToggle.focus({preventScroll: true});
        toast(television ? 'Press OK to play' : 'Press Play to start');
      } else recover();
    }
  }
  function resetCues(s) {
    s.cues = [];
    s.subEmpty = s.subAfter = 0;
    s.after = Math.max(-1, current(s) - 60);
    if (s.subRequest?.controller) s.subRequest.controller.abort();
    clearTimeout(s.subRequest?.timer);
    s.subRequest = null;
    mirrorCues(s);
    setText(elSubs, '');
    showPictures([]);
  }
  async function attach(s, play, kept = false) {
    if (kept) s.videoDetached = true;       // Its source is already in place: nothing to unload.
    resetVideo(s);
    s.stalledAt = 0;
    s.seekWaitSince = 0;
    s.statusErrors = 0;
    if (s.stalledToast) {
      s.stalledToast = false;
      clearTimeout(toastTimer);
      elToast.hidden = true;
    }
    if (s.lastMode !== play.mode) {
      s.retries = 0;
      s.lastMode = play.mode;
    }
    s.play = play;
    s.localWindow = Array.isArray(play.local_window) && play.local_window.length >= 2 ? play.local_window : null;
    s.drawnSec = -1;
    s.endsMinute = null;
    setText(elDuration, time(play.duration));
    root.classList.toggle('subs-large', play.subtitle_size === 'large');
    s.seekingTo = play.start;
    s.startAt = !android && play.start - play.t0 > 5 ? play.start : null;     // Open until settle().
    s.startAgain = 0;
    s.attachedAt = Date.now();
    s.sub = s.restoreSub == null ? play.sub_sel : s.restoreSub;
    s.restoreSub = null;
    resetCues(s);
    updateBadges(s);
    elNext.hidden = !play.next;
    showFiller('');
    setText(elEpisode, episode(s));
    elCountdown.hidden = true;
    root.classList.remove('countdown-on');
    if (!s.extent && (!play.progressive || s.source === 'disk')) s.extent = play.duration;
    const keepPaused = !!s.keepPaused;
    s.keepPaused = false;
    s.wantResume = !keepPaused;
    if (play.mode === 'A' || nativeHls()) {
      s.loading = false;
      s.videoDetached = false;
      if (kept) {
        video.pause();      // Still filling its buffer when OK came: "playing" must be heard again.
        if (video.readyState) loadedMetadata();
      } else {
        android?.expect(play.native_audio ? play.audio_sel : null);
        video.src = source(play);
      }
      if (television && play.mode === 'A') loadKeys(s, play);
    } else {
      try {
        const Hls = await hls();
        if (session !== s || s.play !== play) return;
        if (!Hls || !Hls.isSupported()) return fail('This browser doesn’t support the video format.');
        const useWorker = !webos && typeof Worker === 'function';
        const adapter = s.hls = new Hls({enableWorker: useWorker, startPosition: Math.max(0, play.start - play.t0),
          liveDurationInfinity: false, startFragPrefetch: true, lowLatencyMode: false,
          maxBufferLength: 18, maxMaxBufferLength: 24, backBufferLength: 12, maxBufferSize: 48000000,
          maxBufferHole: 2.0, nudgeMaxRetry: 8, fragLoadingTimeOut: 30000, fragLoadingMaxRetry: 4});
        s.hlsMediaRetries = 0;
        s.hlsNetRetries = 0;
        s.hlsMediaAt = 0;
        adapter.on(Hls.Events.ERROR, (_, data) => {
          if (session !== s || s.hls !== adapter) return;
          if (data && data.response && data.response.code === 410) {
            clearTimeout(s.poll);
            return poll(s);
          }
          if (!data || !data.fatal) return;
          if (play.mode === 'B' && (video.error?.code === 3 || video.error?.code === 4)) return recover();
          if (Hls.ErrorTypes && data.type === Hls.ErrorTypes.MEDIA_ERROR &&
              typeof adapter.recoverMediaError === 'function') {
            const now = Date.now();
            if ((!s.hlsMediaAt || now - s.hlsMediaAt >= 1000) && (s.hlsMediaRetries = (s.hlsMediaRetries || 0) + 1) <= 2) {
              s.hlsMediaAt = now;
              if (!video.paused) s.wantResume = true;
              return adapter.recoverMediaError();
            }
          }
          if (Hls.ErrorTypes && data.type === Hls.ErrorTypes.NETWORK_ERROR &&
              typeof adapter.startLoad === 'function' && (s.hlsNetRetries = (s.hlsNetRetries || 0) + 1) <= 2) {
            return adapter.startLoad();
          }
          recover();
        });
        if (Hls.Events.MANIFEST_PARSED) {
          adapter.on(Hls.Events.MANIFEST_PARSED, () => {
            if (session === s && s.hls === adapter && s.wantResume && video.paused) resume();
          });
        }
        if (Hls.Events.MEDIA_ATTACHED) {
          adapter.on(Hls.Events.MEDIA_ATTACHED, () => {
            if (session === s && s.hls === adapter && s.wantResume && s.started && video.paused) resume();
          });
        }
        s.loading = false;
        s.videoDetached = false;
        adapter.loadSource(play.url);
        adapter.attachMedia(video);
      } catch (_) { if (session === s) fail('Video player unavailable.'); return; }
    }
    if (keepPaused) {
      clearTimeout(toastTimer);
      elToast.hidden = true;
      prep.hidden = true;
      setBusy(!(video.readyState >= 2));
      draw();
      osd();
    } else if (!s.hls) {
      resume();
    }
  }
  async function select(lane, audio, dest, recovering = false) {
    const s = session;
    if (!s || !s.play || s.failed || (s.switching && dest == null)) return;
    const replacing = !!s.seekWaitSince;
    s.selection?.controller?.abort();
    s.switching = true;
    // Preserve deliberate paused state across remux seeks; lane/audio switches keep playing.
    if (!replacing) s.keepPaused = dest != null && lane === s.play.mode && s.started && video.paused && !s.wantResume;
    // A slow heartbeat for the old window must not delay the next status poll.
    clearTimeout(s.poll);
    s.polling = null;
    if (audio === s.play.audio_sel) s.restoreSub = s.sub;
    let pos = dest == null ? current(s) : dest;
    if (!finite(pos)) pos = s.play.start;
    s.seekingTo = pos;
    s.startAt = null;
    s.seekLane = lane;
    s.seekAudio = audio;
    s.selectGen = (s.selectGen || 0) + 1;
    // Render the destination position on the timeline immediately before tearing down <video>,
    // so the OSD never stays frozen at the old timestamp during a server-side seek.
    if (!recovering || root.classList.contains('osd-on')) osd();
    draw();
    s.stalledAt = 0;
    s.seekWaitSince = Date.now();
    s.statusErrors = 0;
    if (s.stalledToast) {
      s.stalledToast = false;
      clearTimeout(toastTimer);
      elToast.hidden = true;
    }
    resetVideo(s);
    setBusy(true);
    // One retry for a missing response. Both attempts and subsequent buffering
    // share the original 45 s deadline, including while the page is suspended.
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    const request = s.selection = {controller};
    const body = {sid: s.sid, pos, lane, audio, gen: s.selectGen, caps: capabilities()};
    if (recovering) body.recover = true;
    if (dest == null) body.audio_change = true;
    if (s.skippedTo === pos) body.skip_intro = true;
    let r;
    for (let attempt = 0; attempt < 2; attempt++) {
      const remaining = 45000 - (Date.now() - s.seekWaitSince);
      r = await post('select', body, {signal: controller?.signal, retry: false,
        timeout: attempt ? remaining : Math.min(20000, remaining)});
      if (s !== session || s.selection !== request || s.failed) return;
      if (Date.now() - s.seekWaitSince >= 45000) return fail('The stream took too long to respond.');
      if (r.ok || r.status || r.aborted) break;
    }
    s.selection = null;
    s.switching = false;
    if (r.status === 410) return endSession(s, r);
    if (!r.ok || r.data.error) return fail(r.data.error);
    // Keep the timeline and target available while the new variant buffers.
    progress(s, r.data);
    if (r.data.play) attach(s, r.data.play);
    const selectElapsed = s.seekWaitSince ? Math.max(0, Date.now() - s.seekWaitSince) : 0;
    schedule(s, s.seekWaitSince ? Math.max(20, 200 - selectElapsed) : 3000);
  }
  function recover() {
    const s = session;
    if (!s || !s.play || s.failed || s.loading || s.switching) return;
    const mode = s.play.mode;
    const errCode = video.error && video.error.code;
    // A fresh attach may report a small timestamp offset before the first frame.
    const at = current(s);
    const pos = s.playingAt && (!s.play.progressive || at > s.play.start + 0.25) ? at : s.play.start;
    if (mode === 'B' && (errCode === 3 || errCode === 4)) {
      return select('C', s.play.audio_sel, pos, true);
    }
    // A progressive stream hiccup (AV1 MKV interleave gap, brief download dip, or MSE glitch)
    // should re-prime the same lane at current pos before degrading or giving up.
    if ((s.play.progressive || mode === 'C') && (s.retries = (s.retries || 0) + 1) <= (s.play.progressive ? 5 : 2)) {
      return select(mode, s.play.audio_sel, pos, true);
    }
    if (mode === 'C') return fail('Playback stopped unexpectedly.');
    select(mode === 'A' ? 'B' : 'C', s.play.audio_sel, pos, true);
  }

  function schedule(s, delay = null) {
    clearTimeout(s.poll);
    if (s !== session || !s.sid || s.failed || s.switching || s.polling) return;
    const ms = delay != null ? delay : (s.play && !s.seekWaitSince ? 3000 : 200);
    s.poll = setTimeout(() => poll(s), ms);
  }
  async function poll(s) {
    if (s !== session || s.failed || s.switching || s.polling) return;
    const play = s.play;
    const request = s.polling = {};
    const waiting = !play || !!s.seekWaitSince;
    const startedAt = Date.now();
    let nextDelay = null;
    try {
      const payload = {sid: s.sid, paused: video.paused, title: s.item.title};
      if (play && play.variant != null) payload.variant = play.variant;
      if (s.started && play && !video.seeking && s.seekingTo == null && finite(current(s))) payload.pos = current(s);
      const options = {timeout: 5000, retry: false};
      const r = waiting ? await ui.api(base + 'status?sid=' + s.sid, options) : await post('beat', payload, options);
      if (s !== session || s.failed || s.polling !== request || s.play !== play) return;
      if (r.status === 410) return endSession(s, r);
      if (s.seekWaitSince && Date.now() - s.seekWaitSince >= 45000) return fail('The stream took too long to respond.');
      if (!r.ok && !waiting) return; // A missed heartbeat can retry without interrupting playback.
      if (waiting && !r.ok && (!r.status || r.status >= 502) && ++s.statusErrors <= 12) {
        nextDelay = Math.min(2000, 200 * s.statusErrors);
        return; // About fifteen seconds of network trouble, a Wi-Fi hop included.
      }
      if (!r.ok || (r.data && r.data.error)) return fail(r.data && r.data.error);
      s.statusErrors = 0;
      progress(s, r.data);
      if (waiting && r.data.play) attach(s, r.data.play);
      if (!s.play || s.seekWaitSince) nextDelay = Math.max(20, 200 - Math.max(0, Date.now() - startedAt));
    } finally {
      if (s.polling === request) {
        s.polling = null;
        schedule(s, nextDelay);
      }
    }
  }
  function cueTime(str) {
    return str.split(':').reduce((n, part) => 60 * n + Number(part), 0);
  }
  function stripSdhEnabled() {
    try { return localStorage.getItem('spectre_keep_sdh') !== '1'; } catch (_) { return true; }
  }
  function trackKind(s) {
    const sub = s?.play?.subs?.find(t => t.i === s.sub);
    return {picture: !!sub?.picture, forced: !!sub?.forced, sdh: !!(sub && (sub.sdh || /\b(?:sdh|sme|cc)\b/i.test(sub.label || '')))};
  }
  function cleanCue(raw, {sdh = false, forced = false} = {}) {
    let text = raw
      .replace(/\{\\[^}]*\}/g, '')
      .replace(/<[^>]+>/g, '')
      .replace(/&nbsp;/gi, ' ')
      .replace(/&quot;/gi, '"')
      .replace(/&apos;|&#0?39;|&#x27;/gi, "'")
      .replace(/&lt;/gi, '<')
      .replace(/&gt;/gi, '>')
      .replace(/&amp;/gi, '&');
    // A forced track only carries signs and foreign lines, so its brackets are the text itself.
    if (stripSdhEnabled() && !forced) {
      // Brackets hold sounds, except a place or a date ("[London, 1945]"). The colon goes with a leading one only.
      text = text.replace(/(^|\n)([-–—]?[ \t]*)\[[^\]\d]*\][ \t]*:?[ \t]*/g, '$1$2').replace(/[ \t]*\[[^\]\d]*\]/g, '');
      // Parentheses hold sounds only where a sentence starts or has just ended: "The (real) culprit" stays.
      if (sdh) text = text.replace(/(^|\n|[.!?…][ \t]*)([-–—]?[ \t]*)\([^)\d]*\)[ \t]*:?[ \t]*/g, '$1$2');
      const hadMulti = text.includes('\n');
      const lines = text.split(/\r?\n/)
        .map(line => line.replace(/[ \t]+/g, ' ').trim())
        .filter(line => line && !/^[-–—♪♫\s]+$/.test(line));
      if (hadMulti && lines.length === 1 && /^[-–—]\s+/.test(lines[0])) {
        lines[0] = lines[0].replace(/^[-–—]\s+/, '');
      }
      text = lines.join('\n');
    }
    return text.trim();
  }
  async function subtitles(s) {
    if (s.sub < 0 || !(s.playingAt || (video.paused && !s.wantResume && video.readyState >= 2)) || Date.now() < s.subAfter || s.subRequest || s.cues.length > 60 || !s.play.sub_url ||
        (s.cues.length && s.cues[s.cues.length - 1].end > current(s) + 120)) return;
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    const request = s.subRequest = {controller, timer: null};
    request.timer = setTimeout(() => {
      if (request === s.subRequest) s.subRequest = null;
      controller?.abort();
    }, 10000);
    const pos = current(s);
    const url = s.play.sub_url + s.sub + '.vtt?after=' + s.after + '&pos=' + Math.floor(pos);
    try {
      const response = await fetch(url, {signal: controller?.signal});
      if (!response.ok) return;
      const raw = await response.text();
      if (s !== session || request !== s.subRequest) return;
      const before = s.cues.length;
      const kind = trackKind(s);
      for (const chunk of raw.split(/\r?\n\r?\n/)) {
        const match = chunk.match(/^([\d:.]+) --> ([\d:.]+)[^\n]*\n([\s\S]*)/);
        if (!match) continue;
        const start = cueTime(match[1]), end = cueTime(match[2]);
        s.after = Math.max(s.after, start);
        if (end <= pos - 4) continue;
        if (kind.picture) {
          const parts = match[3].trim().split(' '), image = new Image(), box = parts.slice(0, 6).map(Number);
          if (!(box[4] > 0 && box[5] > 0)) continue;
          image.onload = image.onerror = draw;      // While paused nothing else would paint it for a second.
          image.src = 'data:image/png;base64,' + parts[6];
          s.cues.push({start, end, value: '', image, box});
          continue;
        }
        const value = cleanCue(match[3], kind);
        if (value) s.cues.push({start, end, value});
      }
      if (s.cues.length !== before) { s.subEmpty = 0; mirrorCues(s); }
      else if ((s.subEmpty = (s.subEmpty || 0) + 1) > 5) s.subAfter = Date.now() + Math.min(10000, 1000 * s.subEmpty);
      draw();
    } catch (_) { /* Retry on the next tick. */ }
    finally {
      clearTimeout(request.timer);
      if (request === s.subRequest) s.subRequest = null;
    }
  }
  function tick() {
    const s = session;
    if (!s || s.failed) return;
    const minute = Math.floor(Date.now() / 60000);
    if (s.minute !== minute) {
      s.minute = minute;
      setText(elClock, formatClock(new Date()));
    }
    if (!s.sid) return;
    if (s.seekWaitSince) {
      const waited = Date.now() - s.seekWaitSince;
      if (waited >= 45000) return fail('The stream took too long to respond.');
      if (s.started && waited >= 25000 && !s.stalledToast) {
        s.stalledToast = true;
        toast('The stream is slow. Waiting for more video…', true);
      }
    }
    if (!s.play || s.loading) return;
    // A slow link is not a broken lane: the TV needs several seconds for its first frame.
    if ((!s.playingAt || !video.videoWidth) && !video.paused && Date.now()-s.attachedAt > 20000) return recover();
    if (s.startAt != null && s.startAgain && s.seekingTo != null && video.seeking && !video.paused &&
        Date.now() - s.startAgain > 20000) return recover();
    if (!s.started) return;
    if (s.playingAt && !video.paused && Date.now() - s.playingAt > 30000) {
      s.retries = s.hlsMediaRetries = s.hlsNetRetries = 0;
    }
    draw();
    subtitles(s);
  }
  function request(item, options) {
    const body = {media_type: item.media_type, tmdb_id: item.id || item.tmdb_id, title: item.title,
      original_title: item.original_title, year: item.year, imdb_id: item.imdb_id, cut: options.cut, device: deviceId,
      client: Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-'),
      caps: capabilities()};
    if (body.media_type === 'bonus') Object.assign(body, {episode: item.episode_number, film: item.film});
    if (body.media_type === 'tv') {
      body.season = options.season || item.season_number || 1;
      body.episode = options.episode || item.episode_number || 1;
    }
    return body;
  }
  // The TV starts slowly, or not at all, at an offset that is not a keyframe.
  function source(play) {
    const start = Math.max(0, play.start - play.t0);
    const precise = play.container === 'fmp4' || play.precise_start;
    return play.url + (start > (precise ? .01 : .5) ? '#t=' + start.toFixed(3) : '');
  }
  // The TV fills its buffer before the first image moves: three to eight seconds for a film on the disk. While a
  // title waits on its page, the same start is made without sound or picture, then held. OK only releases it.
  const sameTitle = (a, b) => ['media_type', 'tmdb_id', 'season', 'episode', 'cut'].every(k => String(a[k]) === String(b[k]));
  /** @type {SpectreHeld<ReturnType<typeof request>> | null} */
  let held = null;
  function hold(item, options = {}) {
    if (!webos || session || document.hidden) return;
    const body = request(item, options);
    if (held && sameTitle(held.body, body)) return;
    release();
    cancelMeasure();
    /** @type {SpectreHeld<ReturnType<typeof request>>} */
    const h = held = {body, sid: null, play: null, timer: null, since: Date.now(), beat: Date.now(), still: false};
    post('open', {...body, hold: true}, {retry: false}).then(r => {
      h.sid = (r.data && r.data.sid) || null;
      if (held !== h) return h.taken || (h.sid && stop({sid: h.sid}));
      const play = r.ok && !r.data.error && r.data.play;
      if (!play || play.mode !== 'A') return release();
      h.play = play;
      video.muted = true;
      video.src = source(play);
      video.play().catch(() => { if (held === h) release(); });
      h.timer = setInterval(() => keep(h), 40);
    });
  }
  function keep(h) {
    const now = Date.now();
    if (!h.still) {
      if (now - h.since > 20000 || video.error?.code) return release();
      if (video.seeking || video.readyState < 2 || video.currentTime < h.play.start - h.play.t0 + .04) return;
      // Another voice than the file's own may need another way to play it: leave that to a normal start.
      const voice = h.play.audio.find(a => a.i === h.play.audio_sel);
      if (h.play.native_audio && voice && !selectNativeAudioTrack(video.audioTracks, voice, h.play, true)) return release();
      video.pause();
      h.still = true;
    }
    if (now - h.since > 180000) return release();
    if (now - h.beat > 20000) {
      h.beat = now;
      post('beat', {sid: h.sid, paused: true}, {retry: false, timeout: 5000}).then(r => { if (held === h && !r.ok) release(); });
    }
  }
  function release() {
    const h = held;
    if (!h) return;
    held = null;
    clearInterval(h.timer);
    if (h.play) {
      video.pause();
      video.removeAttribute('src');
      video.load();
    }
    video.muted = false;
    if (h.sid) stop({sid: h.sid});
  }
  async function open(item, options = {}, origin) {
    if (session) return;
    cancelMeasure();
    if (!options || !options._autoAdvance) autoAdvances = 0;
    let body = request(item, options);
    const h = held && sameTitle(held.body, body) ? held : null;
    if (h) {
      held = null;
      h.taken = true;
      clearInterval(h.timer);
      video.muted = false;        // Here and not later: leaving before the answer must not leave the next film silent.
      body = h.body;        // The same client: the server turns the held session into this viewing.
    } else release();
    if (options && options._closePrev) body.close_prev = options._closePrev;
    if (ui.suspend) ui.suspend();
    /** @type {SpectrePlayerSession} */
    const s = session = {
      body, item, options, origin, sid: null, opened: Date.now(), extent: 0, cues: [], subOffset: 0,
      started: false, drawnSec: -1, endsMinute: null, localWindow: null, stalledAt: 0, stalledToast: false,
      seekWaitSince: 0, statusErrors: 0, enteredMacFs: !!options._enteredMacFs,
    };
    root.hidden = prep.hidden = false;
    playbackState(s, false);
    bindMediaSession(s);
    if (!television) { syncVolumeUI(); syncFullscreenUI(); }
    root.classList.add('osd-on');
    root.classList.remove('scrubbing', 'drawer-open', 'skip-on', 'countdown-on');
    document.body.classList.add('watching');
    elToast.hidden = elCountdown.hidden = elError.hidden = true;
    setBusy(false);
    setText(elBadges, '');
    setText(elEnds, '');
    setText(elRemaining, '');
    prep.focus({preventScroll: true});
    setText(elTitle, item.title);
    setText(elEpisode, episode(s));
    if (ui.title) ui.title(elPrepTitle, item);
    else setText(elPrepTitle, item.title);
    setText(elPrepEp, episode(s));
    tickTimer = setInterval(tick, 1000);
    tick();
    if (!television && !nativeHls()) hls().catch(() => {});
    const openStart = Date.now();
    const r = await post('open', body);
    if (s !== session) {
      if (r.data.sid) stop({sid: r.data.sid});
      return;
    }
    const same = !!(h && h.play && r.data.play && h.sid === r.data.sid && h.play.url === r.data.play.url);
    if (h && !same) {
      video.pause();
      video.removeAttribute('src');
      video.load();
    }
    s.sid = r.data.sid;
    if (!r.ok || r.data.error) return fail(r.data.error);
    progress(s, r.data);
    if (r.data.play) attach(s, r.data.play, same);
    schedule(s, s.play ? 3000 : Math.max(20, 200 - Math.max(0, Date.now() - openStart)));
  }
  function next(auto, target = session?.play?.next) {
    const s = session;
    if (!s || !s.play || !target) return;
    const isAuto = auto === true;
    autoAdvances = isAuto ? autoAdvances + 1 : 0;
    const outroStart = s.play.segments && s.play.segments.outro ? s.play.segments.outro.start : s.play.duration * 0.85;
    const finished = !elCountdown.hidden || current(s) >= Math.min(s.play.duration * 0.85, outroStart);
    const keepMacFs = !!s.enteredMacFs;
    s.advancing = true;
    const prevPayload = close(finished);
    open(s.item, {...target, local: !!target.ready, _autoAdvance: isAuto, _closePrev: prevPayload, _enteredMacFs: keepMacFs}, s.origin);
  }
  function canSeekLocally(play, local, s) {
    if (local < 0) return false;
    // Completed direct files support arbitrary HTTP byte ranges without reloading.
    if (play.mode === 'A' && !play.progressive) return true;
    // Lane B can cut a segment between keyframes. Only a decoded buffer
    // guarantees an arbitrary local jump there.
    if (play.mode === 'C' && s && s.localWindow && play.progressive &&
        local >= s.localWindow[0] + 0.5 && local <= s.localWindow[1] - 0.5) return true;
    const ranges = video.buffered;
    for (let i = 0; i < ranges.length; i++) {
      if (ranges.start(i) <= local && local < ranges.end(i)) return true;
    }
    return false;
  }
  // On a film still downloading, the server fetches the place being pointed at before the jump is
  // confirmed: the 600 ms the remote waits for another press are then spent loading it.
  function aim(dest, exact = false) {
    const s = session;
    if (!s?.play?.progressive || !s.started || s.seekWaitSince || !finite(dest) ||
        (aimed != null && Math.abs(dest - aimed) < 10) ||     // A hand never holds the remote still.
        canSeekLocally(s.play, dest - s.play.t0, s)) return;
    aimed = dest;
    clearTimeout(aimTimer);
    aimTimer = setTimeout(() => {
      if (session === s && !s.seekWaitSince && !s.failed) post('aim', {sid: s.sid, pos: dest, exact}, {retry: false, timeout: 3000});
    }, 120);
  }
  // A direct film shows a place off its indexed pictures about two seconds later than one of them.
  async function loadKeys(s, play) {
    s.keys = null;
    const r = await ui.api(play.url.replace(/[^/]*$/, 'keys.json'), {retry: false});
    if (s === session && s.play === play && r.ok && Array.isArray(r.data)) s.keys = r.data;
  }
  function indexed(s, dest) {
    const keys = s.keys;
    if (!keys || !keys.length) return dest;
    let low = 0, high = keys.length;
    while (low < high) {
      const mid = (low + high) >> 1;
      if (keys[mid] <= dest) low = mid + 1;
      else high = mid;
    }
    const at = current(s), before = keys[low - 1], after = keys[low];
    // A step forward must move forward, however far apart the indexed pictures are.
    if (before != null && dest - before <= 8 && (dest < at || before > at + 1)) return before;
    return dest > at && after != null && after - dest <= 4 ? after : dest;
  }
  // Once the title has started, a jump asked while the stream comes back counts too: it starts over from there.
  const seekable = s => s.initialized || s.seekWaitSince || (s.started && !s.loading);
  function performSeek(dest = null, exact = false) {
    const s = session;
    if (!s) return;
    if (dest == null) {
      dest = s.scrub;
      s.skippedTo = null;
    }
    clearScrub(s);
    if (!s.play || !seekable(s) || !finite(dest)) return;
    if (Math.abs(dest - current(s)) > .2) {
      if (s.seekWaitSince) return select(s.seekLane, s.seekAudio, dest);
      if (!exact && s.play.mode === 'A') dest = indexed(s, dest);
      const local = dest - s.play.t0;
      if (!s.initialized || !canSeekLocally(s.play, local, s)) return select(s.play.mode, s.play.audio_sel, dest);
      s.seekingTo = dest;
      s.startAt = null;
      resetCues(s);
      try { video.currentTime = local; }
      catch (_) { return select(s.play.mode, s.play.audio_sel, dest); }
      draw();
    }
    if (!exact) osd();
  }
  function seekAbsolute(dest) {
    const s = session;
    if (!s?.play || !seekable(s) || !Number.isFinite(dest)) return;
    const max = seekLimit(s, dest, 10);
    if (dest > max && max < s.play.duration) {
      toast('Video loaded up to ' + time(s.extent) + '. Please wait.');
      if (dest >= current(s) && max <= current(s)) {
        clearScrub(s);
        draw();
        return osd();
      }
    }
    s.skippedTo = null;
    return performSeek(Math.max(0, Math.min(max, dest, lastStop(s))));
  }
  // The film's own pictures, one every ten seconds, a hundred per sheet. A sheet shows once it has arrived.
  const sheets = new Map();
  let shotAt = null;
  function sheet(t, thumbs) {
    const i = Math.max(0, Math.min(thumbs.count - 1, Math.round(t / thumbs.every))), size = thumbs.cols * thumbs.rows;
    const url = thumbs.url + String(Math.floor(i / size) + 1).padStart(3, '0') + '.jpg';
    let image = sheets.get(url);
    if (!image) {
      sheets.set(url, image = new Image());
      image.onload = () => { if (shotAt != null) showShot(shotAt); };
      image.src = url;
      if (sheets.size > 3) sheets.delete(sheets.keys().next().value);     // A sheet takes 17 MB of the television's memory.
    }
    return {url, col: i % size % thumbs.cols, row: Math.floor(i % size / thumbs.cols), ready: image.complete && image.naturalWidth > 0};
  }
  function showShot(t) {
    const thumbs = session?.play?.thumbs, bar = elScrub.getBoundingClientRect?.();
    shotAt = t;
    const at = thumbs && bar?.width ? sheet(t, thumbs) : null;
    elShot.hidden = !at?.ready;
    if (!at?.ready) return;
    elShot.style.aspectRatio = thumbs.width + '/' + thumbs.height;
    elShot.style.backgroundImage = `url(${at.url})`;
    elShot.style.backgroundPosition = `${at.col / (thumbs.cols - 1) * 100}% ${at.row / (thumbs.rows - 1) * 100}%`;
    const width = elShot.offsetWidth || 0, x = t / session.play.duration * bar.width - width / 2;
    elShot.style.transform = `translate3d(${Math.max(0, Math.min(bar.width - width, x)).toFixed(1)}px,0,0)`;
  }
  function hideBubble() {
    shotAt = null;
    elBubble.hidden = elShot.hidden = true;
  }
  function positionBubble(ratio) {
    const clamped = Math.max(0.03, Math.min(0.97, ratio));
    const rect = scrubRect || (elScrub.getBoundingClientRect ? elScrub.getBoundingClientRect() : null);
    if (rect && rect.width > 0) {
      elBubble.style.left = '0px';
      elBubble.style.transform = `translate3d(${(clamped * rect.width).toFixed(1)}px,0,0) translateX(-50%)`;
    } else {
      elBubble.style.transform = '';
      elBubble.style.left = (clamped * 100) + '%';
    }
  }
  function scrub(delta, repeat, absolute, delay = 600) {
    const s = session;
    if (!s?.play || !seekable(s)) return;
    s.osdNav = false;
    s.repeats = repeat ? (s.repeats || 0) + 1 : 0;
    const step = s.repeats >= 20 ? 60 : s.repeats >= 8 ? 30 : Math.abs(delta);
    const from = s.scrub == null ? current(s) : s.scrub;
    const dest = absolute == null ? from + Math.sign(delta)*step : absolute;
    const max = seekLimit(s, dest, 10);
    if (dest > max && max < s.play.duration) {
      toast('Video loaded up to ' + time(s.extent) + '. Please wait.');
      if (dest >= from && max <= from) return; // Forward must never jump backwards.
    }
    s.scrub = Math.max(0, Math.min(max, dest, Math.max(from, lastStop(s))));
    hideMarkers();
    elBubble.hidden = false;
    root.classList.add('scrubbing');
    setText(elBubble, time(s.scrub));
    positionBubble(s.play.duration > 0 ? s.scrub / s.play.duration : 0);
    showShot(s.scrub);
    aim(s.scrub);
    clearTimeout(seekTimer);
    osd();
    draw();
    if (s.seekWaitSince && !repeat) return performSeek();
    seekTimer = setTimeout(performSeek, delay);
  }
  function closeDrawer() {
    drawer.hidden = true;
    root.classList.remove('drawer-open');
    if (session) {
      session.osdNav = false;
      session.subOffsetBtn = null;
    }
    video.focus({preventScroll: true});
    osd();
  }
  function normAudioLang(code) {
    const c = String(code || '').trim().toLowerCase().replace('_', '-').split('-')[0];
    if (!c || c === 'und' || c === 'mul') return '';
    // Canonicalize the same language in ISO 639-1 and 639-2 metadata.
    try { return Intl.getCanonicalLocales(c)[0]; } catch (_) { return c; }
  }
  function nativeLangMatches(nt, target) {
    const nl = normAudioLang(nt && nt.language);
    const language = normAudioLang(target.language);
    if (!nl || !language) return null;
    return nl === language;
  }
  function nativeLabelMatches(nt, target) {
    const tl = String((nt && nt.label) || '').trim().toLowerCase();
    if (!tl) return false;
    const tt = String(target.title || '').trim().toLowerCase();
    if (tt && tl === tt) return true;
    if (tl === String(target.label || '').toLowerCase()) return true;
    return false;
  }
  function nativeLabelConflicts(nt, target) {
    const tl = String((nt && nt.label) || '').trim().toLowerCase();
    // Accessibility tracks can share a language with the main soundtrack.
    const described = nt.kind === 'descriptions' || /\b(?:ad|audio description|descriptive audio)\b/.test(tl);
    if (described !== !!target.ad) return true;
    if (/\bcommentary\b/.test(tl) && !nativeLabelMatches(nt, target)) return true;
    return false;
  }
  function enableNativeTrack(native, idx) {
    try {
      for (let i = 0; i < native.length; i++) native[i].enabled = i === idx;
      return !!native[idx].enabled;
    } catch (_) {
      return false;
    }
  }
  // LG webOS can reorder video.audioTracks (placing the MKV default=1 track at index 0),
  // so never blindly index by FFmpeg stream order. Match by label/language/default and
  // return false whenever ambiguous so the caller falls back cleanly to Lane B remux.
  function selectNativeAudioTrack(native, target, play, isInitialLoad) {
    if (!target) return false;
    if (android) return android.track(target.i, play.audio_count || play.audio.length);
    if (!native || !native.length) return !!(isInitialLoad && target.native_default);
    const tracks = [];
    for (let i = 0; i < native.length; i++) tracks.push(native[i]);

    const exact = [];
    for (let i = 0; i < tracks.length; i++) {
      if (nativeLabelMatches(tracks[i], target) && nativeLangMatches(tracks[i], target) !== false &&
          !nativeLabelConflicts(tracks[i], target)) exact.push(i);
    }
    if (exact.length === 1) return enableNativeTrack(native, exact[0]);

    if (isInitialLoad && target.native_default) {
      const curIdx = tracks.findIndex(t => t && t.enabled);
      if (curIdx >= 0 && nativeLangMatches(tracks[curIdx], target) !== false && !nativeLabelConflicts(tracks[curIdx], target)) {
        return true;
      }
    }

    const byLang = [];
    for (let i = 0; i < tracks.length; i++) {
      if (nativeLangMatches(tracks[i], target) === true && !nativeLabelConflicts(tracks[i], target)) byLang.push(i);
    }
    if (byLang.length === 1) return enableNativeTrack(native, byLang[0]);

    const hasMeta = tracks.some(t => normAudioLang(t && t.language) || String((t && t.label) || '').trim());
    const reorderedRisk = (play.audio || []).some(a => a.native_default && a.i !== 0);
    if (!hasMeta && !reorderedRisk && native[target.i] && !nativeLabelConflicts(native[target.i], target)) return enableNativeTrack(native, target.i);
    return false;
  }

  function openTracks() {
    const s = session;
    if (!s || !s.play || s.switching) return;
    const play = s.play;
    drawer.hidden = false;
    root.classList.add('drawer-open');
    hideMarkers();
    osd();
    drawer.innerHTML =
      '<div class="p-drawer-head"><h2>Audio &amp; subtitles</h2>' +
      '<button type="button" class="p-drawer-close" aria-label="Close">' + ui.icon('close') + 'Close</button></div>' +
      '<div class="p-drawer-cols">' +
      '<div class="p-drawer-col" data-col="audio"><h3>Audio</h3></div>' +
      '<div class="p-drawer-col" data-col="subs"><h3>Subtitles</h3></div>' +
      '</div><div class="p-drawer-foot">' +
      '<div class="p-drawer-tools">' +
      '<div class="p-tool-group" data-group="size"><span class="p-tool-label">Subtitle size</span><div class="p-tool-row" data-row="size"></div></div>' +
      '<div class="p-tool-group" data-group="sync"><span class="p-tool-label">Subtitle delay</span><div class="p-tool-row" data-row="sync"></div></div>' +
      '</div></div>';
    const closeBtn = /** @type {HTMLButtonElement} */ (drawer.querySelector('.p-drawer-close'));
    if (closeBtn) closeBtn.onclick = closeDrawer;
    const colAudio = drawer.querySelector('[data-col="audio"]') || drawer;
    const colSubs = drawer.querySelector('[data-col="subs"]') || drawer;
    const foot = drawer.querySelector('.p-drawer-foot') || drawer;
    const rowSize = drawer.querySelector('[data-row="size"]') || foot;
    const rowSync = drawer.querySelector('[data-row="sync"]') || foot;
    s.drawerCols = [[], []];
    s.drawerFootRow = [];
    s.drawerModeBtn = null;
    s.drawerCloseBtn = closeBtn || null;
    s.lastFootIdx = 0;
    s.subOffsetBtn = null;
    s.trackButtons = [];
    function entry(parent, colIdx, label, active, callback, keepOpen) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.textContent = label;
      if (active != null && btn.setAttribute) btn.setAttribute('aria-pressed', String(active));
      btn.onclick = () => { if (!keepOpen) closeDrawer(); callback(btn); };
      s.trackButtons.push(btn);
      if (colIdx === 0 || colIdx === 1) s.drawerCols[colIdx].push(btn);
      if (parent && parent.appendChild) parent.appendChild(btn);
      return btn;
    }
    function remember(audio, sub) {
      if (s.body.media_type === 'tv') post('preferences', {sid: s.sid, audio, sub}).then(r => {
        if (session === s && !r.ok) toast('Could not save track selection');
      });
    }
    function chooseSub(i, manual) {
      s.sub = i;
      if (manual) s.chosenSub = true;
      remember(play.audio_sel, i);
      s.subAfter = 0;
      resetCues(s);
      updateBadges(s);
      if (i < 0) fetch(play.sub_url + '-1.vtt').catch(() => {});
      else subtitles(s);
    }
    // Only two tracks that read the same need the name their file gives them.
    const distinct = (tracks, t) => {
      let label = t.label || trackTag(t) || 'Track ' + (t.i + 1);
      if (t.forced && !/\bforced\b/i.test(label)) label += ' · Forced';
      if (t.sdh && !/\bSDH\b/i.test(label)) label += ' · SDH';
      if (t.ad && !/\b(?:AD|audio description)\b/i.test(label)) label += ' · Audio description';
      const same = tracks.filter(o => o !== t && o.label === t.label);
      if (t.picture && same.some(o => !o.picture)) label += ' · Image';
      if (!same.some(o => !o.picture === !t.picture)) return label;
      if (t.title && !label.split(' · ').includes(t.title)) return label + ' · ' + t.title;
      return label + ' · Track ' + (t.i + 1);
    };
    for (const a of play.audio) {
      entry(colAudio, 0, distinct(play.audio, a), play.audio_sel === a.i, () => {
        if (a.i === play.audio_sel) return remember(a.i, s.sub);
        const subtitle = s.chosenSub ? s.sub : a.sub_sel;
        const native = video.audioTracks;
        if (play.native_audio && (android?.abilities?.audio || ['aac', 'ac3', 'eac3']).includes(a.codec) &&
            selectNativeAudioTrack(native, a, play, false)) {
          play.audio_sel = a.i;
          chooseSub(subtitle, false);
          return;
        }
        remember(a.i, subtitle);
        s.restoreSub = subtitle;
        select(play.mode === 'C' ? 'C' : 'B', a.i);
      }, false);
    }
    const subButtons = [];
    function markActive(group, activeBtn) {
      for (const b of group) if (b.setAttribute) b.setAttribute('aria-pressed', String(b === activeBtn));
    }
    subButtons.push(entry(colSubs, 1, 'Off', s.sub < 0, btn => {
      markActive(subButtons, btn);
      chooseSub(-1, true);
    }, true));
    for (const sub of play.subs) {
      subButtons.push(entry(colSubs, 1, distinct(play.subs, sub), s.sub === sub.i, btn => {
        markActive(subButtons, btn);
        chooseSub(sub.i, true);
      }, true));
    }
    const sizeButtons = [];
    for (const [size, label] of [['normal', 'Normal'], ['large', 'Large']]) {
      const btn = entry(rowSize, -1, label, (play.subtitle_size || 'normal') === size, async b => {
        markActive(sizeButtons, b);
        play.subtitle_size = size;
        root.classList.toggle('subs-large', size === 'large');
        const r = await post('preferences', {sid: s.sid, subtitle_size: size});
        if (s !== session) return;
        if (!r.ok) return toast('Could not save subtitle size');
        toast('Subtitles · ' + label);
      }, true);
      sizeButtons.push(btn);
      s.drawerFootRow.push(btn);
    }
    const syncMinus = entry(rowSync, -1, '−0.25 s', null, () => stepSubOffset(-0.25, true), true);
    syncMinus.id = 'p-sub-minus';
    if (syncMinus.setAttribute) syncMinus.setAttribute('aria-label', 'Show subtitles 0.25 seconds earlier');
    const syncReset = entry(rowSync, -1, formatSubOffset(s.subOffset), null, () => setSubOffset(0, true), true);
    syncReset.id = 'p-sub-offset';
    syncReset.className = 'p-sync-val';
    s.subOffsetBtn = syncReset;
    updateSubOffsetUI(s);
    const syncPlus = entry(rowSync, -1, '+0.25 s', null, () => stepSubOffset(0.25, true), true);
    syncPlus.id = 'p-sub-plus';
    if (syncPlus.setAttribute) syncPlus.setAttribute('aria-label', 'Show subtitles 0.25 seconds later');
    s.drawerFootRow.push(syncMinus, syncReset, syncPlus);
    const modeBtn = entry(foot, -1, 'No sound? Switch mode', null,
      () => select(play.mode === 'A' ? 'B' : 'C', play.audio_sel), false);
    modeBtn.className = 'mode';
    s.drawerModeBtn = modeBtn;
    const activeBtn = s.trackButtons.find(b => b.getAttribute && b.getAttribute('aria-pressed') === 'true')
      || drawer.querySelector('[aria-pressed=true]') || s.trackButtons[0];
    if (activeBtn && activeBtn.focus) activeBtn.focus();
  }
  function toggle() {
    if (!session || !session.play || session.loading) return;
    if (session.scrub != null) return performSeek();
    if (video.paused) resume(); else { session.wantResume = false; video.pause(); }
    osd();
  }
  function onDrawerKey(s, k, back) {
    if (back) return closeDrawer();
    const cols = s.drawerCols || [s.trackButtons, []];
    const footRow = s.drawerFootRow || [];
    const modeBtn = s.drawerModeBtn || null;
    const active = /** @type {HTMLElement} */ (document.activeElement);
    if (k === 13 && active && (s.trackButtons.includes(active) || active === s.drawerCloseBtn)) {
      active.click();
      return;
    }
    if (active && active === s.drawerCloseBtn) {
      if (k === 40) {
        const target = cols[1][0] || cols[0][0] || footRow[0] || modeBtn;
        if (target) target.focus();
      } else if (k === 37) closeDrawer();
      return;
    }
    const footIdx = footRow.indexOf(active);
    if (footIdx >= 0) {
      s.lastFootIdx = footIdx;
      if (k === 37) {
        if (footIdx > 0) footRow[footIdx - 1].focus();
        else closeDrawer();
      } else if (k === 39) {
        if (footIdx < footRow.length - 1) footRow[footIdx + 1].focus();
      } else if (k === 40) {
        if (modeBtn) modeBtn.focus();
      } else if (k === 38) {
        const targetCol = footIdx >= 2 && cols[1].length ? cols[1] : (cols[0].length ? cols[0] : cols[1]);
        if (targetCol && targetCol.length) targetCol[targetCol.length - 1].focus();
      }
      return;
    }
    if (modeBtn && active === modeBtn) {
      if (k === 38) {
        const target = footRow[Math.min(s.lastFootIdx || 0, Math.max(0, footRow.length - 1))]
          || (cols[0].length ? cols[0][cols[0].length - 1] : cols[1][cols[1].length - 1]);
        if (target) target.focus();
      } else if (k === 37) closeDrawer();
      return;
    }
    const c0 = cols[0].indexOf(active), c1 = cols[1].indexOf(active);
    const col = c1 >= 0 ? 1 : (c0 >= 0 ? 0 : (cols[0].length ? 0 : 1));
    const idx = c1 >= 0 ? c1 : Math.max(0, c0);
    if (k === 38) {
      const list = cols[col].length ? cols[col] : s.trackButtons;
      if (idx > 0) list[idx - 1].focus();
    } else if (k === 40) {
      const list = cols[col].length ? cols[col] : s.trackButtons;
      if (idx < list.length - 1) {
        list[idx + 1].focus();
      } else if (footRow.length) {
        const targetIdx = col === 1 && footRow.length >= 3 ? 2 : 0;
        s.lastFootIdx = targetIdx;
        footRow[targetIdx].focus();
      } else if (modeBtn) {
        modeBtn.focus();
      }
    } else if (k === 39 && col === 0 && cols[1].length) {
      cols[1][Math.min(idx, cols[1].length - 1)].focus();
    } else if (k === 37) {
      if (col === 1 && cols[0].length) cols[0][Math.min(idx, cols[0].length - 1)].focus();
      else closeDrawer();
    }
  }
  function onKey(e) {
    if (e.metaKey || e.ctrlKey) return;
    if (!television && (e.target?.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(e.target?.tagName)) &&
        e.key !== 'Escape') return;
    const s = session, key = e.key || '';
    if (!television && key === 'Tab') {
      if (s?.play && !s.failed && prep.hidden) { s.osdNav = true; osd(); }
      return;
    }
    e.preventDefault();
    autoAdvances = 0;
    const k = e.keyCode || ({Enter:13, ArrowLeft:37, ArrowRight:39, ArrowUp:38, ArrowDown:40, Escape:27, ' ':32})[key];
    const repeatable = [37, 39, 412, 417, 38, 40].includes(k) || ['[', ']', '+', '=', '-'].includes(key);
    if (!s || (e.repeat && !repeatable)) return;
    const back = [461, 27, 8].includes(k);
    if (s.play && !s.failed) {
      if (key === '[' || (!key && k === 219)) return stepSubOffset(-0.25, true);
      if (key === ']' || (!key && k === 221)) return stepSubOffset(0.25, true);
    }
    if (!elCountdown.hidden) {
      if (back) return stay();
      const held = s.cardHeld || document.activeElement === elPlayNext || document.activeElement === elStay;
      if (held && k === 13) return document.activeElement === elStay ? stay() : acceptCountdown();
      if (held ? [37, 38, 39, 40].includes(k) : !s.osdNav && [38, 40].includes(k)) {
        return (held && [39, 40].includes(k) ? elStay : elPlayNext).focus({preventScroll: true});
      }
    }
    if (k === 13 && !elSkip.hidden && s.scrub == null && !s.osdNav && !video.paused) {
      return skipMarker();
    }
    if (k === 413) return close();
    if (!drawer.hidden) return onDrawerKey(s, k, back);
    if (back) {
      if (s.scrub != null) {
        clearScrub(s);
        draw();
        return osd();
      }
      if (s.started && !s.failed && prep.hidden && root.classList.contains('osd-on')) {
        clearTimeout(hideTimer);
        root.classList.remove('osd-on');
        s.osdNav = false;
        // Pressing Back shakes the Magic Remote, and that shake must not undo it.
        wakeAfter = Date.now() + (television ? 900 : 300);
        wakeFrom = null;
        if (pointerFrame) cancelAnimationFrame(pointerFrame);
        pointerFrame = 0;
        video.focus({preventScroll: true});
        return;
      }
      return close();
    }
    // Until the first image, OK and the media keys have nothing to act on: they must not pause or cancel it.
    if (s.failed || !s.play || !prep.hidden) {
      if (!elError.hidden) {
        const choices = [elRetry, elCancel].filter(el => el && !el.hidden);
        const at = Math.max(0, choices.findIndex(el => el === document.activeElement));
        if (k === 37) choices[Math.max(0, at - 1)].focus();
        if (k === 39) choices[Math.min(choices.length - 1, at + 1)].focus();
        if (k === 13) choices[at].click();
      } else if (elPrepBack) {
        if ([37, 38, 39, 40].includes(k)) elPrepBack.focus({preventScroll: true});
        else if (k === 13 && document.activeElement === elPrepBack) close();
      }
      return;
    }
    if (!television) {
      const lower = key.length === 1 ? key.toLowerCase() : '';
      if (!e.altKey) {
        if (lower === 'k') return toggle();
        if (lower === 'j' || lower === 'l') return seekAbsolute(current(s) + (lower === 'j' ? -10 : 10));
        if (/^\d$/.test(key)) return seekAbsolute(Number(key) * s.play.duration / 10);
        if (lower === 'p') return togglePip();
        if (lower === 'c') return openTracks();
        // Numeric-only remotes retain the two-row OSD navigation below.
        if (!s.osdNav && (key === 'ArrowUp' || key === 'ArrowDown')) return stepVolume(k === 38 ? .05 : -.05);
      }
      if (!e.altKey && (lower === 'f' || (!key && k === 70))) return toggleFullscreen();
      if (!e.altKey && (lower === 'm' || (!key && k === 77))) return toggleMute(true);
      if (key === '+' || key === '=' || (!key && (k === 187 || k === 107))) return stepVolume(0.05);
      if (key === '-' || key === '_' || (!key && (k === 189 || k === 109))) return stepVolume(-0.05);
    }
    // A jump asked with −10 or +10 leaves the other keys to the buttons. The arrows' own jumps clear osdNav.
    if (s.osdNav && (s.scrub == null || k !== 40) && root.classList.contains('osd-on')) {
      const btns = osdButtons();
      const idx = btns.findIndex(btn => btn === document.activeElement);
      if (k === 37 || k === 39) {
        if (btns.length) {
          const nextIdx = idx < 0 ? 0 : Math.max(0, Math.min(btns.length - 1, idx + (k === 37 ? -1 : 1)));
          btns[nextIdx].focus({preventScroll: true});
        }
        return osd();
      }
      if (k === 38) {
        s.osdNav = false;
        video.focus({preventScroll: true});
        return osd();
      }
      if (k === 40) return openTracks();
      if (k === 13 && idx >= 0) {
        const btn = btns[idx];
        if (typeof btn.click === 'function') btn.click();
        else btn.onclick?.(e);
        if (btn === elRewind || btn === elForward) s.osdNav = true;
        return;
      }
    }
    switch (k) {
      case 13: case 32: case 179: return toggle();
      case 415: return resume();
      case 19: s.wantResume = false; if (s.seekWaitSince) s.keepPaused = true; return video.pause();
      case 412: case 417: case 37: case 39: return scrub(({412:-30,417:30,37:-10,39:10})[k], e.repeat);
      case 40:
        s.osdNav = true;
        osd();
        (elToggle || osdButtons()[0]).focus({preventScroll: true});
        return;
      case 460: return openTracks();
      case 38: case 457: return osd();
    }
  }
  // Direct MKVs can mark a forced track as default. Only the user's selected
  // WebVTT overlay should be visible, even if the TV adds native tracks late.
  function disableNativeSubs() {
    const tracks = video.textTracks;
    if (!tracks) return;
    for (let i = 0; i < tracks.length; i++) {
      if (tracks[i] === ownedTrack) continue;
      if (tracks[i].kind === 'subtitles' || tracks[i].kind === 'captions') tracks[i].mode = 'disabled';
    }
  }
  if (video.textTracks) video.textTracks.addEventListener('addtrack', disableNativeSubs);
  function loadedMetadata() {
    const s = session;
    if (!s || !s.play || s.loading || s.initialized) return;
    s.initialized = true;
    disableNativeSubs();
    const start = Math.max(0, s.play.start - s.play.t0);
    const precise = ('container' in s.play && s.play.container === 'fmp4') ||
      ('precise_start' in s.play && s.play.precise_start);
    if ((precise || start > .5) && Math.abs(video.currentTime - start) > (precise ? .05 : .5)) video.currentTime = start;
    else if (s.startAt == null) s.seekingTo = null;
    if (video.paused && !s.wantResume) elToast.hidden = true;
    if (!s.hls && s.wantResume && video.paused && !s.playingAt) resume();
    if (pipBtn && typeof video.webkitSupportsPresentationMode === 'function') {
      pipBtn.hidden = !video.webkitSupportsPresentationMode('picture-in-picture');
    }
    if (s.play.native_audio && s.play.audio_sel >= 0) {
      const audio = s.play.audio.find(a => a.i === s.play.audio_sel);
      if (!selectNativeAudioTrack(video.audioTracks, audio, s.play, true)) {
        select('B', s.play.audio_sel);
        return;
      }
    }
  }
  // An LG set can drop the jump to the start place and play from the beginning. The place is then asked for once more.
  // Until that is over current() keeps saying it, or a beat would overwrite the saved one.
  const dropped = s => s.startAt != null && video.currentTime + s.play.t0 < s.startAt - 5;
  function settle(s) {
    if (video.seeking || (s.startAt != null && video.readyState === 0)) return;
    const start = s.startAt, lost = dropped(s);
    // Before it plays only a paused film that landed near its place is where it should be.
    if (start != null && !s.playingAt && (lost || !s.initialized || !video.paused || s.wantResume)) return;
    // At first the clock may only repeat the place asked for: it is believed once it has gone on from there.
    if (start != null && Math.abs(video.currentTime + s.play.t0 - start) < 1) return;
    if (lost && !s.startAgain) {
      s.startAgain = Date.now();
      s.seekingTo = start;
      setBusy(true);
      try { video.currentTime = start - s.play.t0; } catch (_) { /* As if it was dropped again. */ }
      return;
    }
    if (lost && Date.now() - s.startAgain < 1000) return;       // The jump may only begin a moment later.
    if (lost) setBusy(false);
    s.seekingTo = s.startAt = null;
    if (lost) resetCues(s);     // It goes on where it is, and so do its subtitles.
  }
  video.addEventListener('loadedmetadata', loadedMetadata);
  video.addEventListener('loadeddata', () => {
    const s = session;
    if (!s || s.loading) return;
    if (!video.seeking) setBusy(false);
  });
  video.addEventListener('canplay', () => {
    const s = session;
    if (!s || !s.play || s.loading) return;
    if (!video.seeking) setBusy(false);
    if (s.wantResume && video.paused) resume();
  });
  video.addEventListener('playing', () => {
    const s = session;
    if (!s || s.loading || !s.play) return;
    clearTimeout(stallTimer);
    setBusy(false);
    disableNativeSubs();
    if (!s.playingAt) {
      s.playingAt = Date.now();
      const forced = s.play.subs.some(t => t.i === s.sub && t.forced);
      s.subAfter = s.playingAt + (s.play.progressive && forced ? 2000 : 0);
    }
    if (!s.initialized && video.readyState > 0) loadedMetadata();       // Its event is late.
    s.started = true;
    s.wantResume = false;
    playbackState(s, true);
    const first = !prep.hidden;
    prep.hidden = elError.hidden = elToast.hidden = true;
    if (elPrepTitle.replaceChildren) elPrepTitle.replaceChildren();
    else elPrepTitle.textContent = '';
    settle(s);
    if (first || root.classList.contains('osd-on')) osd();     // A short wait for data must not bring them back.
    draw();
    subtitles(s);
  });
  video.addEventListener('pause', () => {
    if (!session || session.loading || video.ended || !session.started) return;
    playbackState(session, false);
    clearTimeout(stallTimer);
    setBusy(false);
    if (document.activeElement === elSkip) video.focus({preventScroll: true});
    osd();
  });
  // The controls of the system (full screen, picture in picture, AirPlay) move the film without asking here.
  video.addEventListener('seeking', () => {
    if (session) session.fillerAt = null;
    if (!television && session && session.seekingTo == null) session.startAt = null;
  });
  video.addEventListener('seeked', () => {
    if (!session || session.loading || video.seeking) return;
    setBusy(false);
    settle(session);
    if (video.paused) elToast.hidden = true;
    draw();
  });
  video.addEventListener('waiting', () => {
    clearTimeout(stallTimer);
    clearTimeout(busyTimer);
    const s = session;
    if (!s || s.loading || s.switching || !s.play) return;
    busyTimer = setTimeout(() => {
      if (session === s && s.started && !video.paused && !s.loading && !s.switching && s.play) {
        setBusy(true);
      }
    }, 350);
    // tick() owns the first-frame watchdog, including on reattach after a seek.
    if (!s.playingAt) return;
    stallTimer = setTimeout(() => {
      if (session === s && s.started && !s.loading && !s.switching && s.play && !video.paused &&
          s.extent > current(s) + 15) recover();
    }, 22000);
  });
  video.addEventListener('timeupdate', draw);
  video.addEventListener('error', recover);
  video.addEventListener('ended', () => {
    if (!session || session.loading) return;
    const s = session;
    if (!s.play) return;
    // The stream can stop long before the film does: carry on from there, the title is not finished.
    if ((elCountdown.hidden && current(s) < s.play.duration * 0.9) ||
        creditScenes(s.play.segments).some(m => current(s) < m.end - 2)) return recover();
    if (s.play.next && !s.cancelNext && autoAdvances < 3) return next(true);
    close(true);
  });
  function toggleOsdNow(s) {
    if (!root.classList.contains('osd-on')) return osd();
    clearTimeout(hideTimer);
    root.classList.remove('osd-on');
    s.osdNav = false;
  }
  function tapVideo(x) {
    const s = session;
    if (!s?.play || s.failed) return;
    if (!drawer.hidden) return closeDrawer();
    autoAdvances = 0;
    const rect = video.getBoundingClientRect();
    const part = (x - rect.left) / rect.width;
    const side = part < 1 / 3 ? -1 : part > 2 / 3 ? 1 : 0;
    if (!side) {
      clearTimeout(tapTimer);
      tapTimer = null;
      tapSide = 0;
      return toggleOsdNow(s);
    }
    clearTimeout(tapTimer);
    if ((tapTimer || Date.now() < tapUntil) && side === tapSide) {
      tapTimer = null;
      tapUntil = Date.now() + 600;    // Each further tap on the same side adds ten seconds.
      toast(side > 0 ? '+10 s' : '−10 s');
      clearTimeout(toastTimer);
      toastTimer = setTimeout(() => { elToast.hidden = true; }, 900);
      return seekAbsolute(current(s) + side * 10);
    }
    tapSide = side;
    tapTimer = setTimeout(() => {
      tapTimer = null;
      if (s !== session || !drawer.hidden) return;
      toggleOsdNow(s);
    }, 280);
  }
  if (!television) {
    document.addEventListener('keyup', e => {
      const s = session;
      if (!s || s.scrub == null || s.repeats || dragId != null) return;
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') performSeek();
    });
    video.addEventListener('pointerdown', e => {
      if (e.pointerType === 'mouse' || e.isPrimary === false) { tapStart = null; return; }
      tapStart = {id: e.pointerId, x: e.clientX, y: e.clientY};
    });
    video.addEventListener('pointercancel', () => { tapStart = null; });
    video.addEventListener('pointerup', e => {
      if (!tapStart || tapStart.id !== e.pointerId) return;
      const start = tapStart;
      tapStart = null;
      ignoreMouseUntil = Date.now() + 650;
      if (Math.hypot(start.x - e.clientX, start.y - e.clientY) <= 14) tapVideo(e.clientX);
    });
  }
  video.onclick = event => {
    if (!television && Date.now() < ignoreMouseUntil) return;
    if (!television && event && (event.pointerType === 'touch' || (!event.pointerType && touch()))) return tapVideo(event.clientX);
    autoAdvances = 0;
    if (!drawer.hidden) return closeDrawer();
    toggle();
  };
  elBack.onclick = elCancel.onclick = () => close();
  if (elPrepBack) elPrepBack.onclick = () => close();
  elTracks.onclick = () => { autoAdvances = 0; openTracks(); };
  elToggle.onclick = () => { autoAdvances = 0; toggle(); };
  elForward.onclick = () => { autoAdvances = 0; scrub(10, false, null, television ? 600 : 180); };
  elRewind.onclick = () => { autoAdvances = 0; scrub(-10, false, null, television ? 600 : 180); };
  elNext.onclick = () => next(false);
  elPlayNext.onclick = () => { autoAdvances = 0; acceptCountdown(); };
  elFiller.onclick = () => { autoAdvances = 0; skipFiller(); };
  elStay.onclick = () => { autoAdvances = 0; stay(); };
  elSkip.onclick = () => { autoAdvances = 0; skipMarker(); };
  function scrubTarget(x) {
    const s = session;
    const rect = scrubRect || elScrub.getBoundingClientRect();
    if (!s?.play || !rect.width || !(s.play.duration > 0)) return;
    return Math.max(0, Math.min(1, (x - rect.left) / rect.width)) * s.play.duration;
  }
  elScrub.onclick = event => {
    if (Date.now() < ignoreScrubClickUntil) return;
    autoAdvances = 0;
    return seekAbsolute(scrubTarget(event.clientX));
  };
  elScrub.onmouseenter = () => {
    if (elScrub.getBoundingClientRect) scrubRect = elScrub.getBoundingClientRect();
  };
  function previewScrub(x) {
    scrubHoverX = x;
    if (scrubHoverFrame) return;
    const paint = () => {
      scrubHoverFrame = 0;
      const cur = session;
      if (!cur?.play || (cur.scrub != null && dragId == null)) return;
      const preview = scrubTarget(scrubHoverX);
      if (!finite(preview)) return;
      if (dragId != null) {
        cur.scrub = preview;
        draw();
      }
      const pct = preview / cur.play.duration;
      elBubble.hidden = false;
      setText(elBubble, time(preview));
      positionBubble(pct);
      showShot(preview);
      aim(preview);
    };
    if (typeof requestAnimationFrame === 'function') scrubHoverFrame = requestAnimationFrame(paint);
    else paint();
  }
  elScrub.onmousemove = event => {
    if (dragId == null && session?.scrub == null && Date.now() >= ignoreScrubClickUntil) previewScrub(event.clientX);
  };
  if (!television) {
    elScrub.addEventListener('pointerdown', e => {
      const s = session;
      if (!s?.play || !seekable(s) || dragId != null || e.button !== 0 || e.isPrimary === false) return;
      try { elScrub.setPointerCapture(e.pointerId); } catch (_) { return; }
      e.preventDefault();
      autoAdvances = 0;
      clearTimeout(seekTimer);
      dragId = e.pointerId;
      scrubRect = elScrub.getBoundingClientRect();
      s.scrub = current(s);
      s.osdNav = false;
      root.classList.add('scrubbing');
      hideMarkers();
      osd();
      previewScrub(e.clientX);
    });
    elScrub.addEventListener('pointermove', e => {
      if (dragId === e.pointerId) previewScrub(e.clientX);
    });
    elScrub.addEventListener('pointerup', e => {
      if (dragId !== e.pointerId || !session) return;
      ignoreScrubClickUntil = Date.now() + 500;
      const dest = scrubTarget(e.clientX);
      clearScrub(session);
      seekAbsolute(dest);
    });
    const cancelDrag = e => {
      if (dragId !== e.pointerId || !session) return;
      clearScrub(session);
      draw();
      osd();
    };
    elScrub.addEventListener('pointercancel', cancelDrag);
    elScrub.addEventListener('lostpointercapture', cancelDrag);
  }
  elScrub.onmouseleave = () => {
    if (dragId != null) return;
    scrubRect = null;
    if (scrubHoverFrame && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(scrubHoverFrame);
    scrubHoverFrame = 0;
    if (session && session.scrub == null) hideBubble();
  };
  if (elRetry) elRetry.onclick = () => {
    const s = session;
    const scope = s.body.media_type === 'tv' ? {season: s.body.season, episode: s.body.episode} : {};
    s.advancing = true;     // Same title, same screen: the page behind has nothing to restore.
    close(false);
    open(s.item, {...s.options, ...scope, _closePrev: undefined}, s.origin);
  };
  let pointerFrame = 0;
  root.onmousemove = event => {
    const now = Date.now();
    if (now < ignoreMouseUntil || now < wakeAfter || pointerFrame || !session || !session.started) return;
    // A hand holding the remote never stops trembling. Visible controls stay for a real move,
    // hidden ones come back for a sweep: enough travel from one point within 600 ms.
    const travel = root.classList.contains('osd-on') ? (television ? 24 : 8) : television ? 60 : 12;
    if (!wakeFrom || now - wakeFrom.at > 600) {
      wakeFrom = {x: event.clientX, y: event.clientY, at: now};
      return;
    }
    if (Math.hypot(event.clientX - wakeFrom.x, event.clientY - wakeFrom.y) < travel) return;
    wakeFrom = null;
    pointerFrame = requestAnimationFrame(() => {
      pointerFrame = 0;
      if (session && session.started) osd();
    });
  };
  window.addEventListener('resize', () => { scrubRect = null; });
  window.addEventListener('pagehide', shutdown);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      cancelMeasure();
      releaseWake();
      if (television) { release(); close(false); }
    } else if (!television && session?.sid) {
      acquireWake();
      clearTimeout(session.poll);
      poll(session);
    }
  });
  window.spectrePlayerShutdown = shutdown;
  return {open, close, shutdown, hold, release, onKey, get active() { return !!session; }};
};
