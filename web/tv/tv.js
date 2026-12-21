import {api, button, byId, controls, element, episode, icon, isTV, moveFocus, playLabel, time} from './ui.js';
import {createPlayer} from './player.js';

const main = byId('main'), detail = byId('detail');
const nav = Array.from(document.querySelector('nav').querySelectorAll('button'));
const tabs = new Map(nav.map(node => [node.getAttribute('data-tab'), node]));
let data, tab = 'home', query = '', revision = 0, previousFocus, notification;
let scene, sceneTimer, sceneRevision = 0, asleep = false;
const player = createPlayer(() => refresh(true));

function toast(value) {
  clearTimeout(notification);
  const node = byId('toast');
  node.textContent = value;
  node.hidden = false;
  notification = setTimeout(() => { node.hidden = true; }, 3500);
}

function focusFirst(node) {
  node.querySelector(controls)?.focus({preventScroll: true});
}

function disposeScene() {
  ++sceneRevision;
  scene?.dispose();
  scene = null;
}

function activity() {
  if (document.hidden || asleep || player.active) scene?.pause();
  else scene?.resume(data.config.prefs.spotlight_sound);
}

async function spotlight(hero, item, actions, surface) {
  const manifest = data.spotlight;
  if (!manifest || manifest.tmdb_id !== item.tmdb_id || manifest.media_type !== item.media_type) return;
  const generation = ++sceneRevision;
  const stage = element('div', 'scene');
  const over = element('div', 'scene over');
  stage.setAttribute('aria-hidden', 'true');
  over.setAttribute('aria-hidden', 'true');
  hero.append(stage, over);
  const mute = button('Sound on', () => scene?.setMuted(mute.getAttribute('aria-pressed') === 'true'));
  mute.id = surface === 'home' ? 'hero-spotlight-mute' : 'detail-spotlight-mute';
  if (manifest.audio && data.config.prefs.spotlight_sound) actions.append(mute);
  try {
    const {mount} = await import('./spotlights/runtime.js');
    if (generation !== sceneRevision || !hero.isConnected) return;
    scene = mount({
      root: stage, overRoot: over, heroEl: hero, surface, item, manifest, isTV: isTV(),
      isMobile: innerWidth <= 760, reducedMotion: matchMedia('(prefers-reduced-motion: reduce)').matches,
      autoplay: false, onMute(muted) {
        mute.setAttribute('aria-pressed', String(!muted));
        mute.textContent = muted ? 'Sound on' : 'Mute';
      },
    });
    activity();
  } catch (_) {
    stage.remove();
    over.remove();
    mute.remove();
  }
}

function artwork(item, featured = false) {
  const image = new Image();
  const local = '/api/tv/frame/' + item.play_id;
  image.alt = '';
  image.loading = featured ? 'eager' : 'lazy';
  image.decoding = 'async';
  image.onerror = () => {
    if (image.getAttribute('src') !== local) image.src = local;
    else image.remove();
  };
  image.src = item.backdrop ? (featured ? item.backdrop : item.backdrop.replace('/w1280/', '/w780/')) : local;
  return image;
}

function play(item) {
  scene?.pause();
  player.open(item);
}

function watchButton(item) {
  const node = button('', async () => {
    if (node.hasAttribute('aria-busy')) return;
    node.setAttribute('aria-busy', 'true');
    try {
      const enabled = !item.in_watchlist;
      await api('watchlist', {id: item.id, enabled});
      item.in_watchlist = enabled;
      update();
      toast(enabled ? 'Added to My List' : 'Removed from My List');
      if (detail.hidden) await refresh(true);
    } catch (error) {
      toast(error.message);
    } finally {
      node.removeAttribute('aria-busy');
    }
  });
  function update() {
    node.replaceChildren(icon(item.in_watchlist ? 'check' : 'plus'), 'My List');
    node.setAttribute('aria-pressed', String(item.in_watchlist));
  }
  update();
  return node;
}

function hero(item, isDetail = false) {
  const section = element('section', 'hero');
  const copy = element('div', 'copy');
  const actions = element('div', 'actions');
  const kind = item.media_type === 'movie' ? 'Movie' : 'Series';
  const featured = data.spotlight && item.tmdb_id === data.spotlight.tmdb_id &&
                   item.media_type === data.spotlight.media_type;
  const tagline = featured ? data.spotlight.kicker : kind;
  const info = [tagline, item.year, episode(item), item.ended && 'Watched'].filter(Boolean).join('  ·  ');
  copy.append(element('p', 'kicker', info), element('h1', '', item.title));
  if (item.overview) copy.append(element('p', 'summary', item.overview));
  actions.append(button(playLabel(item), () => play(item), 'primary', 'play'));
  if (!isDetail) actions.append(button('Details', () => openDetail(item.id), '', 'info'));
  else if (item.position) actions.append(button('Start over', () => play({...item, position: 0})));
  actions.append(watchButton(item));
  copy.append(actions);
  section.append(artwork(item, true), copy);
  if (featured) void spotlight(section, item, actions, isDetail ? 'detail' : 'home');
  return section;
}

function marker(card, item) {
  if (!item.position || !item.duration || item.ended) return;
  const progress = element('span', 'progress');
  const bar = element('span');
  bar.style.transform = 'scaleX(' + Math.min(1, item.position / item.duration) + ')';
  progress.append(bar);
  card.append(progress);
}

function card(item) {
  const node = button('', () => openDetail(item.id), 'card');
  node.dataset.id = item.id;
  const art = element('span', 'art');
  art.append(artwork(item));
  marker(art, item);
  const label = item.ended ? 'Watched' : item.position ? time(item.duration - item.position) + ' left' : '';
  const info = [item.year, episode(item), label].filter(Boolean).join('  ·  ');
  node.append(art, element('strong', '', item.title), element('span', 'meta', info));
  return node;
}

function shelf(row, grid = false) {
  const section = element('section', 'shelf');
  section.id = 'row-' + row.id;
  const track = element('div', grid ? 'grid' : 'track');
  track.append(...row.items.map(card));
  section.append(element('h2', '', row.title), track);
  return section;
}

function closeDetail() {
  if (detail.hidden) return;
  disposeScene();
  detail.hidden = true;
  detail.replaceChildren();
  document.querySelector('header').removeAttribute('inert');
  main.removeAttribute('inert');
  previousFocus?.focus({preventScroll: true});
}

async function openDetail(id) {
  const version = ++revision;
  try {
    const {item} = await api('detail/' + id);
    if (version !== revision || player.active) return;
    previousFocus = document.activeElement;
    disposeScene();
    main.setAttribute('inert', '');
    document.querySelector('header').setAttribute('inert', '');
    const back = button('Back', () => refresh(true), 'close', 'back');
    detail.replaceChildren(back, hero(item, true));
    if (item.episodes) {
      let season, list;
      for (const ep of item.episodes) {
        if (ep.season !== season) {
          season = ep.season;
          list = element('div', 'episodes');
          detail.append(element('h2', '', 'Season ' + season), list);
        }
        const progress = ep.progress || {};
        const subtitle = progress.ended ? 'Watched' : progress.position ? 'Resume at ' + time(progress.position) : 'Play';
        const control = button('Episode ' + ep.episode, () => play({
          ...item, ...ep, id: item.id, play_id: ep.id, position: progress.ended ? 0 : (progress.position || 0),
        }), 'episode', 'play');
        control.append(element('span', 'meta', subtitle));
        marker(control, progress);
        list.append(control);
      }
    }
    detail.hidden = false;
    detail.scrollTop = 0;
    focusFirst(detail.querySelector('.actions'));
  } catch (error) { toast(error.message); }
}

function empty(title, text, action) {
  const node = element('section', 'message');
  const mark = new Image();
  mark.src = 'brand-emblem.webp';
  mark.alt = '';
  node.append(mark, element('h1', '', title), element('p', '', text));
  if (action) node.append(action);
  return node;
}

async function scan() {
  try {
    const {files} = await api('scan', {});
    await refresh(true);
    toast(`${files} media file${files === 1 ? '' : 's'} found`);
  } catch (error) { toast(error.message); }
}

function settings() {
  const panel = element('section', 'panel');
  const {tmdb, vaapi, prefs} = data.config;
  const audio = button('', async () => {
    try {
      const result = await api('config', {spotlight_sound: !prefs.spotlight_sound});
      prefs.spotlight_sound = result.prefs.spotlight_sound;
      update();
    } catch (error) { toast(error.message); }
  });
  function update() {
    audio.textContent = 'Spotlight sound ' + (prefs.spotlight_sound ? 'on' : 'off');
    audio.setAttribute('aria-pressed', String(prefs.spotlight_sound));
  }
  update();
  panel.append(element('h1', '', 'Settings'), element('h2', '', 'Library'),
    element('p', '', data.count + (data.count === 1 ? ' title' : ' titles') + ' in this household'),
    button('Scan library', scan), element('h2', '', 'Playback'), audio,
    element('p', '', vaapi ? 'Intel VAAPI enabled' : 'Software transcoding'),
    element('h2', '', 'Metadata & Credits'), element('p', '', tmdb ? 'TMDB enabled' : 'Using filenames and local video frames'),
    element('small', '', 'This product uses the TMDB API but is not endorsed or certified by TMDB.'));
  if (window.spectreMac) panel.append(button('Change Server', () => window.spectreMac.switchServer()));
  return panel;
}

function search() {
  const panel = element('section', 'search');
  const input = document.createElement('input');
  input.type = 'search';
  input.placeholder = 'Search movies and series...';
  input.setAttribute('aria-label', 'Search movies and series');
  input.autocomplete = 'off';
  input.maxLength = 200;
  input.value = query;
  const results = element('div');
  results.setAttribute('aria-live', 'polite');
  let timer, request;
  async function run() {
    request?.abort();
    request = new AbortController();
    const {signal} = request;
    if (!query.trim()) return results.replaceChildren();
    try {
      const {results: items} = await api('search?q=' + encodeURIComponent(query), undefined, signal);
      if (!signal.aborted) results.replaceChildren(items.length
        ? shelf({id: 'results', title: 'Results', items}, true)
        : element('p', 'no-results', 'No titles found.'));
    } catch (error) {
      if (!signal.aborted) toast(error.message);
    }
  }
  input.oninput = () => {
    query = input.value;
    clearTimeout(timer);
    request?.abort();
    timer = setTimeout(run, 160);
  };
  input.onkeydown = event => {
    if (event.key === 'Enter') {
      event.preventDefault();
      focusFirst(results);
    }
  };
  panel.append(input, results);
  void run();
  return panel;
}

function render() {
  disposeScene();
  main.replaceChildren();
  for (const [name, node] of tabs) {
    if (name === tab) node.setAttribute('aria-current', 'page');
    else node.removeAttribute('aria-current');
  }
  if (tab === 'settings') return main.append(settings());
  if (tab === 'search') return main.append(search());
  if (!data.count) {
    main.append(empty('Your library is empty', 'Add videos to Movies or Series, then scan your library.',
                      button('Scan library', scan, 'primary')));
    return;
  }
  const rows = data.rows.filter(row => row.items.length);
  if (tab === 'home') {
    main.append(hero(data.hero));
    const seen = new Set();
    for (const row of rows) {
      const items = row.items.filter(item => !seen.has(item.id));
      if (items.length) main.append(shelf({...row, items}));
      for (const item of items) seen.add(item.id);
    }
  } else {
    const row = rows.find(row => row.id === tab);
    if (row) main.append(shelf(row, true));
    else if (tab === 'watchlist') main.append(empty('My List', 'Choose My List on any title to save it here.', null));
    else main.append(empty('No ' + tab + ' yet', 'Add files to your library, then scan again.', button('Scan library', scan)));
  }
}

function switchTab(name) {
  if (!data || player.active) return;
  ++revision;
  closeDetail();
  tab = name;
  render();
  main.scrollTop = 0;
  if (tab === 'search') focusFirst(main);
  else tabs.get(tab)?.focus({preventScroll: true});
}

async function refresh(restore = false) {
  const active = detail.hidden ? document.activeElement : previousFocus;
  const target = active?.dataset?.id, row = active?.closest?.('.shelf')?.id;
  const offset = main.scrollTop;
  closeDetail();
  const version = ++revision;
  try {
    const page = await api('bootstrap');
    if (version !== revision || player.active) return;
    data = page;
    render();
    clearTimeout(sceneTimer);
    if (data.clock) {
      const delay = data.clock.next_change_ms - data.clock.now_ms;
      sceneTimer = setTimeout(() => {
        if (detail.hidden && !player.active) void refresh(true);
      }, Math.min(2147483647, Math.max(500, delay)));
    }
    if (restore) main.scrollTop = offset;
    // Older TV engines without CSS.escape can still restore ordinary catalog IDs.
    const escaped = target && (window.CSS?.escape ? CSS.escape(target) : /^[\w-]+$/.test(target) && target);
    const selector = escaped && `[data-id="${escaped}"]`;
    const restored = /** @type {HTMLElement} */ (selector && (byId(row)?.querySelector(selector) || main.querySelector(selector)));
    if (restored) {
      restored.focus({preventScroll: true});
      restored.scrollIntoView({block: 'nearest', inline: 'nearest'});
    } else if (restore && nav.includes(active)) active.focus();
    else if (main.querySelector(controls)) focusFirst(main);
    else tabs.get(tab).focus();
  } catch (error) {
    if (version !== revision) return;
    main.replaceChildren(empty('Library unavailable', 'Check the server connection and try again.',
                                button('Try again', () => refresh(), 'primary')));
    focusFirst(main);
  } finally {
    window.spectreMac?.notifyReady?.();
  }
}

for (const [name, node] of tabs) {
  node.prepend(icon(name === 'watchlist' ? 'mylist' : name));
  node.addEventListener('click', () => switchTab(name));
}

document.addEventListener('keydown', event => {
  if (player.active) return player.key(event);
  scene?.interact?.(performance.now());
  const key = event.key;
  const input = event.target instanceof HTMLInputElement;
  if (key === 'Escape' || event.keyCode === 461 || (key === 'Backspace' && !input)) {
    event.preventDefault();
    if (!detail.hidden) void refresh(true);
    else if (tab !== 'home') switchTab('home');
    else if (window.webOSSystem) window.webOSSystem.close?.();
    else { main.scrollTop = 0; focusFirst(main); }
  } else if (key === '/' && !input) {
    event.preventDefault();
    switchTab('search');
  } else if (key.startsWith('Arrow')) {
    if (input && ['ArrowLeft', 'ArrowRight'].includes(key)) return;
    event.preventDefault();
    moveFocus(detail.hidden ? byId('app') : detail, key);
  } else if (event.keyCode === 415 && !input) {
    const scope = detail.hidden ? main : detail;
    const id = /** @type {HTMLElement} */ (document.activeElement)?.dataset.id;
    const item = id && data.rows.flatMap(r => r.items).find(c => c.id === id);
    if (item) play(item);
    else /** @type {HTMLButtonElement} */ (scope.querySelector('.primary'))?.click();
  }
});

function updateClock() {
  byId('clock').textContent = new Date().toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
}
updateClock();
setInterval(updateClock, 15000);
window.addEventListener('spectremac:sleep', event => {
  asleep = /** @type {CustomEvent} */ (event).detail.asleep;
  activity();
});
document.addEventListener('visibilitychange', activity);
window.addEventListener('pagehide', disposeScene);
void refresh();
