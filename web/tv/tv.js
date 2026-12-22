import {
  api, button, byId, cardBadge, controls, defaultSeason, element, episode,
  groupSeasons, icon, isTV, moveFocus, playLabel, specPills, time,
} from './ui.js';
import {
  getAmbientPref, mountAmbient, prefersReducedMotion, setAmbientPref, shouldRunAmbient,
} from './ambient.js';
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
  else scene?.resume(data?.config?.prefs?.spotlight_sound);
}

async function spotlight(heroEl, item, actions, surface) {
  const manifest = data.spotlight;
  if (!manifest || manifest.tmdb_id !== item.tmdb_id || manifest.media_type !== item.media_type) return;
  const generation = ++sceneRevision;
  const stage = element('div', 'scene');
  const over = element('div', 'scene over');
  stage.setAttribute('aria-hidden', 'true');
  over.setAttribute('aria-hidden', 'true');
  heroEl.append(stage, over);
  const mute = button('Sound on', () => scene?.setMuted(mute.getAttribute('aria-pressed') === 'true'));
  mute.id = surface === 'home' ? 'hero-spotlight-mute' : 'detail-spotlight-mute';
  if (manifest.audio && data.config.prefs.spotlight_sound) actions.append(mute);
  try {
    const {mount} = await import('./spotlights/runtime.js');
    if (generation !== sceneRevision || !heroEl.isConnected) return;
    scene = mount({
      root: stage, overRoot: over, heroEl, surface, item, manifest, isTV: isTV(),
      isMobile: innerWidth <= 760, reducedMotion: prefersReducedMotion(),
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

function ambientHero(heroEl) {
  if (!shouldRunAmbient()) return;
  const stage = element('div', 'scene ambient');
  stage.setAttribute?.('aria-hidden', 'true');
  heroEl.append(stage);
  try {
    scene = mountAmbient({
      root: stage, heroEl, isTV: isTV(),
      isMobile: typeof innerWidth === 'number' && innerWidth <= 760,
      reducedMotion: prefersReducedMotion(),
    });
    activity();
  } catch (_) {
    stage.remove?.();
  }
}

function artwork(item, featured = false) {
  const image = new Image();
  const local = '/api/tv/frame/' + item.play_id;
  image.alt = '';
  image.loading = featured ? 'eager' : 'lazy';
  image.decoding = 'async';
  // The server makes two frames at a time. A large library asks for more: come back rather than leave a hole.
  let delay = 500;
  image.onerror = () => {
    if (image.getAttribute('src') !== local) image.src = local;
    else if (delay > 8000) image.remove();
    else {
      setTimeout(() => { if (image.isConnected) image.src = local; }, delay);
      delay *= 2;
    }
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

function renderSpecPills(item) {
  const pills = specPills(item);
  if (!pills.length) return null;
  const row = element('div', 'specs');
  row.setAttribute?.('aria-label', 'Media specifications');
  for (const label of pills) {
    const accent = /^(?:4K|8K|HDR|DV|Dolby)/i.test(label);
    row.append(element('span', accent ? 'spec-pill accent' : 'spec-pill', label));
  }
  return row;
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
  const specs = renderSpecPills(item);
  if (specs) copy.append(specs);
  if (item.overview) copy.append(element('p', 'summary', item.overview));
  actions.append(button(playLabel(item), () => play(item), 'primary', 'play'));
  if (!isDetail) actions.append(button('Details', () => openDetail(item.id), '', 'info'));
  else if (item.position) actions.append(button('Start over', () => play({...item, position: 0})));
  actions.append(watchButton(item));
  copy.append(actions);
  section.append(artwork(item, true), copy);
  if (featured) void spotlight(section, item, actions, isDetail ? 'detail' : 'home');
  else if (!isDetail) ambientHero(section);
  return section;
}

function marker(cardNode, item) {
  if (!item.position || !item.duration || item.ended) return;
  const progress = element('span', 'progress');
  const bar = element('span');
  bar.style.transform = 'scaleX(' + Math.min(1, item.position / item.duration) + ')';
  progress.append(bar);
  cardNode.append(progress);
}

function card(item) {
  const node = button('', () => openDetail(item.id), 'card');
  node.dataset.id = item.id;
  const art = element('span', 'art');
  art.append(artwork(item));
  const badge = cardBadge(item);
  if (badge) art.append(element('span', 'card-badge ' + badge.tone, badge.label));
  marker(art, item);
  const label = item.ended ? 'Watched'
    : (item.position && badge?.tone !== 'resume' ? time(item.duration - item.position) + ' left' : '');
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

function buildEpisodeItem(series, allEpisodes, index) {
  const ep = allEpisodes[index];
  const progress = ep.progress || {};
  const next = index + 1 < allEpisodes.length
    ? buildEpisodeItem(series, allEpisodes, index + 1)
    : null;
  return {
    ...series, ...ep, id: series.id, play_id: ep.id,
    position: progress.ended ? 0 : (progress.position || 0),
    next_episode: next,
  };
}

function seriesEpisodes(item) {
  const seasons = groupSeasons(item.episodes);
  if (!seasons.length) return null;
  const allEpisodes = seasons.flatMap(s => s.episodes);
  const indexById = new Map();
  allEpisodes.forEach((ep, i) => indexById.set(ep.id, i));
  const section = element('section', 'series-episodes');
  const bar = element('div', 'seasons-bar');
  const heading = element('h2', '', '');
  const summary = element('span', 'season-count', '');
  bar.append(heading, summary);
  section.append(bar);

  let pills = null;
  const pillMap = new Map();
  let selected = defaultSeason(seasons, item);

  const list = element('div', 'episodes');
  function renderSeason(seasonNum) {
    selected = seasonNum;
    const group = seasons.find(s => s.season === seasonNum) || seasons[0];
    heading.textContent = 'Season ' + group.season;
    summary.textContent = group.watched
      ? `${group.watched} / ${group.total} watched`
      : `${group.total} episode${group.total === 1 ? '' : 's'}`;
    for (const [num, node] of pillMap) {
      const active = num === group.season;
      node.classList.toggle('active', active);
      node.setAttribute('aria-selected', String(active));
    }
    const nodes = group.episodes.map(ep => {
      const progress = ep.progress || {};
      const watched = Boolean(progress.ended);
      const subtitle = watched ? 'Play again'
        : progress.position ? 'Resume at ' + time(progress.position) : 'Play';
      const control = button('', () => play(buildEpisodeItem(item, allEpisodes, indexById.get(ep.id))),
        watched ? 'episode watched' : 'episode');
      const head = element('span', 'episode-head');
      const label = element('span', 'episode-label');
      label.append(icon(watched ? 'check' : 'play'), 'Episode ' + ep.episode);
      head.append(label);
      if (watched) {
        const mark = element('span', 'watched-mark');
        mark.append(icon('check'), 'Watched');
        head.append(mark);
      }
      control.append(head);
      if (ep.title) control.append(element('span', 'episode-title', ep.title));
      control.append(element('span', 'meta', subtitle));
      marker(control, progress);
      return control;
    });
    list.replaceChildren(...nodes);
  }

  if (seasons.length > 1) {
    pills = element('div', 'season-pills');
    pills.setAttribute('role', 'tablist');
    pills.setAttribute('aria-label', 'Seasons');
    for (const s of seasons) {
      const pill = button('Season ' + s.season, () => renderSeason(s.season), 'season-pill');
      pill.setAttribute('role', 'tab');
      pillMap.set(s.season, pill);
      pills.append(pill);
    }
    section.append(pills);
  }
  section.append(list);
  renderSeason(selected);
  return section;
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
    const episodesBlock = seriesEpisodes(item);
    if (episodesBlock) detail.append(episodesBlock);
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

function emptyLibrary() {
  const node = empty(
    'Your library is empty',
    'Add video files to your Movies or Series folders, then scan your library.',
    null,
  );
  const tree = element('div', 'onboarding-tree');
  tree.append(
    element('p', 'onboarding-label', 'Expected folder structure'),
    element('pre', 'onboarding-code',
      'media/\n' +
      '  Movies/\n' +
      '    Example Film (2024)/Example Film (2024).mkv\n' +
      '  Series/\n' +
      '    Example Show (2024)/Season 01/Example Show S01E01.mkv'),
  );
  node.append(tree, button('Scan library', scan, 'primary'));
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
      updateAudio();
    } catch (error) { toast(error.message); }
  });
  function updateAudio() {
    audio.textContent = 'Spotlight sound ' + (prefs.spotlight_sound ? 'on' : 'off');
    audio.setAttribute('aria-pressed', String(prefs.spotlight_sound));
  }
  updateAudio();

  let ambientOn = getAmbientPref();
  const ambientToggle = button('', () => {
    ambientOn = !ambientOn;
    setAmbientPref(ambientOn);
    updateAmbient();
    toast('Ambient hero motion ' + (ambientOn ? 'enabled' : 'disabled'));
  });
  function updateAmbient() {
    ambientToggle.textContent = 'Ambient hero motion: ' + (ambientOn ? 'on' : 'off');
    ambientToggle.setAttribute('aria-pressed', String(ambientOn));
  }
  updateAmbient();

  const playbackActions = element('div', 'settings-actions');
  playbackActions.append(audio, ambientToggle);

  panel.append(
    element('h1', '', 'Settings'),
    element('h2', '', 'Library'),
    element('p', '', data.count + (data.count === 1 ? ' title' : ' titles') + ' in this household'),
    button('Scan library', scan),
    element('h2', '', 'Playback'),
    playbackActions,
    ...(prefersReducedMotion()
      ? [element('small', '', 'Ambient hero motion is paused while Reduce Motion is enabled.')]
      : []),
    element('p', '', vaapi ? 'Intel VAAPI enabled' : 'Software transcoding'),
    element('h2', '', 'Metadata & Credits'),
    element('p', '', tmdb ? 'TMDB enabled' : 'Using filenames and local video frames'),
    element('small', '', 'This product uses the TMDB API but is not endorsed or certified by TMDB.'),
  );
  if (window.spectreMac) panel.append(button('Change Server', () => window.spectreMac.switchServer()));
  return panel;
}

function search() {
  const panel = element('section', 'search');
  const header = element('div', 'search-header');
  const input = document.createElement('input');
  input.type = 'search';
  input.placeholder = 'Search movies and series...';
  input.setAttribute('aria-label', 'Search movies and series');
  input.autocomplete = 'off';
  input.maxLength = 200;
  input.value = query;

  const meta = element('div', 'search-meta');
  const countPill = element('span', 'count-pill', '');
  countPill.setAttribute('aria-live', 'polite');
  countPill.hidden = true;
  const hint = element('span', 'kbd-hint');
  hint.setAttribute('aria-hidden', 'true');
  hint.append(element('kbd', 'kbd', '/'), ' to search');
  meta.append(countPill, hint);
  header.append(input, meta);

  const results = element('div');
  results.setAttribute('aria-live', 'polite');
  let timer, request;
  async function run() {
    request?.abort();
    request = new AbortController();
    const {signal} = request;
    if (!query.trim()) {
      countPill.hidden = true;
      countPill.textContent = '';
      return results.replaceChildren();
    }
    try {
      const {results: items} = await api('search?q=' + encodeURIComponent(query), undefined, signal);
      if (!signal.aborted) {
        countPill.textContent = `${items.length} result${items.length === 1 ? '' : 's'}`;
        countPill.hidden = false;
        results.replaceChildren(items.length
          ? shelf({id: 'results', title: 'Results', items}, true)
          : element('p', 'no-results', 'No titles found.'));
      }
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
  panel.append(header, results);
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
    main.append(emptyLibrary());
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
    const escaped = target && (typeof window.CSS?.escape === 'function'
      ? window.CSS.escape(target)
      : /^[\w-]+$/.test(target) && target);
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

document.addEventListener('focusin', event => {
  if (!scene?.setFocus || player.active || !detail.hidden) return;
  const node = /** @type {HTMLElement} */ (event.target);
  const rect = node?.getBoundingClientRect?.();
  if (!rect || !innerWidth || !innerHeight) return;
  const nx = Math.max(-1, Math.min(1, ((rect.left + rect.width / 2) / innerWidth) * 2 - 1));
  const ny = Math.max(-1, Math.min(1, ((rect.top + rect.height / 2) / innerHeight) * 2 - 1));
  scene.setFocus(nx, ny);
});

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
