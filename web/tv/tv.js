/* Spectre TV: LG webOS and browser client */
(() => {
  'use strict';

  /** @param {ParentNode} [root] */
  const $ = (sel, root = document) => root.querySelector(sel);
  /** @param {ParentNode} [root] */
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const android = window.spectreAndroid;
  const television = !!window.webOSSystem || /Web0S|webOS/i.test(navigator.userAgent) || !!android;
  const coarse = window.matchMedia('(pointer: coarse)');
  function updateDeviceMode() {
    const classes = document.documentElement.classList;
    classes.toggle('is-webos', television);
    if (television) return;
    const touch = coarse.matches;
    const phone = window.innerWidth <= 760 || (touch && window.innerHeight <= 500);
    classes.toggle('is-touch', touch);
    classes.toggle('is-desktop', !touch);
    classes.toggle('is-mobile', phone);
    classes.toggle('is-tablet', touch && !phone);
  }

  const GENRES = [
    { id: 28, name: 'Action', type: 'movie' },
    { id: 878, name: 'Sci-Fi', type: 'movie' },
    { id: 53, name: 'Thriller', type: 'movie' },
    { id: 35, name: 'Comedy', type: 'movie' },
    { id: 27, name: 'Horror', type: 'movie' },
    { id: 16, name: 'Animation', type: 'movie' },
    { id: 80, name: 'Crime', type: 'movie' },
    { id: 99, name: 'Documentary', type: 'movie' },
    { id: 10765, name: 'Sci-Fi series', type: 'tv' },
    { id: 18, name: 'Drama', type: 'movie' },
  ];

  const KB_KEYS = [
    'A','B','C','D','E','F',
    'G','H','I','J','K','L',
    'M','N','O','P','Q','R',
    'S','T','U','V','W','X',
    'Y','Z','0','1','2','3',
    '4','5','6','7','8','9',
  ];

  const browseTabs = ['home', 'movies', 'series'];
  const state = {
    page: 0,
    searchSeq: 0,
    detailSeq: 0,
    seasonSeq: 0,
    heroItem: null,
    pollSeq: 0,
    previewTimer: null,
    lastContent: null,
    tab: 'home',
    config: null,
    heroCard: null,
    seasonData: null,
    rows: [],
    activeDownloads: [],
    detailStack: [],
    currentDetail: null,
    selectedSeason: 1,
    searchType: 'all',
    activeGenre: null,
    searchBaseTitle: 'Trending now',
    searchTimer: null,
    focusedEl: null,
    pollTimer: null,
    lastRepeatKey: 0,
    seasonSwitchTimer: null,
    episodesOrigin: null,
    pendingEpisodeFocus: false,
  };

  // ---------------- Utilities ----------------
  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function typo(text) {
    return String(text == null ? '' : text).replace(/(\p{L})'(?=\p{L})/gu, '$1’');
  }

  function fmtRuntime(mins) {
    const m = Number(mins || 0);
    if (!m) return '';
    const h = Math.floor(m / 60);
    const rem = m % 60;
    return !h ? `${m} min` : rem ? `${h}h ${rem}m` : `${h}h`;
  }

  let toastTimer = null;
  // The same circular loader on every screen, and only once the wait can be felt.
  let loaderTimer = null;
  function pageLoader(on) {
    clearTimeout(loaderTimer);
    const el = $('#page-loader');
    if (on) loaderTimer = setTimeout(() => { el.hidden = false; }, 300);
    else el.hidden = true;
  }

  function showToast(msg, kind = 'ok', ms = 4200) {
    const el = $('#toast');
    el.textContent = msg;
    el.className = `toast ${kind}`;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add('hidden'), ms);
  }

  const unreachable = 'Spectre isn’t responding. Try again.';
  async function api(path, opts = {}) {
    const method = (opts.method || 'GET').toUpperCase();
    const isGet = method === 'GET';
    const timeoutMs = opts.timeout || (isGet ? 12000 : 90000);
    const maxAttempts = (isGet && opts.retry !== false) ? 2 : 1;
    const headers = { Accept: 'application/json' };
    let body;
    if (opts.body !== undefined) {
      headers['Content-Type'] = 'application/json';
      body = JSON.stringify(opts.body);
    }
    for (let attempt = 1; attempt <= maxAttempts; attempt++) {
      if (opts.signal && opts.signal.aborted) {
        return { ok: false, aborted: true, data: { error: 'Request canceled.' } };
      }
      const ctrl = typeof AbortController === 'function' ? new AbortController() : null;
      const onOuterAbort = ctrl && opts.signal ? () => ctrl.abort() : null;
      if (onOuterAbort) opts.signal.addEventListener('abort', onOuterAbort, { once: true });
      const timer = ctrl ? setTimeout(() => ctrl.abort(), timeoutMs) : null;
      try {
        // The page asked for Home before the scripts arrived. That answer serves once.
        const early = path === '/api/tv/home?tab=home&limit=4&offset=0' && window.spectreHome;
        if (early) {
          window.spectreHome = null;
          ctrl?.signal.addEventListener('abort', () => early.stop?.abort(), { once: true });
        }
        const r = (early && await early.answer) || await fetch(path, { method, headers, body, signal: ctrl ? ctrl.signal : undefined });
        if (attempt < maxAttempts && (r.status === 502 || r.status === 503 || r.status === 504)) {
          if (r.body && r.body.cancel) r.body.cancel().catch(() => {});
          if (timer) clearTimeout(timer);
          await new Promise(res => setTimeout(res, 550));
          continue;
        }
        const data = await r.json().catch(() => ({ ok: false, error: unreachable }));
        if (!r.ok && !data.error) data.error = unreachable;
        return { ok: r.ok && data.ok !== false, status: r.status, data };
      } catch (_) {
        if (opts.signal && opts.signal.aborted) {
          return { ok: false, aborted: true, data: { error: 'Request canceled.' } };
        }
        if (attempt < maxAttempts) {
          await new Promise(res => setTimeout(res, 550));
          continue;
        }
        return { ok: false, data: { error: 'Can’t reach Spectre. Check your connection.' } };
      } finally {
        if (timer) clearTimeout(timer);
        if (onOuterAbort) opts.signal.removeEventListener('abort', onOuterAbort);
      }
    }
  }

  // Only successful reads of stable catalog data are reusable. Download
  // telemetry and user actions always go to the server.
  const cache = new Map();
  const inflight = new Map();
  let cacheGen = 0;
  function cached(path) {
    const entry = cache.get(path);
    if (entry && entry.until > Date.now()) return entry.response;
    if (!entry?.keep || entry.keep < Date.now()) cache.delete(path);
    return null;
  }

  function rememberCatalog(path, response) {
    if (cache.size >= 100) cache.delete(cache.keys().next().value);
    const clock = response.data?.spotlight_clock;
    const ttl = validClock(clock) ? Math.min(120000, clock.next_change_ms - serverNow(clock)) : 120000;
    // A browse tab outlives its freshness: it is painted at once, then refreshed behind the picture.
    const keep = !path.startsWith('/api/tv/home?tab=') ? 0
      : Date.now() + (validClock(clock) ? Math.min(1800000, clock.next_change_ms - serverNow(clock)) : 1800000);
    cache.set(path, { until: Date.now() + ttl, keep, response });
  }

  async function readCatalog(path) {
    const gen = cacheGen;
    const key = gen + ':' + path;
    if (inflight.has(key)) return inflight.get(key);
    const req = api(path).then(response => {
      inflight.delete(key);
      if (response.ok && gen === cacheGen) rememberCatalog(path, response);
      return response;
    }, err => {
      inflight.delete(key);
      throw err;
    });
    inflight.set(key, req);
    return req;
  }

  function invalidateCatalog() {
    ++cacheGen;
    cache.clear();
  }

  const inProgress = item => !item.played && item.resume_ticks > 0;
  // What the main button starts was seen to the end: it offers to see it again.
  const seen = item => !!item.played && !item.next_up;
  const seriesHasProgress = item => Boolean(
    item.has_progress || inProgress(item) || item.next_up || item.played ||
    (item.season_number || 1) > 1 || (item.episode_number || 1) > 1
  );
  const arriving = status => ['downloading', 'processing'].includes(status);
  const playable = item => !!item && (item.available === true || arriving(item.status || item.play?.state));
  const comingSoon = item => !playable(item) && !!(item.is_unreleased || item.in_theaters || item.awaiting_video);
  const nowhere = (item, ep) => ep ? ep.is_aired && !playable(ep) : !playable(item) && !comingSoon(item);
  const downloadLabel = item => percent(item.download_progress) + '% ready';
  const listed = (season, episode) => season === state.selectedSeason && state.seasonData?.itemId === state.currentDetail?.id &&
    state.seasonData?.episodes.find(ep => ep.episode_number === episode) || undefined;
  const longDay = date => new Date(date + 'T12:00:00')
    .toLocaleDateString('en-US', { day: 'numeric', month: isCompactScreen ? 'short' : 'long' });
  // A title that is only waiting for its date says so. "Coming soon" is for those without one.
  function arrival(item) {
    if (item.next_air_date) return 'New episode on ' + longDay(item.next_air_date);
    const dated = /^\d{4}-\d\d-\d\d$/.test(item.release_date || '') && comingSoon(item) && item.is_unreleased;
    return dated ? (item.media_type === 'tv' ? 'Starts ' : 'Available ') + longDay(item.release_date) : '';
  }
  // All that is out was seen: the day of the next episode says more than the label of an old one.
  const returning = item => seen(item) && !!item.next_air_date;
  function shortDate(date) {
    if (!date) return '';
    if (date.length !== 10) return date;
    return new Date(date + 'T12:00:00').toLocaleDateString('en-US', { day: 'numeric', month: 'short', year: 'numeric' });
  }

  // ---------------- Clock ----------------
  const clockFmt = typeof Intl === 'object' && Intl.DateTimeFormat
    ? new Intl.DateTimeFormat('en-US', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }) : null;
  let lastClockMinute = -1;
  function updateClock() {
    if (player.active || document.hidden) return;
    const now = Date.now();
    const minute = Math.floor(now / 60000);
    if (minute === lastClockMinute) return;
    lastClockMinute = minute;
    const d = new Date(now);
    $('#clock').textContent = clockFmt ? clockFmt.format(d) : d.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
  }

  const icons = {
    volume: '<path d="M3 9h4l5-4v14l-5-4H3zM16 9q3 3 0 6M19 6q6 6 0 12"/>',
    silent: '<path d="M3 9h4l5-4v14l-5-4H3zM16 10l5 5m0-5-5 5"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
    home: '<path d="M3 10l9-8 9 8v11h-6v-7H9v7H3z"/>',
    movies: '<rect x="3" y="3" width="18" height="18" rx="3"/><path d="M3 9h18M7 3l3 6m3-6 3 6"/>',
    series: '<rect x="2" y="4" width="20" height="14" rx="3"/><path d="M8 21h8m-6-8V9l4 2z"/>',
    mylist: '<path d="M5 4a1 1 0 0 1 1-1h12a1 1 0 0 1 1 1v17l-7-5-7 5z"/>',
    settings: '<path d="M3 7h4m5 0h9M3 17h9m5 0h4"/><circle cx="9.5" cy="7" r="2.5"/><circle cx="14.5" cy="17" r="2.5"/>',
    check: '<path d="m4 12 5 5L20 6"/>',
    plus: '<path d="M12 4v16M4 12h16"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-9v.3"/>',
    play: '<path fill="currentColor" d="m6 4 13 8-13 8z"/>',
    pause: '<path stroke-width="4" d="M8 5v14m8-14v14"/>',
    trailer: '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="M7 4v16M17 4v16M2 9h5m10 0h5M2 15h5m10 0h5m-12-6 4 3-4 3z"/>',
    star: '<path fill="currentColor" stroke="none" d="M12 2.6l2.9 6 6.5.9-4.7 4.6 1.1 6.5-5.8-3.1-5.8 3.1 1.1-6.5L2.6 9.5l6.5-.9z"/>',
    restart: '<path d="M4.4 7a9.2 9.2 0 1 1-1.2 8M4 2v5h5"/>',
    list: '<path d="M8 6h13M8 12h13M8 18h13M3 6h.1M3 12h.1M3 18h.1"/>',
    next: '<path d="m9 5 7 7-7 7"/>',
    episodes: '<rect x="3" y="8" width="18" height="13" rx="2"/><path d="M6 4h12m-8 8 5 2.5-5 2.5z"/>',
    like: '<path d="M6 10H3v10h3zm0 0c5-4 4-8 6-8 3 0 2 5 1 7h6q3 0 2 4l-2 6q-.5 2-3 2L6 20"/>',
    love: '<path d="M12 21 4 13C-3 5 7 0 12 6 17 0 27 5 20 13z"/>',
    close: '<path d="M5 5l14 14M5 19 19 5"/>',
    back: '<path d="M4 12h16M4 12l7-7M4 12l7 7"/>',
  };
  function icon(name) {
    return `<svg class="icon i-${name}" viewBox="0 0 24 24" stroke="currentColor" fill="none" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icons[name === 'dislike' ? 'like' : name]}</svg>`;
  }

  function button(cls, html, action, id) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = cls + ' focusable';
    if (id) b.id = id;
    b.innerHTML = html;
    b.addEventListener('click', () => action(b));
    return b;
  }

  async function runBusy(el, fn) {
    if (!el || el.hasAttribute('aria-busy')) return;
    el.setAttribute('aria-busy', 'true');
    try {
      return await fn();
    } finally {
      el.removeAttribute('aria-busy');
    }
  }

  const pad = n => String(n).padStart(2, '0');
  const percent = n => Math.min(100, Math.max(0, Math.round(Number(n) || 0)));
  const mediaKey = item => item.media_type + ':' + (item.id || item.tmdb_id);
  const isBrowse = () => browseTabs.includes(state.tab);
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
  const navCurrent = () => $('.nav-btn.active');

  // The browse grid is deterministic. Variable-height panels use one snapshot
  // of unscaled offsets per render, independent of their current scroll position.
  const layers = ['exit', 'trailer', 'extras', 'episodes', 'detail'].map(id => $('#' + id + '-overlay'));
  const app = $('#app');
  const navTabs = $$('.nav-btn');
  function activeScope() {
    return layers.find(layer => !layer.classList.contains('hidden')) || app;
  }

  let isCompactScreen = (window.innerWidth || 1920) <= 800;
  function kbHidden() {
    return !television || isCompactScreen;
  }

  function closeMorePanel(refocusBtn = false) {
    const more = $('#detail-more-panel');
    if (!more || more.hidden) return false;
    more.hidden = true;
    const moreBtn = $('#detail-more-btn');
    if (moreBtn) moreBtn.setAttribute('aria-expanded', 'false');
    invalidatePanels();
    if (refocusBtn && moreBtn && visible(moreBtn)) setFocus(moreBtn, false);
    return true;
  }

  function preferredEpisode(list = $('#episodes-list')) {
    if (!list) return null;
    return $('.episode-row.current-episode', list) || $('.episode-row', list);
  }

  function scrollEpisodeIntoView(list, row) {
    if (!list) return;
    stopScroll(list);
    if (row && list.firstElementChild) {
      list.scrollTop = Math.max(0, row.offsetTop - list.firstElementChild.offsetTop - (television ? 4 : 0));
    } else {
      list.scrollTop = 0;
    }
  }

  function searchDefaultFocus() {
    return (!kbHidden() && $('.kb-key')) || $('#search-input');
  }

  function visible(el) {
    if (!el || !el.isConnected || el.disabled || el.closest('.hidden, [hidden]')) return false;
    if (el.classList && el.classList.contains('kb-key') && kbHidden()) return false;
    if (state.tab === 'search' && el.closest(television ? '#search-autocomplete' : '#search-suggest-bar')) return false;
    return true;
  }

  let boxes = new WeakMap(), grids = new WeakMap();
  function invalidatePanels() {
    boxes = new WeakMap();
    grids = new WeakMap();
  }

  function layoutBox(el) {
    if (!boxes.has(el)) {
      const parent = el.offsetParent && layoutBox(el.offsetParent);
      const left = el.offsetLeft + (parent ? parent.left : 0);
      const top = el.offsetTop + (parent ? parent.top : 0);
      const width = el.offsetWidth, height = el.offsetHeight;
      boxes.set(el, {
        top, left, width, height, center: left + width / 2,
        scrollWidth: el.scrollWidth || width,
        scrollHeight: el.scrollHeight || height,
      });
    }
    return boxes.get(el);
  }

  // Between two parts of a page the television gets the time to draw, and to hear the next key.
  const breath = () => new Promise(resolve => setTimeout(resolve, 40));

  // Keep unfinished lists alive across playback, but mount no artwork behind the decoder.
  let playbackDone, resumePage;
  const motions = new WeakMap();
  // A list hidden in the middle of its movement never says that it has arrived.
  function moving(el) {
    const motion = motions.get(el);
    if (motion?.until < performance.now()) stopScroll(el);
    return motions.get(el);
  }
  function stopScroll(el, retarget = false) {
    const motion = motions.get(el);
    if (!motion) return;
    motions.delete(el);
    if (motion.done) {
      el.removeEventListener('scrollend', motion.done);
      // A reversal can happen before the first scroll event, with the old destination still pending.
      if (!retarget) el.scrollTo({left: el.scrollLeft, top: el.scrollTop, behavior: 'instant'});
    } else cancelAnimationFrame(motion.frame);
  }

  function scrollToPoint(el, pos) {
    const horizontal = pos.left !== undefined;
    const prop = horizontal ? 'scrollLeft' : 'scrollTop';
    const b = layoutBox(el);
    const size = horizontal ? b.width : b.height;
    const limit = (horizontal ? b.scrollWidth : b.scrollHeight) - size;
    const target = Math.max(0, Math.min(limit, horizontal ? pos.left : pos.top));
    const previous = moving(el);
    if (previous?.target === target) return;
    const start = el[prop];
    const distance = target - start;
    if (!distance) return stopScroll(el);
    stopScroll(el);
    if (reducedMotion.matches || Math.abs(distance) < 2 || Math.abs(distance) > size * 1.5) {
      el[prop] = target;
      return;
    }
    const motion = { target };
    // Restarting native easing on each repeat strands the focus several rows off screen.
    // Let the compositor handle an isolated press, then follow repeats on the shorter curve.
    if (television && 'onscrollend' in window && !previous) {
      // The television moves the list by itself, whatever the page is busy with.
      motion.until = performance.now() + 900;
      motions.set(el, motion);
      motion.done = () => {
        if (motions.get(el) === motion && Math.abs(el[prop] - target) < 2) stopScroll(el, true);
      };
      el.addEventListener('scrollend', motion.done);
      el.scrollTo({[horizontal ? 'left' : 'top']: target, behavior: 'smooth'});
      return;
    }
    const time = performance.now();
    const duration = television && previous ? 110 : 150;
    const tick = now => {
      const t = Math.min(1, Math.max(0, (now - time) / duration));
      el[prop] = target - distance * (1 - t) ** 3;
      if (t < 1) motion.frame = requestAnimationFrame(tick);
      else motions.delete(el);
    };
    motion.frame = requestAnimationFrame(tick);
    motions.set(el, motion);
  }

  function reveal(el, area, margin, horizontal = false) {
    const frame = layoutBox(area);
    const item = layoutBox(el);
    if (television && (area.id === 'search-results' || area.id === 'episodes-list')) {
      // Keep the next row within reach while the current movement finishes.
      margin = Math.max(0, Math.min(item.height + margin, (frame.height - item.height) / 2));
    }
    const start = horizontal ? item.left - frame.left : item.top - frame.top;
    const min = start + (horizontal ? item.width - frame.width : item.height - frame.height) + margin;
    const max = start - margin;
    // During a held D-pad input, keep aiming at the pending destination.
    // Sampling an intermediate frame would strand the section halfway up.
    const current = moving(area)?.target ?? (horizontal ? area.scrollLeft : area.scrollTop);
    const target = Math.min(max, Math.max(min, current));
    scrollToPoint(area, horizontal ? { left: target } : { top: target });
  }

  function alignFocus(el) {
    if (!television) {
      el.scrollIntoView?.({block: 'nearest', inline: 'nearest', behavior: reducedMotion.matches ? 'auto' : 'smooth'});
      return;
    }
    if (el.shelf && el.shelf.catalog) return;
    if (el.closest('#hero')) return;
    if (languageMenu && languageMenu.list.contains(el)) {
      reveal(languageMenu.list, $('#stage'), 56);
      return reveal(el, languageMenu.list, 8);
    }
    if (el.closest('#search-suggest-bar')) {
      reveal(el, $('#search-suggest-bar'), 10, true);
    } else if (el.closest('#episodes-list')) {
      reveal(el, $('#episodes-list'), 24);
    } else if (el.closest('#extras-list')) {
      reveal(el, $('#extras-list'), 16);
    } else if (el.closest('#season-tabs')) {
      reveal(el, $('#season-tabs'), 16);
    } else if (el.closest('#detail-scroll')) {
      const scroll = $('#detail-scroll');
      const section = el.closest('.detail-section');
      if (!section) {
        if (el.id === 'detail-back') scrollToPoint(scroll, { top: 0 });
        else reveal(el, scroll, layoutBox(scroll).height * .08);
      } else reveal(el, scroll, layoutBox(scroll).height * .075);
    } else {
      const area = el.closest('#search-results, .search-left, #stage');
      if (area) reveal(el, area, area.id === 'stage' ? 56 : 22);
    }
  }

  function setFocus(el, scroll = true) {
    const scope = activeScope();
    if (!visible(el) || !scope.contains(el)) return;
    if (el.dataset?.place === 'poster' && el.closest('#search-results')) fillPlace(el);
    const prev = state.focusedEl;
    if (el === prev && el === document.activeElement && !scroll) return;
    if (el !== prev && !(el.shelf && el.shelf.catalog)) cancelPreview();
    if (languageMenu && !languageMenu.list.contains(el) && languageMenu.toggle !== el) closeLanguages();
    state.focusedEl = el;
    holdFocused(el);
    // Move native focus before any styling or shelf mutations. Otherwise
    // focus() forces a second style/layout pass for every remote repeat.
    if (!el.matches('input')) {
      if (document.activeElement !== el) el.focus({ preventScroll: true });
    } else if (document.activeElement !== el) {
      if (!television && el.id === 'search-input') el.focus({preventScroll: true});
      else if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
    }
    if (prev && prev !== el) {
      prev.classList.remove('focused');
      if (prev.shelf && prev.shelf !== el.shelf) prev.shelf.section.classList.remove('current');
      const prevCard = prev.closest && prev.closest('.settings-card');
      const nextCard = el.closest && el.closest('.settings-card');
      if (prevCard && prevCard !== nextCard) prevCard.classList.remove('has-focus');
    }
    el.classList.add('focused');
    const settingsCard = el.closest && el.closest('.settings-card');
    if (settingsCard) settingsCard.classList.add('has-focus');
    if (el !== prev) {
      if (el.episode) state.lastEpisode = el;
      if (scope.id === 'detail-overlay' && (!el.closest || !el.closest('#detail-more-panel, #detail-more-btn'))) {
        closeMorePanel();
      }
      if (scroll && scope.id === 'episodes-overlay' && el.dataset && el.dataset.season && el.closest && el.closest('#season-tabs')) {
        const sn = Number(el.dataset.season);
        clearTimeout(state.seasonSwitchTimer);
        if (state.currentDetail && sn && sn !== state.selectedSeason) {
          state.seasonSwitchTimer = setTimeout(() => {
            if (activeScope().id === 'episodes-overlay' && state.currentDetail && state.focusedEl === el) {
              selectSeason(state.currentDetail, sn);
            }
          }, 130);
        }
      }
    } else if (el.episode) updateEpisodeState(el);
    if (state.tab === 'search' && scope === app) {
      if (el !== prev) {
        state.enterSearchFrom = null;
        if (television && prev && el.closest('#tv-keyboard')) pauseSearchPaint();
      }
      const head = $('#search-results-head');
      if (head) {
        if (el.closest && el.closest('#search-results') && el.media) {
          const yr = el.media.year ? ` (${el.media.year})` : '';
          head.textContent = `${state.searchBaseTitle} · ${el.media.title}${yr}`;
          maybeExtendSearch(el.column);
        } else if (prev && prev.closest && prev.closest('#search-results')) {
          head.textContent = state.searchBaseTitle;
        }
      }
    }
    if (el.shelf) {
      alignShelf(el, scroll);
      if (el.shelf.catalog) {
        if (el !== prev) previewSelection(el);
      }
    }
    if (el !== prev && el.media && el.classList.contains('card') && !el.shelf?.catalog) warmDetail(el);
    if (!television && spotlight && el.dataset.nav === 'home' && scope === app) restorePremiere();
    if (!el.dataset.nav && scope === app) state.lastContent = el;
    if (scroll && (!el.dataset.nav || !television)) alignFocus(el);
  }

  function firstContent() {
    if (spotlight && state.heroItem === spotlight.item) return $('#hero-actions .focusable');
    if (visible(state.lastContent)) return state.lastContent;
    if (isBrowse()) return $('#rows-container .focusable') || $('#hero-actions .focusable');
    if (state.tab === 'search') return searchDefaultFocus();
    if (state.tab === 'settings') return $('.settings-card .focusable');
    return $$('#view-mylist .focusable').find(visible);
  }

  function gridLines(root) {
    if (!grids.has(root)) {
      const rows = [];
      let y;
      for (const el of $$('.focusable', root)) {
        if (!visible(el)) continue;
        const top = layoutBox(el).top;
        if (y !== top) rows.push([]);
        rows[rows.length - 1].push(el);
        y = top;
      }
      grids.set(root, rows);
    }
    return grids.get(root);
  }

  function moveInLines(lines, el, dir, allowNav = false) {
    lines = lines.filter(row => row.length);
    const i = lines.findIndex(row => row.includes(el));
    if (i < 0) return null;
    const j = lines[i].indexOf(el);
    const loop = el.closest('#detail-actions') && lines[i].length > 2 ? lines[i] : null;
    if (dir === 'left') return lines[i][j - 1] || loop?.[loop.length - 1];
    if (dir === 'right') return lines[i][j + 1] || loop?.[0];
    const next = lines[i + (dir === 'up' ? -1 : 1)];
    if (!next) return allowNav && dir === 'up' ? navCurrent() : null;
    if (next.length === 1) return next[0];
    if (next[0].closest('.detail-actions, .hero-actions') || lines[i].length === 1) return next[0];
    const center = node => node.shelf ? (node.column - node.shelf.first + .5) * node.shelf.stride + node.shelf.edge : layoutBox(node).center;
    const x = center(el);
    return next.reduce((a, b) => Math.abs(center(a) - x) <= Math.abs(center(b) - x) ? a : b);
  }

  function nearestCard(dest, el) {
    const row = el.shelf;
    const slot = Math.round((el.column - row.first + .5) * row.stride / dest.stride - .5);
    return dest.track.children[Math.min(dest.data.items.length - 1, dest.first + Math.max(0, Math.min(slot, dest.columns - 1)))];
  }

  function browseTarget(el, dir, restoreOnUp = true) {
    if (el.shelf) {
      const row = el.shelf;
      if (dir === 'right') {
        if (el.nextElementSibling) {
          maybeExtendShelf(row, el.column + 1);
          return el.nextElementSibling;
        }
        if (row.data.has_more || row.loadingMore) {
          maybeExtendShelf(row, el.column);
          return el;
        }
        return row.data.items.length > 1 ? row.track.firstElementChild : null;
      }
      if (dir === 'left') return el.previousElementSibling || (row.data.items.length > 1 && !row.data.has_more ? row.track.lastElementChild : null);
      const dest = row.catalog.shelves[row.index + (dir === 'up' ? -1 : 1)];
      if (!dest) {
        if (dir === 'up') {
          if (spotlight && (!television || restoreOnUp)) restorePremiere();
          else if (!spotlight || yielding) renderHero(el.media);
          return $('#hero-actions .focusable') || navCurrent();
        }
        return null;
      }
      populate(dest);
      return nearestCard(dest, el);
    }
    if (dir === 'up') return navCurrent();
    if (dir === 'down') return state.heroCard || $('#rows-container .focusable');
    return dir === 'left' ? el.previousElementSibling : el.nextElementSibling;
  }

  function episodesTarget(el, dir) {
    const seasonItems = [...$$('#season-tabs .season-btn')].filter(visible);
    const epRows = [...$$('#episodes-list .episode-row')].filter(visible);
    const activeSeasonBtn = $('.season-btn.active', $('#season-tabs')) || seasonItems[0];
    const preferredEp = preferredEpisode() || epRows[0];
    const horizontalSeasons = isCompactScreen || document.documentElement?.classList.contains('is-mobile');
    if (el.id === 'episodes-back') {
      if (dir === 'down') return activeSeasonBtn || preferredEp || null;
      if (dir === 'right') return preferredEp || activeSeasonBtn || null;
      return null;
    }
    if (el.closest && el.closest('#season-tabs')) {
      const idx = seasonItems.indexOf(el);
      if (horizontalSeasons) {
        if (dir === 'left') return idx > 0 ? seasonItems[idx - 1] : null;
        if (dir === 'right') return seasonItems[idx + 1] || null;
        if (dir === 'up') return $('#episodes-back');
        if (dir === 'down') return preferredEp || null;
        return null;
      }
      if (dir === 'up') return idx > 0 ? seasonItems[idx - 1] : $('#episodes-back');
      if (dir === 'down') return seasonItems[idx + 1] || null;
      if (dir === 'right') {
        const season = Number(el.dataset.season);
        if (season && season !== state.selectedSeason) selectSeason(state.currentDetail, season, {focusEp: true});
        else if (!preferredEp) state.pendingEpisodeFocus = true;
        else return visible(state.lastEpisode) ? state.lastEpisode : preferredEp;
      }
      return null;
    }
    if (el.closest && el.closest('#episodes-list')) {
      const idx = epRows.indexOf(el);
      if (dir === 'left') return horizontalSeasons ? null : (activeSeasonBtn || $('#episodes-back'));
      if (dir === 'up') return idx > 0 ? epRows[idx - 1] : (horizontalSeasons ? activeSeasonBtn || $('#episodes-back') : $('#episodes-back'));
      if (dir === 'down') return epRows[idx + 1] || null;
      return null;
    }
    return preferredEp || activeSeasonBtn || $('#episodes-back');
  }

  function detailTarget(scope, el, dir) {
    const more = $('#detail-more-panel'), moreBtn = $('#detail-more-btn');
    const options = visible(more) ? $$('.focusable', more).filter(visible) : [];
    if (options.includes(el)) {
      if (dir === 'up') return options[options.indexOf(el) - 1] || moreBtn;
      if (dir === 'down') return options[options.indexOf(el) + 1] || null;
      return dir === 'left' ? moreBtn : null;
    }
    if (el === moreBtn && options.length && (dir === 'right' || dir === 'down')) return options[0];
    const bothLower = visible($('#detail-similar-section')) && visible($('#detail-cast-section')) &&
      $('#detail-lower-grid')?.classList.contains('has-both') && (window.innerWidth || 1920) > 1080;
    if (!grids.has(scope)) {
      const lines = [[$('#detail-back')], ...gridLines($('#detail-actions')), ...gridLines($('#detail-choices'))];
      if (bothLower) {
        const simRows = gridLines($('#detail-similar'));
        const castRows = gridLines($('#detail-cast'));
        const count = Math.max(simRows.length, castRows.length);
        for (let i = 0; i < count; i++) {
          const row = [...(simRows[i] || []), ...(castRows[i] || [])];
          if (row.length) lines.push(row);
        }
      } else {
        if (visible($('#detail-similar-section'))) lines.push(...gridLines($('#detail-similar')));
        if (visible($('#detail-cast-section'))) lines.push(...gridLines($('#detail-cast')));
      }
      grids.set(scope, lines);
    }
    const own = bothLower && el.closest?.('#detail-similar, #detail-cast');
    if (own) {
      // Two panels side by side: stay in one while moving up and down, cross over at the same height.
      const inside = moveInLines(gridLines(own), el, dir);
      if (inside || dir === 'down') return inside;
      if (dir !== 'up') {
        const other = own.id === 'detail-cast' ? (dir === 'left' && '#detail-similar') : (dir === 'right' && '#detail-cast');
        const mid = node => layoutBox(node).top + layoutBox(node).height / 2;
        const ends = other ? gridLines($(other)).map(row => row[dir === 'left' ? row.length - 1 : 0]) : [];
        return ends.length ? ends.reduce((a, b) => Math.abs(mid(a) - mid(el)) <= Math.abs(mid(b) - mid(el)) ? a : b) : null;
      }
    }
    return moveInLines(grids.get(scope), el, dir);
  }

  function settingsTarget(el, dir) {
    if (languageMenu && languageMenu.list.contains(el)) {
      if (dir === 'up' && el.previousElementSibling) return el.previousElementSibling;
      if (dir === 'down') return el.nextElementSibling;
      const {toggle} = languageMenu;
      closeLanguages();
      return toggle;
    }
    const cards = $$('.settings-card');
    const columns = cards.length > 1 && layoutBox(cards[0]).top === layoutBox(cards[1]).top ? 2 : 1;
    const cardIdx = cards.findIndex(c => c.contains(el));
    if (cardIdx >= 0 && columns === 2 && (dir === 'left' || dir === 'right')) {
      const inLine = moveInLines(gridLines(cards[cardIdx]), el, dir);
      if (inLine) return inLine;
      const targetCol = (cardIdx % 2) + (dir === 'left' ? -1 : 1);
      if (targetCol === 0 || targetCol === 1) {
        const candidates = cards.filter((_, idx) => idx % 2 === targetCol).flatMap(c => $$('.focusable', c).filter(visible));
        if (candidates.length) {
          const y = layoutBox(el).top;
          return candidates.reduce((a, b) => Math.abs(layoutBox(a).top - y) <= Math.abs(layoutBox(b).top - y) ? a : b);
        }
      }
      return null;
    }
    if (cardIdx >= 0) {
      const col = cardIdx % columns;
      const colLines = cards.filter((_, idx) => idx % columns === col).flatMap(c => gridLines(c));
      return moveInLines(colLines, el, dir, true);
    }
    return firstContent();
  }

  function nextTarget(el, dir, restoreOnUp = true) {
    const scope = activeScope();
    if (!visible(el) || !scope.contains(el)) return scope === app ? navCurrent() : $$('.focusable', scope).find(visible);
    if (scope === app && el.dataset.nav) {
      if (dir === 'down') {
        if (state.tab !== el.dataset.nav) return switchTab(el.dataset.nav);
        if (isBrowse() && state.heroCard) {
          if (!spotlight) renderHero(state.heroCard.media);
          else if (!television) restorePremiere();
          return $('#hero-actions .focusable');
        }
        return firstContent();
      }
      if (dir === 'up') return null;
      return navTabs[navTabs.indexOf(el) + (dir === 'left' ? -1 : 1)];
    }
    if (scope === app && isBrowse()) return browseTarget(el, dir, restoreOnUp);
    if (scope.id === 'exit-overlay') return moveInLines([$$('.focusable', scope).filter(visible)], el, dir);
    if (scope.id === 'trailer-overlay') {
      return $(dir === 'up' || !scope.classList.contains('playing') ? '#trailer-close' : '#trailer-toggle');
    }
    if (scope.id === 'extras-overlay') {
      if (dir === 'left') return closeExtras();
      const rows = [$('#extras-close'), ...Array.from($('#extras-list').children).filter(row => row.classList.contains('focusable'))];
      const at = rows.indexOf(el);
      return dir === 'up' ? rows[at - 1] || null : dir === 'down' ? rows[at + 1] || null : null;
    }
    if (scope.id === 'episodes-overlay') return episodesTarget(el, dir);
    if (scope.id === 'detail-overlay') return detailTarget(scope, el, dir);
    if (state.tab === 'search') {
      const bar = $('#search-suggest-bar');
      const barItems = television && visible(bar) ? $$('.focusable', bar).filter(visible) : [];
      const origin = () => visible(state.searchOrigin) ? state.searchOrigin : searchDefaultFocus();
      if (television && el.closest('#search-suggest-bar')) {
        const idx = barItems.indexOf(el);
        if (dir === 'left') return barItems[idx - 1] || origin();
        if (dir === 'right') return barItems[idx + 1] || null;
        if (dir === 'up') return navCurrent();
        if (dir === 'down') return $('#search-results .card');
        return null;
      }
      if (el.closest('#search-results')) {
        const target = moveInLines(gridLines($('#search-results')), el, dir, !barItems.length);
        if (target) return target;
        if (dir === 'up' && barItems.length) return barItems[0];
        return dir === 'left' ? origin() : null;
      }
      const target = moveInLines(gridLines($('.search-left')), el, dir, true);
      if (!target && dir === 'right') {
        state.searchOrigin = el;
        // Right after a letter belongs to the new results, even if the old posters are still visible.
        if (television && el.closest('#tv-keyboard') && (state.searchTimer || $('#search-results').hasAttribute('aria-busy'))) {
          state.enterSearchFrom = el;
          resumeSearchPaint();
          if (state.searchTimer) runSearch($('#search-input').value);
          return null;
        }
        return $('#search-results .card') || barItems[0] || null;
      }
      return target;
    }
    if (state.tab === 'settings') return settingsTarget(el, dir);
    if (el.closest('#mylist-status')) return dir === 'up' ? navCurrent() : null;
    const lines = [
      ...$$('#resume-rows .row-track').map(track => Array.from(track.children)),
      ...$$('#mylist-rows .row-track').map(track => Array.from(track.children)),
    ];
    const next = moveInLines(lines, el, dir, true);
    if (!next && (dir === 'left' || dir === 'right') && el.shelf && el.shelf.data.items.length > 1) {
      return dir === 'right' ? el.shelf.track.firstElementChild : el.shelf.track.lastElementChild;
    }
    return next;
  }

  function handleBack() {
    if (state.tab === 'settings' && closeLanguages(true)) return;
    switch (activeScope().id) {
      case 'exit-overlay':
        $('#exit-overlay').classList.add('hidden');
        setFocus(navCurrent(), false);
        resumeAfterOverlay();
        return;
      case 'trailer-overlay': return closeTrailer();
      case 'extras-overlay': return closeExtras();
      case 'episodes-overlay': return closeEpisodesOverlay();
      case 'detail-overlay':
        if (closeMorePanel(true)) return;
        return closeDetail();
    }
    if (document.activeElement && document.activeElement.matches && document.activeElement.matches('input')) {
      document.activeElement.blur();
      return;
    }
    if (state.tab !== 'home') return switchTab('home');
    if (!state.focusedEl || !state.focusedEl.dataset.nav) return setFocus(navCurrent());
    if (state.tab !== 'home') return switchTab('home');
    if (window.webOSSystem || android) {
      pauseSpotlight(.07);
      $('#exit-overlay').classList.remove('hidden');
      setFocus($('#exit-cancel'));
    } else setFocus(firstContent());
  }

  // Mirror the open layers with same-URL entries. A player handoff, or replacing
  // a confirmation with playback, can close and reopen a layer in one turn.
  function bindHistory() {
    const history = window.history;
    if (television || !history?.pushState) return;
    let depth = 0, unwinding = false, suspended = false;
    const detail = $('#detail-overlay'), more = $('#detail-more-panel');
    const level = () => (state.tab === 'home' ? 0 : 1) + Number(player.active) +
      layers.filter(layer => !layer.classList.contains('hidden')).length +
      (detail.classList.contains('hidden') ? 0 : state.detailStack.length + Number(!more.hidden));
    function sync() {
      if (unwinding || suspended) return;
      const target = level();
      if (target < depth) {
        unwinding = true;
        history.go(target - depth);
      } else {
        while (depth < target) history.pushState({spectreDepth: ++depth}, '');
      }
    }
    history.replaceState({spectreDepth: 0}, '');
    const observer = new MutationObserver(sync);
    for (const layer of layers) observer.observe(layer, {attributeFilter: ['class']});
    for (const panel of [more, $('#player')]) observer.observe(panel, {attributeFilter: ['hidden']});
    observer.observe(app, {attributeFilter: ['data-view']});
    window.addEventListener('popstate', event => {
      const target = event.state?.spectreDepth ?? 0;
      const steps = unwinding ? 0 : depth - target;
      depth = target;
      unwinding = false;
      for (let i = 0; i < steps && level() > target; i++) {
        if (player.active && $('#player').classList.contains('drawer-open')) player.onKey({keyCode: 27, key: 'Escape', preventDefault() {}});
        else if (player.active) player.close();
        else if (activeScope() !== app) handleBack();
        else switchTab('home');
      }
      sync();
    });
    window.addEventListener('pagehide', () => { suspended = true; }, true);
    window.addEventListener('pageshow', () => { suspended = false; sync(); });
    sync();
  }

  function handlePlayShortcut(e, scope, focused) {
    if (scope.id === 'episodes-overlay' && focused && focused.episode && playable(focused.episode) && state.currentDetail) {
      e.preventDefault();
      if (!e.repeat) {
        watch(state.currentDetail, focused, {
          season: state.selectedSeason, episode: focused.episode.episode_number,
          name: focused.episode.name, local: focused.episode.available,
        });
      }
      return true;
    }
    if (scope === app || scope.id === 'detail-overlay') {
      const targetItem = (focused && focused.media)
        || (scope.id === 'detail-overlay' && state.currentDetail)
        || (scope === app && isBrowse() && state.heroItem);
      if (playable(targetItem)) {
        e.preventDefault();
        if (!e.repeat) watch(targetItem, focused || $('#detail-play') || $('#hero-actions .play-action'));
        return true;
      }
    }
    return false;
  }

  function bindGlobalKeys() {
    let pointerFrame = 0, pointerTarget;
    let dwellTimer, dwellTarget, lastX, lastY;
    function cancelDwell() {
      clearTimeout(dwellTimer);
      dwellTarget = null;
    }
    function remoteHover(e) {
      const el = e.target.closest('.focusable');
      // Leaving the candidate cancels its dwell even on a sub-threshold move.
      if (dwellTarget && el !== dwellTarget) cancelDwell();
      if (trailer) moveTrailer(e);
      if (lastX != null && Math.hypot(e.clientX - lastX, e.clientY - lastY) < 8) return;
      lastX = e.clientX;
      lastY = e.clientY;
      app.classList.add('pointer');
      if (!el || el === state.focusedEl || el === document.activeElement) return;
      clearTimeout(dwellTimer);     // The pointer has to slow down on a card, crossing it is not choosing it.
      const heroAction = el.closest('#hero-actions');
      if (el.shelf?.catalog || el.dataset.nav === 'home' || heroAction) {
        dwellTarget = el;
        dwellTimer = setTimeout(() => {
          dwellTarget = null;
          if (player.active || displayInactive() || !el.isConnected || activeScope() !== app) return;
          setFocus(el, false);
          // A cancelled card preview can leave the current premiere paused.
          if (heroAction && yielding && featured(state.heroItem)) renderHero(state.heroItem);
        }, 150);
      } else {
        // Keep hover between the search field and keyboard keys immediate.
        setFocus(el, false);
      }
    }
    if (television) {
      document.addEventListener('mouseout', e => {
        if (dwellTarget && !dwellTarget.contains(e.relatedTarget)) cancelDwell();
      });
      for (const type of ['pointerdown', 'mousedown', 'click', 'keydown', 'wheel']) {
        document.addEventListener(type, cancelDwell, true);
      }
      window.addEventListener('blur', cancelDwell);
      document.addEventListener('cursorStateChange', /** @param {CustomEvent} e */ e => {
        if (e.detail?.visibility === false) app.classList.remove('pointer');
      });
    }
    document.addEventListener('keydown', e => {
      const k = e.key, kc = e.keyCode;
      if (!launchRevealed) {
        // webOS reports cursor in/out as keys, sometimes alongside a pointer move.
        if (kc === 1536 || kc === 1537 || k === 'Unidentified') return;
        const intentional = kc === 13 || kc === 32 || kc === 27 || kc === 8 || kc === 461
          || (kc >= 37 && kc <= 40)
          || ['Enter', ' ', 'Escape', 'Backspace', 'Back', 'BrowserBack', 'ArrowLeft', 'ArrowUp', 'ArrowRight', 'ArrowDown'].includes(k);
        if (intentional) {
          e.preventDefault();
          if (!e.repeat) skipLaunch();
        }
        return;
      }
      if (player.active) return player.onKey(e);
      const scope = activeScope();
      if (scope.id === 'trailer-overlay') {
        wakeTrailer();
        if (onTrailerKey(e)) return;
      }
      const input = !!(document.activeElement && document.activeElement.matches && document.activeElement.matches('input:not([type="checkbox"])'));
      if (!television && !e.isComposing && !e.altKey &&
          (((e.metaKey || e.ctrlKey) && k?.toLowerCase() === 'f') || (!input && k === '/' && !e.metaKey && !e.ctrlKey))) {
        e.preventDefault();
        if (e.repeat) return;
        if (scope !== app) {
          state.detailStack = [];
          for (let i = 0; i <= layers.length && activeScope() !== app; i++) handleBack();
        }
        if (state.tab !== 'search') switchTab('search');
        const field = $('#search-input');
        setFocus(field, false);
        field.focus({preventScroll: true});
        return;
      }
      const enter = k === 'Enter' || kc === 13;
      const dir = ({ ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down' })[k]
        || ({ 37: 'left', 38: 'up', 39: 'right', 40: 'down' })[kc];
      if ((kc === 415 || kc === 179) && !input && handlePlayShortcut(e, scope, state.focusedEl)) return;
      // LG remote CH+ (427) / CH- (428) jumps cleanly between shelves on browse views.
      if ((kc === 427 || kc === 428) && scope.id === 'app' && isBrowse()) {
        e.preventDefault();
        const origin = (state.focusedEl && state.focusedEl.shelf ? state.focusedEl : state.heroCard) || $('#rows-container .focusable');
        const dest = origin && nextTarget(origin, kc === 427 ? 'up' : 'down', false);
        if (dest) setFocus(dest);
        return;
      }
      // On desktop keyboard inside Search, Backspace removes a character when query is non-empty.
      if (k === 'Backspace' && !input && state.tab === 'search' && scope.id === 'app' && $('#search-input').value) {
        e.preventDefault();
        const now = Date.now();
        if (!e.repeat || now - state.lastRepeatKey >= 90) {
          state.lastRepeatKey = now;
          $('#kb-backspace').click();
        }
        return;
      }
      if (kc === 461 || k === 'Escape' || (k === 'Backspace' && !input)) {
        e.preventDefault();
        if (!e.repeat) handleBack();
        return;
      }
      if (input && !enter && dir !== 'up' && dir !== 'down') return;
      const el = state.focusedEl;
      if (dir || k === 'Tab') {
        e.preventDefault();
        cancelAnimationFrame(pointerFrame);
        pointerFrame = 0;
        app.classList.remove('pointer');
        const order = k === 'Tab' && $$('.focusable', scope).filter(visible);
        const target = order ? order[(order.indexOf(el) + (e.shiftKey ? order.length - 1 : 1)) % order.length] : nextTarget(el, dir);
        if (target) setFocus(target);
      } else if (enter || k === ' ') {
        e.preventDefault();
        if (!visible(el) || !scope.contains(el)) return;
        if (e.repeat) {
          // Allow holding OK on the on-screen delete key (~11 chars/s).
          if (el.id === 'kb-backspace') {
            const now = Date.now();
            if (now - state.lastRepeatKey >= 90) {
              state.lastRepeatKey = now;
              el.click();
            }
          }
          return;
        }
        if (input) {
          if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
          if (el.id === 'search-input') runSearch(el.value, true);
          else if (el.id === 'cfg-torrent' && !torrent) $('#btn-torrent').click();
        } else if (el.matches('input')) el.focus({ preventScroll: true });
        else el.click();
      } else if (!input && state.tab === 'search' && scope.id === 'app'
          && k && k.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
        const field = $('#search-input');
        setFocus(field);
        field.focus({ preventScroll: true });
      }
    });
    document.addEventListener('mousemove', e => {
      if (!launchRevealed || player.active) return;
      if (television) return remoteHover(e);
      if (!e.movementX && !e.movementY && app.classList.contains('pointer')) return;
      if (trailer) moveTrailer(e);
      pointerTarget = e.target;
      if (pointerFrame) return;
      pointerFrame = requestAnimationFrame(() => {
        pointerFrame = 0;
        if (player.active) return;
        app.classList.add('pointer');
        const el = pointerTarget.closest('.focusable');
        pointerTarget = null;
        // Desktop hover only changes the visible artwork. Native focus, text editing,
        // season selection and speculative requests belong to explicit actions.
        if (el === state.hoverCard) return;
        clearTimeout(state.hoverTimer);
        state.hoverCard = el;
        if (!el?.shelf?.catalog || coarse.matches || activeScope() !== app ||
            document.activeElement?.matches(spotlight ? 'input' : 'input, #hero-actions *')) {
          if (spotlight && activeScope() === app && !coarse.matches) {
            renderHero(state.focusedEl?.shelf?.catalog ? state.focusedEl.media : spotlight.item);
          }
          return;
        }
        cancelPreview();
        if (spotlight && !featured(el.media)) { yielding = true; pauseSpotlight(); }
        state.hoverTimer = setTimeout(() => {
          if (el.isConnected && !player.active && activeScope() === app &&
              $('#view-browse').scrollTop < $('#hero').offsetHeight) renderHero(el.media);
        }, 125);
      });
    });
    document.addEventListener('click', e => {
      if (launchRevealed) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      skipLaunch();
    }, true);
    if (television) document.addEventListener('wheel', e => {
      if (!launchRevealed || player.active || !(e.target instanceof Element)) return;
      const section = e.target.closest('.media-row');
      if (section && Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
        e.preventDefault();
        const row = section.shelf;
        if (Date.now() - (state.lastWheel || 0) < 110) return;
        state.lastWheel = Date.now();
        const count = row.track.children.length;
        if (count > 0) {
          const from = state.focusedEl && state.focusedEl.shelf === row ? state.focusedEl.column : row.first;
          setFocus(row.track.children[(from + Math.sign(e.deltaX) + count) % count], false);
        }
        return;
      }
      const area = e.target.closest('#detail-scroll, #extras-list, #episodes-list, #season-tabs, .search-left, #search-results, #stage');
      if (area) stopScroll(area);
      if (activeScope().id === 'app' && isBrowse() && e.deltaY) {
        e.preventDefault();
        if (Date.now() - (state.lastWheel || 0) < 140) return;
        state.lastWheel = Date.now();
        const origin = state.heroCard || $('#rows-container .focusable');
        // From the hero, the first notch down lands on the first row.
        const fromHero = e.deltaY > 0 && state.focusedEl?.closest?.('#hero-actions');
        if (origin) setFocus(fromHero ? origin : nextTarget(origin, e.deltaY > 0 ? 'down' : 'up', false));
      }
    }, { passive: false });
    if (!television) document.addEventListener('pointerdown', () => app.classList.add('pointer'), {passive: true});
    document.addEventListener('mousedown', e => {
      if (!launchRevealed || player.active || !(e.target instanceof Element)) return;
      const el = e.target.closest('.focusable');
      if (el) {
        // Keep clicks on search keyboard/clear buttons from losing clicks to input blur.
        if (el.id === 'kb-backspace' || el.id === 'search-clear' || el.classList.contains('kb-key')) {
          e.preventDefault();
        }
        setFocus(el, false);
      } else if (e.target === $('#exit-overlay') || e.target === $('#extras-overlay')) {
        handleBack();
      }
    });
    window.addEventListener('blur', () => {
      // A cross-origin player must not capture webOS Back.
      setTimeout(() => {
        if (document.activeElement === $('#trailer-frame') && activeScope().id === 'trailer-overlay') {
          setFocus($('#trailer-close'), false);
        }
      }, 0);
    });
    document.addEventListener('focusin', e => {
      if (!launchRevealed || player.active || !(e.target instanceof Element)) return;
      const el = e.target.closest('.focusable');
      if (el && el !== state.focusedEl) setFocus(el, false);
    });
  }

  function statusBadgeHtml(item) {
    if (arriving(item.status)) return '<span>' + downloadLabel(item) + '</span>';
    if (playable(item) || arrival(item)) return '';
    if (comingSoon(item)) return item.in_theaters ? '<span>In theaters</span>' : '<span>Coming soon</span>';
    return '';
  }

  function progressBar(item) {
    if (!inProgress(item)) return '';
    // Preserve fractional progress. A single leading pixel marks very short resumes.
    const ratio = Math.min(1, Math.max(0, (Number(item.played_pct) || 0) / 100));
    return `<span class="card-progress" role="progressbar" aria-label="Playback progress" aria-valuenow="${percent(ratio * 100)}"><span style="transform:scaleX(${ratio})"></span></span>`;
  }

  function cardStatus(item, ranked) {
    const status = ranked ? '' : statusBadgeHtml(item);
    return (status ? '<span class="card-badges">' + status + '</span>' : '') + progressBar(item);
  }

  function updateCardStatus(card) {
    if (card.dataset.place) return;      // Drawn later, from the title as it is by then.
    const surface = $('.card-surface', card);
    for (const old of $$('.card-badges, .card-progress', surface)) old.remove();
    surface.classList.toggle('has-progress', inProgress(card.media));
    surface.insertAdjacentHTML('beforeend', cardStatus(card.media, card.classList.contains('card-top10-wrap')));
    const line = $('.card-sub', card);
    if (line) line.innerHTML = cardLine(card.media);
    const isPoster = card.classList.contains('card-poster') || card.classList.contains('card-top10-wrap');
    const frameSrc = isPoster ? (card.media.poster || card.media.backdrop)
      : (card.media.episode_still || card.media.backdrop || card.media.poster);
    if (frameSrc && frameSrc.startsWith('/api/tv/frame/')) {
      const img = $('.card-img', card);
      if (img && (img.getAttribute?.('src') || img.src || '').startsWith('/api/tv/frame/') && img.getAttribute?.('src') !== frameSrc) {
        img.src = frameSrc;
      }
      if (card.dataset && typeof card.dataset.thumb === 'string' && card.dataset.thumb.startsWith('/api/tv/frame/')) {
        card.dataset.thumb = frameSrc;
      }
    }
  }

  function tmdbSize(src, size) {
    return (src || '').replace(/(image\.tmdb\.org\/t\/p\/)\w+\//, '$1' + size + '/');
  }

  const backdrops = new Map();
  const shelfThumbs = new Map();
  const logos = new Map();
  function clearBackdrops() {
    for (const kept of [backdrops, logos, shelfThumbs]) {
      for (const img of kept.values()) {
        if (img && !img.isConnected && img.removeAttribute) img.removeAttribute('src');
      }
      kept.clear();
    }
  }

  function releaseImages(el) {
    if (!el) return;
    if (el.querySelectorAll) {
      for (const img of el.querySelectorAll('img[src]')) {
        if (img.removeAttribute) img.removeAttribute('src');
      }
    }
    if (el.replaceChildren) el.replaceChildren();
    else el.innerHTML = '';
  }
  function canWarmImages() {
    return !document.hidden && !playbackSuspended && !navigator.connection?.saveData;
  }

  function warmImage(pool, url, limit) {
    if (!url) return;
    let img = pool.get(url);
    if (img) pool.delete(url);
    else {
      img = new Image();
      img.alt = '';
      img.decoding = 'async';
      img.fetchPriority = 'low';
      img.src = url;
      if (television) img.decode?.().catch(() => {});
    }
    pool.set(url, img);
    if (pool.size > limit) {
      const [oldest, old] = pool.entries().next().value;
      if (!old.isConnected) old.removeAttribute('src');
      pool.delete(oldest);
    }
  }

  function preloadNeighbors(el) {
    const row = el.parentElement;
    if (!row || !row.classList.contains('row-track') || !canWarmImages()) return;
    const total = row.children.length;
    const near = [-1, 1].map(step => row.children[(el.column + step + total) % total]);
    // Above and below use the same horizontal slot as the D-pad, including mixed row widths.
    if (television && el.shelf?.catalog) {
      for (const step of [-1, 1]) {
        const dest = el.shelf.catalog.shelves[el.shelf.index + step];
        if (dest?.track.childElementCount) near.push(nearestCard(dest, el));
      }
    }
    const current = television ? backdropURL(el.media) : tmdbSize(el.media.backdrop_hd || el.media.backdrop, 'w1280');
    for (const card of near) {
      if (!card?.media || (!card.media.backdrop_hd && !card.media.backdrop)) continue;
      const url = television ? backdropURL(card.media) : tmdbSize(card.media.backdrop_hd || card.media.backdrop, 'w1280');
      if (url !== current) warmImage(backdrops, url, 5);
    }
  }

  function artwork(src, cls, alt = '', eager = false) {
    return src ? `<img class="${cls}" src="${esc(src)}" loading="${eager ? 'eager' : 'lazy'}" decoding="async" alt="${esc(alt)}">` : '';
  }

  function cardLine(item) {
    const remaining = item.remaining_min ? fmtRuntime(item.remaining_min) + ' left' : '';
    const epTail = remaining || (item.episode_name ? item.episode_name : '');
    return (!returning(item) && (item.available || inProgress(item) || item.next_up) && (item.episode_label || epTail)
      ? [item.episode_label, typo(epTail)] : arrival(item) ? [arrival(item)]
      : [item.year, item.media_type === 'tv' ? 'Series' : (item.genres || [])[0]]).filter(Boolean).map(esc).join(' · ');
  }

  function thumbnail(item, style, row) {
    const poster = style === 'poster' || style === 'top10';
    const src = poster ? item.poster || item.backdrop : item.episode_still || item.backdrop || item.poster;
    // At 1080p the two visible shelves use 334px landscapes and 130px posters.
    // Larger images stall the decoder during held Down, especially the first poster shelf.
    const compact = television && row?.catalog && window.innerWidth <= 1920;
    const size = compact ? (poster ? 'w185' : 'w342')
      : poster ? 'w342' : item.episode_still || television ? 'w500' : 'w780';
    return tmdbSize(src, size);
  }

  // While Down is held the mounting timer can be cancelled at every step. Start the
  // small images two moves ahead without building another row or loading the full catalogue.
  function warmShelf(row) {
    if (!row || row.track.childElementCount || !canWarmImages()) return;
    const end = Math.min(row.data.items.length, row.first + row.columns);
    for (let i = row.first; i < end; i++) {
      warmImage(shelfThumbs, thumbnail(row.data.items[i], row.data.style, row), 24);
    }
  }

  function cardMarkup(item, style, eager, load, row = null) {
    const ranked = style === 'top10';
    const name = esc(typo(item.title));
    const num = Number(item.rank) || 1;
    const poster = style === 'poster' || ranked;
    const thumb = thumbnail(item, style, row);
    const digits = ranked ? `<svg class="top10-num" viewBox="0 0 150 250" preserveAspectRatio="none" aria-hidden="true">
      <text x="75" y="236" text-anchor="middle" textLength="${num === 1 ? 112 : 142}" lengthAdjust="spacingAndGlyphs">${num}</text></svg>` : '';
    const cls = ranked ? 'card-top10-wrap' + (num === 10 ? ' ten' : '') : 'card card-' + style;
    let info = '';
    if (!poster || !thumb) {
      info = `<span class="card-info"><span class="card-title">${name}</span><span class="card-sub">${cardLine(item)}</span></span>`;
    }
    const image = load ? artwork(thumb, 'card-img', '', eager) : '';
    const deferred = !load && thumb ? ` data-thumb="${esc(thumb)}"` : '';
    const label = poster ? ` aria-label="${ranked ? 'No. ' + num + ' · ' : ''}${name}"` : '';
    const progCls = inProgress(item) ? ' has-progress' : '';
    const inside = `${digits}<span
      class="card-surface${ranked ? ' top10-poster' : ''}${progCls}">${image}${info}${cardStatus(item, ranked)}</span>`;
    if (load === 'inside') return inside;
    return `<button type="button" class="${esc(cls)} focusable${thumb ? '' : ' missing'}"
      data-id="${esc(item.id)}" data-type="${esc(item.media_type)}"${label}${deferred}>${inside}</button>`;
  }

  // A shelf holds up to two hundred titles and shows six. On the television the others are empty places of the
  // right size until they come near: building them all took three frames at every step from shelf to shelf.
  function cardPlace(item, style) {
    const ranked = style === 'top10';
    const cls = ranked ? 'card-top10-wrap' + (Number(item.rank) === 10 ? ' ten' : '') : 'card card-' + style;
    return `<button type="button" class="${esc(cls)} focusable" data-id="${esc(item.id)}" data-type="${esc(item.media_type)}"
      data-place="${esc(style)}" aria-label="${ranked ? 'No. ' + (Number(item.rank) || 1) + ' · ' : ''}${esc(typo(item.title))}"></button>`;
  }

  // The grid keeps real buttons for D-pad navigation. Decode posters only near the viewport.
  let searchPosters;
  function watchSearchPosters(grid) {
    searchPosters?.disconnect();
    searchPosters = null;
    if (!television || typeof IntersectionObserver !== 'function') return;
    searchPosters = new IntersectionObserver(async entries => {
      if (playbackDone) await playbackDone;
      for (const {target, isIntersecting} of entries) {
        if (!grid.contains(target)) continue;
        if (isIntersecting && target.hasAttribute('data-place')) fillPlace(target);
        target.classList.toggle('near', isIntersecting);
      }
    }, {root: grid, rootMargin: '100% 0px'});
  }

  function fillCards(track, items, style = 'landscape', row = null) {
    // A single parse per shelf. Native lazy loading alone can fetch several
    // screens horizontally, competing with the hero on a 9 Mbit/s connection.
    // Three rows of five cover the TV viewport. The observer also handles taller screens.
    const posters = track.id === 'search-results' && searchPosters;
    // Lazy loading on webOS sometimes waits until the row has already scrolled into view.
    const eager = row?.catalog && (row.index < 2 || (television && canWarmImages()));
    track.innerHTML = items.map((item, i) => {
      const nearby = posters ? i < 15 : !row || (i >= row.first - 1 && i <= row.first + row.columns);
      return television && !nearby ? cardPlace(item, style) : cardMarkup(item, style, eager && i >= row.first && i < row.first + row.columns, nearby, row);
    }).join('');
    const cards = track.children;
    items.forEach((item, i) => {
      cards[i].media = item;
      cards[i].column = i;
      cards[i].shelf = row;
      if (posters) posters.observe(cards[i]);
    });
    track.onclick = e => {
      const card = e.target.closest('button');
      if (card && card.media) openDetail(card.media);
    };
  }

  function fillPlace(card) {
    const {media, dataset: {place}} = card;
    card.innerHTML = cardMarkup(media, place, true, 'inside', card.shelf);
    card.classList.toggle('missing', !$('.card-img', card));
    if (place === 'landscape') card.removeAttribute('aria-label');
    delete card.dataset.place;
  }

  function loadThumbs(row) {
    const cards = row.track.children;
    const end = Math.min(cards.length, row.first + row.columns + 1);
    for (let i = Math.max(row.first - 1, 0); i < end; i++) {
      const card = cards[i];
      if (card.dataset.place) fillPlace(card);
      if (!card.dataset.thumb) continue;
      $('.card-surface', card).insertAdjacentHTML('afterbegin', artwork(card.dataset.thumb, 'card-img', '', true));
      delete card.dataset.thumb;
    }
  }

  // Resolve clamp(), rem and safe-area offsets once before each batch of shelf writes.
  function shelfLayout() {
    const width = $('#stage').clientWidth || window.innerWidth;
    const probe = $('#shelf-metrics');
    const style = probe?.isConnected && window.getComputedStyle?.(probe);
    const edge = parseFloat(style?.width) || width * .042;
    const rem = parseFloat(style?.fontSize) || 16;
    return { width, height: window.innerHeight, edge, rem };
  }

  // A shelf owns its column and translation even while its cards are retired.
  function sizeShelf(row, { layout = shelfLayout(), deferScroll = false } = {}) {
    const { width, height, edge, rem } = layout;
    const poster = row.data.style === 'poster';
    const ranked = row.data.style === 'top10';
    const ratio = ranked ? 1.37 : poster ? 2 / 3 : 16 / 9;
    row.edge = edge;
    const space = width - 2 * edge;
    const gap = television ? Math.min(width * .012, height * .021) : Math.max(10, Math.min(1.15 * rem, width * .012));
    if (television) {
      const maxHeight = row.catalog ? height * (poster || ranked ? .191 : .18) : width * (poster ? .157 : .104);
      row.columns = Math.max(1, Math.ceil((space + gap) / (maxHeight * ratio + gap)));
      row.stride = (space + gap) / row.columns;
    } else {
      // Fit complete cards between the two edges. Touch leaves part of the
      // next card visible to advertise horizontal scrolling.
      const ideal = (poster ? 10.4 : ranked ? 18.4 : 17.4) * rem;
      const peek = coarse.matches || width <= 760 ? .45 : 0;
      row.columns = Math.max(poster ? 2 : 1, Math.round((space + gap) / (ideal + gap) - peek));
      row.stride = (space + gap) / (row.columns + peek);
    }
    row.max = Math.max(0, row.data.items.length - row.columns);
    const card = row.stride - gap;
    row.track.style.setProperty('--card-width', card + 'px');
    row.track.style.setProperty('--card-height', card / ratio + 'px');
    row.track.style.setProperty('--gap', gap + 'px');
    if (television) translateShelf(row, row.first);
    else if (!deferScroll) {
      row.section.classList.add('at-start');
      row.section.classList.toggle('at-end', !row.max);
    }
  }

  function syncShelfScroll(row, { scrollLeft, clientWidth, scrollWidth } = row.frame) {
    // The nearest column keeps the next thumbnail loaded during a partial swipe.
    row.first = Math.max(0, Math.round(scrollLeft / row.stride));
    row.section.classList.toggle('at-start', scrollLeft <= 1);
    row.section.classList.toggle('at-end', !row.data.has_more && scrollLeft + clientWidth >= scrollWidth - 1);
    loadThumbs(row);
    maybeExtendShelf(row, row.first + row.columns);
  }

  async function maybeExtendShelf(row, nearIndex) {
    if (!row || !row.data?.expandable || !row.data.has_more || row.loadingMore) return;
    if (row.data.items.length >= 200) {
      row.data.has_more = false;
      return;
    }
    if (nearIndex < row.data.items.length - Math.max(5, (row.columns || 4) + 1)) return;
    const page = row.data.next_page || 2;
    row.loadingMore = true;
    const r = await api('/api/tv/row/' + encodeURIComponent(row.data.id) + '?page=' + page);
    row.loadingMore = false;
    if (playbackDone) await playbackDone;
    if (!row.section.isConnected) return;
    if (!r.ok || !Array.isArray(r.data?.items)) return;     // The next move asks again.
    const existing = new Set(row.data.items.map(mediaKey));
    const fresh = r.data.items.filter(item => {
      const k = mediaKey(item);
      if (existing.has(k)) return false;
      existing.add(k);
      return true;
    });
    row.data.next_page = r.data.next_page || (page + 1);
    row.data.has_more = Boolean(r.data.has_more) && row.data.items.length + fresh.length < 200;
    if (fresh.length) {
      const startCol = row.data.items.length;
      row.data.items.push(...fresh);
      row.max = Math.max(0, row.data.items.length - row.columns);
      // A late page belongs to the shelf data. An evicted track must be rebuilt from column zero.
      if (row.catalog && !row.track.childElementCount) return;
      const html = fresh.map((item, idx) => {
        const col = startCol + idx;
        const nearby = col >= row.first - 1 && col <= row.first + row.columns + 2;
        return television && !nearby ? cardPlace(item, row.data.style) : cardMarkup(item, row.data.style, false, nearby, row);
      }).join('');
      row.track.insertAdjacentHTML('beforeend', html);
      const cards = row.track.children;
      fresh.forEach((item, idx) => {
        const col = startCol + idx;
        if (cards[col]) {
          cards[col].media = item;
          cards[col].column = col;
          cards[col].shelf = row;
        }
      });
      if (television) {
        row.section.classList.toggle('at-end', !row.max && !row.data.has_more);
      } else if (row.frame?.isConnected) {
        row.section.classList.toggle('at-end', !row.data.has_more && row.frame.scrollLeft + row.frame.clientWidth >= row.frame.scrollWidth - 1);
      }
    }
    if (typeof row.selected === 'number') {
    }
  }

  function translateShelf(row, first) {
    const prev = row.first;
    row.first = Math.min(row.max, Math.max(0, first));
    if (row.track.childElementCount) loadThumbs(row);
    const wrapped = row.max > 0 && (
      (prev === 0 && row.first === row.max) ||
      (prev === row.max && row.first === 0) ||
      Math.abs(row.first - prev) > Math.max(1, row.columns || 1)
    );
    if (row.snapFrame && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(row.snapFrame);
      row.snapFrame = 0;
    }
    if (wrapped && row.track.style) {
      row.track.style.transition = 'none';
      row.track.style.transform = 'translate3d(' + (-row.first * row.stride) + 'px,0,0)';
      if (typeof requestAnimationFrame === 'function') {
        row.snapFrame = requestAnimationFrame(() => {
          row.snapFrame = requestAnimationFrame(() => {
            row.snapFrame = 0;
            if (row.track.style) row.track.style.transition = '';
          });
        });
      } else {
        row.track.style.transition = '';
      }
    } else {
      if (row.track.style && row.track.style.transition === 'none') row.track.style.transition = '';
      row.track.style.transform = 'translate3d(' + (-row.first * row.stride) + 'px,0,0)';
    }
    // Infinite-looping shelves keep both navigation arrows active whenever cards overflow.
    const canLoop = row.max > 0;
    row.section.classList.toggle('at-start', !canLoop);
    row.section.classList.toggle('at-end', !canLoop);
  }

  function populate(row) {
    if (row.track.childElementCount) return;
    fillCards(row.track, row.data.items, row.data.style, row);
    if (row.catalog) row.catalog.mounted.add(row);
  }

  function showWindow(catalog, index) {
    if (catalog.index === index) return;
    // The two shelves on screen now, those around them once the movement is over.
    const end = Math.min(catalog.shelves.length, index + 2);
    for (let i = index; i < end; i++) populate(catalog.shelves[i]);
    // Held keys can outrun the settling timer. Bound the number of live shelves even then.
    if (catalog.mounted.size > 6) trimWindow(catalog, index);
    scheduleWindow(catalog, index);
    if (catalog.index != null && launchRevealed) {
      const next = index + (index > catalog.index ? 3 : -2);
      clearTimeout(catalog.lookAhead);
      catalog.lookAhead = setTimeout(() => {
        if (catalog.index === index && catalog.track.isConnected && activeScope() === app) warmShelf(catalog.shelves[next]);
      }, 24);
    }
    // Each shell always occupies exactly half the browse viewport.
    catalog.track.style.transform = 'translate3d(0,' + (-index * 50) + '%,0)';
    catalog.index = index;
  }

  function scheduleWindow(catalog, index) {
    clearTimeout(catalog.settling);
    catalog.settling = setTimeout(() => settleWindow(catalog, index), 105);
  }

  function trimWindow(catalog, index) {
    const start = Math.max(0, index - 2);
    const end = Math.min(catalog.shelves.length, index + 4);
    for (const row of catalog.mounted) {
      if (row.index < start || row.index >= end) {
        releaseImages(row.track);
        catalog.mounted.delete(row);
      }
    }
  }

  // One shelf at a time, each in a pause of its own.
  function settleWindow(catalog, index) {
    if (!catalog.track.isConnected || catalog.index !== index) return;
    if (playbackDone) {
      playbackDone.then(() => {
        if (catalog.track.isConnected && catalog.index === index) scheduleWindow(catalog, index);
      });
      return;
    }
    trimWindow(catalog, index);
    const around = [index + 2, index - 1, index + 3, index - 2].map(i => catalog.shelves[i]);
    for (const row of around) {
      if (!row || catalog.mounted.has(row) || row.track.childElementCount) continue;
      populate(row);
      catalog.settling = setTimeout(() => settleWindow(catalog, index), 70);
      return;
    }
  }

  function alignShelf(el, scroll) {
    const row = el.shelf;
    if (television) {
      if (scroll && row.catalog) showWindow(row.catalog, row.index);
      const first = Math.min(el.column, Math.max(row.first, el.column - row.columns + 1));
      if (first !== row.first) translateShelf(row, first);
    }
    row.section.classList.toggle('current', el === state.focusedEl);
    if (row.selected !== el.column) {
      row.selected = el.column;
    }
    maybeExtendShelf(row, el.column);
  }

  function createShelfSection(data, index, catalog, layout) {
    const section = document.createElement('section');
    section.className = 'media-row';
    section.dataset.rowId = data.id;
    const title = data.id === 'spectre-library' ? 'Spectre Library' : data.title;
    section.innerHTML = `<div class="row-header">
        <h2 class="row-title">${esc(title)}</h2>
      </div><div class="shelf-frame"><div class="row-track"></div></div>`;
    const row = { section, data, index, catalog, first: 0, track: $('.row-track', section),
      frame: television ? null : $('.shelf-frame', section) };
    section.shelf = row;
    sizeShelf(row, { layout });
    if (catalog) catalog.shelves.push(row);
    if (!catalog || !television) populate(row);
    if (row.frame) {
      let queued = false;
      row.frame.addEventListener('scroll', () => {
        if (queued) return;
        queued = true;
        requestAnimationFrame(() => {
          queued = false;
          if (row.frame.isConnected) syncShelfScroll(row);
        });
      }, {passive: true});
    }
    for (const dir of [-1, 1]) {
      if (data.items.length <= 1) break;
      const arrow = document.createElement('button');
      arrow.className = 'row-arrow ' + (dir < 0 ? 'previous' : 'next');
      arrow.type = 'button';
      arrow.tabIndex = -1;
      arrow.setAttribute('aria-label', dir < 0 ? 'Previous titles' : 'Next titles');
      arrow.innerHTML = icon('next');
      arrow.onclick = () => {
        if (!television) {
          maybeExtendShelf(row, row.first + row.columns * 2);
          row.frame.scrollBy({left: dir * row.columns * row.stride, behavior: reducedMotion.matches ? 'auto' : 'smooth'});
          return;
        }
        const step = Math.max(1, row.columns - 1);
        if (dir > 0) maybeExtendShelf(row, row.first + step + row.columns);
        const target = dir > 0
          ? (row.first >= row.max ? (row.data.has_more ? row.max : 0) : Math.min(row.max, row.first + step))
          : (row.first <= 0 ? row.max : Math.max(0, row.first - step));
        translateShelf(row, target);
        setFocus(row.track.children[row.first], true);
      };
      section.appendChild(arrow);
    }
    return section;
  }

  function renderRows(container, rows, selected = 0) {
    const nonEmpty = (rows || []).filter(row => row.items && row.items.length);
    container.innerHTML = nonEmpty.length ? '' : '<p class="empty">No titles to show yet.</p>';
    if (!nonEmpty.length) return;
    const holder = document.createElement('div');
    const catalog = { track: holder, shelves: [], mounted: new Set() };
    holder.className = 'catalog-track';
    const layout = shelfLayout();
    nonEmpty.forEach((data, index) => {
      holder.appendChild(createShelfSection(data, index, catalog, layout));
    });
    if (television) showWindow(catalog, selected);
    container.appendChild(holder);
    invalidatePanels();
    return catalog;
  }

  // The first four shelves cover the screen and the next two moves. Give the remote
  // a turn between batches of the remaining shelf headers, even on a cache hit.
  async function extendBrowse(catalog, rows) {
    if (!television) return appendBrowseRows(catalog, rows);
    for (let i = 0; i < rows.length; i += 4) {
      await breath();
      if (playbackDone) await playbackDone;
      if (!catalog.track.isConnected) return;
      appendBrowseRows(catalog, rows.slice(i, i + 4));
    }
  }

  function appendBrowseRows(catalog, rows) {
    if (!catalog || !catalog.track.isConnected) return;
    const existingIds = new Set(catalog.shelves.map(s => s.data.id));
    const additions = (rows || []).filter(row => row.items && row.items.length && !existingIds.has(row.id));
    if (!additions.length) return;
    const startIndex = catalog.shelves.length;
    const layout = shelfLayout();
    for (const data of additions) {
      catalog.track.appendChild(createShelfSection(data, catalog.shelves.length, catalog, layout));
    }
    if (television) {
      const curIdx = catalog.index || 0;
      const end = Math.min(catalog.shelves.length, curIdx + 2);
      for (let i = startIndex; i < end; i++) populate(catalog.shelves[i]);
      if (startIndex < curIdx + 4) scheduleWindow(catalog, curIdx);
    }
    invalidatePanels();
  }

  function resizeLayout() {
    if (!television) updateDeviceMode();
    isCompactScreen = (window.innerWidth || 1920) <= 800;
    invalidatePanels();
    const shelves = Array.from($$('.media-row'), section => section.shelf).filter(Boolean);
    // Batch style writes first, then geometry reads, avoiding forced layout thrashing per shelf.
    const layout = shelfLayout();
    for (const row of shelves) sizeShelf(row, { layout, deferScroll: !television });
    if (!television) {
      const metrics = shelves.filter(row => row.frame?.isConnected).map(row => {
        const {scrollLeft, clientWidth, scrollWidth} = row.frame;
        return {row, scrollLeft, clientWidth, scrollWidth};
      });
      for (const m of metrics) syncShelfScroll(m.row, m);
    }
    const card = state.focusedEl && state.focusedEl.shelf ? state.focusedEl : state.heroCard;
    if (card && card.isConnected && television) alignShelf(card, true);
  }
  window.addEventListener('resize', resizeLayout);

  function clearScene(layer) {
    if (layer.pending) layer.pending.removeAttribute('src');
    layer.pending = null;
    layer.dataset.src = '';
    releaseImages(layer);
  }

  // Leave the last decoded frame in place until the replacement is ready.
  function showSceneFrame(layer, img) {
    const stale = Array.from(layer.children);
    layer.appendChild(img);
    if (stale.length) {
      setTimeout(() => stale.forEach(n => {
        if (n.parentElement === layer) {
          if (n.removeAttribute) n.removeAttribute('src');
          n.remove();
        }
      }), 180);
    }
  }

  function backdropURL(item, large = true) {
    const source = item.backdrop_hd || item.backdrop || item.poster;
    const fullSize = large && source?.startsWith('https://image.tmdb.org/t/p/original/');
    if (fullSize && !television) return source;
    return tmdbSize((fullSize && item.backdrop) || source, 'w1280');
  }

  function paintScene(layer, item) {
    const src = backdropURL(item, layer.id === 'hero-bg' || layer.id === 'detail-backdrop');
    const original = src?.startsWith('https://image.tmdb.org/t/p/original/');
    if (layer.dataset.src === src) return;
    if (!src) return clearScene(layer);
    if (layer.pending) layer.pending.removeAttribute('src');
    layer.dataset.src = src;
    const warm = backdrops.get(src);
    if (warm && warm.complete && warm.naturalWidth) {
      backdrops.delete(src);
      layer.pending = null;
      awaitImg(warm).then(() => {
        if (layer.dataset.src === src && warm.naturalWidth) showSceneFrame(layer, warm);
      });
      return;
    }
    // Promote a request still in flight instead of starting the same download again.
    if (warm) backdrops.delete(src);
    const img = layer.pending = warm && !warm.complete ? warm : new Image();
    img.alt = '';
    img.decoding = 'async';
    img.fetchPriority = 'high';
    img.onload = async () => {
      try { await img.decode(); } catch (_) { /* Already decoded or superseded. */ }
      if (layer.pending !== img) return;
      layer.pending = null;
      showSceneFrame(layer, img);
    };
    img.onerror = () => {
      if (layer.pending !== img) return;
      const fallback = tmdbSize(src, original ? 'w1280' : 'w780');
      if (fallback && fallback !== img.src && !img.dataset.retried) {
        img.dataset.retried = '1';
        img.src = fallback;
        return;
      }
      clearScene(layer);
    };
    if (img !== warm) img.src = src;
  }

  function logoSource(item) {
    const small = tmdbSize(item.logo, 'w500');
    const src = !television && item.logo.startsWith('https://image.tmdb.org/t/p/original/') ? item.logo : small;
    // Its pixels are read below. A copy kept from before, asked for without that right, would be refused: another address.
    return {small, src: src.startsWith('https://image.tmdb.org/') ? src + '?ink' : src};
  }

  // TMDB also has logos drawn in black, for light pages: here they are on the screen and nobody sees them.
  // 'white' for one to show in white, 'none' when it would be an empty space or a plain block, '' for all the others.
  const inks = new Map();
  function logoInk(img) {
    const known = inks.get(img.src);
    if (known !== undefined) return known;
    let ink = '';
    try {
      const canvas = document.createElement('canvas');
      const w = canvas.width = 64;
      const h = canvas.height = Math.max(1, Math.min(64, Math.round(w * img.naturalHeight / img.naturalWidth)));
      const ctx = canvas.getContext('2d', {willReadFrequently: true});
      ctx.drawImage(img, 0, 0, w, h);
      const px = ctx.getImageData(0, 0, w, h).data;
      let drawn = 0, lit = 0;
      for (let i = 0; i < px.length; i += 4) {
        drawn += px[i + 3];
        if (Math.max(px[i], px[i + 1], px[i + 2]) >= 80) lit += px[i + 3];
      }
      const covered = drawn / (255 * w * h);
      if (covered < .005) ink = 'none';
      else if (lit < drawn * .15) ink = covered > .9 ? 'none' : 'white';
    } catch (_) { /* Not readable: shown as it is. */ }
    if (inks.size > 300) inks.clear();
    inks.set(img.src, ink);
    return ink;
  }

  // The plain title only shows when there is no drawn one, or when that one is late: both in turn look like a flash.
  function renderTitle(root, item, expected = false) {
    // A page is painted from its card, then again once complete: the same title must not go and come back.
    const shown = root.lastElementChild;
    if (item.logo && shown?.tagName === 'IMG' && !shown.hidden && shown.alt === item.title && shown.src === logoSource(item).src) return;
    clearTimeout(root.titleTimer);
    // A text already read stays until the drawn title takes its place, never an empty line between the two.
    const read = shown?.tagName === 'H1' && !shown.style.visibility && shown.textContent === typo(item.title);
    const plain = document.createElement('h1');
    plain.className = 'hero-title-text' + (item.title.length > 35 ? ' long' : '');
    plain.textContent = typo(item.title);
    root.innerHTML = '';
    root.appendChild(plain);
    if (!item.logo && !expected) return;
    if (!read) {
      plain.style.visibility = 'hidden';
      root.titleTimer = setTimeout(() => { plain.style.visibility = ''; }, 700);
    }
    if (!item.logo) return;
    const {small, src} = logoSource(item);
    let img = logos.get(src);
    if (img && !img.isConnected && img.complete && img.naturalWidth) logos.delete(src);
    else {
      img = new Image();
      img.crossOrigin = 'anonymous';
    }
    img.className = 'hero-logo-img';
    img.alt = item.title;
    img.decoding = 'async';
    const drawn = () => {
      if (!root.contains(plain)) return;
      clearTimeout(root.titleTimer);
      const ink = logoInk(img);
      if (ink === 'none') {
        plain.style.visibility = '';
        img.remove();
        return;
      }
      img.classList.toggle('ink-white', ink === 'white');
      img.hidden = false;
      plain.remove();
    };
    img.onload = () => { if (root.contains(img)) drawn(); };
    if (src !== small) img.onerror = () => {
      img.onerror = null;
      if (!root.contains(img)) return;
      img.removeAttribute('crossorigin');
      img.src = small;
    };
    img.hidden = true;
    root.appendChild(img);
    if (img.src !== src) img.src = src;
    if (img.complete && img.naturalWidth) drawn();
  }

  function warmLogo(item) {
    if (!item.logo) return;
    const {src} = logoSource(item);
    if (logos.has(src)) return;
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.decoding = 'async';
    img.fetchPriority = 'low';
    img.src = src;
    logos.set(src, img);
    if (logos.size > 16) {
      const [oldest, old] = logos.entries().next().value;
      if (!old.isConnected) old.removeAttribute('src');
      logos.delete(oldest);
    }
  }

  function mergePreview(item, fresh) {
    for (const [key, value] of Object.entries(fresh)) {
      if (value || item[key] == null || key === 'available') item[key] = value;
    }
  }

  // What the next press can bring to the top of the screen: its title is then drawn at once.
  function warmTitles(card) {
    if (document.hidden || navigator.connection?.saveData) return;
    const near = [card.nextElementSibling, card.previousElementSibling, card.nextElementSibling?.nextElementSibling];
    for (const step of [1, -1]) {
      const row = card.shelf?.catalog?.shelves[card.shelf.index + step];
      if (row?.track.childElementCount) near.push(nearestCard(row, card));
    }
    for (const item of near.map(el => el?.media)) {
      if (!item) continue;
      if (item.logo !== undefined || (state.config && !state.config.tmdb)) { warmLogo(item); continue; }
      readCatalog(`/api/tv/preview/${item.media_type}/${item.id}`).then(r => {
        if (!r.ok || !r.data.item) return;
        if (item.logo === undefined) mergePreview(item, r.data.item);
        warmLogo(item);
      }).catch(() => {});
    }
  }

  // A card outside the shelves, of a search or of similar titles: its page is ready, title included, when OK opens it.
  function warmDetail(card) {
    const item = card.media;
    state.previewTimer = setTimeout(() => {
      if (state.focusedEl !== card || document.hidden || player.active || navigator.connection?.saveData) return;
      const path = `/api/tv/detail/${item.media_type}/${item.id}`;
      const ready = r => { if (r.ok && r.data.item) warmLogo(r.data.item); };
      const hit = cached(path);
      if (hit) ready(hit);
      else readCatalog(path).then(ready).catch(() => {});
    }, 150);
  }

  function metadata(item, detail) {
    const parts = [];
    if (item.match_score >= 70) parts.push(`<span class="meta-match">${Number(item.match_score)}% match</span>`);
    if (item.year) parts.push(`<span>${esc(item.year)}</span>`);
    if (item.certification) parts.push(`<span class="meta-cert">${esc(item.certification)}</span>`);
    // An unreleased series has a date to show, its number of seasons can wait for its own page.
    if (item.seasons_count && (detail || !arrival(item))) parts.push(`<span>${Number(item.seasons_count)} season${item.seasons_count > 1 ? 's' : ''}</span>`);
    else if (!item.seasons_count && item.runtime) parts.push(`<span>${fmtRuntime((detail && chosenCut(item)?.runtime) || item.runtime)}</span>`);
    if (item.vote_average) parts.push(`<span>${icon('star')}${Number(item.vote_average).toLocaleString('en-US', {minimumFractionDigits: 1, maximumFractionDigits: 1})}</span>`);
    if (!detail || !nowhere(item)) parts.push(`<span class="status-label">${statusLabel(item)}</span>`);     // The button says it there.
    if (item.episode_label && !comingSoon(item)) parts.push(returning(item) ? `<span class="meta-next">${esc(arrival(item))}</span>` : `<span>${esc(item.episode_label)}</span>`);
    if (detail && item.genres && item.genres.length) parts.push(`<span class="meta-genres">${esc(item.genres.join(' · '))}</span>`);
    return parts.join('');
  }

  function statusLabel(item) {
    if (arriving(item.status)) return downloadLabel(item);
    if (comingSoon(item)) return arrival(item) || (item.in_theaters ? 'In theaters' : 'Coming soon');
    return nowhere(item) ? 'Not in your library' : '';
  }

  function cancelPreview() {
    clearTimeout(state.hoverTimer);
    clearTimeout(state.previewTimer);
    clearTimeout(state.neighborTimer);
    clearTimeout(state.backdropTimer);
    clearTimeout(state.titleTimer);
    if (state.previewCtrl) state.previewCtrl.abort();
    state.previewCtrl = null;
  }

  function previewSelection(card) {
    cancelPreview();
    // A vertical repeat passes many different backdrops. Keep the last one until the viewer settles.
    const across = television && state.heroCard?.shelf && state.heroCard.shelf !== card.shelf;
    state.heroCard = card;
    if (spotlight && !featured(card.media)) { yielding = true; pauseSpotlight(); }
    const current = () => state.focusedEl === card && card.isConnected && !player.active && activeScope() === app;
    const item = card.media;
    const now = Date.now();
    if (across && (!state.lastShelfAt || now - state.lastShelfAt > 360)) {
      // Start a missing backdrop early on a single move, never for every row of a rapid scroll.
      state.backdropTimer = setTimeout(() => {
        if (current() && canWarmImages() && (item.backdrop_hd || item.backdrop)) warmImage(backdrops, backdropURL(item), 5);
      }, 155);
    }
    if (across) state.lastShelfAt = now;
    state.previewTimer = setTimeout(async () => {
      if (!current()) return;
      renderHero(item);
      if (television) preloadNeighbors(card);
      state.titleTimer = setTimeout(() => { if (current()) warmTitles(card); }, 140);
      // Neighbours are a lower priority than the selected title on slow Wi-Fi.
      state.neighborTimer = setTimeout(() => {
        if (!current()) return;
        if (!television) preloadNeighbors(card);
        // OK then opens a complete page at once.
        const detail = `/api/tv/detail/${item.media_type}/${item.id}`;
        if (!cached(detail)) readCatalog(detail).catch(() => {});
      }, 420);
      if (item.logo !== undefined || (state.config && !state.config.tmdb)) return;
      const path = `/api/tv/preview/${item.media_type}/${item.id}`;
      const ctrl = typeof AbortController === 'function' ? new AbortController() : null;
      state.previewCtrl = ctrl;
      const gen = cacheGen;
      const hit = cached(path);
      const r = hit || await api(path, { signal: ctrl ? ctrl.signal : undefined, retry: false });
      if ((ctrl && ctrl.signal.aborted) || !current()) return;
      state.previewCtrl = null;
      if (!r.ok || !r.data.item) return;
      if (!hit && gen === cacheGen) rememberCatalog(path, r);
      const wasPlayable = playable(item);
      mergePreview(item, r.data.item);
      if (wasPlayable !== playable(item)) renderHeroActions(item);
      renderTitle($('#hero-logo-wrap'), heroArt(item));
      $('#hero-meta').innerHTML = metadata(item, false);
      $('#hero-overview').textContent = typo(item.overview);
    }, across ? 360 : television ? 170 : 125);     // On a television once the shelf has stopped: both together cost pictures.
  }

  function watchButton(item, primary = false) {
    const label = () => icon(item.in_watchlist ? 'check' : 'plus') + 'My List';
    const btn = button(primary ? 'btn-primary watch' : 'btn-secondary watch', label(), b => runBusy(b, async () => {
      const res = await toggleWatchlist(item);
      if (res === null) return;
      item.in_watchlist = res;
      for (const el of $$('.watch, [data-type][data-id]')) {
        if (!el.media || mediaKey(el.media) !== mediaKey(item)) continue;
        el.media.in_watchlist = res;
        if (el.classList.contains('watch')) {
          el.innerHTML = label();
          el.setAttribute('aria-pressed', String(res));
        }
      }
    }));
    btn.media = item;
    btn.setAttribute('aria-pressed', String(!!item.in_watchlist));
    return btn;
  }

  // The shelf cursor always belongs to a real card. A premiere owns only the
  // opening preview, and can relinquish it without changing the catalog.
  /** @type {SpectreSpotlight} */
  let spotlight, detailSpotlight;
  /** @type {SpectreSpotlightController} */
  let scene;
  let spotClock, boundaryTimer, minuteTimer, loading, muteButton;
  let detailClock, detailBoundaryTimer, detailMuteButton, detailRequest = 0;
  let runtime, sceneSurface, sceneKey;
  let generation = 0, scheduleRequest = 0, spotMuted = true;
  let playbackSuspended = false, pageHidden = false, heroOutside = false, yielding = false;
  let displayAsleep = false, windowBlurred = false, idle = false, idleTimer, idleDeadline;
  const idleDelay = 5 * 60 * 1000;
  const displayInactive = () => !!(pageHidden || displayAsleep || windowBlurred || document.hidden || document['webkitHidden']);
  const featured = item => !!(item && spotlight && mediaKey(item) === mediaKey(spotlight.item));
  const campaignKey = manifest => manifest && manifest.slug + ':' + manifest.revision;
  const soundEnabled = () => state.config?.prefs?.intro_sound === true;
  const validClock = clock => Number.isFinite(clock?.now_ms) && Number.isFinite(clock.next_change_ms) &&
    clock.next_change_ms > clock.now_ms;
  const received = new WeakMap();
  const serverNow = clock => {
    const t = performance.now();
    if (!received.has(clock)) received.set(clock, t);
    return clock.now_ms + (t - received.get(clock));
  };

  function scheduleBoundary(clock, refresh, limit = 2147483647) {
    if (!clock) return null;
    const delay = clock.next_change_ms - serverNow(clock);
    return setTimeout(refresh, Math.max(1, Math.min(delay, limit)));
  }

  function heroArt(item) {
    if (!featured(item) || item === spotlight.item) return item;
    // A resume card keeps its own episode, play state and label.
    const art = spotlight.item;
    return {...item, backdrop: art.backdrop || item.backdrop, backdrop_hd: art.backdrop_hd || item.backdrop_hd,
      logo: art.logo || item.logo};
  }

  function spotlightPalette(el, manifest) {
    const colors = manifest?.fallback_palette;
    if (!colors && !el.classList.contains('spotlight-active')) return;
    el.classList.toggle('spotlight-active', !!colors);
    for (const name of ['base', 'ambient', 'highlight']) {
      el.style.setProperty('--spot-' + name, colors?.[name] || '');
    }
  }

  function soundButton(id) {
    return button('btn-icon', '', () => {
      if (soundEnabled()) scene?.setMuted(!spotMuted);
    }, id);
  }

  function showMute(muted, failed = false) {
    spotMuted = muted;
    for (const control of [muteButton, detailMuteButton]) {
      if (!control) continue;
      control.innerHTML = icon(muted ? 'silent' : 'volume');
      control.setAttribute('aria-pressed', String(!muted));
      control.setAttribute('aria-disabled', String(failed || !soundEnabled()));
      control.setAttribute('aria-label', failed ? 'Sound unavailable' : !soundEnabled()
        ? 'Sound is off in Settings' : muted ? 'Unmute' : 'Mute');
    }
  }

  function eventKicker(manifest, clock, item, surface) {
    clearTimeout(minuteTimer);
    let label = manifest.kicker.toLocaleUpperCase('en-US');
    if (manifest.countdown_to && clock) {
      const now = serverNow(clock);
      const target = Date.parse(manifest.countdown_to);
      const day = ms => {
        const date = new Date(ms);
        return Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / 86400000;
      };
      const days = day(target) - day(now);
      if (target <= now) {
        if (playable(item)) label = 'NOW AVAILABLE';
      } else {
        label = days > 1 ? label + ' · ' + days + ' DAYS TO GO' : days === 1 ? 'OUT TOMORROW' : 'OUT TODAY';
        minuteTimer = setTimeout(() => eventKicker(manifest, clock, item, surface), 60000 - now % 60000);
      }
    }
    $(surface === 'detail' ? '#detail-kicker' : '#hero-kicker').textContent = label;
  }

  function checkIdle() {
    const remaining = idleDeadline - performance.now();
    if (remaining > 0) {
      idleTimer = setTimeout(checkIdle, remaining);
      return;
    }
    idle = true;
    pauseSpotlight(.15);
  }

  function spotlightActivity() {
    if (idle && !displayInactive()) {
      idle = false;
      if (eligible()) reconcileSpotlight();
    }
    // Move the deadline without creating a timer on every pointer sample.
    if (idleTimer) {
      const now = performance.now();
      idleDeadline = now + idleDelay;
      if (television) scene?.interact?.(now);
    }
  }

  function clearSpotlightTimers() {
    clearTimeout(minuteTimer);
    clearTimeout(idleTimer);
    idleTimer = null;
  }

  function pauseSpotlight(seconds = .18) {
    clearSpotlightTimers();
    if (loading) { ++generation; loading = null; }
    try { scene?.pause(seconds); } catch (_) { disposeSpotlight(); }
  }

  function disposeSpotlight() {
    ++generation;
    loading = null;
    clearSpotlightTimers();
    try { scene?.dispose(); } catch (_) {}
    scene = sceneKey = sceneSurface = null;
    spotMuted = true;
  }

  function resetSpotlight() {
    ++scheduleRequest;
    clearTimeout(boundaryTimer);
    clearDetailSpotlight();
    disposeSpotlight();
    spotlightPalette($('#hero'), null);
    spotlight = spotClock = muteButton = null;
    heroOutside = yielding = false;
  }

  function shutdownSpotlight() {
    pageHidden = true;
    ++scheduleRequest;
    ++detailRequest;
    clearTimeout(boundaryTimer);
    clearTimeout(detailBoundaryTimer);
    disposeSpotlight();
  }

  function bindSpotlightEvents() {
    displayAsleep = !!window.spectreMac?.['displayAsleep'];
    let inactive = displayInactive(), cleanup;
    function displayChanged() {
      if (inactive === displayInactive()) return;
      inactive = displayInactive();
      if (inactive) {
        state.hiddenAt = Date.now();
        pauseSpotlight(.15);
        stopDownloadsPoll();
        if (trailer) $('#trailer-video').pause();
        return;
      }
      if (Date.now() - state.hiddenAt > 60000 && ['home', 'movies', 'series', 'mylist'].includes(state.tab)) {
        invalidateCatalog();
        state.playbackDirty = true;
        if (!player.active && activeScope() === app) scheduleContinueRefresh();
      }
      // Resume a still-valid campaign immediately, even on a slow network.
      if (eligible()) reconcileSpotlight();
      if (detailClock) recheckDetailSpotlight();
      else if (spotClock) recheckSpotlight();
      updateClock();
      if (state.tab !== 'settings') pollDownloads();
    }
    window.addEventListener('spectremac:sleep', /** @param {CustomEvent} e */ e => {
      if (typeof e.detail?.asleep !== 'boolean') return;
      displayAsleep = e.detail.asleep;
      displayChanged();
    });
    if (television) {
      window.addEventListener('blur', () => { windowBlurred = true; displayChanged(); });
      window.addEventListener('focus', () => { windowBlurred = false; displayChanged(); });
    }
    for (const type of ['visibilitychange', 'webkitvisibilitychange']) {
      document.addEventListener(type, displayChanged);
    }
    window.addEventListener('pagehide', e => {
      pageHidden = true;
      displayChanged();
      // A cached page keeps its paused loop. Release a departing page after the fade.
      if (!e.persisted) cleanup = setTimeout(shutdownSpotlight, 150);
    });
    window.addEventListener('pageshow', () => {
      clearTimeout(cleanup);
      pageHidden = false;
      displayChanged();
    });
    for (const type of ['keydown', 'pointermove', 'pointerdown', 'click', 'wheel']) {
      document.addEventListener(type, spotlightActivity, {capture: true, passive: true});
    }
  }

  function restorePremiere() {
    const catalog = state.heroCard?.shelf?.catalog;
    if (catalog?.shelves.length) {
      if (television) showWindow(catalog, 0);
      state.heroCard = catalog.shelves[0].track.firstElementChild;
    }
    if (!television) $('#view-browse').scrollTop = 0;
    heroOutside = false;
    renderHero(spotlight.item);
  }

  /** @returns {{surface: 'home' | 'detail', manifest: SpectreSpotlight, item: SpectreMediaItem,
   *             clock: {now_ms: number, next_change_ms: number} | null} | null} */
  function eligible() {
    if (playbackSuspended || player.active || idle || displayInactive()) return null;
    const scope = activeScope();
    if (launchRevealed && scope.id === 'detail-overlay' && detailSpotlight &&
        (!detailClock || serverNow(detailClock) < detailClock.next_change_ms)) {
      return {surface: 'detail', manifest: detailSpotlight, clock: detailClock, item: detailSpotlight.item};
    }
    if (scope === app && state.tab === 'home' && !yielding && !heroOutside && featured(state.heroItem) &&
        (!spotClock || serverNow(spotClock) < spotClock.next_change_ms)) {
      return {surface: 'home', manifest: spotlight, clock: spotClock, item: state.heroItem};
    }
    return null;
  }

  function reconcileSpotlight() {
    const target = eligible();
    if (!target) return pauseSpotlight(displayInactive() || idle ? .15 : 0);
    const {surface, manifest, clock, item} = target;
    const key = campaignKey(manifest);
    if (scene && sceneKey !== key) disposeSpotlight();
    eventKicker(manifest, clock, item, surface);
    showMute(spotMuted);
    if (launchRevealed && !idleTimer) {
      idleDeadline = performance.now() + idleDelay;
      idleTimer = setTimeout(checkIdle, idleDelay);
    }
    if (scene && sceneSurface === surface) {
      if (!launchRevealed) return;
      try { scene.resume(soundEnabled()); } catch (_) { disposeSpotlight(); showMute(true, true); }
      return;
    }
    if (loading) return;
    if (!runtime) {
      const id = ++generation;
      const url = '/tv/spotlights/runtime.js?v=63';
      loading = import(url).then(module => {
        if (id !== generation) return;
        loading = null;
        runtime = module;
        reconcileSpotlight();
      }).catch(() => {
        if (id === generation) { disposeSpotlight(); showMute(true, true); }
      });
      return;
    }
    let previous;
    const detail = surface === 'detail';
    const overRoot = $(detail ? '#detail-spotlight-over' : '#hero-spotlight-over');
    try {
      const host = {
        root: $(detail ? '#detail-spotlight' : '#hero-spotlight'), overRoot, overEl: overRoot,
        heroEl: $(detail ? '#detail-overlay' : '#hero'), surface, manifest, item,
      };
      if (!scene?.retarget?.(host)) {
        // A cold or incompatible stage still claims the live soundtrack first.
        previous = scene;
        scene = null;
        const id = ++generation;
        scene = runtime.mount({
          ...host, isTV: television, sharedAudio: true,
          isMobile: document.documentElement.classList.contains('is-mobile'), reducedMotion: reducedMotion.matches,
          autoplay: television || !!window.spectreMac?.isApp, prewarm: !launchRevealed,
          onMute: (muted, failed) => { if (id === generation) showMute(muted, failed); },
        });
      }
      sceneSurface = surface;
      sceneKey = key;
      if (launchRevealed) scene.resume(soundEnabled());
    } catch (_) {
      disposeSpotlight();
      showMute(true, true);
    } finally {
      try { previous?.dispose(); } catch (_) {}
    }
  }

  function applySpotlight(data, initial = false) {
    ++scheduleRequest;
    clearTimeout(boundaryTimer);
    const previous = spotlight;
    const candidate = data.spotlight;
    const next = candidate?.item?.title && typeof candidate.kicker === 'string' ? candidate : null;
    const changed = previous?.slug !== next?.slug || previous?.revision !== next?.revision;
    if (changed && !detailSpotlight) disposeSpotlight();
    spotlight = next;
    spotClock = validClock(data.spotlight_clock) ? data.spotlight_clock : null;
    boundaryTimer = scheduleBoundary(spotClock, recheckSpotlight);
    if (initial) return;
    const actions = $('#hero-actions');
    const index = Array.from(actions.children).indexOf(state.focusedEl);
    const browsing = state.focusedEl?.shelf || yielding || (state.hoverCard?.shelf && !television);
    const atTop = !browsing && (state.heroItem === previous?.item ||
      ((!television || !previous || featured(state.heroItem)) && (index >= 0 || state.focusedEl?.dataset?.nav === 'home')));
    const item = atTop ? next?.item || state.heroCard?.media : state.heroItem;
    const needsUpdate = featured(state.heroItem) || (previous && state.heroItem &&
      mediaKey(previous.item) === mediaKey(state.heroItem));
    if ((changed && (atTop || needsUpdate)) || (atTop && next)) {
      state.heroItem = null;
      renderHero(item);
      if (index >= 0 && activeScope() === app) setFocus(actions.children[index] || actions.firstElementChild, false);
    } else if (spotlight && activeScope() === app) reconcileSpotlight();
  }

  function setDetailSpotlight(next) {
    if (!next && !detailSpotlight) return;
    detailSpotlight = next;
    spotlightPalette($('#detail-overlay'), next);
    const kicker = $('#detail-kicker');
    kicker.classList.toggle('hidden', !next);
    if (!next) {
      clearTimeout(minuteTimer);
      kicker.textContent = '';
    }
    const actions = $('#detail-actions');
    if (next?.audio) {
      detailMuteButton ||= soundButton('detail-spotlight-mute');
      if (!actions.contains(detailMuteButton)) actions.appendChild(detailMuteButton);
      showMute(spotMuted);
    } else if (detailMuteButton) {
      const focused = state.focusedEl === detailMuteButton;
      detailMuteButton.remove();
      detailMuteButton = null;
      if (focused && activeScope().id === 'detail-overlay') setFocus($('#detail-back'), false);
    }
    invalidatePanels();
  }

  function clearDetailSpotlight() {
    ++detailRequest;
    clearTimeout(detailBoundaryTimer);
    detailClock = null;
    setDetailSpotlight(null);
  }

  function applyDetailSpotlight(data, item) {
    ++detailRequest;
    clearTimeout(detailBoundaryTimer);
    detailClock = validClock(data.spotlight_clock) ? data.spotlight_clock : null;
    detailBoundaryTimer = scheduleBoundary(detailClock, recheckDetailSpotlight);
    const candidate = data.spotlight;
    const matches = candidate && typeof candidate.kicker === 'string' && item.reaction !== 'dislike' &&
      mediaKey(candidate.item || candidate) === mediaKey(item) &&
      (!detailClock || serverNow(detailClock) < detailClock.next_change_ms);
    const next = matches ? {...candidate, item} : null;
    if (!next) disposeSpotlight();
    setDetailSpotlight(next);
    if (next) reconcileSpotlight();
  }

  async function recheckDetailSpotlight() {
    if (!detailClock || pageHidden) return;
    clearTimeout(detailBoundaryTimer);
    if (serverNow(detailClock) >= detailClock.next_change_ms) {
      disposeSpotlight();
      setDetailSpotlight(null);
    } else {
      // Keep the deadline armed during a slow foreground refresh or a nested overlay.
      detailBoundaryTimer = scheduleBoundary(detailClock, recheckDetailSpotlight);
    }
    const item = state.currentDetail;
    if (!item || document.hidden || playbackSuspended || player.active || activeScope().id !== 'detail-overlay') return;
    const id = ++detailRequest, gen = cacheGen;
    const path = '/api/tv/detail/' + item.media_type + '/' + item.id;
    const r = await api(path, {retry: false});
    if (id !== detailRequest || item !== state.currentDetail || pageHidden) return;
    const fresh = r.data?.item;
    if (!r.ok || !fresh || mediaKey(fresh) !== mediaKey(item) || gen !== cacheGen) {
      const now = serverNow(detailClock);
      if (now >= detailClock.next_change_ms) {
        applyDetailSpotlight({spotlight_clock: {now_ms: now, next_change_ms: now + 30000}}, item);
      } else {
        clearTimeout(detailBoundaryTimer);
        detailBoundaryTimer = scheduleBoundary(detailClock, recheckDetailSpotlight, 30000);
        reconcileSpotlight();
      }
      return;
    }
    rememberCatalog(path, r);
    // Refresh only the campaign and its art. Keep episode selection, focus and scroll.
    if (!player.active && !playbackSuspended &&
        (fresh.logo !== item.logo || fresh.backdrop_hd !== item.backdrop_hd || fresh.backdrop !== item.backdrop)) {
      for (const key of ['backdrop', 'backdrop_hd', 'logo']) item[key] = fresh[key];
      paintScene($('#detail-backdrop'), item);
      renderTitle($('#detail-logo-wrap'), item);
    }
    applyDetailSpotlight(r.data, item);
  }

  function resumeAfterOverlay() {
    const scope = activeScope();
    if (scope.id === 'detail-overlay') {
      if (detailClock && serverNow(detailClock) >= detailClock.next_change_ms) recheckDetailSpotlight();
      else if (detailSpotlight) reconcileSpotlight();
      return;
    }
    if (scope !== app) return;
    if (sceneSurface === 'detail' || loading || !spotClock) {
      if (eligible()) reconcileSpotlight();
      else disposeSpotlight();
    }
    // A boundary may have elapsed while a nested overlay owned focus.
    if (!spotClock) return;
    if (serverNow(spotClock) >= spotClock.next_change_ms) return recheckSpotlight();
    clearTimeout(boundaryTimer);
    boundaryTimer = scheduleBoundary(spotClock, recheckSpotlight);
    reconcileSpotlight();
  }

  async function recheckSpotlight() {
    if (!spotClock || state.tab !== 'home' || pageHidden) return;
    clearTimeout(boundaryTimer);
    if (!detailSpotlight && serverNow(spotClock) >= spotClock.next_change_ms) disposeSpotlight();
    if (document.hidden || playbackSuspended || player.active || activeScope() !== app) return;
    const id = ++scheduleRequest, page = state.page, gen = cacheGen;
    const r = await api('/api/tv/home?tab=home&limit=4&offset=0', {retry: false});
    if (id !== scheduleRequest || state.page !== page || state.tab !== 'home' || pageHidden) return;
    if (playbackSuspended || player.active || document.hidden || activeScope() !== app) return;
    if (!r.ok || gen !== cacheGen) {
      if (serverNow(spotClock) >= spotClock.next_change_ms) {
        const now = serverNow(spotClock);
        applySpotlight({spotlight_clock: {now_ms: now, next_change_ms: now + 30000}});
      } else {
        boundaryTimer = scheduleBoundary(spotClock, recheckSpotlight, 30000);
        reconcileSpotlight();
      }
      return;
    }
    applySpotlight(r.data);
  }

  function renderHero(item) {
    const wasYielding = yielding;
    yielding = false;
    $('#hero').classList.toggle('hidden', !item);
    spotlightPalette($('#hero'), featured(item) ? spotlight : null);
    if (!item || state.heroItem === item) {
      if (!item && !detailSpotlight) pauseSpotlight(0);
      else if (spotlight && activeScope() === app) reconcileSpotlight();
      return;
    }
    state.heroItem = item;
    $('#hero').dataset.type = item.media_type;
    const art = heroArt(item);
    paintScene($('#hero-bg'), art);
    const media = item.media_type === 'tv' ? 'Series' : 'Movie';
    $('#hero-kicker').textContent = [media].concat((item.genres || []).slice(0, 2)).join('  ·  ');
    renderTitle($('#hero-logo-wrap'), art, art.logo === undefined && !!state.config?.tmdb);
    $('#hero-meta').innerHTML = metadata(item, false);
    $('#hero-overview').textContent = typo(item.overview);
    renderHeroActions(item);
    if (spotlight && activeScope() === app) {
      if (featured(item)) reconcileSpotlight();
      else if (!wasYielding) pauseSpotlight();
    }
  }

  // Keep the player's event bindings, but mount its video surface only after
  // the intro has released the TV's single decoder, even on an early open.
  const movieScreen = $('#screen');
  const player = window.createSpectrePlayer({
    api, icon, title: renderTitle, toast: showToast,
    linkProbeDelay() {
      // The player's first probe can fire while the intro is still playing.
      if (!launchRevealed && television && spotlight) return spotlightDelay;
      return probeAfter ? Math.max(0, probeAfter - performance.now()) : 0;
    },
    suspend() {
      playbackSuspended = true;
      if (!playbackDone) playbackDone = new Promise(resolve => { resumePage = resolve; });
      disposeSpotlight();
      cancelPreview();
      finishLaunchReveal();
      $('#player').prepend(movieScreen);
      clearBackdrops();
      clearScene($('#hero-bg'));
      clearScene($('#detail-backdrop'));
      if ($('#episodes-backdrop')) clearScene($('#episodes-backdrop'));
      releaseImages($('#hero-logo-wrap'));
      releaseImages($('#detail-logo-wrap'));
      // Drop decoded stills/posters without losing the origin button or selection.
      for (const img of $$('#app img[src]:not(.brand-s)')) {
        img.dataset.restoreSrc = img.getAttribute('src');
        img.removeAttribute('src');
      }
    },
    restore(session, payload) {
      movieScreen.remove();
      invalidateCatalog();
      if (!session.advancing) {
        invalidatePanels();
        for (const img of $$('img[data-restore-src]')) {
          img.src = img.dataset.restoreSrc;
          delete img.dataset.restoreSrc;
        }
        if (state.currentDetail) {
          renderDetailContent(state.currentDetail);
          if ($('#episodes-overlay') && !$('#episodes-overlay').classList.contains('hidden') && $('#episodes-backdrop')) {
            paintScene($('#episodes-backdrop'), state.currentDetail);
          }
        }
        if (isBrowse() && state.heroItem) {
          const art = heroArt(state.heroItem);
          paintScene($('#hero-bg'), art);
          renderTitle($('#hero-logo-wrap'), art);
        }
      }
      const item = session.item;
      // An extra has a position of its own: nothing of the film changes.
      const extra = item.media_type === 'bonus';
      if (extra && state.extras && state.currentDetail) loadExtras(state.currentDetail);
      const recorded = !extra && payload && payload.pos != null;
      let restoreFocusTarget = null;
      if (recorded) {
        state.playbackDirty = true;
        touched.set(mediaKey(item), item);
        const pct = 100 * payload.pos / session.play.duration;
        const length = session.play.duration, tv = item.media_type === 'tv', outro = session.play.segments?.outro;
        const pending = session.play.segments?.post_credit_scenes?.some(scene => payload.pos < scene.end);
        const played = payload.ended || (!pending && (pct >= (tv ? 90 : 92) ||
          (tv && ((outro && !outro.guess && payload.pos >= outro.start) || (length >= 1200 && length - payload.pos <= 150)))));
        const remainingMin = played ? 0 : Math.max(0, Math.ceil((session.play.duration - payload.pos) / 60));
        const fields = {played, played_pct: pct, resume_ticks: played ? 0 : Math.round(payload.pos*1e7), remaining_min: remainingMin};
        // Seen to the end, it is not the next one any more.
        if (played && tv) Object.assign(fields, {next_up: false, episode_label: `S${pad(session.body.season)} · E${pad(session.body.episode)}`});
        const same = m => m && mediaKey(m) === mediaKey(item) && (m.media_type !== 'tv' ||
          (m.season_number === session.body.season && m.episode_number === session.body.episode));
        const shelved = state.rows.flatMap(row => row.items || []);
        updateCards(same, fields);
        if (same(state.currentDetail)) {
          Object.assign(state.currentDetail, fields);
          // Resume goes on in the cut that was playing, also one picked by hand.
          const cut = (state.currentDetail.cuts || []).find(c => c.names.includes(session.play.cut));
          if (cut) state.cut = cut.id;
          updatePrimary(state.currentDetail);
          $('#detail-meta').innerHTML = metadata(state.currentDetail, true);
        }
        if (item.media_type === 'tv' && state.currentDetail && mediaKey(state.currentDetail) === mediaKey(item)
            && state.selectedSeason === session.body.season) {
          const epRow = $$('.episode-row').find(r => r.episode && r.episode.episode_number === session.body.episode);
          if (epRow) {
            Object.assign(epRow.episode, fields);
            const still = $('.ep-still', epRow);
            if (still) {
              const progress = $('.card-progress', still);
              if (progress) progress.remove();
              still.insertAdjacentHTML('beforeend', progressBar(epRow.episode));
            }
            updateEpisodeState(epRow);
            if (played && state.currentDetail.episode_number === session.body.episode) {
              const nextRow = $$('.episode-row').find(r => r.episode && r.episode.episode_number === session.body.episode + 1);
              if (nextRow && playable(nextRow.episode)) {
                state.currentDetail.episode_number = nextRow.episode.episode_number;
                state.currentDetail.episode_label = `S${pad(session.body.season)} · E${pad(nextRow.episode.episode_number)}`;
                state.currentDetail.next_up = !nextRow.episode.played;
                state.currentDetail.resume_ticks = 0;
                state.currentDetail.played = !!nextRow.episode.played;
                updateEpisodeState(nextRow);
                updatePrimary(state.currentDetail);
                $('#detail-meta').innerHTML = metadata(state.currentDetail, true);
                if (session.origin === epRow) restoreFocusTarget = nextRow;
              } else if (nextRow && state.seasonData?.episodes.every(ep => !ep.is_aired || ep.played)) {
                // The next one is not out: this one stays on the button, beside the day of the next.
                for (const media of [state.currentDetail, state.heroItem, ...shelved, ...$$('[data-type][data-id]').map(card => card.media)]) {
                  if (same(media)) media.next_air_date = nextRow.episode.air_date;
                }
                $('#detail-meta').innerHTML = metadata(state.currentDetail, true);
                if (same(state.heroItem)) $('#hero-meta').innerHTML = metadata(state.heroItem, false);
              }
            }
            if (state.seasonData && state.seasonData.episodes) updateSeasonSummary(state.seasonData.episodes);
          }
        }
      }
      if (session.advancing) return;
      // After several episodes in a row, land on the one that was playing, not on the first one launched.
      if (!restoreFocusTarget && session.origin?.episode) {
        restoreFocusTarget = $('.episode-row.current-episode') || $$('.episode-row').find(r => r.episode?.episode_number === session.body.episode);
      }
      playbackSuspended = false;
      resumePage?.();
      playbackDone = resumePage = null;
      const focusTarget = visible(restoreFocusTarget) ? restoreFocusTarget
        : visible(session.origin) ? session.origin
        : $$('#detail-actions .focusable', activeScope()).find(visible) || activeScope().querySelector('.focusable');
      setFocus(focusTarget, restoreFocusTarget != null);
      resumeAfterOverlay();
      if (!document.hidden && state.tab !== 'settings') pollDownloads();
      if (state.playbackDirty && activeScope().id === 'app' && ['home', 'movies', 'series', 'mylist', 'search'].includes(state.tab)) {
        scheduleContinueRefresh();
      }
    }
  });
  movieScreen.remove();
  if (window.spectrePlayerShutdown) {
    const shutdown = window.spectrePlayerShutdown;
    window.spectrePlayerShutdown = () => { shutdownSpotlight(); return shutdown(); };
  }

  function renderHeroActions(item) {
    const actions = $('#hero-actions');
    actions.innerHTML = '';
    const future = !playable(item);
    actions.appendChild(future ? watchButton(item, true) : playButton(item, true));
    actions.appendChild(button('btn-secondary', icon('info') + 'More info', () => openDetail(item)));
    if (!future) actions.appendChild(watchButton(item));
    const withSound = featured(item) && !!spotlight.audio;
    actions.classList.toggle('with-sound', withSound);
    if (withSound) {
      muteButton ||= soundButton('hero-spotlight-mute');
      actions.appendChild(muteButton);
      showMute(spotMuted);
    }
  }

  function playLabel(item, showEp = false) {
    const epTag = showEp && item.media_type === 'tv' && item.season_number && item.episode_number
      ? ` S${pad(item.season_number)}·E${pad(item.episode_number)}` : '';
    return icon('play') + (inProgress(item) ? 'Resume' : seen(item) ? 'Watch again' : 'Play') + epTag;
  }

  function playButton(item, showEp = false) {
    return button('btn-primary play-action',
      playLabel(item, showEp), b => watch(item, b));
  }

  function watch(item, btn, options = {}) {
    if (player.active) return;
    const tv = item.media_type === 'tv';
    const season = tv ? options.season || item.season_number || 1 : null;
    const episode = tv ? options.episode || (season === item.season_number && item.episode_number) || 1 : null;
    const target = tv && item === state.currentDetail && listed(season, episode);
    if (target ? !playable(target) : !(options.local ?? playable(item))) return;
    const cut = chosenCut(item);
    const local = cut ? cut.on_disk : !arriving((target || item).status || target?.play?.state);
    player.open(item, {...options, local, season, episode, ...(cut && {cut: cut.id})}, btn);
  }

  async function toggleWatchlist(item) {
    const r = await api('/api/tv/watchlist', {
      method: 'POST',
      body: {
        media_type: item.media_type,
        tmdb_id: item.id,
        title: item.title,
        poster: item.poster || '',
        backdrop: item.backdrop || '',
      },
    });
    if (!r.ok) {
      showToast(r.data.error || 'Could not update My List', 'err');
      return null;
    }
    showToast(r.data.in_watchlist ? `Added ${item.title} to My List` : `Removed ${item.title} from My List`);
    invalidateCatalog();
    state.listDirty = true;
    return r.data.in_watchlist;
  }

  async function sendReaction(item, reaction) {
    const next = item.reaction === reaction ? 'none' : reaction;
    const r = await api('/api/tv/react', {
      method: 'POST',
      body: {
        media_type: item.media_type,
        tmdb_id: item.id,
        reaction: next,
        genre_ids: item.genre_ids || [],
        title: item.title || '',
      },
    });
    if (!r.ok) {
      showToast(r.data.error || 'Could not save reaction', 'err');
      return null;
    }
    invalidateCatalog();
    item.reaction = r.data.reaction;
    const labels = {
      love: 'Loved it. We’ll suggest more like this.',
      like: 'Liked. We’ll suggest more like this.',
      dislike: 'We’ll suggest fewer titles like this.',
    };
    showToast(labels[r.data.reaction] || 'Reaction removed');
    return r.data.reaction;
  }

  // The detail and season counters invalidate slow replies after Back,
  // a related title, or a rapid change of season.
  // On the TV a film on the disk is started ahead, silently: the one under the focus, once it stays there.
  let holdTimer;
  function holdFocused(el) {
    clearTimeout(holdTimer);
    const item = state.currentDetail, main = el.id === 'detail-play';
    if (!television || !item || (!main && !el.episode)) return;
    const tv = item.media_type === 'tv';
    const season = tv ? main ? item.season_number || 1 : state.selectedSeason : undefined;
    const episode = tv ? main ? item.episode_number || 1 : el.episode.episode_number : undefined;
    const ep = el.episode || listed(season, episode);
    const cut = chosenCut(item);
    if (cut ? !cut.on_disk : !playable(ep || item) || arriving((ep || item).status || ep?.play?.state)) return;
    holdTimer = setTimeout(() => {
      if (state.focusedEl === el && item === state.currentDetail && !player.active && !trailer && !detailSpotlight && !document.hidden) {
        player.hold(item, {season, episode, local: true, ...(cut && {cut: cut.id})});
      }
    }, 600);
  }

  async function openDetail(preview, restore = {}) {
    player.release();
    clearTimeout(trailerTimer);
    if (state.currentDetail) {
      if (state.detailStack.length >= 12) state.detailStack.shift();
      state.detailStack.push({ item: state.currentDetail, season: state.selectedSeason,
        spotlight: detailSpotlight, spotlight_clock: detailClock,
        related: $$('#detail-similar .focusable').indexOf(state.focusedEl), top: $('#detail-scroll').scrollTop });
    } else if (!restore.item) state.detailOrigin = state.focusedEl;
    clearDetailSpotlight();
    cancelPreview();
    invalidatePanels();
    const seq = ++state.detailSeq;
    ++state.seasonSeq;
    state.currentDetail = null;
    state.cut = null;
    renderCuts(null);
    state.selectedSeason = null;
    state.pendingEpisodeFocus = false;
    clearTimeout(state.seasonSwitchTimer);
    $('#episodes-overlay')?.classList.add('hidden');
    $('#detail-overlay').classList.remove('hidden');
    for (const list of $$('#detail-cast, #detail-similar, #season-tabs, #episodes-list')) releaseImages(list);
    if ($('#season-summary')) $('#season-summary').textContent = '';
    stopScroll($('#detail-scroll'));
    $('#detail-scroll').scrollTop = 0;
    for (const section of $$('.detail-section')) section.classList.add('hidden');
    $('#detail-lower-grid')?.classList.remove('has-both');
    $('#detail-actions').innerHTML = '';
    const morePanel = $('#detail-more-panel');
    if (morePanel) {
      morePanel.innerHTML = '';
      morePanel.hidden = true;
    }
    $('#library-notice').hidden = true;
    const path = `/api/tv/detail/${preview.media_type}/${preview.id}`;
    let r = restore.item ? { ok: true, data: restore } : cached(path);
    if (!r) {
      // Carry a matching live premiere through the network wait. Detail's own
      // response is authoritative, including a withdrawn or disliked title.
      if (featured(preview)) applyDetailSpotlight({spotlight, spotlight_clock: spotClock}, preview);
      else disposeSpotlight();
      renderDetailContent(heroArt(preview));
      $('#detail-overlay').classList.add('pending');
      // The main action is known from the card. A second OK while the page loads plays the title, it never closes it.
      const primary = playable(preview) ? playButton(preview, true) : watchButton(preview, true);
      $('#detail-actions').appendChild(primary);
      setFocus(primary, false);
      r = await readCatalog(path);
    }
    if (playbackDone) await playbackDone;
    if (seq !== state.detailSeq) return;
    $('#detail-overlay').classList.remove('pending');
    if (!r.ok || !r.data?.item) {
      clearDetailSpotlight();
      disposeSpotlight();
      const origin = state.detailOrigin;
      const retry = button('btn-primary', 'Try again', () => { openDetail(preview); state.detailOrigin = origin; });
      $('#detail-actions').replaceChildren(retry);
      setFocus(retry, false);
      showToast('Could not load title details.', 'err');
      return;
    }
    // One series can have multiple in-progress episodes. Never mutate the
    // cached show with the position of a particular continue-watching card.
    invalidatePanels();
    const item = { ...r.data.item };
    if (preview.awaiting_video) item.awaiting_video = true;
    // A remote next-up card can have zero progress and a different target
    // from the cached show, even when other episodes are in the library.
    // The card of an episode already seen gives way when the show has one to go on with.
    if ((!seen(preview) || seen(item)) && (inProgress(preview) || (preview.episode_number && (preview.available || preview.next_up ||
        preview.episode_number > 1 || preview.season_number > 1)))) {
      for (const key of ['available', 'status', 'download_progress', 'played', 'resume_ticks', 'played_pct', 'next_up', 'episode_label', 'season_number', 'episode_number']) {
        if (preview[key] != null) item[key] = preview[key];
      }
    }
    state.currentDetail = item;
    const seasons = item.seasons || [];
    const initial = seasons.find(s => s.season_number === (restore.season || item.season_number)) || seasons[0];
    state.selectedSeason = initial ? initial.season_number : null;
    renderDetailContent(item);
    renderDetailButtons(item);
    applyDetailSpotlight(r.data, item);
    if (trailerKeys(item).length) trailerTimer = setTimeout(() => prepareTrailer(item), 800);
    // The first OK must see the final play action and the selected season.
    const whole = !television || restore.related >= 0;
    const interrupted = async () => {
      await breath();
      if (playbackDone) await playbackDone;
      return seq !== state.detailSeq;
    };
    if (state.selectedSeason) renderSeasonsUI(item);
    loadSelection(item);
    if (arriving(item.status)) pollDownloads();
    if (!whole) {
      setFocus($$('#detail-actions .focusable').find(visible) || $('#detail-back'));
      if (await interrupted()) return;
    }
    const hasCast = !!(item.cast && item.cast.length);
    const hasSimilar = !!(item.similar && item.similar.length);
    const lowerGrid = $('#detail-lower-grid');
    if (lowerGrid) lowerGrid.classList.toggle('has-both', hasCast && hasSimilar);
    if (hasSimilar) {
      $('#detail-similar-section').classList.remove('hidden');
      const grid = $('#detail-similar');
      fillCards(grid, item.similar);
      invalidatePanels();
    }
    if (hasSimilar && !whole && hasCast && await interrupted()) return;
    if (hasCast) {
      $('#detail-cast-section').classList.remove('hidden');
      const cast = $('#detail-cast');
      cast.innerHTML = '';
      for (const c of item.cast.slice(0, 12)) {
        cast.appendChild(button('cast-card', `<span class="portrait">${esc(c.name.charAt(0))}${artwork(c.photo, 'cast-photo')}</span>
          <span class="cast-meta"><span class="cast-name">${esc(c.name)}</span><span class="cast-char">${esc(c.character)}</span></span>`, () => searchActor(c.name)));
      }
    }
    if (restore.related >= 0) {
      $('#detail-scroll').scrollTop = restore.top;
      setFocus($$('#detail-similar .focusable')[restore.related] || $('#detail-back'));
    } else if (whole) setFocus($$('#detail-actions .focusable').find(visible) || $('#detail-back'));
    else invalidatePanels();
  }

  function renderDetailContent(item) {
    paintScene($('#detail-backdrop'), item);
    renderTitle($('#detail-logo-wrap'), item, item.logo === undefined && !!state.config?.tmdb);
    $('#detail-overlay').setAttribute('aria-label', item.title);
    $('#detail-tagline').textContent = typo(item.tagline);
    $('#detail-meta').innerHTML = metadata(item, true);
    $('#detail-overview').textContent = typo(item.overview) || 'No synopsis available.';
    const credits = [];
    if (item.director) credits.push(`<strong>${item.media_type === 'tv' ? 'Created by' : 'Directed by'}</strong> ${esc(item.director)}`);
    if (item.cast && item.cast.length) credits.push(`<strong>Starring</strong> ${esc(item.cast.slice(0, 4).map(c => c.name).join(', '))}`);
    $('#detail-credits-line').innerHTML = credits.join(' &nbsp; · &nbsp; ');
  }

  function searchActor(name) {
    if (!name) return;
    state.detailStack = [];
    closeDetail();
    state.activeGenre = null;
    state.searchType = 'all';
    switchTab('search');
    const field = $('#search-input');
    field.value = name;
    setFocus(field, false);
    runSearch(name, true);
  }

  async function updateProgress(item, action, opts = {}) {
    player.release();       // It was started at the position that changes here.
    const body = { media_type: item.media_type, tmdb_id: item.id, action };
    const scope = opts.scope;
    if (item.media_type === 'tv' && action !== 'dismiss' && scope !== 'series') {
      body.season = opts.season || item.season_number || state.selectedSeason || 1;
      if (scope !== 'season') {
        if (opts.episode) body.episode = opts.episode;
        else if (item.episode_number) body.episode = item.episode_number;
      }
    }
    const r = await api('/api/tv/progress', { method: 'POST', body });
    if (!r.ok) {
      showToast(r.data.error || 'Could not update progress.', 'err');
      return false;
    }
    invalidateCatalog();
    state.playbackDirty = true;
    touched.set(mediaKey(item), item);
    if (action === 'dismiss') {
      item.resume_ticks = 0;
      item.next_up = false;
      if (item.media_type === 'movie') {
        item.played = false;
        item.played_pct = 0;
        item.remaining_min = 0;
      }
      if (!opts.silent) showToast('Removed from Continue Watching.');
    } else if (action === 'watched') {
      item.played = true;
      item.resume_ticks = 0;
      item.played_pct = 100;
      item.remaining_min = 0;
      item.next_up = false;
      if (body.episode) item.episode_label = `S${pad(body.season)} · E${pad(body.episode)}`;
      if (!opts.silent) {
        showToast(item.media_type === 'tv' && body.episode
          ? `S${pad(body.season)}·E${pad(body.episode)} marked as watched.` : 'Marked as watched.');
      }
    } else if (scope === 'series') {
      item.played = false;
      item.resume_ticks = 0;
      item.played_pct = 0;
      item.remaining_min = 0;
      item.next_up = false;
      item.has_progress = false;
      item.season_has_progress = [];
      item.season_number = 1;
      item.episode_number = 1;
      item.episode_label = 'S01 · E01';
      if (!opts.silent) showToast('Series progress reset.');
    } else if (scope === 'season') {
      item.played = false;
      item.resume_ticks = 0;
      item.played_pct = 0;
      item.remaining_min = 0;
      item.next_up = false;
      item.season_number = body.season;
      item.episode_number = 1;
      item.episode_label = 'S' + pad(body.season) + ' · E01';
      if (Array.isArray(item.season_has_progress)) {
        item.season_has_progress = item.season_has_progress.filter(s => s !== body.season);
        item.has_progress = item.season_has_progress.length > 0;
      }
      if (!opts.silent) showToast(`Season ${body.season} progress reset.`);
    } else {
      item.played = false;
      item.resume_ticks = 0;
      item.played_pct = 0;
      item.remaining_min = 0;
      if (!opts.silent) showToast('Marked as unwatched.');
    }
    return true;
  }

  // A series may start halfway through a season. Never reset progress before
  // checking that the first episode of the requested restart is playable.
  async function canRestart(item, season) {
    let first = listed(season, 1);
    if (!first) {
      const result = await readCatalog('/api/tv/season/' + item.id + '/' + season);
      if (item !== state.currentDetail) return false;
      first = result.data.season?.episodes?.find(ep => ep.episode_number === 1);
    }
    if (playable(first)) return true;
    showToast('The first episode is not in your library.');
    return false;
  }

  function renderDetailButtons(item) {
    const box = $('#detail-actions');
    const more = $('#detail-more-panel');
    box.innerHTML = '';
    if (more) {
      more.innerHTML = '';
      more.hidden = true;
    }
    const play = playButton(item, true);
    play.id = 'detail-play';
    box.appendChild(play);
    if (comingSoon(item)) box.appendChild(watchButton(item));
    if (item.media_type === 'tv' && item.seasons && item.seasons.length) {
      box.appendChild(button('btn-secondary', icon('list') + 'Episodes', () => openEpisodesOverlay(item), 'detail-episodes-btn'));
    }
    if (!comingSoon(item)) box.appendChild(watchButton(item));
    if (trailerKeys(item).length) {
      const preview = button('btn-secondary', icon('trailer') + 'Trailer', () => openTrailer(item), 'detail-trailer');
      let warmed = false;
      for (const type of ['focus', 'pointerenter']) {
        preview.addEventListener(type, () => { if (!warmed) { warmed = true; askTrailer(item, 'started'); } });
      }
      box.appendChild(preview);
    }
    for (const [code, tip] of [['like', 'Like'], ['love', 'Love'], ['dislike', 'Not for me']]) {
      const btn = button('btn-react', icon(code), () => runBusy(box, async () => {
        const reaction = await sendReaction(item, code);
        if (item !== state.currentDetail) return;
        if (reaction === 'dislike') {
          if (featured(item)) applySpotlight({spotlight_clock: spotClock});
          if (detailSpotlight) applyDetailSpotlight({spotlight_clock: detailClock}, item);
        } else if (reaction && !detailSpotlight && detailClock) recheckDetailSpotlight();
        for (const b of $$('.btn-react', box)) b.setAttribute('aria-pressed', String(b.dataset.reaction === item.reaction));
      }));
      btn.dataset.reaction = code;
      btn.title = tip;
      btn.setAttribute('aria-label', tip);
      btn.setAttribute('aria-pressed', String(item.reaction === code));
      box.appendChild(btn);
    }
    const moreBtn = button('btn-icon', '<svg class="icon" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="5" cy="12" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="19" cy="12" r="2"/></svg>', () => {
      if (!more) return;
      const open = more.hidden;
      more.hidden = !open;
      moreBtn.setAttribute('aria-expanded', String(open));
      if (open) positionDetailMorePanel();
      invalidatePanels();
      if (open) {
        const first = $$('.focusable', more).find(visible);
        if (first) setFocus(first, !television);
      } else {
        setFocus(moreBtn, false);
      }
    }, 'detail-more-btn');
    moreBtn.title = 'More options';
    moreBtn.setAttribute('aria-label', 'More options');
    moreBtn.setAttribute('aria-expanded', 'false');
    box.appendChild(moreBtn);

    const target = more || box;
    if (item.media_type === 'movie' && playable(item) && inProgress(item)) {
      target.appendChild(button('btn-secondary btn-compact', icon('restart') + 'Start over', b => runBusy(b, async () => {
        const ok = await updateProgress(item, 'unwatched', { silent: true });
        if (!ok || item !== state.currentDetail) return;
        closeMorePanel();
        updatePrimary(item);
        watch(item, $('#detail-play'));
      }), 'detail-restart-btn'));
    } else if (item.media_type === 'tv' && playable(item) && seriesHasProgress(item)) {
      const curSeason = item.season_number || state.selectedSeason || 1;
      if ((item.seasons && item.seasons.length > 1) ||
          (Array.isArray(item.season_has_progress) && item.season_has_progress.includes(curSeason))) {
        target.appendChild(button('btn-secondary btn-compact', icon('restart') + `Restart season ${curSeason}`, b => runBusy(b, async () => {
          if (!await canRestart(item, curSeason)) return;
          const ok = await updateProgress(item, 'unwatched', { season: curSeason, scope: 'season', silent: true });
          if (!ok || item !== state.currentDetail) return;
          closeMorePanel();
          $('#detail-meta').innerHTML = metadata(item, true);
          updatePrimary(item);
          if (state.selectedSeason === curSeason) loadEpisodes(item, curSeason, state.seasonSeq);
          watch(item, $('#detail-play'), {season: curSeason, episode: 1});
        }), 'detail-restart-season-btn'));
      }
      target.appendChild(button('btn-secondary btn-compact', icon('restart') + 'Restart series', b => runBusy(b, async () => {
        if (!await canRestart(item, 1)) return;
        const ok = await updateProgress(item, 'unwatched', { scope: 'series', silent: true });
        if (!ok || item !== state.currentDetail) return;
        closeMorePanel();
        state.selectedSeason = 1;
        if (item.seasons && item.seasons.length) renderSeasonsUI(item);
        $('#detail-meta').innerHTML = metadata(item, true);
        loadSelection(item);
        watch(item, $('#detail-play'), {season: 1, episode: 1});
      }), 'detail-restart-series-btn'));
    }
    const watchedLabel = () => icon(item.played ? 'close' : 'check') + (item.played ? 'Mark as unwatched' : 'Mark as watched');
    const watchedBtn = button('btn-secondary btn-compact', watchedLabel(), b => runBusy(b, async () => {
      const nextAction = item.played ? 'unwatched' : 'watched';
      const ok = await updateProgress(item, nextAction);
      if (!ok || item !== state.currentDetail) return;
      b.innerHTML = watchedLabel();
      $('#detail-meta').innerHTML = metadata(item, true);
      updatePrimary(item);
      if (state.selectedSeason) loadEpisodes(item, state.selectedSeason, state.seasonSeq);
    }), 'detail-watched-btn');
    watchedBtn.hidden = comingSoon(item);
    target.appendChild(watchedBtn);
    if (inProgress(item) || item.next_up) {
      target.appendChild(button('btn-secondary btn-compact', icon('close') + 'Remove from Continue Watching', b => runBusy(b, async () => {
        const ok = await updateProgress(item, 'dismiss');
        if (!ok || item !== state.currentDetail) return;
        b.hidden = true;
        updatePrimary(item);
      }), 'detail-dismiss-btn'));
    }
  }

  function positionDetailMorePanel() {
    const more = $('#detail-more-panel');
    const moreBtn = $('#detail-more-btn');
    if (!more || !moreBtn || more.hidden) return;
    const wrap = more.parentElement;
    const wrapW = (wrap && wrap.clientWidth) || (window.innerWidth || 1920) - 160;
    const btnLeft = moreBtn.offsetLeft || 0;
    const btnTop = moreBtn.offsetTop || 0;
    const btnW = moreBtn.offsetWidth || 48;
    const btnH = moreBtn.offsetHeight || 48;
    const panelW = more.offsetWidth || 0;
    const panelH = more.offsetHeight || 0;
    const gap = 12;
    if (panelW && btnLeft + btnW + gap + panelW <= wrapW) {
      more.dataset.side = 'right';
      more.style.left = (btnLeft + btnW + gap) + 'px';
      more.style.top = Math.round(btnTop + btnH - panelH) + 'px';     // Grows over the artwork, never over the rows below.
    } else {
      more.dataset.side = 'below';
      const clampedLeft = Math.max(0, Math.min(btnLeft, Math.max(0, wrapW - panelW)));
      more.style.left = clampedLeft + 'px';
      more.style.top = (btnTop + btnH + 10) + 'px';
    }
  }

  // A film kept in several cuts: the one picked on its page, or the one the server would open.
  function chosenCut(item) {
    const cuts = (item && item === state.currentDetail && item.cuts) || [];
    return cuts.find(c => c.id === state.cut) || cuts.find(c => c.selected);
  }

  function renderCuts(item) {
    const row = $('#detail-cuts');
    const cuts = (item && item.cuts) || [];
    const chosen = chosenCut(item);
    const shown = JSON.stringify([cuts, chosen && chosen.id, !!item && !!item.bonus && item.id]);
    if (row.shown === shown) return;
    row.shown = shown;
    const focused = state.focusedEl && row.contains(state.focusedEl) && state.focusedEl.dataset.cut;
    row.hidden = cuts.length < 2;
    // Beside the cuts and not one of them: it opens a list and changes nothing to what the main button plays.
    const bonus = $('#detail-bonus');
    bonus.hidden = !item || !item.bonus;
    bonus.innerHTML = icon('list') + 'Extras' + icon('next');
    bonus.onclick = () => openExtras(item);
    $('#detail-choices').hidden = row.hidden && bonus.hidden;
    if (!row.hidden) $('#detail-meta').innerHTML = metadata(item, true);       // The running time is that of the cut picked.
    const usual = cuts.find(c => c.id === 'cinema')?.runtime;
    row.replaceChildren(...(row.hidden ? [] : cuts.map(cut => {
      const more = usual && cut.runtime && cut.runtime - usual;
      const notes = [fmtRuntime(cut.runtime), more && `${more > 0 ? '+' : '−'}${fmtRuntime(Math.abs(more))}`, cut.note].filter(Boolean);
      const chip = button('filter-chip cut-chip', `<span class="cut-name">${esc(cut.label)}${icon('check')}</span>` +
        (notes.length ? `<span class="cut-note">${esc(notes.join(' · '))}</span>` : ''), () => pickCut(item, cut));
      chip.dataset.cut = cut.id;
      chip.classList.toggle('active', cut === chosen);
      chip.setAttribute('role', 'radio');
      chip.setAttribute('aria-checked', String(cut === chosen));
      return chip;
    })));
    if (focused) setFocus(Array.from(row.children).find(chip => chip instanceof HTMLElement && chip.dataset.cut === focused) || $('#detail-play'), false);
  }

  // What comes with a film has a list of its own.
  function openExtras(item) {
    if (item !== state.currentDetail || player.active) return;
    pauseSpotlight(0);
    $('#toast').classList.add('hidden');
    state.extrasOrigin = state.focusedEl;
    state.extras = {items: null, error: ''};
    $('#extras-overlay').classList.remove('hidden');
    $('#extras-title').textContent = item.title;
    renderExtras(item);
    loadExtras(item);
  }

  async function loadExtras(item) {
    const asked = state.extras;
    const r = await api(`/api/tv/bonus/${item.id}`);
    if (playbackDone) await playbackDone;
    if (asked !== state.extras || item !== state.currentDetail) return;
    if (r.ok) Object.assign(asked, {items: r.data.items, error: ''});
    else if (!asked.items) asked.error = r.data.error || 'Extras are unavailable right now.';
    if (activeScope().id === 'extras-overlay') renderExtras(item);
  }

  function renderExtras(item) {
    invalidatePanels();
    const list = $('#extras-list');
    const focused = list.contains(state.focusedEl) && state.focusedEl.dataset.extra;
    const {items, error} = state.extras;
    $('#extras-subtitle').textContent = items && items.length ? `${items.length} video${items.length > 1 ? 's' : ''} besides the film` : '';
    list.innerHTML = '';
    let section = '';
    (items || []).forEach((extra, idx) => {
      if (extra.section !== section) {
        section = extra.section;
        const heading = document.createElement('p');
        heading.className = 'extras-section';
        heading.textContent = section;
        list.appendChild(heading);
      }
      const label = inProgress(extra) ? 'Resume' : extra.played ? 'Watch again' : 'Play';
      const row = button('extra-item', `
        <span class="extra-rank">${pad(idx + 1)}</span>
        <span class="extra-name">${esc(extra.title)}</span>
        <span class="extra-play">${icon('play')} ${label}</span>${progressBar(extra)}`, b => {
        if (player.active) return;
        ++state.pollSeq;
        player.open({media_type: 'bonus', id: item.id, episode_number: extra.id, title: extra.title, film: item.title,
          year: item.year, imdb_id: item.imdb_id}, {local: true}, b);
      });
      row.dataset.extra = String(extra.id);
      row.setAttribute('aria-label', `${label} the extra ${extra.title}`);
      list.appendChild(row);
    });
    if (!items || !items.length) list.textContent = error || (items ? 'No extras.' : 'Loading…');
    const rows = Array.from(list.children).filter(el => el instanceof HTMLElement && el.dataset.extra);
    setFocus(rows.find(el => el.dataset.extra === focused) || rows[0] || $('#extras-close'), !!focused);
  }

  function closeExtras() {
    stopScroll($('#extras-list'));
    $('#extras-overlay').classList.add('hidden');
    state.extras = null;
    setFocus(visible(state.extrasOrigin) ? state.extrasOrigin : $$('#detail-actions .focusable').find(visible), false);
    resumeAfterOverlay();
    return null;
  }

  function pickCut(item, cut) {
    if (item !== state.currentDetail || player.active) return;
    if (cut !== chosenCut(item)) {
      state.cut = cut.id;
      player.release();       // It was started ahead for the other cut.
      updatePrimary(item);
    }
    setFocus($('#detail-play'), false);     // OK once more, and it plays.
  }

  function updatePrimary(item) {
    invalidatePanels();
    renderCuts(item);
    const play = $('#detail-play');
    const list = $('#detail-actions .watch');
    const first = item.media_type === 'tv' && listed(item.season_number || 1, item.episode_number || 1);
    if (first) {
      item.available = playable(first);
      item.status = first.status || first.play?.state;
      item.download_progress = first.download_progress;
    }
    const future = comingSoon(item);
    const gone = nowhere(item);
    const aired = state.seasonData && state.seasonData.itemId === item.id ? state.seasonData.episodes.filter(ep => ep.is_aired) : [];
    const others = aired.some(playable);
    // The word changes under the eyes: the buttons beside it stay where they are.
    if (gone !== !!play.disabled) play.style.minWidth = gone && play.offsetWidth ? play.offsetWidth + 'px' : '';
    play.hidden = future && !gone;
    play.innerHTML = gone ? icon('close') + 'Not in your library' : playLabel(item, true);
    play.disabled = gone;
    play.classList.toggle('unavailable', gone);
    play.classList.toggle('focusable', !gone);
    play.classList.toggle('btn-secondary', gone);
    play.classList.toggle('btn-primary', !gone);
    const watchedBtn = $('#detail-watched-btn');
    if (watchedBtn) {
      watchedBtn.hidden = future;
      watchedBtn.innerHTML = icon(item.played ? 'close' : 'check') + (item.played ? 'Mark as unwatched' : 'Mark as watched');
    }
    const dismissBtn = $('#detail-dismiss-btn');
    if (dismissBtn) dismissBtn.hidden = future || (!inProgress(item) && !item.next_up);
    const restartBtn = $('#detail-restart-btn');
    if (restartBtn) restartBtn.hidden = future || gone || !inProgress(item);
    const restartSeasonBtn = $('#detail-restart-season-btn');
    if (restartSeasonBtn) restartSeasonBtn.hidden = future || gone || !seriesHasProgress(item);
    const restartSeriesBtn = $('#detail-restart-series-btn');
    if (restartSeriesBtn) restartSeriesBtn.hidden = future || gone || !seriesHasProgress(item);
    const more = $('#detail-more-panel');
    const moreBtn = $('#detail-more-btn');
    if (more && moreBtn) {
      const hasMoreItems = Array.from(more.children).some(el => !el.hidden);
      moreBtn.hidden = !hasMoreItems;
      if (!hasMoreItems) {
        more.hidden = true;
        moreBtn.setAttribute('aria-expanded', 'false');
      } else if (!more.hidden) {
        positionDetailMorePanel();
      }
    }
    const notice = $('#library-notice');
    notice.hidden = !gone;
    if (gone) notice.textContent = item.media_type === 'movie'
      ? 'Add this movie to your library to watch it.'
      : others ? 'Choose an available episode.' : 'Add episodes to your library to watch them.';
    // Lead with Episodes when a different episode is playable.
    const episodes = $('#detail-episodes-btn');
    const lead = gone && others && episodes || list;
    for (const btn of [list, episodes]) {
      const primary = btn === lead && (future || gone);
      btn?.classList.toggle('btn-primary', primary);
      btn?.classList.toggle('btn-secondary', !primary);
    }
    if (!player.active && activeScope().id === 'detail-overlay' && state.focusedEl &&
        (state.focusedEl.hidden || state.focusedEl.disabled)) {
      setFocus(visible(play) ? play : lead, false);
    }
  }

  function loadSelection(item) {
    const seq = ++state.seasonSeq;
    const season = state.selectedSeason;
    state.seasonData = null;
    updatePrimary(item);
    if (season) loadEpisodes(item, season, seq);
  }

  function selectSeason(item, seasonNum, { focusEp = false } = {}) {
    clearTimeout(state.seasonSwitchTimer);
    if (!item || !seasonNum) return;
    if (state.selectedSeason === seasonNum) {
      if (focusEp) {
        const ep = preferredEpisode();
        if (ep) setFocus(ep);
        else state.pendingEpisodeFocus = true;
      }
      return;
    }
    state.selectedSeason = seasonNum;
    state.pendingEpisodeFocus = !!focusEp;
    const tabs = $('#season-tabs');
    for (const x of $$('.season-btn', tabs)) {
      const on = Number(x.dataset.season) === seasonNum;
      x.classList.toggle('active', on);
      x.setAttribute('aria-pressed', String(on));
    }
    const heading = $('#episodes-season-heading');
    if (heading) heading.textContent = 'Season ' + Number(seasonNum);
    loadSelection(item);
  }

  function openEpisodesOverlay(item) {
    if (!item || !item.seasons || !item.seasons.length) return;
    pauseSpotlight(.07);
    closeMorePanel();
    state.episodesOrigin = state.focusedEl;
    const ov = $('#episodes-overlay');
    if (!ov) return;
    ov.classList.remove('hidden');
    // The strip of seasons is horizontal on a phone, and could not be measured while hidden.
    const season = $('.season-btn.active', $('#season-tabs')), strip = $('#season-tabs');
    if (!television && season) strip.scrollLeft = Math.max(0, season.offsetLeft - (strip.clientWidth - season.offsetWidth) / 2);
    if ($('#episodes-backdrop')) paintScene($('#episodes-backdrop'), item);
    if ($('#episodes-show-title')) $('#episodes-show-title').textContent = item.title || '';
    if ($('#episodes-season-heading')) {
      $('#episodes-season-heading').textContent = state.selectedSeason ? 'Season ' + Number(state.selectedSeason) : '';
    }
    invalidatePanels();
    const list = $('#episodes-list');
    const cur = preferredEpisode(list);
    const activeSeason = $('.season-btn.active', $('#season-tabs')) || $('.season-btn', $('#season-tabs'));
    if (list && cur) {
      state.pendingEpisodeFocus = false;
      scrollEpisodeIntoView(list, cur);
      setFocus(cur, false);
    } else {
      state.pendingEpisodeFocus = true;
      setFocus(activeSeason || $('#episodes-back'), false);
    }
  }

  function stopEpisodeScroll() {
    stopScroll($('#season-tabs'));
    stopScroll($('#episodes-list'));
  }

  function closeEpisodesOverlay() {
    stopEpisodeScroll();
    clearTimeout(state.seasonSwitchTimer);
    state.pendingEpisodeFocus = false;
    const ov = $('#episodes-overlay');
    if (ov) ov.classList.add('hidden');
    if ($('#episodes-backdrop')) clearScene($('#episodes-backdrop'));
    invalidatePanels();
    const origin = visible(state.episodesOrigin) ? state.episodesOrigin
      : $('#detail-episodes-btn') || $$('#detail-actions .focusable').find(visible) || $('#detail-back');
    state.episodesOrigin = null;
    setFocus(origin, false);
    resumeAfterOverlay();
  }

  function renderSeasonsUI(item) {
    const tabs = $('#season-tabs');
    stopScroll(tabs);
    tabs.innerHTML = '';
    for (const s of item.seasons) {
      const count = s.episode_count ? `<span class="season-count">${Number(s.episode_count)} ep.</span>` : '';
      const b = button('season-btn', `<span>Season ${Number(s.season_number)}</span>${count}`, () => {
        selectSeason(item, s.season_number, { focusEp: state.selectedSeason === s.season_number });
      });
      b.dataset.season = String(s.season_number);
      b.classList.toggle('active', s.season_number === state.selectedSeason);
      b.setAttribute('aria-pressed', String(s.season_number === state.selectedSeason));
      tabs.appendChild(b);
    }
    const heading = $('#episodes-season-heading');
    if (heading && state.selectedSeason) heading.textContent = 'Season ' + Number(state.selectedSeason);
    const active = $('.active', tabs);
    if (active && tabs.firstElementChild) tabs.scrollTop = Math.max(0, active.offsetTop - tabs.firstElementChild.offsetTop);
  }

  function updateEpisodeState(row) {
    const ep = row.episode;
    const detail = state.currentDetail;
    const current = ep.is_aired && !ep.played && detail && state.selectedSeason === detail.season_number &&
      ep.episode_number === detail.episode_number;
    const absent = !!detail && nowhere(detail, ep);
    row.classList.toggle('current-episode', !!current);
    row.classList.toggle('absent', absent);
    const status = $('.ep-state', row);
    status.classList.toggle('watched', !!ep.played);
    status.classList.toggle('local', !ep.played && !inProgress(ep) && !!ep.available);
    if (arriving(ep.status || ep.play?.state)) {
      status.textContent = downloadLabel(ep);
    } else if (ep.played) {
      status.innerHTML = icon('check') + 'Watched';
    } else if (absent) {
      status.textContent = 'Not in your library';
    } else if (inProgress(ep)) {
      status.textContent = ep.remaining_min ? fmtRuntime(ep.remaining_min) + ' left' : 'In progress';
    } else if (ep.available) {
      status.textContent = current ? 'Up next · In library' : 'In library';
    } else if (current) {
      status.textContent = 'Up next';
    } else {
      status.textContent = '';
    }
  }

  function updateSeasonSummary(episodes) {
    const summaryEl = $('#season-summary');
    if (!summaryEl) return;
    if (!episodes || !episodes.length) {
      summaryEl.textContent = '';
      return;
    }
    const watched = episodes.filter(e => e.played).length;
    const total = `${episodes.length} episode${episodes.length > 1 ? 's' : ''}`;
    summaryEl.textContent = watched ? `${watched} of ${episodes.length} watched` : total;
  }

  let episodeRender = 0;
  async function addLater(episodes, add, current, start, end) {
    // Browsing season tabs often replaces the selection before any lower row can be seen.
    if (state.focusedEl?.dataset?.season && activeScope().id === 'episodes-overlay') {
      await new Promise(resolve => setTimeout(resolve, 360));
    }
    while (start || end < episodes.length) {
      await breath();
      if (playbackDone) await playbackDone;
      if (!current()) return;
      // Work outwards from the selected episode in both directions.
      for (let i = 0; i < 5 && (start || end < episodes.length); i++) {
        if (start && (i % 2 || end === episodes.length)) add(--start);
        else add(end++);
      }
      invalidatePanels();
    }
  }

  const fillerBadge = kind => kind ? `<span class="ep-filler">${kind === 'full' ? 'Filler' : 'Half filler'}</span>` : '';

  async function finishFillers(id, season, stored, current) {
    // A first lookup can take several seconds. Ask only for the labels, leaving focus, images and scroll alone.
    for (const delay of [750, 1500, 2500, 4000, 5000, 8000, 10000, 15000, 15000, 15000]) {
      await new Promise(resolve => setTimeout(resolve, delay));
      if (playbackDone) await playbackDone;
      if (!current()) return;
      if (document.hidden) continue;
      const r = await api(`/api/tv/fillers/${id}`, {retry: false, timeout: 3000});
      if (playbackDone) await playbackDone;
      if (!current()) return;
      if (!r.ok || !r.data.kinds) continue;
      // Rows built later and the next visit to this season use the same marks.
      for (const data of [state.seasonData, stored]) {
        data.fillers_pending = false;
        for (const ep of data.episodes) ep.filler = r.data.kinds[season + ':' + ep.episode_number] || null;
      }
      for (const row of $$('#episodes-list .episode-row')) {
        if (row.episode.filler) $('.ep-state', row).insertAdjacentHTML('beforebegin', fillerBadge(row.episode.filler));
      }
      return;
    }
  }

  async function loadEpisodes(item, season, seq) {
    const render = ++episodeRender;
    const current = () => state.seasonSeq === seq && episodeRender === render;
    invalidatePanels();
    const list = $('#episodes-list');
    stopScroll(list);
    const path = `/api/tv/season/${item.id}/${season}`;
    const hit = cached(path);
    if (!hit) {
      list.innerHTML = '<div class="loader late" role="status" aria-label="Loading episodes"></div>';
      list.scrollTop = 0;
    }
    const r = hit || await readCatalog(path);
    if (playbackDone) await playbackDone;
    if (!current()) return;
    state.seasonData = r.ok ? { ...r.data.season, itemId: item.id, episodes: (r.data.season.episodes || []).map(ep => ({...ep})) }
      : { episodes: [], is_season_unreleased: true };
    const episodes = state.seasonData.episodes;
    if (state.seasonData.fillers_pending && episodes.length) finishFillers(item.id, season, r.data.season, current);
    // A short season fits in the TV's layer budget. A long anime keeps the same list with offscreen rows skipped.
    list.classList.toggle('short-season', television && episodes.length <= 32);
    if (episodes.some(ep => arriving(ep.status))) pollDownloads();
    updateSeasonSummary(episodes);
    if (state.focusedEl?.id === 'detail-play') holdFocused(state.focusedEl);     // Now it is known whether that episode is here.
    updatePrimary(item);
    releaseImages(list);
    if (!episodes.length) list.textContent = r.ok ? 'No episodes in this season.' : 'Could not load episodes.';
    const fallbackBg = tmdbSize(item.backdrop_hd || item.backdrop || '', 'w500');
    let currentEl = null;
    // Leave cheap, equal-height spaces above a late resume point. Replacing them leaves
    // the scroll position untouched, even when the user has started moving again.
    const selected = season === item.season_number ? episodes.findIndex(ep => ep.is_aired &&
      ep.episode_number === item.episode_number && (!ep.played || (inProgress(item) && !ep.available))) : -1;
    const start = television ? Math.max(0, selected - 3) : 0;
    const end = television ? Math.min(episodes.length, Math.max(0, selected) + 7) : episodes.length;
    if (start) list.innerHTML = '<div class="episode-slot" aria-hidden="true"></div>'.repeat(start);
    const add = index => {
      const ep = episodes[index];
      if (season === item.season_number && ep.episode_number === item.episode_number && inProgress(item) && !ep.available) {
        // A file may be missing even though we still have a resume position.
        Object.assign(ep, {resume_ticks: item.resume_ticks, played_pct: item.played_pct, played: false});
      }
      const stillSrc = ep.still ? tmdbSize(ep.still, 'w500') : fallbackBg;
      const stillCls = ep.still ? 'still-img' : 'still-img still-fallback';
      const airLabel = shortDate(ep.air_date);
      const dated = !ep.is_aired && airLabel;
      const copy = typo(ep.overview).trim() || (ep.is_aired ? 'Synopsis coming soon.' : (airLabel ? `Airs ${airLabel}.` : 'Coming soon.'));
      const rightMeta = ep.runtime ? fmtRuntime(ep.runtime) : (dated && ep.overview ? airLabel : '');
      const html = `
        <span class="ep-still">${stillSrc ? artwork(stillSrc, stillCls) : ''}
          ${playable(ep) ? '<span class="ep-badge">' + icon('play') + '</span>' : ep.is_aired || (dated && !ep.overview) ? '' : `<span class="ep-upcoming-pill">${esc(airLabel || 'Coming soon')}</span>`}
          ${progressBar(ep)}</span>
        <span class="episode-copy">
          <span class="ep-heading">
            <strong class="ep-title">${Number(ep.episode_number)}. ${esc(typo(ep.name))}</strong>
            <span class="ep-meta-right">${fillerBadge(ep.filler)}<span class="ep-state"></span>${rightMeta ? `<span class="ep-runtime">${esc(rightMeta)}</span>` : ''}</span>
          </span>
          <span class="ep-overview${ep.overview ? '' : ' ep-upcoming-copy'}">${esc(copy)}</span>
        </span>`;
      let row;
      if (playable(ep)) {
        row = button('episode-row', html, b => watch(item, b, {
          season, episode: ep.episode_number, name: ep.name, local: ep.available
        }));
      } else {
        // The remote can scroll past missing and future episodes, but Enter is inert.
        row = document.createElement('div');
        row.className = 'episode-row focusable';
        row.tabIndex = 0;
        row.innerHTML = html;
        row.setAttribute('aria-disabled', 'true');
      }
      row.episode = ep;
      updateEpisodeState(row);
      if (row.classList.contains('current-episode')) currentEl = row;
      if (index < start) list.children[index].replaceWith(row);
      else list.appendChild(row);
    };
    for (let i = start; i < end; i++) add(i);
    if (start || end < episodes.length) addLater(episodes, add, current, start, end);
    scrollEpisodeIntoView(list, currentEl);
    invalidatePanels();
    const wantEpFocus = state.pendingEpisodeFocus;
    state.pendingEpisodeFocus = false;
    if (activeScope().id === 'episodes-overlay' && (wantEpFocus || !state.focusedEl || !visible(state.focusedEl))) {
      setFocus(currentEl || preferredEpisode(list) || $('.season-btn.active', $('#season-tabs')) || $('#episodes-back'), false);
    }
  }

  function closeDetail() {
    stopEpisodeScroll();
    stopScroll($('#detail-scroll'));
    player.release();
    clearTimeout(trailerTimer);
    clearTimeout(state.seasonSwitchTimer);
    state.pendingEpisodeFocus = false;
    ++state.detailSeq;
    ++state.seasonSeq;
    state.currentDetail = null;
    $('#episodes-overlay')?.classList.add('hidden');
    if ($('#episodes-backdrop')) clearScene($('#episodes-backdrop'));
    if (state.detailStack.length) {
      const previous = state.detailStack.pop();
      return openDetail(previous.item, previous);
    }
    $('#detail-overlay').classList.add('hidden');
    clearDetailSpotlight();
    clearBackdrops();
    clearScene($('#detail-backdrop'));
    invalidatePanels();
    releaseImages($('#detail-logo-wrap'));
    $('#detail-actions').replaceChildren();
    $('#season-tabs').replaceChildren();
    releaseImages($('#detail-cast'));
    releaseImages($('#detail-similar'));
    releaseImages($('#episodes-list'));
    state.seasonData = null;
    state.episodesOrigin = null;
    if (isBrowse() && (state.heroCard || spotlight) && !state.heroItem) {
      const index = $$('#hero-actions .focusable').indexOf(state.detailOrigin);
      renderHero((index >= 0 && spotlight) ? spotlight.item : state.heroCard?.media);
      if (index >= 0) state.detailOrigin = $$('#hero-actions .focusable')[index];
    }
    const origin = visible(state.detailOrigin) ? state.detailOrigin : firstContent() || navCurrent();
    state.detailOrigin = null;
    setFocus(origin, false);
    resumeAfterOverlay();
    if (state.listDirty && state.tab === 'mylist') { state.listDirty = false; return loadMyListView(state.page); }
    if (state.playbackDirty && ['home', 'movies', 'series', 'mylist', 'search'].includes(state.tab)) {
      scheduleContinueRefresh();
    }
  }

  // Trailers. Finding a version in the right voice that plays here takes the server a second or more, so the
  // page asks ahead, and staying on it or reaching the button starts the download. A click shows what has
  // arrived and lets the rest come. Only the whole file can be jumped into: it takes over at the first jump.
  let trailer = null, trailerTimer, trailerHudTimer, trailerSeekTimer, trailerFrom = null;
  const trailerKeys = item => item.trailer_keys?.length ? item.trailer_keys
    : item.trailer_key ? [{key: item.trailer_key, lang: ''}] : [];
  const askTrailer = (item, until) => api('/api/tv/stream/trailer/resolve', {method: 'POST', timeout: 90000, body: {
    keys: trailerKeys(item), film: {title: item.title, original_title: item.original_title, year: item.year}, until,
  }});

  // Whoever stays on the page may well ask for its trailer: the file is then already there.
  async function prepareTrailer(item) {
    const reading = () => state.currentDetail === item && !player.active && !trailer;
    const r = await askTrailer(item, 'found');
    if (r.ok && !r.data.here && reading()) trailerTimer = setTimeout(() => { if (reading()) askTrailer(item, 'idle'); }, 1500);
  }

  function wakeTrailer() {
    const overlay = $('#trailer-overlay');
    overlay.classList.add('hud');
    clearTimeout(trailerHudTimer);
    if (overlay.classList.contains('playing') && !$('#trailer-video').paused) {
      trailerHudTimer = setTimeout(() => {
        overlay.classList.remove('hud');
        $('#trailer-bubble').hidden = true;
      }, 3500);
    }
  }

  // A hand holding the remote never stops trembling: hidden controls wait for a real sweep, as in the player.
  function moveTrailer(e) {
    const now = Date.now(), shown = $('#trailer-overlay').classList.contains('hud');
    if (!trailerFrom || now - trailerFrom.at > 600) trailerFrom = {x: e.clientX, y: e.clientY, at: now};
    const travel = Math.hypot(e.clientX - trailerFrom.x, e.clientY - trailerFrom.y);
    if (travel < (television ? (shown ? 24 : 60) : shown ? 4 : 12)) return;
    trailerFrom = null;
    wakeTrailer();
  }

  const trailerClock = seconds => Math.floor(seconds / 60) + ':' + pad(Math.floor(seconds % 60));
  function trailerLength() {
    const length = $('#trailer-video').duration, known = trailer?.version?.duration;
    // While it arrives, some players take what has come so far for the whole.
    return (trailer?.live && known) || (Number.isFinite(length) ? length : known || 0);
  }

  function syncTrailer() {
    if (!trailer) return;
    const video = $('#trailer-video'), length = trailerLength();
    const at = Math.min(trailer.target ?? (video.currentTime || 0), length);
    $('#trailer-pos').textContent = trailerClock(at);
    $('#trailer-left').textContent = length ? '−' + trailerClock(length - at) : '';
    $('#trailer-played').style.transform = `scaleX(${length ? at / length : 0})`;
    $('#trailer-head').style.transform = `translate3d(${length ? at / length * 100 : 0}%,0,0)`;
    const paused = String(!!video.paused);
    const toggle = $('#trailer-toggle');
    if (toggle.dataset.paused !== paused) {
      toggle.dataset.paused = paused;
      toggle.innerHTML = icon(video.paused ? 'play' : 'pause');
    }
  }

  function toggleTrailer() {
    const video = $('#trailer-video');
    if (!trailer?.version) return;
    if (video.paused) video.play().catch(() => {});
    else video.pause();
    wakeTrailer();
  }

  function trailerBubble(at) {
    const bubble = $('#trailer-bubble');
    bubble.hidden = false;
    bubble.textContent = trailerClock(at);
    bubble.style.left = at / trailerLength() * 100 + '%';
  }

  // Several quick presses make one jump: the bar follows each of them, the television seeks once.
  function seekTrailer(to, delay = 0) {
    const open = trailer, length = trailerLength();
    if (!length) return;
    open.target = Math.max(0, Math.min(to, length - 1));
    clearTimeout(trailerSeekTimer);
    const go = () => {
      if (trailer !== open) return;
      if (delay) $('#trailer-bubble').hidden = true;
      if (open.live) return switchTrailer(open);
      $('#trailer-video').currentTime = open.target;
      open.target = null;
    };
    syncTrailer();
    wakeTrailer();
    trailerSeekTimer = 0;
    if (!delay) return go();
    trailerBubble(open.target);
    trailerSeekTimer = setTimeout(() => { trailerSeekTimer = 0; go(); }, delay);
  }

  // A jump asked while the trailer is still arriving waits for the whole file.
  function switchTrailer(open) {
    if (!open.whole) return $('#trailer-overlay').classList.add('waiting');
    const to = open.target, paused = $('#trailer-video').paused;
    open.live = false;
    open.target = null;
    playTrailer(open, to, paused);
  }

  function playTrailer(open, from = 0, paused = false) {
    const video = $('#trailer-video');
    open.from = open.live ? 0 : from;
    video.src = open.live ? open.version.live_url : open.version.stream_url + (from ? '#t=' + from.toFixed(2) : '');
    if (paused) return video.load();
    video.play().catch(() => {
      // Autoplay refused: the first frame and the controls wait for OK.
      if (trailer === open && video.paused) wakeTrailer();
    });
  }

  function releaseTrailer() {
    clearTimeout(trailerHudTimer);
    clearTimeout(trailerSeekTimer);
    $('#trailer-bubble').hidden = true;
    const video = $('#trailer-video');
    video.pause();
    video.removeAttribute('src');
    video.load();
    $('#trailer-frame').src = 'about:blank';
    $('#trailer-frame').classList.add('hidden');
  }

  function openTrailer(item) {
    player.release();       // One picture at a time on the TV.
    pauseSpotlight(0);
    clearTimeout(trailerTimer);
    const open = trailer = {item, version: null, target: null, live: false, whole: false, retried: false};
    const overlay = $('#trailer-overlay');
    overlay.classList.remove('hidden', 'playing', 'failed');
    const art = $('#detail-backdrop').dataset.src;
    if (art) $('#trailer-poster').src = art;
    renderTitle($('#trailer-logo'), item);
    $('#trailer-title').textContent = item.title;
    $('#trailer-kind').textContent = 'Trailer';
    $('#trailer-message').textContent = '';
    syncTrailer();
    wakeTrailer();
    setFocus($('#trailer-toggle'), false);
    startTrailer(open);
  }

  // Apple's players only take a file they can ask for piece by piece.
  const playsArrivals = television || /Chrome\/|Chromium|Edg\//.test(navigator.userAgent);
  async function startTrailer(open, from = 0, whole = !playsArrivals) {
    const r = await askTrailer(open.item, whole ? 'ready' : 'started');
    if (trailer !== open) return;
    if (!r.ok || !r.data.stream_url) return failTrailer(open);
    open.version = r.data;
    open.live = !whole && !r.data.here;
    $('#trailer-kind').textContent = ['Trailer', r.data.voice].filter(Boolean).join(' · ');
    playTrailer(open, from);
    if (!open.live || !(await askTrailer(open.item, 'ready')).ok || trailer !== open) return;
    open.whole = true;
    if (open.live && open.target != null && !trailerSeekTimer) switchTrailer(open);
  }

  function failTrailer(open) {
    const keys = trailerKeys(open.item);
    if (location.protocol === 'https:' && keys.length) {
      const frame = $('#trailer-frame');
      frame.classList.remove('hidden');
      frame.src = `https://www.youtube.com/embed/${encodeURIComponent(keys[0].key)}?autoplay=1&rel=0&disablekb=1`;
    } else $('#trailer-message').textContent = 'No trailer available for this title.';
    $('#trailer-overlay').classList.add('failed');
    wakeTrailer();
    setFocus($('#trailer-close'), false);
  }

  function bindTrailer() {
    const video = $('#trailer-video'), overlay = $('#trailer-overlay');
    video.addEventListener('playing', () => {
      if (!trailer) return;
      overlay.classList.remove('waiting');
      overlay.classList.add('playing');
      syncTrailer();
      wakeTrailer();
    });
    video.addEventListener('waiting', () => overlay.classList.add('waiting'));
    video.addEventListener('pause', () => { syncTrailer(); wakeTrailer(); });
    video.addEventListener('timeupdate', () => {
      // An LG says it starts at the place in the address, then plays from the beginning.
      if (trailer?.from && video.currentTime && !video.seeking) {
        const {from} = trailer;
        trailer.from = 0;
        if (video.currentTime < from - 1) video.currentTime = from;
      }
      if (overlay.classList.contains('hud')) syncTrailer();
    });
    // The link was cut. Carry on from the same second with the whole file, and ask for that one only once more.
    const resume = open => {
      open.retried = !open.live;
      open.live = false;
      startTrailer(open, video.currentTime, true);
    };
    video.addEventListener('ended', () => {
      // A television also says "ended" when the data stops before the end.
      if (trailer?.version && !trailer.retried && video.currentTime < trailer.version.duration - 4) return resume(trailer);
      if (trailer) closeTrailer(true);
    });
    video.addEventListener('error', () => {
      if (!trailer?.version) return;
      if (trailer.retried) return failTrailer(trailer);
      resume(trailer);
    });
    video.onclick = $('#trailer-toggle').onclick = toggleTrailer;
    bindTrailerBar();
    $('#trailer-close').onclick = closeTrailer;
    $('#trailer-close').innerHTML = icon('back') + 'Back';
  }

  // Point at a moment to read it, click to go there. Outside the television the bar can be dragged too.
  function bindTrailerBar() {
    const bar = $('#trailer-scrub'), bubble = $('#trailer-bubble'), overlay = $('#trailer-overlay');
    let dragging = false, dropped = 0;
    const under = x => {
      const box = bar.getBoundingClientRect();
      return Math.max(0, Math.min(1, (x - box.left) / box.width)) * trailerLength();
    };
    bar.onmousemove = e => { if (!dragging && trailerLength()) trailerBubble(under(e.clientX)); };
    bar.onmouseleave = () => { if (!dragging) bubble.hidden = true; };
    bar.onmousedown = e => e.preventDefault();      // The focus stays on the pause button.
    bar.onclick = e => {
      if (Date.now() - dropped < 500) return;
      setFocus($('#trailer-toggle'), false);
      seekTrailer(under(e.clientX));
    };
    if (television) return;
    bar.addEventListener('pointerdown', e => {
      if (e.button || !trailerLength()) return;
      bar.setPointerCapture(e.pointerId);
      dragging = true;
      overlay.classList.add('scrubbing');
      drag(e);
    });
    const drag = e => {
      if (!dragging || !trailer) return;
      trailer.target = under(e.clientX);
      trailerBubble(trailer.target);
      syncTrailer();
      wakeTrailer();
    };
    const drop = e => {
      if (!dragging) return;
      dragging = false;
      dropped = Date.now();
      bubble.hidden = true;
      overlay.classList.remove('scrubbing');
      if (!trailer) return;
      if (e.type === 'pointerup') seekTrailer(under(e.clientX));
      else { trailer.target = null; syncTrailer(); }
    };
    bar.addEventListener('pointermove', drag);
    bar.addEventListener('pointerup', drop);
    bar.addEventListener('pointercancel', drop);
  }

  function onTrailerKey(e) {
    const kc = e.keyCode, k = e.key;
    const enter = kc === 13 || k === 'Enter';
    const step = ({37: -10, 39: 10, 412: -10, 417: 10})[kc];
    const media = k === ' ' || [32, 19, 179, 415].includes(kc);
    if (!step && !media && !(enter && state.focusedEl?.id === 'trailer-toggle')) return false;
    e.preventDefault();
    if (step) seekTrailer((trailer.target ?? $('#trailer-video').currentTime) + step, 250);
    else if (!e.repeat) toggleTrailer();
    return true;
  }

  function closeTrailer(seen = false) {
    trailer = null;
    releaseTrailer();
    const overlay = $('#trailer-overlay');
    overlay.classList.add('hidden');
    overlay.classList.remove('playing', 'waiting', 'failed', 'hud', 'scrubbing');
    $('#trailer-poster').removeAttribute('src');
    releaseImages($('#trailer-logo'));
    // After the last image comes the film itself.
    setFocus((seen === true && $('#detail-play')) || $('#detail-trailer') || $('#detail-back'), false);
    resumeAfterOverlay();
  }

  function readRecentSearches() {
    try {
      const raw = JSON.parse(localStorage.getItem('spectre_recent_searches') || '[]');
      return Array.isArray(raw) ? raw.filter(s => typeof s === 'string' && s.trim()).slice(0, 5) : [];
    } catch (_) { return []; }
  }

  function saveRecentSearch(q) {
    const clean = (q || '').trim();
    if (clean.length < 2) return;
    try {
      const list = [clean, ...readRecentSearches().filter(s => s.toLowerCase() !== clean.toLowerCase())].slice(0, 5);
      localStorage.setItem('spectre_recent_searches', JSON.stringify(list));
    } catch (_) {}
  }

  function foldSearch(text) {
    return String(text || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
  }

  function highlightSuggest(label, query) {
    const raw = String(label || '');
    const q = foldSearch(query).trim();
    if (!q || !raw) return esc(raw);
    const chars = Array.from(raw);
    let folded = '';
    const map = [];
    for (let i = 0; i < chars.length; i++) {
      const f = foldSearch(chars[i]);
      for (let j = 0; j < f.length; j++) map.push(i);
      folded += f;
    }
    const idx = folded.indexOf(q);
    if (idx < 0) return esc(raw);
    const start = map[idx];
    const end = (map[idx + q.length - 1] ?? start) + 1;
    return esc(chars.slice(0, start).join(''))
      + `<mark class="suggest-match">${esc(chars.slice(start, end).join(''))}</mark>`
      + esc(chars.slice(end).join(''));
  }

  function clearSearchAutocomplete() {
    const wrap = $('#search-autocomplete');
    const qWrap = $('#search-suggest-queries-wrap');
    const tWrap = $('#search-suggest-titles-wrap');
    const qBox = $('#search-suggest-queries');
    const tBox = $('#search-suggest-titles');
    const bar = $('#search-suggest-bar');
    const genresWrap = $('#search-genres-wrap');
    if (tBox) releaseImages(tBox);
    if (qBox) qBox.replaceChildren();
    if (tBox) tBox.replaceChildren();
    if (bar) {
      stopScroll(bar);
      bar.replaceChildren();
    }
    if (wrap) wrap.classList.add('hidden');
    if (qWrap) qWrap.classList.add('hidden');
    if (tWrap) tWrap.classList.add('hidden');
    if (bar) bar.classList.add('hidden');
    if (genresWrap) genresWrap.classList.remove('hidden');
    invalidatePanels();
  }

  function applySuggestion(sug) {
    const field = $('#search-input');
    if (!sug) return;
    if (sug.kind === 'genre' && sug.genre_id) {
      const genre = { id: Number(sug.genre_id), name: sug.label || sug.text, type: sug.media_type || 'movie' };
      if (field) field.value = '';
      state.activeGenre = genre;
      state.searchType = genre.type;
      clearSearchAutocomplete();
      renderRecentSearches();
      runSearch('', false, genre);
      return;
    }
    const term = String(sug.text || sug.label || '').trim();
    if (!term) return;
    if (field) field.value = term;
    state.activeGenre = null;
    renderRecentSearches();
    runSearch(term, true);
  }

  function renderSearchAutocomplete(query, suggestions = [], items = []) {
    const q = (query || '').trim();
    const wrap = $('#search-autocomplete');
    const qWrap = $('#search-suggest-queries-wrap');
    const tWrap = $('#search-suggest-titles-wrap');
    const qBox = $('#search-suggest-queries');
    const tBox = $('#search-suggest-titles');
    const bar = $('#search-suggest-bar');
    const genresWrap = $('#search-genres-wrap');
    if (!q || state.activeGenre) {
      clearSearchAutocomplete();
      return;
    }
    const sugs = Array.isArray(suggestions) ? suggestions.slice(0, television ? 6 : 4) : [];
    const topTitles = !television && Array.isArray(items) ? items.slice(0, 4) : [];
    const hasAny = sugs.length > 0 || topTitles.length > 0;
    if (!hasAny) {
      clearSearchAutocomplete();
      return;
    }
    if (!television && qBox && qWrap) {
      qBox.replaceChildren();
      for (const sug of sugs) {
        const subHtml = sug.sub ? `<span class="suggest-tag">${esc(sug.sub)}</span>` : '';
        const btn = button(
          'suggest-row',
          `${icon('search')}<span class="suggest-text">${highlightSuggest(sug.label || sug.text, q)}</span>${subHtml}`,
          () => applySuggestion(sug)
        );
        btn.setAttribute('role', 'option');
        qBox.appendChild(btn);
      }
      qWrap.classList.toggle('hidden', !sugs.length);
    }
    if (!television && tBox && tWrap) {
      releaseImages(tBox);
      tBox.replaceChildren();
      for (const item of topTitles) {
        const art = item.poster || item.backdrop || '';
        const thumb = art ? tmdbSize(art, item.poster ? 'w185' : 'w300') : '';
        const imgHtml = thumb ? `<img class="suggest-thumb" src="${esc(thumb)}" loading="eager" decoding="async" alt="">` : '';
        const kindLabel = item.media_type === 'tv' ? 'Series' : 'Movie';
        const metaParts = [kindLabel, item.year, item.available ? 'In library' : ''].filter(Boolean).map(esc);
        const availCls = item.available ? ' is-local' : '';
        const btn = button(
          'suggest-title-row' + availCls,
          `<span class="suggest-thumb-box">${imgHtml}</span>`
          + `<span class="suggest-title-copy"><span class="suggest-title-name">${highlightSuggest(item.title, q)}</span>`
          + `<span class="suggest-title-meta">${metaParts.join(' · ')}</span></span>`,
          () => openDetail(item)
        );
        btn.media = item;
        btn.setAttribute('role', 'option');
        tBox.appendChild(btn);
      }
      tWrap.classList.toggle('hidden', !topTitles.length);
    }
    if (bar) {
      stopScroll(bar);
      bar.scrollLeft = 0;
      bar.replaceChildren();
      for (const sug of sugs) {
        const btn = button(
          'filter-chip suggest-chip',
          `${icon('search')}<span>${highlightSuggest(sug.label || sug.text, q)}</span>`,
          () => applySuggestion(sug)
        );
        bar.appendChild(btn);
      }
      bar.classList.toggle('hidden', !television || !sugs.length);
    }
    if (wrap) wrap.classList.toggle('hidden', television);
    if (genresWrap) genresWrap.classList.toggle('hidden', !television);
  }

  function renderRecentSearches() {
    const wrap = $('#search-recent-wrap');
    const box = $('#search-recent');
    const field = $('#search-input');
    if (!wrap || !box) return;
    // Once hidden, the recent list and the keyboard geometry stay the same as more letters arrive.
    if (field?.value.trim() && wrap.classList.contains('hidden')) return;
    const recent = field && field.value.trim() ? [] : readRecentSearches();
    wrap.classList.toggle('hidden', !recent.length);
    box.innerHTML = '';
    for (const term of recent) {
      box.appendChild(button('filter-chip', esc(term), () => {
        field.value = term;
        state.activeGenre = null;
        runSearch(term, true);
      }));
    }
    invalidatePanels();
  }

  function initSearchUI() {
    const kb = $('#tv-keyboard');
    const field = $('#search-input');
    const press = b => {
      clearTimeout(b.releaseKey);
      b.classList.add('pressed');
      b.releaseKey = setTimeout(() => b.classList.remove('pressed'), 135);
    };
    const edit = (char, b) => {
      press(b);
      state.activeGenre = null;
      if (char === null && !field.value) return;
      field.value = char === null ? Array.from(field.value).slice(0, -1).join('') : field.value + char.toLowerCase();
      field.scrollLeft = 1e6;
      if (!field.value.trim()) clearSearchAutocomplete();
      renderRecentSearches();
      scheduleSearch(field.value);
    };
    for (const ch of KB_KEYS) kb.appendChild(button('kb-key', ch, b => edit(ch, b)));
    kb.appendChild(button('kb-key wide', 'Space', b => edit(' ', b)));
    kb.appendChild(button('kb-key wide', icon('back') + 'Delete', b => edit(null, b), 'kb-backspace'));
    $('#kb-backspace').setAttribute('aria-label', 'Delete last character');
    for (const genre of GENRES) {
      $('#genre-chips').appendChild(button('filter-chip', esc(genre.name), () => {
        field.value = '';
        state.activeGenre = genre;
        state.searchType = genre.type;
        clearSearchAutocomplete();
        renderRecentSearches();
        runSearch('', false, genre);
      }));
    }
    field.addEventListener('input', () => {
      state.activeGenre = null;
      if (!field.value.trim()) clearSearchAutocomplete();
      renderRecentSearches();
      scheduleSearch(field.value);
    });
    $('#search-clear').onclick = () => {
      press($('#search-clear'));
      field.value = '';
      state.activeGenre = null;
      clearSearchAutocomplete();
      renderRecentSearches();
      runSearch('');
      setFocus(searchDefaultFocus());
    };
    for (const b of $$('[data-stype]')) {
      b.onclick = () => {
        state.searchType = b.dataset.stype;
        runSearch(field.value, false, field.value.trim() ? null : state.activeGenre);
      };
    }
    renderRecentSearches();
  }

  // The network can work while the viewer moves between letters. Painting a page of
  // posters on the LG can stall the next key, so wait for a pause or an explicit Right.
  let keyboardIdle, releaseKeyboard, keyboardTimer;
  function pauseSearchPaint(delay = 340) {
    if (!keyboardIdle) keyboardIdle = new Promise(resolve => { releaseKeyboard = resolve; });
    clearTimeout(keyboardTimer);
    keyboardTimer = setTimeout(resumeSearchPaint, delay);
  }

  function resumeSearchPaint() {
    clearTimeout(keyboardTimer);
    releaseKeyboard?.();
    keyboardIdle = releaseKeyboard = null;
  }

  function scheduleSearch(q) {
    if (state.searchCtrl) state.searchCtrl.abort();
    clearTimeout(state.searchTimer);
    ++state.searchSeq;
    state.enterSearchFrom = null;
    state.searchHasMore = false;
    if (television) pauseSearchPaint();
    state.searchTimer = setTimeout(() => runSearch(q), 180);
  }

  async function runSearch(query, focusResults = false, genre = null) {
    clearTimeout(state.searchTimer);
    state.searchTimer = null;
    state.searchHasMore = false;
    if (state.searchCtrl) state.searchCtrl.abort();
    const ctrl = typeof AbortController === 'function' ? new AbortController() : null;
    state.searchCtrl = ctrl;
    const seq = ++state.searchSeq;
    const q = query.trim(), type = state.searchType;
    if (q) state.activeGenre = null;
    else clearSearchAutocomplete();
    const activeGenre = genre || (!q ? state.activeGenre : null);
    for (const b of $$('#view-search .filter-chip:not(.suggest-chip)')) {
      const active = b.dataset.stype ? type === b.dataset.stype : !!activeGenre && b.textContent === activeGenre.name;
      b.classList.toggle('active', active);
      b.setAttribute('aria-pressed', String(active));
    }
    const head = $('#search-results-head');
    const grid = $('#search-results');
    const label = activeGenre ? activeGenre.name : q ? `Results for “${q}”` : 'Trending now';
    head.setAttribute('aria-busy', 'true');
    grid.setAttribute('aria-busy', 'true');
    if (!grid.childElementCount) grid.innerHTML = '<div class="loader late" role="status" aria-label="Searching"></div>';
    const qs = new URLSearchParams({ q, type });
    if (activeGenre) qs.set('genre', String(activeGenre.id));
    const path = '/api/tv/search?' + qs;
    const hit = cached(path);
    const r = hit || await api(path, { signal: ctrl ? ctrl.signal : undefined, retry: false });
    if (r.aborted || seq !== state.searchSeq || state.tab !== 'search') return;
    if (!hit && r.ok) rememberCatalog(path, r);
    state.searchCtrl = null;
    if (!focusResults && keyboardIdle && state.focusedEl?.closest('#tv-keyboard, #search-input')) {
      await keyboardIdle;
      if (seq !== state.searchSeq || state.tab !== 'search') return;
    }
    if (playbackDone) {
      await playbackDone;
      if (seq !== state.searchSeq || state.tab !== 'search') return;
    }
    const enter = state.enterSearchFrom && state.enterSearchFrom === state.focusedEl;
    state.enterSearchFrom = null;
    const items = (r.ok && Array.isArray(r.data.results) ? r.data.results : []).filter(i => type === 'all' || i.media_type === type);
    const suggestions = r.ok && Array.isArray(r.data.suggestions) ? r.data.suggestions : [];
    stopScroll(grid);
    grid.scrollTop = 0;
    renderSearchAutocomplete(q, suggestions, items);
    invalidatePanels();
    if (q && items.length) saveRecentSearch(q);
    const selected = grid.contains(state.focusedEl) && state.focusedEl.media;
    const origin = state.detailOrigin;
    state.searchQuery = q;
    state.searchActiveGenre = activeGenre;
    state.searchNextPage = r.ok ? (r.data.next_page || 2) : 2;
    state.searchHasMore = Boolean(r.ok && r.data.has_more);
    state.searchLoadingMore = false;
    state.searchSeenKeys = new Set(items.map(mediaKey));
    watchSearchPosters(grid);
    fillCards(grid, items, 'poster');
    if (items.some(item => arriving(item.status))) pollDownloads();
    if (!items.length) {
      grid.innerHTML = `<p class="empty">${r.ok ? 'No results. Try another title or filter.' : 'Search unavailable. Try again shortly.'}</p>`;
    }
    state.searchBaseTitle = label;
    head.textContent = label;
    $('#search-status').textContent = label + (items.length ? '' : ', no results');
    head.removeAttribute('aria-busy');
    grid.removeAttribute('aria-busy');
    if (state.searchHasMore) fillSearch(seq);
    if (activeScope().id === 'detail-overlay' && origin && origin.media) {
      state.detailOrigin = $$('.card', grid).find(c => mediaKey(c.media) === mediaKey(origin.media)) || searchDefaultFocus();
    } else if (enter) {
      setFocus($('.card', grid) || $('#search-suggest-bar .focusable') || state.focusedEl);
    } else if (selected || (state.focusedEl && !visible(state.focusedEl)) || (focusResults && state.focusedEl === $('#search-input'))) {
      const same = selected && $$('.card', grid).find(c => mediaKey(c.media) === mediaKey(selected));
      setFocus(same || $('.card', grid) || searchDefaultFocus());
    }
  }

  // A tall window can show the whole first page: without anything to scroll, nothing would ask for the next.
  async function fillSearch(seq) {
    // Wait for the grid's layout before reading its height, even under slow rasterization.
    if (television) await new Promise(resolve => requestAnimationFrame(() => setTimeout(resolve, 0)));
    const grid = $('#search-results');
    // The results scroll beside the keyboard, the whole page scrolls on a phone.
    const full = () => [grid, $('.search-layout')].some(el => el.scrollHeight > el.clientHeight + 420);
    for (let i = 0; i < 4 && seq === state.searchSeq && grid.clientHeight && !full(); i++) {
      const before = grid.childElementCount;
      await maybeExtendSearch();
      if (grid.childElementCount === before) return;
    }
  }

  async function maybeExtendSearch(nearIndex = null) {
    if (state.tab !== 'search' || !state.searchHasMore || state.searchLoadingMore) return;
    const grid = $('#search-results');
    if (!grid || !grid.isConnected) return;
    const total = grid.children.length;
    if (total >= 200) {
      state.searchHasMore = false;
      return;
    }
    // A held Down can move through several rows during one page request.
    if (nearIndex != null && nearIndex < total - (television ? 20 : 10)) return;
    const seq = state.searchSeq;
    const page = state.searchNextPage || 2;
    const type = state.searchType;
    const qs = new URLSearchParams({ q: state.searchQuery || '', type, page: String(page) });
    if (state.searchActiveGenre) qs.set('genre', String(state.searchActiveGenre.id));
    state.searchLoadingMore = true;
    const r = await api('/api/tv/search?' + qs, { retry: false });
    if (playbackDone) await playbackDone;
    if (seq !== state.searchSeq || state.tab !== 'search') return;
    state.searchLoadingMore = false;
    if (!r.ok || !Array.isArray(r.data?.results)) return;     // The next move asks again.
    const seen = state.searchSeenKeys || (state.searchSeenKeys = new Set());
    const fresh = r.data.results.filter(i => {
      if (type !== 'all' && i.media_type !== type) return false;
      const k = mediaKey(i);
      if (seen.has(k)) return false;
      seen.add(k);
      return true;
    });
    state.searchNextPage = r.data.next_page || (page + 1);
    state.searchHasMore = Boolean(r.data.has_more) && (total + fresh.length) < 200;
    if (fresh.length) {
      const startCol = grid.children.length;
      const html = fresh.map(item => searchPosters ? cardPlace(item, 'poster') : cardMarkup(item, 'poster', false, true)).join('');
      grid.insertAdjacentHTML('beforeend', html);
      const cards = grid.children;
      fresh.forEach((item, idx) => {
        const col = startCol + idx;
        if (cards[col]) {
          cards[col].media = item;
          cards[col].column = col;
          cards[col].shelf = null;
          searchPosters?.observe(cards[col]);
        }
      });
      invalidatePanels();
    }
  }

  function myListStatus(kind) {
    const status = $('#mylist-status');
    pageLoader(kind === 'loading');
    status.hidden = !kind || kind === 'loading';
    status.classList.toggle('mylist-message', kind === 'error' || kind === 'empty');
    status.replaceChildren();
    if (!kind || kind === 'loading') return;
    const error = kind === 'error';
    status.innerHTML = error
      ? '<h2>Could not load your list</h2><p>Check your connection to Spectre and try again.</p>'
      : '<h2>Your list is empty</h2><p>Add movies and series to My List to see them here.</p>';
    status.appendChild(error
      ? button('btn-primary', 'Try again', () => loadMyListView(state.page))
      : button('btn-primary', 'Browse the catalog', () => switchTab('home')));
  }

  // A playback refresh owns only the Continue shelf. Leave saved titles,
  // favorites and the library mounted, including their focus and scroll state.
  function renderMyListRows(rows, continueOnly = false) {
    const primary = $('#resume-rows'), library = $('#mylist-rows');
    const stage = $('#stage');
    const top = stage.scrollTop;
    const previous = Array.from(primary.children).find(el => el.dataset.rowId === 'continue-watching')?.shelf;
    const left = previous?.frame?.scrollLeft;
    const layout = shelfLayout();
    previous?.section.remove();
    let resume;
    for (const data of rows) {
      if (!Array.isArray(data?.items) || !data.items.length) continue;
      if (continueOnly && data.id !== 'continue-watching') continue;
      const section = createShelfSection(data, 0, null, layout);
      if (data.id === 'continue-watching') {
        resume = section.shelf;
        const afterList = Array.from(primary.children).find(el => el.dataset.rowId !== 'my-list');
        primary.insertBefore(section, afterList || null);
      } else if (data.id === 'spectre-library') library.appendChild(section);
      else primary.appendChild(section);
    }
    myListStatus(primary.childElementCount || library.childElementCount ? null : 'empty');
    invalidatePanels();
    if (previous && resume) {
      if (television) translateShelf(resume, previous.first);
      else {
        resume.frame.scrollLeft = left;
        syncShelfScroll(resume);
      }
    }
    const origin = state.focusedEl?.shelf === previous ? state.focusedEl : state.lastContent;
    if (previous && origin?.shelf === previous) {
      const cards = Array.from(resume?.track.children || []);
      const matches = cards.filter(card => mediaKey(card.media) === mediaKey(origin.media));
      const same = matches.find(card => card.media.season_number === origin.media.season_number
        && card.media.episode_number === origin.media.episode_number);
      state.lastContent = same || matches[0] || cards[Math.min(origin.column, cards.length - 1)] || null;
      if (state.focusedEl === origin) setFocus(firstContent() || navCurrent(), false);
    }
    stopScroll(stage);
    stage.scrollTop = top;
  }

  async function loadMyListView(page) {
    const path = '/api/tv/home?tab=mylist';
    const hit = cached(path);
    releaseImages($('#resume-rows'));
    releaseImages($('#mylist-rows'));
    if (!hit) myListStatus('loading');
    const home = hit || await readCatalog(path);
    if (page !== state.page || state.tab !== 'mylist') return;
    if (!home.ok || !Array.isArray(home.data?.rows)) {
      cache.delete(path);
      myListStatus('error');
    } else renderMyListRows(home.data.rows);
    focusLoadedPage();
  }

  function syncSwitches() {
    for (const input of $$('.toggle-row input')) input.parentElement.setAttribute('aria-checked', String(input.checked));
  }

  let languageMenu = null;
  const languageNames = typeof Intl.DisplayNames === 'function' ? new Intl.DisplayNames('en', {type: 'language'}) : null;
  const languages = ('aa ab ae af ak am an ar as av ay az ba be bg bh bi bm bn bo br bs ca ce ch co cr cs cu cv cy da de dv dz ' +
    'ee el en eo es et eu fa ff fi fj fo fr fy ga gd gl gn gu gv ha he hi ho hr ht hu hy hz ia id ie ig ii ik io is it iu ' +
    'ja jv ka kg ki kj kk kl km kn ko kr ks ku kv kw ky la lb lg li ln lo lt lu lv mg mh mi mk ml mn mr ms mt my na nb nd ' +
    'ne ng nl nn no nr nv ny oc oj om or os pa pi pl ps pt qu rm rn ro ru rw sa sc sd se sg si sk sl sm sn so sq sr ss st ' +
    'su sv sw ta te tg th ti tk tl tn to tr ts tt tw ty ug uk ur uz ve vi vo wa wo xh yi yo za zh zu').split(' ');
  function languageLabel(code, audio) {
    if (!code) return audio ? 'Original' : 'Off';
    return languageNames?.of(code) || code.toUpperCase();
  }

  function closeLanguages(refocus = false) {
    if (!languageMenu) return false;
    const {toggle, list} = languageMenu;
    languageMenu = null;
    toggle.setAttribute('aria-expanded', 'false');
    list.hidden = true;
    list.replaceChildren();
    invalidatePanels();
    if (refocus) setFocus(toggle);
    return true;
  }

  function showLanguage(toggle, code, audio) {
    toggle.dataset.mode = code;
    $('strong', toggle).textContent = languageLabel(code, audio);
  }

  function bindLanguages(audio) {
    const toggle = $(audio ? '#cfg-audio-pref' : '#cfg-sub-pref');
    const list = $(audio ? '#audio-options' : '#sub-options');
    toggle.onclick = () => {
      const same = languageMenu?.toggle === toggle;
      closeLanguages();
      if (same) return;
      const selected = toggle.dataset.mode || '';
      const choices = languages.map(code => ({code, label: languageLabel(code, audio)}));
      choices.sort((a, b) => a.label.localeCompare(b.label, 'en'));
      if (selected && !languages.includes(selected)) choices.unshift({code: selected, label: languageLabel(selected, audio)});
      choices.unshift({code: '', label: languageLabel('', audio)});
      let active;
      for (const {code, label} of choices) {
        const option = button('toggle-row', esc(label), () => {
          closeLanguages(true);
          showLanguage(toggle, code, audio);
          savePrefs(audio ? 'audio_language' : 'subtitle_language', code);
        });
        option.setAttribute('aria-pressed', String(code === selected));
        if (code === selected) active = option;
        list.appendChild(option);
      }
      toggle.setAttribute('aria-expanded', 'true');
      list.hidden = false;
      languageMenu = {toggle, list};
      invalidatePanels();
      setFocus(active);
    };
  }

  function settingsMessage(id, text, ok) {
    const msg = $(id);
    msg.textContent = text;
    msg.className = 'cfg-msg' + (ok == null ? '' : ok ? ' ok' : ' err');
  }

  function applySettings(cfg) {
    const label = $('#cfg-tmdb-mask');
    label.textContent = cfg.tmdb ? '✓ Configured' : 'Optional';
    label.classList.toggle('ready', !!cfg.tmdb);
    for (const key of ['movies', 'series']) {
      const names = cfg.folders?.[key];
      $('#cfg-' + key).textContent = (Array.isArray(names) ? names.join(', ') : names) || 'Not configured';
    }
    const prefs = cfg.prefs || {};
    $('#cfg-prefetch').checked = prefs.prefetch !== false;
    $('#cfg-intro-sound').checked = prefs.intro_sound !== false;
    syncSwitches();
    showLanguage($('#cfg-audio-pref'), prefs.audio_language || '', true);
    showLanguage($('#cfg-sub-pref'), prefs.subtitle_language || '', false);
    $('#cfg-size strong').textContent = prefs.subtitle_size === 'large' ? 'Large' : 'Normal';
    $('#torrent-card').hidden = !cfg.torrents;
    invalidatePanels();
  }

  // Nobody types a magnet link with a remote: the television names the address to open elsewhere.
  let torrent = null;     // What was looked into and can be added.
  let torrentId = '';     // What was added and has no title yet.
  let torrentTimer = null;
  let torrentRows = '[]';
  let torrentDownloader = 'running';

  // "Part 2" comes before "Part 10".
  const inOrder = titles => titles.slice().sort((a, b) =>
    a.title.localeCompare(b.title, 'en', {numeric: true}) || a.season - b.season || a.episode - b.episode);

  function torrentLines(titles) {
    const lines = new Map();
    for (const t of titles) {
      const name = t.title + (t.year ? ` (${t.year})` : '');
      const line = t.media_type === 'tv' ? `${name} · season ${t.season}` : name;
      lines.set(line, (lines.get(line) || 0) + (t.media_type === 'tv' ? 1 : 0));
    }
    return Array.from(lines, ([line, n]) => line + (n ? ` · ${n} episode${n > 1 ? 's' : ''}` : ''));
  }

  function showTorrent(lines, text, ok) {
    $('#torrent-contents').innerHTML = lines.map(line => `<p>${esc(line)}</p>`).join('');
    $('#btn-torrent').textContent = torrent ? 'Add to the library' : 'Look inside';
    settingsMessage('#cfg-torrent-msg', text, ok);
    invalidatePanels();
  }

  async function lookIntoTorrent(body) {
    torrent = null;
    showTorrent([], 'Looking inside…');
    const r = await api('/api/tv/torrents', {method: 'POST', body});
    if (!r.ok) return showTorrent([], r.data.error, false);
    const {titles, size, name, here} = r.data;
    const lines = titles ? torrentLines(inOrder(titles)) : [name || 'A link without a name'];
    if (here) return showTorrent(lines, 'It is already in your library.', true);
    torrent = body;
    showTorrent(lines, titles ? size < 1e9 ? `${Math.ceil(size / 1e6)} MB` : `${(size / 1e9).toFixed(1)} GB`
      : 'A link only tells its name. What it holds appears once it is added.');
  }

  async function addTorrent() {
    showTorrent([], 'Adding…');
    const r = await api('/api/tv/torrents', {method: 'POST', body: {...torrent, add: true}});
    if (!r.ok) return showTorrent([], r.data.error, false);
    torrent = null;
    torrentId = r.data.id;
    invalidateCatalog();    // Whoever has left the page by now finds the film all the same.
    $('#cfg-torrent').value = '';
    showTorrent([], 'Added. Waiting for the first answer…');
    renderTorrents(r.data);
  }

  function renderTorrents({added, downloader}) {
    clearTimeout(torrentTimer);
    if (state.tab !== 'settings') return;
    const running = downloader === 'running';
    if (downloader !== torrentDownloader) {
      torrentDownloader = downloader;
      if (!running || $('#cfg-torrent-msg').textContent.startsWith('The downloader')) settingsMessage('#cfg-torrent-msg', running ? '' : downloader === 'starting' ? 'The downloader is starting…'
        : 'The downloader does not answer. The messages of the server say why.', downloader === 'away' ? false : null);
    }
    const arrived = added.find(row => row.id === torrentId && row.titles.length);
    if (arrived) {
      torrentId = '';
      invalidateCatalog();
      if (!torrent) {     // Otherwise another one is looked into by now, and the card is about that.
        const titles = inOrder(arrived.titles), contents = $('#torrent-contents');
        showTorrent(torrentLines(titles), '✓ In your library. It can be played while it arrives.', true);
        contents.insertBefore(button('btn-secondary', 'Open', () => openDetail(titles[0])), contents.firstChild);
      }
    }
    const waiting = running ? added.filter(row => !row.titles.length) : [];
    const rows = JSON.stringify(waiting);
    if (rows !== torrentRows) {
      torrentRows = rows;
      const list = $('#torrent-waiting');
      const focused = list.contains(state.focusedEl);
      list.replaceChildren();
      for (const row of waiting) {
        const line = document.createElement('div');
        line.className = 'torrent-row';
        line.innerHTML = `<p><strong>${esc(row.name || 'A link without a name')}</strong><br>${esc(row.problem || 'Nobody has answered yet. Spectre keeps trying.')}</p>`;
        line.appendChild(button('btn-secondary', 'Remove', b => runBusy(b, async () => {
          const r = await api(`/api/tv/torrents/${row.id}/remove`, {method: 'POST', body: {}});
          if (!r.ok) return showTorrent([], r.data.error, false);
          if (row.id === torrentId) { torrentId = ''; showTorrent([], ''); }
          await loadTorrents();
        })));
        list.appendChild(line);
      }
      if (focused) setFocus($('#btn-torrent'), false);
      invalidatePanels();
    }
    if (waiting.length || !running) torrentTimer = setTimeout(loadTorrents, 3000);
  }

  async function loadTorrents() {
    clearTimeout(torrentTimer);
    if (television || state.tab !== 'settings' || !state.config?.torrents) return;
    const r = document.hidden ? null : await api('/api/tv/torrents', {retry: false});
    if (r?.ok) renderTorrents(r.data);
    else torrentTimer = setTimeout(loadTorrents, 3000);
  }

  function initTorrentCard() {
    $('#torrent-form').hidden = television;
    $('#torrent-elsewhere').hidden = !television;
    $('#torrent-elsewhere strong').textContent = location.origin;
    if (television) return;
    const link = $('#cfg-torrent'), file = $('#cfg-torrent-file'), go = $('#btn-torrent');
    link.oninput = () => { if (torrent) { torrent = null; showTorrent([], ''); } };
    go.onclick = () => runBusy(go, async () => {
      const magnet = link.value.trim();
      if (torrent) return addTorrent();
      if (!magnet) return showTorrent([], 'Paste a link or choose a file first.', false);
      return lookIntoTorrent({magnet});
    });
    $('#btn-torrent-file').onclick = () => file.click();
    file.onchange = () => runBusy(go, async () => {
      const chosen = file.files[0];
      if (!chosen) return;
      link.value = '';
      torrent = null;
      if (chosen.size > 4194304) {     // The most the server takes.
        file.value = '';
        return showTorrent([], 'This torrent file is too large. Spectre takes up to 4 MB.', false);
      }
      const url = await new Promise(resolve => {
        const reader = new FileReader();
        reader.onloadend = () => resolve(String(reader.result || ''));
        reader.readAsDataURL(chosen);
      });
      file.value = '';     // The same file can be chosen again.
      const data = url.split(',')[1];
      return data ? lookIntoTorrent({torrent: data}) : showTorrent([], 'This is not a torrent file.', false);
    });
  }

  async function loadSettingsView() {
    const page = state.page;
    if (state.config) applySettings(state.config);
    const writes = settingsWrites;
    const r = await api('/api/tv/config');
    if (page !== state.page || state.tab !== 'settings' || state.prefsEdited || writes !== settingsWrites) return;
    if (!r.ok || !r.data.config) return showToast('Settings unavailable.', 'err');
    applySettings(state.config = r.data.config);
    loadTorrents();
  }

  // Serialize changes from rapid remote clicks. Send just the changed preference,
  // so a late initial read cannot overwrite another setting with a default.
  let settingsWrites = Promise.resolve();
  function savePrefs(key, value) {
    state.prefsEdited = true;
    const id = key.endsWith('_language') ? '#cfg-language-msg' : '#cfg-prefs-msg';
    settingsMessage(id, 'Saving…');
    settingsWrites = settingsWrites.then(async () => {
      const r = await api('/api/tv/config', {method: 'POST', body: {prefs: {[key]: value}, test: false}});
      if (r.ok) {
        state.config = r.data.config;
        if (key === 'intro_sound') {
          try { localStorage.setItem('spectre_intro_sound', value ? '1' : '0'); } catch (_) {}
        }
        invalidateCatalog();
      }
      settingsMessage(id, r.ok ? '✓ Saved' : r.data.error || 'Could not save preference.', r.ok);
    });
    const pending = settingsWrites;
    return pending.then(() => {
      if (pending !== settingsWrites) return;
      state.prefsEdited = false;
      if (state.tab === 'settings' && state.config) applySettings(state.config);
    });
  }

  function initSettingsHandlers() {
    for (const input of $$('.toggle-row input')) {
      input.onchange = () => {
        syncSwitches();
        savePrefs(input.id === 'cfg-intro-sound' ? 'intro_sound' : 'prefetch', input.checked);
      };
    }
    $('#cfg-size').onclick = () => {
      const label = $('#cfg-size strong');
      const large = label.textContent !== 'Large';
      label.textContent = large ? 'Large' : 'Normal';
      savePrefs('subtitle_size', large ? 'large' : 'normal');
    };
    bindLanguages(true);
    bindLanguages(false);
    initTorrentCard();
    const save = $('#btn-save-tmdb');
    save.onclick = () => runBusy(save, async () => {
      const field = $('#cfg-tmdb');
      const key = field.value.trim();
      const body = key ? {tmdb_api_key: key, test_tmdb: true} : {test_tmdb: true};
      field.value = '';
      settingsMessage('#cfg-tmdb-msg', 'Testing connection…');
      const r = await api('/api/tv/config', {method: 'POST', body});
      const test = r.data.tests?.tmdb;
      const ok = r.ok && (test ? test.ok : r.data.config?.tmdb);
      settingsMessage('#cfg-tmdb-msg', ok ? '✓ Connected' : test?.message || r.data.error || 'Check your TMDB key.', ok);
      if (r.ok && r.data.config) {
        invalidateCatalog();
        if (state.tab === 'settings' && !state.prefsEdited) applySettings(state.config = r.data.config);
      }
    });
    if (android) {
      const change = $('#btn-server');
      change.hidden = false;
      change.onclick = android.changeServer;
    }
    const scan = $('#btn-scan');
    scan.onclick = () => runBusy(scan, async () => {
      settingsMessage('#cfg-scan-msg', 'Scanning library…');
      const r = await api('/api/tv/scan', {method: 'POST', body: {}});
      if (r.ok) invalidateCatalog();
      settingsMessage('#cfg-scan-msg', r.ok ? '✓ Library scanned' : r.data.error || 'Could not scan library.', r.ok);
    });
  }

  let launchRevealed = false;
  const spotlightDelay = 4500;
  let probeAfter = 0;
  let launchAssetsReady = false;
  let launchScene = null;
  let launchFailsafe = null;
  let continueTimer = null;

  function awaitImg(img) {
    if (!img) return Promise.resolve();
    if (img.complete) {
      return img.decode ? img.decode().catch(() => {}) : Promise.resolve();
    }
    return new Promise(resolve => {
      const done = () => resolve(undefined);
      img.addEventListener('load', () => (img.decode ? img.decode().then(done, done) : done()), { once: true });
      img.addEventListener('error', done, { once: true });
    });
  }

  function preloadLaunchAssets(container) {
    const scene = $('#hero-bg');
    const tasks = [awaitImg(scene.pending || scene.lastElementChild), awaitImg($('#hero-logo-wrap img'))];
    const rows = $$('.media-row', container).slice(0, 2);
    rows.forEach(row => {
      $$('.card-img[loading="eager"]', row).forEach(img => tasks.push(awaitImg(img)));
    });
    // The boot watchdog handles a failed connection. On TV wait for eager
    // cards to decode; on desktop/mobile cap the wait so Home paints immediately.
    const all = Promise.all(tasks);
    const settled = television ? all : Promise.race([all, new Promise(resolve => setTimeout(resolve, 400))]);
    return settled.then(() => new Promise(resolve => requestAnimationFrame(resolve)));
  }

  // The shelves further down have no cards yet, their titles change all the same.
  function updateCards(same, fields) {
    for (const media of new Set([state.heroItem, spotlight?.item, ...state.rows.flatMap(row => row.items || [])])) {
      if (same(media)) Object.assign(media, fields);
    }
    for (const card of $$('[data-type][data-id]')) {
      if (same(card.media)) { Object.assign(card.media, fields); updateCardStatus(card); }
    }
    if (!same(state.heroItem)) return;
    const btn = $('#hero-actions .play-action');
    if (btn) btn.innerHTML = playLabel(state.heroItem, true);
    $('#hero-meta').innerHTML = metadata(state.heroItem, false);
  }

  // Titles seen or marked since. Only the server knows which episode comes next, and all their cards have to say the same.
  const touched = new Map();
  async function refreshTouched() {
    const gen = cacheGen;
    await Promise.all(Array.from(touched, async ([key, item]) => {
      const r = await readCatalog(`/api/tv/detail/${item.media_type}/${item.id}`);
      if (gen !== cacheGen || !r.ok || !r.data?.item) { state.playbackDirty = true; return; }     // The next visit asks again.
      touched.delete(key);
      const fresh = r.data.item;
      const fields = {};
      for (const name of ['available', 'status', 'play', 'played', 'played_pct', 'resume_ticks', 'remaining_min', 'next_up',
        'season_number', 'episode_number', 'episode_label', 'next_air_date',
        'download_progress', 'download_speed', 'download_eta']) fields[name] = fresh[name];
      if (fresh.episode_name) fields.episode_name = fresh.episode_name;
      else {
        updateCards(media => media && mediaKey(media) === key
          && (media.season_number !== fresh.season_number || media.episode_number !== fresh.episode_number), {episode_name: undefined});
      }
      for (const name of ['poster', 'backdrop', 'backdrop_hd']) {
        if (!fresh[name]) continue;
        updateCards(media => media && mediaKey(media) === key && typeof media[name] === 'string'
          && media[name].startsWith('/api/tv/frame/'), {[name]: fresh[name]});
      }
      updateCards(media => media && mediaKey(media) === key, fields);
    }));
  }

  function scheduleContinueRefresh() {
    clearTimeout(continueTimer);
    const targetTab = state.tab;
    const page = state.page;
    continueTimer = setTimeout(async () => {
      if (player.active || activeScope().id !== 'app' || state.tab !== targetTab || state.page !== page) return;
      const gen = cacheGen;
      let homeOk = false;
      const synced = refreshTouched().then(() => { if (homeOk && !touched.size && gen === cacheGen) state.playbackDirty = false; });
      if (targetTab === 'search') return;
      const r = await api('/api/tv/home?tab=' + targetTab + (targetTab === 'home' ? '&limit=1&offset=0' : ''));
      if (!r.ok || player.active || activeScope().id !== 'app' || state.tab !== targetTab || state.page !== page) return;
      if (!Array.isArray(r.data?.rows)) return;
      homeOk = true;
      if (!touched.size && gen === cacheGen) state.playbackDirty = false;
      void synced;
      if (targetTab === 'mylist') {
        renderMyListRows(r.data.rows, true);
        return;
      }
      if (targetTab === 'home' && (spotClock || r.data.spotlight_clock)) applySpotlight(r.data);
      const resumeRow = r.data.rows.find(row => row.id === 'continue-watching');
      // Re-index the window if the resume shelf was added or removed.
      // Restore both the selected item and the viewport, including deep rows.
      const origin = state.heroCard;
      const row = origin && origin.shelf;
      const rows = state.rows.filter(entry => entry.id !== 'continue-watching' && entry.items.length);
      if (resumeRow && resumeRow.items.length) rows.unshift(resumeRow);
      state.rows = rows;
      const index = Math.max(0, row ? rows.findIndex(entry => entry.id === row.data.id) : 0);
      const browse = $('#view-browse');
      const top = browse.scrollTop;
      const offsets = new Map();
      if (!television) {
        for (const section of $$('#rows-container .media-row')) {
          offsets.set(section.shelf.data.id, section.shelf.frame.scrollLeft);
        }
      }
      const catalog = renderRows($('#rows-container'), rows, index);
      if (!catalog) return;
      const dest = catalog.shelves[index];
      if (!television) {
        browse.scrollTop = top;
        for (const shelf of catalog.shelves) {
          const offset = offsets.get(shelf.data.id);
          if (offset) shelf.frame.scrollLeft = offset;
        }
      } else if (row && dest.data.id === row.data.id) translateShelf(dest, row.first);
      const same = origin && Array.from(dest.track.children).find(c => mediaKey(c.media) === mediaKey(origin.media)
        && c.media.episode_number === origin.media.episode_number && c.media.season_number === origin.media.season_number);
      state.heroCard = same || dest.track.firstElementChild;
      if (state.focusedEl === origin) setFocus(state.heroCard, television);
      else if (state.lastContent === origin) state.lastContent = state.heroCard;
    }, 450);
  }

  let tabsPrewarmed = false;
  function prewarmBrowseTabs(delay) {
    if (tabsPrewarmed) return;
    tabsPrewarmed = true;
    setTimeout(async () => {
      if (player.active || document.hidden) return;
      for (const tab of ['movies', 'series']) {
        if (player.active || document.hidden) return;
        const path = '/api/tv/home?tab=' + tab;
        if (!cached(path)) await readCatalog(path);
      }
    }, delay);
  }

  function finishLaunchReveal() {
    if (launchRevealed) return;
    launchRevealed = true;
    document.body.classList.remove('booting');
    clearTimeout(launchFailsafe);
    launchScene?.dispose();
    launchScene = null;
    $('#launch')?.remove();
    window.spectreMac?.notifyReady?.();
    const defer = television && (spotlight || detailSpotlight);
    if (defer) probeAfter = performance.now() + spotlightDelay;
    if (spotlight || detailSpotlight) reconcileSpotlight();
    prewarmBrowseTabs(defer ? spotlightDelay : 2500);
  }

  function startLaunchIntro() {
    const launch = $('#launch');
    // index.html starts it before this script arrives.
    launchScene = launch && window.spectreIntro;
    if (launchScene) launchScene.finish = finishLaunchReveal;
  }

  // OK pressed before Home is ready still counts: the intro ends as soon as there is something behind it.
  let skipWanted = false;
  function skipLaunch() {
    if (launchAssetsReady) finishLaunchReveal();
    else skipWanted = true;
  }

  function triggerLaunchReveal() {
    if (launchRevealed || launchAssetsReady) return;
    launchAssetsReady = true;
    if (skipWanted) return finishLaunchReveal();
    if (launchScene) launchScene.ready();
    else finishLaunchReveal();
  }

  function focusLoadedPage(skipReveal = false) {
    if (activeScope().id === 'app' && !visible(state.focusedEl)) {
      setFocus(firstContent() || navCurrent(), false);
    }
    if (!skipReveal) triggerLaunchReveal();
  }

  function renderBrowseError(tab, message) {
    const container = $('#rows-container');
    container.innerHTML = `<div class="browse-error"><p class="empty">${esc(message || 'Catalog unavailable.')}</p></div>`;
    const retry = button('btn-primary', 'Try again', () => {
      state.focusedEl = null;
      invalidateCatalog();      // A request that still hangs must not answer for the new one.
      loadBrowseTab(tab, ++state.page);
    });
    $('.browse-error', container).appendChild(retry);
    if (activeScope().id === 'app' && !visible(state.focusedEl)) setFocus(retry, false);
  }

  async function loadBrowseTab(tab, page) {
    const container = $('#rows-container');
    if (!television) $('#view-browse').scrollTop = 0;
    const booting = !!$('#launch') && !launchRevealed;
    $('#hero').classList.add('hidden');
    $('#hero-actions').innerHTML = '';
    state.heroCard = null;
    container.innerHTML = '';
    stopScroll(container);
    container.scrollTop = 0;
    const fullPath = '/api/tv/home?tab=' + tab;
    const fresh = cached(fullPath), hit = fresh || cache.get(fullPath)?.response;
    const progressive = tab === 'home' && !hit;
    const path = progressive ? '/api/tv/home?tab=home&limit=4&offset=0' : fullPath;
    const gen = cacheGen;
    if (!hit && !booting) pageLoader(true);
    const r = hit || await readCatalog(path);
    if (page !== state.page || state.tab !== tab) return;
    pageLoader(false);
    if (gen !== cacheGen && (r.data?.spotlight || r.data?.spotlight_clock)) return loadBrowseTab(tab, page);
    if (!r.ok) {
      renderBrowseError(tab, 'Catalog unavailable. Check Settings.');
      focusLoadedPage();
      return;
    }
    state.heroItem = null;
    state.rows = (r.data.rows || []).slice();
    if (!hit && r.data.active_downloads) {
      state.activeDownloads = r.data.active_downloads;
    }
    const rows = state.rows.filter(row => row.items?.length);
    const split = television && !progressive && rows.length > 8;
    const catalog = renderRows(container, split ? rows.slice(0, 4) : rows);
    if (split && catalog) extendBrowse(catalog, rows.slice(4));
    if (state.activeDownloads.length || state.rows.some(row => row.items?.some(item => arriving(item.status)))) pollDownloads();
    const first = $('.row-track > .focusable', container);
    const heroItem = first ? first.media : (r.data.hero || [])[0];
    if (tab === 'home' && gen === cacheGen && (r.data.spotlight || r.data.spotlight_clock)) {
      state.heroCard = catalog?.shelves[0]?.track.firstElementChild || first;
      applySpotlight(r.data, true);
    }
    renderHero(spotlight?.item || heroItem);
    if (progressive) {
      if (r.data.has_more) {
        readCatalog('/api/tv/home?tab=home&offset=4&limit=40').then(more => {
          if (!more.ok) return;
          const baseRows = r.data.rows || [];
          const seenIds = new Set(baseRows.map(row => row.id));
          const extra = (more.data.rows || []).filter(row => !seenIds.has(row.id));
          if (gen === cacheGen) {
            rememberCatalog(fullPath, {
              ...r,
              data: { ...r.data, rows: [...baseRows, ...extra], has_more: false },
            });
          }
          if (page !== state.page || state.tab !== tab || gen !== cacheGen) return;
          if (!extra.length) return;
          const liveSeen = new Set(state.rows.map(row => row.id));
          const fresh = extra.filter(row => !liveSeen.has(row.id));
          if (!fresh.length) return;
          state.rows = state.rows.concat(fresh);
          if (catalog && catalog.track.isConnected) {
            extendBrowse(catalog, fresh);
          } else if (!catalog && !$('.catalog-track', container)) {
            renderRows(container, state.rows);
            const firstCard = $('.row-track > .focusable', container);
            if (!state.heroItem && firstCard) renderHero(firstCard.media);
            focusLoadedPage(booting);
          }
        }).catch(() => {});
      } else if (gen === cacheGen) {
        rememberCatalog(fullPath, r);
      }
    }
    focusLoadedPage(booting);
    if (hit && !fresh) { readCatalog(fullPath); scheduleContinueRefresh(); }
    if (booting) {
      await preloadLaunchAssets(container);
      if (page === state.page && state.tab === tab) triggerLaunchReveal();
    }
  }

  function switchTab(tab) {
    pageLoader(false);
    if (spotClock || spotlight || detailSpotlight || detailClock) resetSpotlight();
    state.hoverCard = null;
    ++state.page;
    ++state.searchSeq;
    clearTimeout(state.searchTimer);
    state.searchTimer = null;
    state.enterSearchFrom = null;
    resumeSearchPaint();
    cancelPreview();
    if (state.searchCtrl) state.searchCtrl.abort();
    state.searchCtrl = null;
    invalidatePanels();
    $('#toast').classList.add('hidden');
    if (state.focusedEl) state.focusedEl.classList.remove('focused');
    state.focusedEl = null;
    state.lastContent = null;
    state.tab = tab;
    app.classList.remove('bar-solid');
    stopScroll($('#stage'));
    $('#stage').scrollTop = 0;
    state.heroCard = state.heroItem = null;
    state.rows = [];
    if (!isBrowse()) {
      clearScene($('#hero-bg'));
      releaseImages($('#hero-logo-wrap'));
      $('#hero-actions').replaceChildren();
      releaseImages($('#rows-container'));
      clearBackdrops();
    }
    if (tab !== 'mylist') {
      releaseImages($('#resume-rows'));
      releaseImages($('#mylist-rows'));
    }
    if (tab !== 'settings') {
      closeLanguages();
      $('#cfg-tmdb').value = '';
    }
    if (tab !== 'search') {
      state.searchOrigin = null;
      stopScroll($('.search-left'));
      stopScroll($('#search-results'));
      $('#search-results-head').removeAttribute('aria-busy');
      $('#search-results').removeAttribute('aria-busy');
      searchPosters?.disconnect();
      releaseImages($('#search-results'));
      clearSearchAutocomplete();
    }
    navTabs.forEach(b => {
      b.classList.toggle('active', b.dataset.nav === tab);
      if (b.dataset.nav === tab) b.setAttribute('aria-current', 'page');
      else b.removeAttribute('aria-current');
    });
    const view = isBrowse() ? 'browse' : tab;
    $$('.view').forEach(el => el.classList.toggle('hidden', el.id !== 'view-' + view));
    $('#app').dataset.view = view;
    if (isBrowse()) loadBrowseTab(tab, state.page);
    else if (tab === 'search') {
      renderRecentSearches();
      setFocus(searchDefaultFocus(), false);
      if (!kbHidden()) pauseSearchPaint(165);   // Let the keyboard appear before decoding the first posters.
      runSearch($('#search-input').value);
    } else if (tab === 'mylist') loadMyListView(state.page);
    else {
      loadSettingsView();
      stopDownloadsPoll();
      setFocus(firstContent(), false);
    }
    if (tab !== 'settings' && state.activeDownloads.length) pollDownloads();
  }

  function stopDownloadsPoll() {
    ++state.pollSeq;
    clearTimeout(state.pollTimer);
    state.pollTimer = null;
  }

  async function pollDownloads() {
    stopDownloadsPoll();
    if (player.active || document.hidden || state.tab === 'settings') return;
    const seq = state.pollSeq;
    const r = await api('/api/tv/downloads', {retry: false});
    if (seq !== state.pollSeq || player.active || document.hidden || state.tab === 'settings') return;
    if (r.ok && Array.isArray(r.data.active)) {
      const previous = state.activeDownloads;
      const live = state.activeDownloads = r.data.active;
      const changed = new Set();
      function refresh(item, title = item) {
        if (!item || !title) return false;
        if (changed.has(item)) return true;
        const matches = d => mediaKey(d) === mediaKey(title) && (title.media_type !== 'tv' ||
          (d.season === (item === title ? item.season_number : state.selectedSeason) && d.episode === item.episode_number));
        const row = live.find(matches);
        if (!row && !arriving(item.status || item.play?.state)) return false;
        item.status = row?.status || (row ? 'downloading' : 'available');
        item.download_progress = row?.progress ?? 100;
        item.download_speed = row?.speed || 0;
        item.download_eta = row?.eta || 0;
        changed.add(item);
        return true;
      }
      for (const card of $$('[data-type][data-id]')) {
        if (refresh(card.media)) updateCardStatus(card);
      }
      for (const row of $$('.episode-row')) {
        if (refresh(row.episode, state.currentDetail)) updateEpisodeState(row);
      }
      for (const [item, id] of [[state.heroItem, '#hero-meta'], [state.currentDetail, '#detail-meta']]) {
        if (refresh(item)) $(id).innerHTML = metadata(item, item === state.currentDetail);
      }
      if (previous.length !== live.length || previous.some(d => !live.some(row => mediaKey(row) === mediaKey(d)))) {
        invalidateCatalog();
      }
    }
    if (state.activeDownloads.length || (!r.ok && arriving(state.currentDetail?.status))) state.pollTimer = setTimeout(pollDownloads, 5000);
  }

  async function boot() {
    updateDeviceMode();
    if (!television) {
      app.classList.add('pointer');
      const browse = $('#view-browse');
      browse.addEventListener('scroll', () => {
        app.classList.toggle('bar-solid', isBrowse() && browse.scrollTop > 8);
        if (spotlight && activeScope() === app) {
          const outside = browse.scrollTop >= $('#hero').offsetHeight;
          if (outside !== heroOutside) {
            heroOutside = outside;
            reconcileSpotlight();
          }
        }
      }, { passive: true });
      coarse.addEventListener?.('change', resizeLayout);
    }
    bindHistory();
    updateClock();
    setInterval(updateClock, 15000);
    bindGlobalKeys();
    bindSpotlightEvents();
    const resize = new ResizeObserver(() => { invalidatePanels(); positionDetailMorePanel(); });
    for (const panel of $$('.settings-grid, .detail-hero-grid')) resize.observe(panel);
    initSearchUI();
    initSettingsHandlers();
    $('#detail-back').innerHTML = icon('back') + 'Back';
    $('#extras-close').innerHTML = icon('close') + 'Close';
    if ($('#episodes-back')) $('#episodes-back').innerHTML = icon('back') + 'Back';
    $('#search-clear').innerHTML = icon('close');
    document.addEventListener('error', e => {
      if (!(e.target instanceof HTMLImageElement)) return;
      // Logo fallback belongs to renderTitle. A still can retry at its
      // original catalog resolution before exposing the episode placeholder.
      if (e.target.classList.contains('hero-logo-img')) return;
      if (e.target.classList.contains('still-img')) {
        const fallback = tmdbSize(e.target.src, 'w300');
        if (fallback !== e.target.src) {
          e.target.src = fallback;
          return;
        }
      }
      if (e.target.classList.contains('suggest-thumb')) {
        e.target.remove();
        return;
      }
      if (e.target.classList.contains('card-img')) {
        const step = Number(e.target.dataset.retry || 0);
        if (step === 0) {
          const bigger = tmdbSize(e.target.src, 'w500');
          if (bigger && bigger !== e.target.src) {
            e.target.dataset.retry = '1';
            e.target.src = bigger;
            return;
          }
        }
        if (step < 2) {
          const btn = e.target.closest('button');
          const media = btn && btn.media;
          const altArt = media && (media.backdrop || media.poster);
          const altUrl = altArt ? tmdbSize(altArt, 'w780') : '';
          if (altUrl && altUrl !== e.target.src) {
            e.target.dataset.retry = '2';
            e.target.src = altUrl;
            return;
          }
        }
      }
      const card = e.target.closest('.card-surface');
      if (card && !$('.card-info', card)) {
        card.parentElement.classList.add('missing');
        card.insertAdjacentHTML('beforeend', `<span class="card-info">${esc(card.parentElement.media.title)}</span>`);
      }
      e.target.remove();
    }, true);
    for (const b of $$('.nav-btn')) {
      if (!television && b.dataset.nav !== 'search') b.insertAdjacentHTML('afterbegin', icon(b.dataset.nav));
      b.onclick = () => {
        if (television && spotlight && b.dataset.nav === 'home' && state.tab === 'home') {
          setFocus(b, false);
          restorePremiere();
        } else switchTab(b.dataset.nav);
      };
    }
    $('#detail-back').onclick = closeDetail;
    $('#extras-close').onclick = closeExtras;
    if ($('#episodes-back')) $('#episodes-back').onclick = closeEpisodesOverlay;
    // The results scroll on their own beside the keyboard, the whole page scrolls on a phone.
    for (const el of [$('#search-results'), $('.search-layout')]) {
      el?.addEventListener('scroll', () => {
        if (el.scrollTop + el.clientHeight >= el.scrollHeight - 420) maybeExtendSearch();
      }, { passive: true });
    }
    if ($('#detail-overlay')) {
      $('#detail-overlay').addEventListener('click', e => {
        if (e.target.closest('#detail-more-panel, #detail-more-btn')) return;
        closeMorePanel();
      });
    }
    bindTrailer();
    $('#exit-cancel').onclick = handleBack;
    $('#exit-confirm').onclick = () => {
      if (window.webOSSystem && window.webOSSystem.close) window.webOSSystem.close();
      else if (android) android.exit();
      else window.close();
    };
    window.addEventListener('offline', () => showToast('Connection lost…', 'err', 6000));
    window.addEventListener('online', () => {
      showToast('Reconnected to Spectre.');
      if (isBrowse() && !$('#rows-container .media-row')) loadBrowseTab(state.tab, state.page);
    });
    reducedMotion.addEventListener?.('change', () => {
      if (spotlight || detailSpotlight) { disposeSpotlight(); reconcileSpotlight(); }
    });
    const hash = location.hash.slice(1);
    const initialTab = [...browseTabs, 'search', 'mylist', 'settings'].includes(hash) ? hash : 'home';
    launchFailsafe = setTimeout(() => {
      if (launchAssetsReady || launchRevealed) return;
      if (isBrowse() && !$('#rows-container').childElementCount) {
        renderBrowseError(state.tab, 'Connecting to Spectre…');
      }
      triggerLaunchReveal();
    }, 7500);
    startLaunchIntro();
    const bootPromise = api('/api/tv/bootstrap');
    switchTab(initialTab);
    if (!isBrowse()) triggerLaunchReveal();
    const b = await bootPromise;
    if (b.ok) {
      state.config = b.data.config;
      try {
        if (b.data.config && b.data.config.prefs && typeof b.data.config.prefs.intro_sound === 'boolean') {
          localStorage.setItem('spectre_intro_sound', b.data.config.prefs.intro_sound ? '1' : '0');
        }
      } catch (_) {}
      if (spotlight || detailSpotlight) reconcileSpotlight();
      if (b.data.active_downloads && state.tab !== 'settings') {
        state.activeDownloads = b.data.active_downloads;
        if (state.activeDownloads.length) pollDownloads();
      }
    }
  }
  document.addEventListener('DOMContentLoaded', boot);
})();
