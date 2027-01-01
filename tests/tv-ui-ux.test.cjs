/* Exercise the shipping TV client with deterministic focus, catalog replies and time. */
const assert = require('node:assert/strict');
const {webcrypto} = require('node:crypto');
const {readFileSync, readdirSync} = require('node:fs');
const {join} = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

// The pause of a television between two parts of a page. It passes by itself here.
const BREATH = 40;
const tv = name => readFileSync(join(__dirname, '../web/tv', name), 'utf8');
const tvSource = tv('tv.js').replace("document.addEventListener('DOMContentLoaded', boot);",
  'globalThis.ui = {state, switchTab, finishLaunchReveal, reconcileSpotlight, recheckSpotlight, applySpotlight, shutdownSpotlight, openTrailer, closeTrailer, bindTrailer, openDetail, setFocus, visible, nextTarget, settingsTarget, loadMyListView, handleBack, loadSelection, watch, pollDownloads, cardMarkup, showWindow, cardPlace, warmShelf, preloadNeighbors, clearBackdrops, shelfThumbs, backdrops, loadEpisodes, maybeExtendShelf, reducedMotion, scrollToPoint, stopScroll, loadBrowseTab, renderBrowseError, paintScene, renderHero, renderDetailContent, warmDetail, logos, renderDetailButtons, updatePrimary, previewSelection, loadSettingsView, initSettingsHandlers, openEpisodesOverlay, closeEpisodesOverlay, browseTarget, scheduleContinueRefresh, kbHidden, updateDeviceMode, player, bindHistory, closeDetail, runSearch, initSearchUI, highlightSuggest, clearSearchAutocomplete, bindKeys() { launchRevealed = true; bindGlobalKeys(); bindSpotlightEvents(); }};');
const flush = () => new Promise(resolve => setImmediate(resolve));

function fixture({local = [], pending = []} = {}) {
  const nodes = new Map(), timers = new Map(), events = {}, plays = [];
  const document = {
    querySelector(selector) {
      if (!nodes.has(selector)) nodes.set(selector, node(selector.slice(1)));
      return nodes.get(selector);
    },
    querySelectorAll: () => [],
    createElement: () => node(),
  };
  function node(id = '') {
    const classes = new Set(id.endsWith('-overlay') ? ['hidden'] : []);
    const children = [];
    const el = {
      id, dataset: {}, style: {}, children, isConnected: true,
      classList: {
        add: name => classes.add(name), remove: name => classes.delete(name),
        contains: name => classes.has(name), toggle: (name, on) => on ? classes.add(name) : classes.delete(name),
      },
      focus() { document.activeElement = el; },
      contains: () => true, matches: () => false, closest: () => null,
      querySelector(selector) { return selector === '.active' ? null : document.querySelector(selector); },
      querySelectorAll: () => [],
      appendChild(child) { children.push(child); },
      get innerHTML() { return el.html || ''; },
      set innerHTML(value) {
        el.html = value;
        if (id !== 'episodes-list') return;
        children.length = 0;
        for (const _ of value.matchAll(/class="episode-slot"/g)) {
          const i = children.length;
          children.push({replaceWith(row) { children[i] = row; }});
        }
      },
      replaceChildren() { children.length = 0; },
      addEventListener(k, handler) { if (k === 'click') el.click = handler; },
      setAttribute() {}, hasAttribute() { return false; }, removeAttribute() {}, remove() {},
    };
    return el;
  }
  const detail = {
    media_type: 'tv', id: 77, title: 'A show', release_date: '2023-04-01',
    in_library: true, available: false, season_number: 2, episode_number: 4,
    seasons: [{season_number: 1}, {season_number: 2}],
  };
  const episodes = Array.from({length: 9}, (_, i) => ({
    episode_number: i + 1, name: 'Episode ' + (i + 1), is_aired: i !== 8,
    available: local.includes(i + 1), play: {state: pending.includes(i + 1) ? 'downloading' : 'unavailable'},
  }));
  const sandbox = {
    document, URLSearchParams, Blob,
    crypto: {getRandomValues: webcrypto.getRandomValues.bind(webcrypto)}, // webOS over LAN HTTP
    window: {
      addEventListener(name, handler) { events[name] = handler; },
      matchMedia: () => ({matches: true}),
      createSpectrePlayer: () => ({open(item, opts) { plays.push(opts); }, hold() {}, release() {}}),
    },
    navigator: {userAgent: 'Web0S Chrome', sendBeacon: () => false}, // exercise the keepalive fallback
    setTimeout(fn, delay) { if (delay === BREATH) Promise.resolve().then(fn); else timers.set(fn, delay); return fn; },
    clearTimeout(fn) { timers.delete(fn); },
    async fetch(path, options) {
      const response = data => ({ok: true, status: 200, json: async () => data});
      if (path === '/api/tv/progress') return response({ok: true});
      if (path.includes('/detail/')) return response({item: detail});
      if (path.includes('/season/')) return response({season: {episodes}});
      throw new Error('Unexpected request ' + path);
    },
  };
  vm.runInNewContext(tvSource, sandbox);
  const ui = sandbox.ui;
  ui.state.config = {prefs: {}};
  return {
    ui, detail, plays, events, document, timers,
    async open(card = detail) { await ui.openDetail(card); await flush(); },
    focus(number) {
      const row = document.querySelector('#episodes-list').children.find(el => el.episode.episode_number === number);
      assert.ok(row);
      ui.setFocus(row, false);
      return row;
    },
  };
}

test('a next-up card overrides the cached series target, even with other episodes on disk', async () => {
  const f = fixture({local: [7]});
  await f.open({...f.detail, season_number: 1, episode_number: 7, episode_label: 'Up next · S01 E07'});
  assert.deepEqual([f.ui.state.currentDetail.season_number, f.ui.state.currentDetail.episode_number], [1, 7]);
  assert.equal(f.detail.episode_number, 4);
  const row = f.focus(7);
  f.ui.watch(f.ui.state.currentDetail, row);
  assert.deepEqual(f.plays.map(r => [r.season, r.episode]), [[1, 7]]);
  f.ui.handleBack();
});

test('only available and growing episodes have a working play control', async () => {
  const f = fixture({local: [2], pending: [3]});
  await f.open();
  for (const number of [1, 2, 3, 9]) {
    const row = f.focus(number);
    if (number === 2 || number === 3) row.click();
    else assert.equal(row.click, undefined);
  }
  assert.deepEqual(f.plays.map(r => [r.episode, r.local]), [[2, true], [3, false]]);
});

test('card playback progress stays fractional beside an arriving title badge, ranks keep accessible names', () => {
  const {ui, detail} = fixture();
  const item = {...detail, title: 'A & B', status: 'downloading', download_progress: 83, played_pct: 0.5};
  assert.match(ui.cardMarkup(item, 'landscape'), /83% ready/);
  assert.doesNotMatch(ui.cardMarkup(item, 'landscape'), /card-progress/);
  item.resume_ticks = 1;
  assert.match(ui.cardMarkup(item, 'landscape'), /scaleX\(0\.005\)/);
  item.played = true;
  for (let rank = 1; rank <= 10; rank++) {
    const html = ui.cardMarkup({...item, rank}, 'top10');
    assert.ok(html.includes('aria-label="No. ' + rank + ' · A &amp; B"'));
    assert.ok(ui.cardPlace({...item, rank}, 'top10').includes('aria-label="No. ' + rank + ' · A &amp; B"'));
    assert.doesNotMatch(html, /card-progress/);
  }
});

test('the TV primes just the next visible thumbnails and limits the image cache', () => {
  const s = richSandbox({webos: true});
  const {warmShelf, shelfThumbs, clearBackdrops} = s.ui;
  const images = Array.from({length: 60}, (_, i) => ({backdrop: 'https://image.tmdb.org/t/p/w780/' + i + '.jpg'}));
  const row = {catalog: {}, data: {items: images, style: 'landscape'}, first: 6, columns: 5, track: {childElementCount: 0}};
  s.navigator.connection = {saveData: true};
  warmShelf(row);
  assert.equal(shelfThumbs.size, 0);
  s.navigator.connection.saveData = false;
  s.document.hidden = true;
  warmShelf(row);
  assert.equal(shelfThumbs.size, 0);
  s.document.hidden = false;
  warmShelf(row);
  assert.deepEqual([...shelfThumbs.keys()].map(url => url.split('/').at(-1)), ['6.jpg','7.jpg','8.jpg','9.jpg','10.jpg']);
  const first = [...shelfThumbs.values()][0];
  assert.equal(first.fetchPriority, 'low');
  assert.match(first.src, /w342/);
  warmShelf(row);
  assert.equal([...shelfThumbs.values()][0], first);
  for (row.first = 11; row.first < 55; row.first += 5) warmShelf(row);
  assert.equal(shelfThumbs.size, 24);
  assert.equal(first.src, '', 'evicted requests are released');
  clearBackdrops();
  assert.equal(shelfThumbs.size, 0);
});

test('backdrops follow the remote vertically as well as horizontally and reuse an unfinished load', async () => {
  const s = richSandbox({webos: true});
  const catalog = {shelves: []};
  for (let j = 0; j < 4; j++) {
    const track = s.document.createElement('div');
    track.classList.add('row-track');
    const row = {track, data: {items: track.children}, catalog, index: j, first: 0, columns: 4, stride: 220};
    catalog.shelves.push(row);
    for (let i = 0; i < 4; i++) {
      const c = track.appendChild(s.document.createElement('button'));
      Object.assign(c, {column: i, shelf: row, media: {backdrop: 'https://image.tmdb.org/t/p/w780/' + j + '-' + i + '.jpg'}});
    }
  }
  const {preloadNeighbors, backdrops, paintScene, clearBackdrops} = s.ui;
  preloadNeighbors(catalog.shelves[1].track.children[2]);
  assert.deepEqual([...backdrops.keys()].map(url => url.split('/').at(-1)).sort(), ['0-2.jpg','1-1.jpg','1-3.jpg','2-2.jpg']);
  const next = catalog.shelves[2].track.children[2];
  const hit = backdrops.get('https://image.tmdb.org/t/p/w1280/2-2.jpg');
  const layer = s.document.querySelector('#hero-bg');
  const original = layer.appendChild(s.document.createElement('img'));
  paintScene(layer, next.media);
  assert.equal(layer.pending, hit);
  assert.equal(hit.fetchPriority, 'high');
  assert.equal(layer.lastElementChild, original);
  await hit.onload();
  assert.equal(layer.lastElementChild, hit);
  preloadNeighbors(next);
  assert.equal(backdrops.size, 5);
  clearBackdrops();
  assert.equal(backdrops.size, 0);
});

test('TV artwork follows shelf dimensions and keeps the larger images on results and desktop', () => {
  const item = {media_type: 'movie', id: 10, title: 'Test', poster: 'https://image.tmdb.org/t/p/w342/a.jpg',
    backdrop: 'https://image.tmdb.org/t/p/w780/b.jpg'};
  const row = {catalog: {}};
  const {ui, window} = richSandbox({webos: true});
  assert.match(ui.cardMarkup(item, 'poster', true, true, row), /w185\/a.jpg/);
  assert.match(ui.cardMarkup(item, 'landscape', true, true, row), /w342\/b.jpg/);
  assert.match(ui.cardMarkup(item, 'poster', false, true), /w342\/a.jpg/);
  window.innerWidth = 3840;
  assert.match(ui.cardMarkup(item, 'poster', true, true, row), /w342\/a.jpg/);
  assert.match(richSandbox({}).ui.cardMarkup(item, 'poster', true, true, row), /w342\/a.jpg/);
});

test('no fade keeps its hold on a picture once it is over', () => {
  // "both" or "forwards" cost the television a layer for every card: 38 frames a second instead of 56.
  for (const file of ['tv.css', 'player.css']) {
    const css = readFileSync(join(__dirname, '../web/tv', file), 'utf8');
    for (const [rule] of css.matchAll(/animation[^;}]*\breveal\b[^;}]*/g)) assert.doesNotMatch(rule, /both|forwards/);
  }
});

test('the browse window mounts what is on screen at once, its neighbours one by one, and keeps horizontal positions', () => {
  const {ui, detail, timers} = fixture();
  const catalog = {track: {style: {}, isConnected: true}, mounted: new Set()};
  catalog.shelves = Array.from({length: 12}, (_, index) => ({
    index, catalog, first: index % 2, columns: 1, data: {items: [detail, detail]},
    track: {
      children: [],
      get childElementCount() { return this.children.length; },
      set innerHTML(html) { this.children = Array.from(html.matchAll(/<button /g), () => ({})); },
      replaceChildren() { this.children = []; },
    },
  }));
  const mounted = () => catalog.shelves.filter(s => s.track.childElementCount).map(s => s.index);
  for (const index of [0, 1, 2, 3, 4, 8, 11, 10, 2, 0]) {
    ui.showWindow(catalog, index);
    for (const i of [index, index + 1]) if (i < 12) assert(mounted().includes(i), 'both shelves on screen are there at once');
    for (let steps = 0; timers.has(catalog.settling); steps++) {
      assert(steps < 8, 'the window comes to rest');
      const before = mounted().length, step = catalog.settling;
      timers.delete(step);
      step();
      assert(mounted().length <= before + 1, 'one shelf at a time');
    }
    const expected = catalog.shelves.filter(s => s.index >= index - 2 && s.index <= index + 3);
    assert.deepEqual(mounted(), expected.map(s => s.index));
    assert.equal(catalog.mounted.size, expected.length);
    for (const shelf of expected) assert.equal(shelf.first, shelf.index % 2);
  }
  for (let i = 0; i < 12; i++) {
    ui.showWindow(catalog, i);
    assert.ok(catalog.mounted.size <= 6, 'a held key never mounts the entire catalogue');
  }
  ui.showWindow(catalog, 6);
  const before = mounted();
  catalog.track.isConnected = false;
  catalog.settling();
  assert.deepEqual(mounted(), before, 'no background work from Home while typing in Search');
});

test('a television draws only the cards near the screen, and a distant one when it comes near', () => {
  const {ui, detail} = fixture();
  const far = ui.cardPlace({...detail, title: 'A & B'}, 'landscape');
  assert.match(far, /data-place="landscape" aria-label="A &amp; B"><\/button>$/);
  assert.match(far, /class="card card-landscape focusable" data-id="77" data-type="tv"/);
  assert.match(ui.cardPlace({...detail, rank: 10}, 'top10'), /class="card-top10-wrap ten focusable"/);
  const inside = ui.cardMarkup(detail, 'landscape', true, 'inside');
  assert.match(inside, /^<span\s+class="card-surface/);
  assert(ui.cardMarkup(detail, 'landscape', true, true).includes(inside), 'the same card as one drawn at once');
});

test('My Spectre keeps its own shelves and Settings contains its configuration cards', () => {
  const html = tv('index.html');
  const mylistBlock = html.split('id="view-mylist"')[1].split('id="view-settings"')[0];
  const settingsBlock = html.split('id="view-settings"')[1].split('</main>')[0];
  assert.ok(mylistBlock.includes('id="resume-rows"'));
  assert.ok(mylistBlock.includes('id="mylist-rows"'));
  assert.doesNotMatch(mylistBlock, /settings-card|view-title/);
  assert.deepEqual([...settingsBlock.matchAll(/<h2>(.*?)<\/h2>/g)].map(m => m[1]),
    ['Playback', 'Languages', 'TMDB · Catalog', 'Library folders', 'Add a torrent']);
  assert.match(settingsBlock, /id="torrent-card" class="settings-card" hidden/);   // Only a module that takes torrents shows it.
});

test('v53 centers the floating browse bar and uses a single safe edge for Mac navigation, shelves and player', () => {
  const css = tv('tv.css'), player = tv('player.css');
  assert.doesNotMatch(css + player, /--window-left|--mac-inset-left/);
  assert.match(css, /\.topbar\s*\{[^}]*grid-template-columns:\s*1fr auto 1fr/);
  const desktop = css.slice(css.indexOf('html:is(.is-desktop,.is-touch)'));
  const topbar = desktop.match(/& \.topbar\s*\{([^}]+)\}/)[1];
  assert.match(topbar, /grid-template-columns:\s*1fr auto 1fr/);
  assert.match(topbar, /padding: var\(--safe-top\) calc\(var\(--edge\) \+ var\(--safe-right\)\) 0 calc\(var\(--edge\) \+ var\(--safe-left\)\)/);
  assert.doesNotMatch(topbar, /background:/);
  assert.match(desktop, /\[data-view="browse"\] #stage\s*\{\s*top: 0/);
  assert.match(css, /\.topbar::before\s*\{[^}]*opacity: 0/);
  assert.match(css, /\.app\.bar-solid \.topbar::before\s*\{\s*opacity: 1/);
  assert.match(css, /\.row-track\s*\{[^}]*padding-inline: var\(--edge\)/);
  assert.match(player, /--osd-x: var\(--edge\)/);
  assert.match(player, /#p-prep-back\s*\{\s*top: calc\(var\(--safe-top\) \+ var\(--osd-y\)\);\s*left: calc\(var\(--safe-left\) \+ var\(--osd-x\)\)/);
});

test('TV styles animate only transforms and opacity and avoid :has() selectors', () => {
  const packages = join(__dirname, '../web/tv/spotlights');
  const campaignCSS = readdirSync(packages, {withFileTypes: true}).filter(entry => entry.isDirectory())
    .flatMap(dir => readdirSync(join(packages, dir.name)).filter(name => name.endsWith('.css'))
      .map(name => tv('spotlights/' + dir.name + '/' + name)));
  const css = tv('tv.css') + tv('player.css') + campaignCSS.join('\n');
  assert.doesNotMatch(css, /backdrop-filter/i);
  assert.doesNotMatch(css, /:has\(/i);
  const transitions = Array.from(css.matchAll(/\btransition:\s*([^;}]+)/g));
  assert.ok(transitions.length);
  for (const [, list] of transitions) {
    for (const rule of list.split(/,(?![^(]*\))/)) assert.match(rule.trim(), /^(transform|opacity|none|visibility 0s)\b/);
  }
  const keyframes = Array.from(css.matchAll(/@keyframes\s+\S+\s*\{((?:[^{}]|\{[^{}]*\})*)\}/g));
  assert.ok(keyframes.length);
  for (const [, frame] of keyframes) {
    for (const [, property] of frame.matchAll(/([\w-]+)\s*:/g)) assert.match(property, /^(transform|opacity)$/);
  }
});

test('remote next_up cards still surface Up next episode labels', () => {
  const {ui, detail} = fixture();
  const card = {...detail, available: false, resume_ticks: 0, next_up: true, episode_label: 'Up next · S01 E02', episode_name: 'The sequel'};
  const html = ui.cardMarkup(card, 'landscape');
  assert.ok(html.includes('Up next · S01 E02'));
  assert.ok(html.includes('The sequel'));
});

const text = html => html.replace(/<[^>]*>/g, '|').replace(/\|+/g, '|').replace(/^\||\|$/g, '');

test('what was seen to the end is offered again, and the day of the next episode replaces its label', () => {
  const s = richSandbox();
  const show = {id: 5, media_type: 'tv', title: 'Series', available: true, played: true, next_up: false, seasons_count: 1,
    season_number: 1, episode_number: 1, episode_label: 'S01 · E01', episode_name: 'The letter', next_air_date: '2027-01-03'};
  const film = {id: 6, media_type: 'movie', title: 'Film', available: true, played: true};
  function hero(item) {
    s.ui.renderHero(item);
    return {button: text(s.document.querySelector('#hero-actions').firstElementChild.innerHTML),
      meta: text(s.document.querySelector('#hero-meta').innerHTML), card: text(s.ui.cardMarkup(item, 'landscape'))};
  }
  assert.deepEqual(hero(show), {button: 'Watch again S01·E01', meta: 'New episode on January 3', card: 'Series|New episode on January 3'});
  const label = {meta: '1 season|S01 · E01', card: 'Series|S01 · E01 · The letter'};
  assert.deepEqual(hero({...show, next_air_date: undefined}), {button: 'Watch again S01·E01', ...label});
  // Not seen, half seen or next in line: the day of a later episode changes nothing.
  const next = {...show, played: false, next_up: true, episode_number: 3, episode_label: 'Next · S01 E03'};
  for (const [item, button, line] of [[{...show, played: false}, 'Play S01·E01', 'S01 · E01'],
    [{...show, played: false, resume_ticks: 9}, 'Resume S01·E01', 'S01 · E01'], [next, 'Play S01·E03', 'Next · S01 E03']]) {
    const shown = hero(item);
    assert.equal(shown.button, button);
    assert.ok(shown.meta.endsWith(line), shown.meta);
    assert.ok(shown.card.includes(line) && !shown.card.includes('New episode on January 3'), shown.card);
  }
  assert.equal(hero({...next, played: true}).button, 'Play S01·E03');
  assert.equal(hero(film).button, 'Watch again');
  assert.equal(hero({...film, played: false}).button, 'Play');
});

test('on a phone the day of the next episode opens the one line of the home page, and its buttons all stay in sight', () => {
  const s = richSandbox();
  s.ui.renderHero({id: 5, media_type: 'tv', title: 'Series', year: 2026, available: true, played: true, episode_label: 'S01 · E01', next_air_date: '2027-01-03'});
  assert.ok(s.document.querySelector('#hero-meta').innerHTML.includes('<span class="meta-next">New episode on January 3</span>'));
  assert.match(tv('tv.css'), /& \.hero-meta \{ max-height: 1\.55rem;[^}]*\}\s*& \.hero-meta \.meta-next \{ order: -1; \}/);
  assert.match(tv('tv.css'), /& \.hero-actions button:first-child \{ flex-shrink: 1; white-space: normal;/, 'the wider word gives way to the buttons beside it');
});

test('after a mark or a viewing all cards of the title say what the server knows, and no other card changes', async () => {
  const label = {id: 5, media_type: 'tv', title: 'Show', available: true, season_number: 1, episode_number: 2, episode_label: 'S01 · E02', resume_ticks: 9, played_pct: 40, remaining_min: 7};
  const now = {...label, episode_number: 3, episode_label: 'Next · S01 E03', next_up: true, resume_ticks: 0, played_pct: 0, remaining_min: undefined};
  let answer;
  for (const tab of ['home', 'mylist', 'search']) {
    for (const how of ['mark', 'viewing']) {
      const s = richSandbox({onFetch: async path => path.includes('/detail/') ? answer : path === '/api/tv/progress' ? {ok: true}
        : path.includes('/season/') ? {season: {episodes: []}} : {}});
      const [below, other, hero, found] = [{...label}, {...label, id: 6}, {...label}, {...label}];
      const card = s.document.createElement('button'), line = s.document.createElement('span');
      const inside = card.querySelector;
      card.querySelector = selector => selector === '.card-sub' ? line : selector === '.card-surface' ? card : inside(selector);
      card.insertAdjacentHTML = () => {};
      card.media = found;
      s.document.querySelectorAll = selector => selector === '[data-type][data-id]' ? [card] : [];
      s.ui.renderHero(hero);
      Object.assign(s.ui.state, {tab, rows: [{id: 'library', items: [other, below]}, {id: 'soon', items: []}]});
      if (how === 'mark') {
        const item = {...label};
        s.ui.state.currentDetail = item;
        s.ui.renderDetailButtons(item);
        s.document.querySelector('#detail-watched-btn').click();
        await flush();
        assert.equal(below.played, undefined, 'the title page itself keeps its episode, the shelves wait for the server');
        s.ui.closeDetail();
      } else s.ui.player.hooks.restore({item: {...label}, advancing: false, body: {season: 1, episode: 2}, play: {duration: 1000}}, {pos: 1000, ended: true});
      const later = async () => {
        const [timer] = [...s.timers.keys()].filter(t => t.delay === 450).slice(-1);
        s.timers.clear();
        await timer.fn();
        await flush();
      };
      answer = {ok: false};
      await later();
      assert.notEqual(below.episode_number, 3, 'no answer changes nothing');
      answer = {item: now};
      s.ui.scheduleContinueRefresh();
      await later();
      for (const media of [below, hero, found]) {
        assert.deepEqual([media.episode_number, media.next_up, media.resume_ticks, media.remaining_min], [3, true, 0, undefined], tab + ' ' + how);
      }
      assert.equal(line.innerHTML, 'Next · S01 E03');
      assert.equal(text(s.document.querySelector('#hero-actions .play-action').innerHTML), 'Play S01·E03');
      assert.deepEqual(other, {...label, id: 6});
      const asked = path => s.requests.filter(r => r.path.startsWith(path)).length;
      assert.equal(asked('/api/tv/detail/tv/5'), 2);
      assert.equal(asked('/api/tv/home') > 0, tab !== 'search');
      s.ui.scheduleContinueRefresh();
      await later();
      assert.equal(asked('/api/tv/detail/tv/5'), 2, 'once is enough');
    }
  }
});

test('refreshTouched keeps continue episode name, updates download progress and frame art, and retries after failure', async () => {
  const e2 = {id: 5, media_type: 'tv', title: 'Show', available: true, status: 'available', download_progress: 0, download_speed: 0, download_eta: 0,
    poster: '/api/tv/frame/tv-5-1-2', backdrop: '/api/tv/frame/tv-5-1-2',
    season_number: 1, episode_number: 2, episode_label: 'S01 · E02', episode_name: 'Old', resume_ticks: 9, played_pct: 40, remaining_min: 7};
  const e3Home = {...e2, episode_number: 3, episode_label: 'Next · S01 E03', episode_name: 'The Return', next_up: true,
    status: 'downloading', download_progress: 43, download_speed: 1e6, download_eta: 60,
    poster: '/api/tv/frame/tv-5-1-3', backdrop: '/api/tv/frame/tv-5-1-3',
    resume_ticks: 0, played_pct: 0, remaining_min: undefined};
  const e3Detail = {...e3Home, episode_name: undefined};
  let detailResp = {ok: false};
  const s = richSandbox({onFetch: async path => path.includes('/detail/') ? detailResp
    : path.startsWith('/api/tv/home') ? {rows: [{id: 'continue-watching', title: 'Continue', style: 'landscape', items: [{...e3Home}]}]}
    : path === '/api/tv/progress' ? {ok: true}
    : path.includes('/season/') ? {season: {episodes: []}} : {}});
  const contItem = {...e3Home};
  const libItem = {...e2};
  const contCard = s.document.createElement('button'), contLine = s.document.createElement('span');
  const libCard = s.document.createElement('button'), libLine = s.document.createElement('span');
  const libImg = s.document.createElement('img');
  libImg.setAttribute('src', '/api/tv/frame/tv-5-1-2');
  libImg.src = '/api/tv/frame/tv-5-1-2';
  for (const [c, l, m, img] of [[contCard, contLine, contItem, null], [libCard, libLine, libItem, libImg]]) {
    const inside = c.querySelector;
    c.querySelector = sel => sel === '.card-sub' ? l : sel === '.card-img' ? img : sel === '.card-surface' ? c : inside(sel);
    c.insertAdjacentHTML = () => {};
    c.media = m;
  }
  s.document.querySelectorAll = sel => sel === '[data-type][data-id]' ? [contCard, libCard] : [];
  Object.assign(s.ui.state, {tab: 'home', rows: [{id: 'continue-watching', items: [contItem]}, {id: 'library', items: [libItem]}]});
  const item = {...e2};
  s.ui.state.currentDetail = item;
  s.ui.renderDetailButtons(item);
  s.document.querySelector('#detail-watched-btn').click();
  await flush();
  s.ui.closeDetail();
  const runTimer = async () => {
    const [timer] = [...s.timers.keys()].filter(t => t.delay === 450).slice(-1);
    assert.ok(timer, 'continue refresh scheduled');
    s.timers.clear();
    await timer.fn();
    await flush();
  };
  await runTimer();
  assert.equal(s.ui.state.playbackDirty, true, 'failed detail keeps playbackDirty true even when home succeeded');
  detailResp = {item: e3Detail};
  s.ui.closeDetail();
  await runTimer();
  assert.equal(contItem.episode_name, 'The Return');
  assert.equal(contLine.innerHTML, 'Next · S01 E03 · The Return');
  assert.equal(libItem.episode_name, undefined);
  assert.equal(libItem.download_progress, 43);
  assert.equal(libItem.download_speed, 1e6);
  assert.equal(libItem.download_eta, 60);
  assert.equal(libItem.backdrop, '/api/tv/frame/tv-5-1-3');
  assert.equal(libImg.src, '/api/tv/frame/tv-5-1-3');
  assert.equal(s.ui.state.playbackDirty, false);
});

test('the card of an episode already seen gives way to the one its title page can go on with', async () => {
  const f = fixture({local: [1, 2, 3]});
  const card = {...f.detail, available: true, played: true, next_up: false, season_number: 1, episode_number: 2, episode_label: 'S01 · E02'};
  const shown = () => ['#detail-play', '#detail-meta'].map(id => text(f.document.querySelector(id).innerHTML));
  Object.assign(f.detail, {available: true, next_up: true, played: false, season_number: 1, episode_number: 3, episode_label: 'Next · S01 E03'});
  await f.open(card);
  assert.equal(shown()[0], 'Play S01·E03');
  assert.ok(shown()[1].endsWith('Next · S01 E03'));
  // Nothing to go on with: the page keeps the episode of the card, and adds the day it knows.
  Object.assign(f.detail, {next_up: false, played: true, episode_number: 1, episode_label: 'S01 · E01', next_air_date: '2027-01-03'});
  await f.open({...card, id: 78});
  assert.equal(shown()[0], 'Watch again S01·E02');
  assert.ok(shown()[1].endsWith('New episode on January 3'));
});

test('an episode seen to its end is not offered as new by the shelves that have no card yet', () => {
  const s = richSandbox();
  const title = id => ({id, media_type: 'tv', title: 'Series', available: true, next_up: true, season_number: 1, episode_number: 2, episode_label: 'Next · S01 E02'});
  const [item, below, other] = [title(5), title(5), title(6)];
  s.ui.state.rows = [{id: 'continue-watching', items: [item]}, {id: 'library', items: [other, below]}, {id: 'soon'}];
  s.ui.player.hooks.restore({item, advancing: false, body: {season: 1, episode: 2}, play: {duration: 1000}}, {pos: 1000, ended: true});
  const hero = media => {
    s.ui.renderHero(media);
    return [text(s.document.querySelector('#hero-actions').firstElementChild.innerHTML), text(s.document.querySelector('#hero-meta').innerHTML)];
  };
  assert.deepEqual(hero(below), ['Watch again S01·E02', 'S01 · E02']);
  assert.deepEqual(hero(other), ['Play S01·E02', 'Next · S01 E02']);
});

test('playback preferences belong to Settings and busy playback retains the circular loader', () => {
  const html = tv('index.html');
  const mylistBlock = html.split('id="view-mylist"')[1].split('id="view-settings"')[0];
  const settingsBlock = html.split('id="view-settings"')[1].split('</main>')[0];
  for (const id of ['cfg-audio-pref', 'cfg-sub-pref', 'cfg-intro-sound', 'cfg-prefetch', 'cfg-size', 'cfg-tmdb', 'btn-scan']) {
    assert.ok(!mylistBlock.includes(id), 'My Spectre must not contain ' + id);
    assert.ok(settingsBlock.includes('id="' + id + '"'), 'Settings must contain ' + id);
  }
  assert.ok(!html.includes('p-prep-status'), 'loader must not show connection subtitle');
  assert.ok(html.includes('<div id="p-busy" hidden aria-hidden="true"></div>'), 'player must expose #p-busy circular spinner');
  assert.match(html, /<video\s+id="screen"[^>]*tabindex="-1"/);
  const playerCss = tv('player.css');
  assert.match(playerCss, /#screen:focus\s*\{[^}]*outline:\s*none/);
  assert.match(playerCss, /#p-busy\s*\{[^}]*pointer-events:\s*none/);
  assert.match(playerCss, /#p-busy::after\s*\{[^}]*animation:\s*p-spin\b/);
  assert.doesNotMatch(tv('tv.css'), /\.still-img\.still-fallback[^}]*filter:/);
});

test('mobile @media (max-width: 800px) hides .kb-grid while keeping native search controls', () => {
  const css = tv('tv.css');
  const html = tv('index.html');
  const match = css.match(/@media\s*\(max-width:\s*800px\)\s*\{([\s\S]*?)\n\}/);
  assert.ok(match, 'missing @media (max-width: 800px) block');
  assert.match(match[1], /\.kb-grid[^{]*\{[^}]*display:\s*none\b/);
  assert.match(html, /class="[^"]*\bkb-grid\b[^"]*"[^>]*id="tv-keyboard"|id="tv-keyboard"[^>]*class="[^"]*\bkb-grid\b[^"]*"/);
  for (const id of ['search-input', 'search-clear', 'search-recent', 'search-filters', 'genre-chips']) {
    assert.ok(html.includes('id="' + id + '"'), 'Search missing ' + id);
  }
});

function richSandbox({onFetch, manualFrames = false, webos = false, touch = false, loadRuntime, now = () => 0, realPlayer = false, abort = false, clock, agent = 'Chrome/140', android} = {}) {
  const nodes = new Map(), timers = new Map(), requests = [], plays = [], holds = [];
  const events = {}, observers = [];
  function listen(name, fn, options) {
    const previous = events[name];
    if (!previous) events[name] = fn;
    else if (options === true || options?.capture) events[name] = e => { fn(e); previous(e); };
    else events[name] = e => { previous(e); fn(e); };
  }
  const Element = {[Symbol.hasInstance]: node => typeof node?.closest === 'function'};
  function makeNode(id = '', tag = 'div') {
    const classes = new Set(id.endsWith('-overlay') ? ['hidden'] : []);
    const attrs = new Map();
    const listeners = new Map();
    const children = [];
    let html = '';
    const el = {
      id, tagName: tag.toUpperCase(), dataset: {}, style: {setProperty(k, v) { this[k] = v; }}, children, isConnected: true,
      textContent: '', value: '', checked: false, hidden: false, scrollLeft: 0, scrollTop: 0,
      get innerHTML() { return html; },
      set innerHTML(val) {
        html = String(val || '');
        if (!html) { children.length = 0; return; }
        if (html.includes('class="episode-slot"')) {
          children.length = 0;
          for (const _ of html.matchAll(/class="episode-slot"/g)) {
            const i = children.length;
            children.push({replaceWith(row) { children[i] = row; }});
          }
        }
        const btns = Array.from(html.matchAll(/<button\b/g));
        if (btns.length) {
          children.length = 0;
          for (let i = 0; i < btns.length; i++) {
            const btn = makeNode('', 'button');
            btn.className = 'focusable';
            el.appendChild(btn);
          }
        }
      },
      get childElementCount() { return children.length; },
      get firstElementChild() { return children[0] || null; },
      get lastElementChild() { return children[children.length - 1] || null; },
      classList: {
        add: (...names) => names.forEach(n => classes.add(n)),
        remove: (...names) => names.forEach(n => classes.delete(n)),
        contains: name => classes.has(name),
        toggle: (name, on) => on ? classes.add(name) : classes.delete(name),
      },
      setAttribute(k, v) { attrs.set(k, String(v)); },
      getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
      hasAttribute(k) { return attrs.has(k); },
      removeAttribute(k) { attrs.delete(k); },
      focus() { document.activeElement = el; },
      contains(target) {
        if (target === el) return true;
        return children.some(c => c === target || (c.contains && c.contains(target)));
      },
      matches: () => false,
      closest(selector) {
        const selectors = selector.split(', ');
        for (let node = el; node; node = node.parentElement) {
          if (selectors.includes('.focusable') && node.className?.includes('focusable')) return node;
          if (selectors.includes('#' + node.id) || (selectors.includes('.hidden') && node.classList.contains('hidden'))
              || (selectors.includes('[hidden]') && node.hidden)) return node;
        }
        return null;
      },
      querySelector(selector) {
        if (selector === '.shelf-frame') {
          if (!el._frame) el._frame = makeNode();
          return el._frame;
        }
        if (selector === '.focusable') return children.find(c => (c.className || '').includes('focusable')) || null;
        if (selector === 'strong') {
          if (!el._strong) el._strong = makeNode('', 'strong');
          return el._strong;
        }
        if (selector === '.row-track') {
          if (!el._track) el._track = makeNode('', 'div');
          return el._track;
        }
        if (selector === '.row-count') {
          if (!el._counter) el._counter = makeNode('', 'span');
          return el._counter;
        }
        if (selector === '.ep-state') {
          if (!el._epState) el._epState = makeNode('', 'span');
          return el._epState;
        }
        if (selector === '.row-track > .focusable' || selector === '.catalog-track') {
          return children[0] || null;
        }
        return nodes.get(selector) || null;
      },
      querySelectorAll(selector) {
        if (selector === '.focusable') return children.filter(c => (c.className || '').includes('focusable'));
        return [];
      },
      appendChild(child) {
        children.push(child);
        child.parentElement = el;
        child.isConnected = true;
        if (child.id) nodes.set('#' + child.id, child);
        return child;
      },
      insertBefore(child, ref) {
        const idx = children.indexOf(child);
        if (idx >= 0) children.splice(idx, 1);
        const pos = ref ? children.indexOf(ref) : -1;
        if (pos >= 0) children.splice(pos, 0, child);
        else children.push(child);
        child.parentElement = el;
        child.isConnected = true;
        return child;
      },
      replaceChildren(...added) {
        html = '';
        for (const child of children) { child.isConnected = false; child.parentElement = null; }
        children.length = 0;
        for (const child of added) el.appendChild(child);
      },
      addEventListener(type, fn) {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
      emit(type) { for (const fn of (listeners.get(type) || [])) fn(); },
      click() {
        if (el.onclick) el.onclick({currentTarget: el});
        for (const fn of (listeners.get('click') || [])) fn({currentTarget: el});
      },
      remove() {
        const siblings = el.parentElement?.children;
        if (siblings) siblings.splice(siblings.indexOf(el), 1);
        el.parentElement = null;
        el.isConnected = false;
      },
    };
    return el;
  }
  const document = {
    hidden: false, activeElement: null,
    documentElement: makeNode('html', 'html'),
    addEventListener: listen,
    body: makeNode('body', 'body'),
    querySelector(selector) {
      if (selector === '#launch') return null;
      if (!nodes.has(selector)) nodes.set(selector, makeNode(selector.replace(/^#/, '')));
      return nodes.get(selector);
    },
    querySelectorAll: () => [],
    createElement: tag => makeNode('', tag),
  };
  class FakeImage {
    dataset = {};
    set src(val) { this._src = val; }
    get src() { return this._src || ''; }
    removeAttribute(k) { if (k === 'src') this._src = ''; }
    addEventListener() {}
  }
  const sandbox = {
    document, Element, HTMLElement: Element, URLSearchParams, Blob, Image: FakeImage, loadRuntime, performance: {now}, location: {protocol: 'http:', origin: 'http://192.168.1.20:8092'},
    ...(abort ? {AbortController} : {}),
    ...(clock ? {Date: class extends Date { static now() { return clock(); } }} : {}),
    MutationObserver: class {
      constructor(callback) { observers.push(callback); }
      observe() {}
      disconnect() {}
    },
    requestAnimationFrame(fn) {
      if (!manualFrames) return fn();
      timers.set(fn, 'frame');
      return fn;
    },
    cancelAnimationFrame(id) { timers.delete(id); },
    crypto: {getRandomValues: webcrypto.getRandomValues.bind(webcrypto)},
    window: {
      innerWidth: 1920, innerHeight: 1080, spectreAndroid: android,
      addEventListener: listen,
      matchMedia: query => ({matches: query.includes('pointer') ? touch : true}),
      createSpectrePlayer: hooks => ({hooks, active: false, open(item, opts, origin) { plays.push({item, opts, origin}); },
        hold(item, opts) { holds.push({title: item.title, ...opts}); }, release() { holds.push(null); }}),
    },
    navigator: {userAgent: webos ? 'Web0S Chrome' : agent, sendBeacon: () => false},
    setTimeout(fn, delay) { const t = {fn, delay}; if (delay === BREATH && !manualFrames) Promise.resolve().then(fn); else timers.set(t, delay); return t; },
    clearTimeout(t) { timers.delete(t); },
    async fetch(path, options = {}) {
      const body = options.body ? JSON.parse(options.body) : undefined;
      requests.push({path, method: options.method || 'GET', body});
      const data = await onFetch(path, options, body);
      return {ok: true, status: 200, json: async () => data};
    },
  };
  if (realPlayer) {
    document.getElementById = id => Object.assign(document.querySelector('#' + id), {insertAdjacentHTML() {}});
    vm.runInNewContext(tv('player.js'), sandbox);
  }
  vm.runInNewContext(tvSource.replace('import(url)', 'loadRuntime(url)'), sandbox);
  return {ui: sandbox.ui, navigator: sandbox.navigator, document, nodes, timers, requests, plays, holds, window: sandbox.window, events, observers};
}

test('progressive Home fetches first 4 rows then appends remaining rows, guards rapid tab switches, and falls back without has_more', async () => {
  let resolveMore;
  const makeRow = id => ({id, title: 'Row ' + id, style: 'landscape', items: [{id: 1, media_type: 'movie', title: 'Film ' + id}]});
  const s = richSandbox({
    async onFetch(path) {
      if (path === '/api/tv/home?tab=home&limit=4&offset=0') {
        return {ok: true, hero: [], rows: [makeRow('r1'), makeRow('r2'), makeRow('r3'), makeRow('r4')], has_more: true};
      }
      if (path === '/api/tv/home?tab=home&offset=4&limit=40') {
        await new Promise(resolve => { resolveMore = resolve; });
        return {ok: true, rows: [makeRow('r5'), makeRow('r6')], has_more: false};
      }
      throw new Error('Unexpected ' + path);
    },
  });
  s.ui.state.tab = 'home';
  s.ui.state.page = 1;
  await s.ui.loadBrowseTab('home', 1);
  assert.deepEqual(s.ui.state.rows.map(r => r.id), ['r1', 'r2', 'r3', 'r4']);
  const track = s.document.querySelector('#rows-container').children[0];
  assert.equal(track.children.length, 4);
  assert.equal(s.requests[0].path, '/api/tv/home?tab=home&limit=4&offset=0');
  assert.equal(s.requests[1].path, '/api/tv/home?tab=home&offset=4&limit=40');
  resolveMore();
  await flush();
  await flush();
  assert.deepEqual(s.ui.state.rows.map(r => r.id), ['r1', 'r2', 'r3', 'r4', 'r5', 'r6']);
  assert.equal(track.children.length, 6);
  assert.deepEqual(track.children.map(c => c.dataset.rowId), ['r1', 'r2', 'r3', 'r4', 'r5', 'r6']);

  // Rapid tab switch must not append stale rows.
  let resolveStale;
  const s2 = richSandbox({
    async onFetch(path) {
      if (path === '/api/tv/home?tab=home&limit=4&offset=0') {
        return {ok: true, hero: [], rows: [makeRow('a1')], has_more: true};
      }
      if (path === '/api/tv/home?tab=home&offset=4&limit=40') {
        await new Promise(resolve => { resolveStale = resolve; });
        return {ok: true, rows: [makeRow('a2')], has_more: false};
      }
      throw new Error('Unexpected ' + path);
    },
  });
  s2.ui.state.tab = 'home';
  s2.ui.state.page = 2;
  await s2.ui.loadBrowseTab('home', 2);
  s2.ui.state.tab = 'movies';
  s2.ui.state.page = 3;
  s2.ui.state.rows = [makeRow('movie1')];
  resolveStale();
  await flush();
  await flush();
  assert.deepEqual(s2.ui.state.rows.map(r => r.id), ['movie1']);

  // Clean fallback when server does not return has_more.
  const s3 = richSandbox({
    async onFetch(path) {
      if (path === '/api/tv/home?tab=home&limit=4&offset=0') {
        return {ok: true, hero: [], rows: [makeRow('f1'), makeRow('f2')]};
      }
      throw new Error('Unexpected ' + path);
    },
  });
  s3.ui.state.tab = 'home';
  s3.ui.state.page = 1;
  await s3.ui.loadBrowseTab('home', 1);
  assert.equal(s3.requests.length, 1);
  assert.deepEqual(s3.ui.state.rows.map(r => r.id), ['f1', 'f2']);
});

test('Home and Detail hero backdrops use balanced w1280 TMDB resolution for fast 1080p TV decode', () => {
  const s = richSandbox({onFetch: async () => ({ok: true})});
  const item = {
    id: 42, media_type: 'movie', title: 'Test Film',
    backdrop: 'https://image.tmdb.org/t/p/w780/abc.jpg',
    backdrop_hd: 'https://image.tmdb.org/t/p/w1280/abc.jpg',
  };
  s.ui.renderHero(item);
  assert.equal(s.document.querySelector('#hero-bg').dataset.src, 'https://image.tmdb.org/t/p/w1280/abc.jpg');
  s.ui.renderDetailContent(item);
  assert.equal(s.document.querySelector('#detail-backdrop').dataset.src, 'https://image.tmdb.org/t/p/w1280/abc.jpg');
});

test('Spotlight Home and Detail use w1280 and w500 on LG, with originals and smaller retries on desktop', () => {
  const base = 'https://image.tmdb.org/t/p/';
  const item = {...premiere().item, backdrop_hd: base + 'original/key.jpg', backdrop: base + 'w1280/tv.jpg',
    logo: base + 'original/title.png'};
  for (const webos of [false, true]) {
    const s = richSandbox({webos});
    s.ui.renderHero(item);
    s.ui.renderDetailContent(item);
    for (const [background, title] of [['#hero-bg', '#hero-logo-wrap'], ['#detail-backdrop', '#detail-logo-wrap']]) {
      const photo = s.document.querySelector(background).pending;
      const logo = s.document.querySelector(title).lastElementChild;
      assert.equal(photo.src, webos ? item.backdrop : item.backdrop_hd);
      assert.equal(logo.src, (webos ? base + 'w500/title.png' : item.logo) + '?ink');
      assert.equal(logo.crossOrigin, 'anonymous', 'its pixels are read');
      photo.onerror();
      assert.equal(photo.src, base + (webos ? 'w780/tv.jpg' : 'w1280/key.jpg'));
      logo.onerror();
      assert.equal(logo.src, base + 'w500/title.png');
      assert.ok(!logo.onerror);
    }
  }
});

test('changing a language saves just that preference and keeps the other settings', async () => {
  const config = {tmdb: true, folders: {movies: 'Movies', series: 'Series'}, prefs: {
    audio_language: '', subtitle_language: '', intro_sound: true, prefetch: false, subtitle_size: 'normal',
  }};
  const s = richSandbox({onFetch: async (path, options, body) => {
    assert.equal(path, '/api/tv/config');
    if (body) Object.assign(config.prefs, body.prefs);
    return {ok: true, config};
  }});
  s.ui.state.tab = 'settings';
  s.ui.initSettingsHandlers();
  await s.ui.loadSettingsView();
  const query = id => s.document.querySelector('#' + id);
  assert.equal(query('cfg-prefetch').checked, false);
  assert.equal(query('cfg-movies').textContent, 'Movies');
  assert.equal(query('cfg-audio-pref').dataset.mode, '');
  query('cfg-sub-pref').onclick();
  query('sub-options').children.find(b => b.innerHTML === 'Spanish').click();
  await flush();
  assert.deepEqual(s.requests.at(-1).body.prefs, {subtitle_language: 'es'});
  assert.equal(query('cfg-sub-pref').dataset.mode, 'es');
  assert.equal(query('cfg-audio-pref').dataset.mode, '');
});

test('Settings looks into a link, adds it, tells when it is in the library and lets a silent one go', async () => {
  const link = 'magnet:?xt=urn:btih:' + 'a'.repeat(40);
  const title = {media_type: 'movie', id: 9, title: 'Sintel', year: 2010, season: 0, episode: 0, progress: 0};
  let added = [], downloader = 'running', failure;
  const s = richSandbox({onFetch: async (path, options, body) => {
    if (path === '/api/tv/config') return {config: {torrents: true, prefs: {}}};
    if (path.endsWith('/remove')) { added = []; return {ok: true, removed: true}; }
    assert.equal(path, '/api/tv/torrents');
    if (failure) return {ok: false, error: failure};
    if (!body) return {ok: true, downloader, added};
    if (!body.add) return {ok: true, name: 'Sintel', titles: null, size: 0, here: false};
    added = [{id: 'a1', name: 'Sintel', problem: '', titles: []}];
    return {ok: true, id: 'a1', downloader, added};
  }});
  const query = id => s.document.querySelector('#' + id), message = () => query('cfg-torrent-msg').textContent;
  const press = async (el = query('btn-torrent')) => { el.click(); await flush(); await flush(); };
  s.ui.state.tab = 'settings';
  s.ui.initSettingsHandlers();
  await s.ui.loadSettingsView();
  await flush();
  assert.equal(query('torrent-card').hidden, false);
  assert.equal(query('torrent-elsewhere').hidden, true);
  await press();
  assert.match(message(), /Paste a link/);
  query('cfg-torrent').value = ' ' + link + ' ';
  failure = 'This is not a magnet link.';
  await press();
  assert.equal(message(), failure);
  assert.equal(query('btn-torrent').textContent, 'Look inside');
  failure = '';
  await press();
  assert.deepEqual(s.requests.at(-1).body, {magnet: link});
  assert.equal(query('btn-torrent').textContent, 'Add to the library');
  query('cfg-torrent').oninput();
  assert.equal(query('btn-torrent').textContent, 'Look inside', 'another link is looked into first');
  await press();
  await press();
  assert.deepEqual(s.requests.at(-1).body, {magnet: link, add: true});
  assert.equal(query('cfg-torrent').value, '');
  const row = query('torrent-waiting').children[0];
  assert.match(row.innerHTML, /Sintel.*Nobody has answered yet/);
  await press(row.children.at(-1));
  assert.equal(s.requests.at(-2).path, '/api/tv/torrents/a1/remove');
  assert.equal(query('torrent-waiting').children.length, 0);

  query('cfg-torrent').value = link;
  await press();
  await press();
  added = [{id: 'a1', name: '', problem: '', titles: [title]}];
  Array.from(s.timers.keys()).find(t => t.delay === 3000).fn();
  await flush();
  assert.match(message(), /In your library/);
  assert.match(query('torrent-contents').innerHTML, /Sintel \(2010\)/);
  assert.equal(query('torrent-contents').children[0].innerHTML, 'Open');
});

function torrentPage(answer) {
  const s = richSandbox({onFetch: async (path, options, body) =>
    path === '/api/tv/config' ? {config: {torrents: true, prefs: {}}} : answer(path, body)});
  const query = id => s.document.querySelector('#' + id);
  s.ui.state.tab = 'settings';
  s.ui.initSettingsHandlers();
  const poll = () => Array.from(s.timers.keys()).find(t => t.delay === 3000);
  return {s, query, poll, press: async () => { query('btn-torrent').click(); await flush(); await flush(); },
    later: async () => { const timer = poll(); s.timers.delete(timer); timer.fn(); await flush(); await flush(); }};
}

test('Settings asks again while the downloader starts, with nothing added too', async () => {
  let downloader = 'starting';
  const {s, query, press, later, poll} = torrentPage((path, body) =>
    body ? {ok: true, name: 'A', titles: [], size: 2e6, here: false} : {ok: true, downloader, added: []});
  await s.ui.loadSettingsView();
  await flush();
  assert.match(query('cfg-torrent-msg').textContent, /is starting/);
  downloader = 'running';
  await later();
  assert.equal(query('cfg-torrent-msg').textContent, '');
  assert.equal(poll(), undefined);
  downloader = 'starting';
  await s.ui.loadSettingsView();
  await flush();
  query('cfg-torrent').value = 'one';
  await press();
  downloader = 'running';
  await later();
  assert.equal(query('cfg-torrent-msg').textContent, '2 MB', 'what was looked into stays');
});

test('a film that arrives leaves the torrent that is looked into alone, and its films stand in order below Open', async () => {
  const film = n => ({media_type: 'movie', id: n, title: 'Part ' + n, year: 2010, season: 0, episode: 0});
  let added = [];
  const {s, query, press, later} = torrentPage((path, body) => {
    if (!body) return {ok: true, downloader: 'running', added};
    if (!body.add) return {ok: true, name: body.magnet, titles: null, size: 0, here: false};
    added = [{id: body.magnet, name: body.magnet, problem: '', titles: []}];
    return {ok: true, id: body.magnet, downloader: 'running', added};
  });
  await s.ui.loadSettingsView();
  query('cfg-torrent').value = 'one';
  await press();
  await press();
  query('cfg-torrent').value = 'two';
  await press();
  const pack = [film(1), film(10), film(2)];
  added = [{id: 'one', name: '', problem: '', titles: pack}, {id: 'x', name: 'waits', problem: '', titles: []}];
  await later();
  assert.match(query('torrent-contents').innerHTML, /two/);
  assert.equal(query('btn-torrent').textContent, 'Add to the library');
  await press();
  added = [{id: 'two', name: '', problem: '', titles: pack}];
  const contents = query('torrent-contents'), insert = contents.insertBefore;
  let below;
  contents.firstChild = 'the first name';
  contents.insertBefore = (child, ref) => { below = ref; return insert(child, ref); };
  await later();
  assert.equal(below, 'the first name');
  assert.match(query('torrent-contents').innerHTML, /Part 1 .*Part 2 .*Part 10 /);
  assert.equal(query('torrent-contents').children[0].innerHTML, 'Open');
});

test('whoever leaves Settings while a film is added finds it in the catalog', async () => {
  let answer, homes = 0;
  const {s, query, press} = torrentPage((path, body) => {
    if (path.startsWith('/api/tv/home')) { homes++; return {rows: []}; }
    if (body?.add) return new Promise(resolve => { answer = resolve; });
    return body ? {ok: true, name: 'A', titles: null, size: 0, here: false} : {ok: true, downloader: 'running', added: []};
  });
  await s.ui.loadSettingsView();
  query('cfg-torrent').value = 'one';
  await press();
  await press();
  s.ui.switchTab('movies');
  await flush();
  s.ui.switchTab('settings');
  s.ui.switchTab('movies');
  await flush();
  const before = homes;
  s.ui.switchTab('series');
  answer({ok: true, id: 'one', downloader: 'running', added: []});
  await flush();
  await flush();
  s.ui.switchTab('movies');
  await flush();
  assert.ok(homes > before + 1, 'the page from before the film is not shown again');
});

test('Enter in the link field looks inside, and a file that is too large is called so', async () => {
  const {s, query} = torrentPage(() => ({ok: true, downloader: 'running', added: []}));
  await s.ui.loadSettingsView();
  s.ui.bindKeys();
  const link = query('cfg-torrent');
  link.matches = () => true;
  link.blur = () => { s.document.activeElement = null; };
  link.value = 'magnet:x';
  query('app').appendChild(link);
  s.ui.state.focusedEl = s.document.activeElement = link;
  const looks = () => s.requests.filter(r => r.path === '/api/tv/torrents' && r.body).length;
  const enter = async () => { s.events.keydown({key: 'Enter', keyCode: 13, preventDefault() {}}); await flush(); await flush(); };
  await enter();
  assert.deepEqual(s.requests.filter(r => r.body).map(r => r.body), [{magnet: 'magnet:x'}]);
  s.document.activeElement = link;
  await enter();
  assert.equal(looks(), 1, 'Enter never adds what was only looked into');
  const file = query('cfg-torrent-file');
  file.files = [{size: 4194305}];
  file.onchange();
  await flush();
  assert.match(query('cfg-torrent-msg').textContent, /too large/);
  assert.equal(looks(), 1);
});

test('the television names the address to open instead of asking for a link', async () => {
  const s = richSandbox({webos: true, onFetch: async path => {
    assert.equal(path, '/api/tv/config');
    return {config: {torrents: true, prefs: {}}};
  }});
  s.ui.state.tab = 'settings';
  s.ui.initSettingsHandlers();
  await s.ui.loadSettingsView();
  await flush();
  assert.equal(s.document.querySelector('#torrent-form').hidden, true);
  assert.equal(s.document.querySelector('#torrent-elsewhere').hidden, false);
  assert.equal(s.document.querySelector('#torrent-elsewhere strong').textContent, 'http://192.168.1.20:8092');
});

test('Detail shows reactions directly on primary bar and tucks secondary actions into #detail-more-panel', () => {
  const html = tv('index.html');
  assert.ok(html.includes('id="detail-more-panel"'));
  assert.match(html, /id="detail-more-panel"[^>]*\bhidden\b/);
  assert.ok(html.includes('id="detail-lower-grid"'));
  const s = richSandbox();
  const item = {
    id: 550, media_type: 'movie', title: 'Spider-Man', release_date: '2026-07-01',
    trailer_key: 'abc123', resume_ticks: 600e7, played_pct: 25, in_library: true, available: true,
  };
  s.ui.state.tab = 'home';
  s.ui.state.currentDetail = item;
  s.ui.renderDetailButtons(item);
  const primary = s.document.querySelector('#detail-actions');
  const more = s.document.querySelector('#detail-more-panel');
  const primaryIds = primary.children.map(c => c.id || c.dataset.reaction || c.className);
  for (const expected of ['detail-play', 'detail-trailer', 'like', 'love', 'dislike', 'detail-more-btn']) {
    assert.ok(primaryIds.includes(expected), 'Expected directly visible on #detail-actions: ' + expected);
  }
  assert.equal(more.hidden, true);
  const moreIds = more.children.map(c => c.id || c.dataset.reaction || c.className);
  for (const expected of ['detail-watched-btn', 'detail-dismiss-btn']) {
    assert.ok(moreIds.includes(expected), 'Expected in #detail-more-panel: ' + expected);
  }
  assert.ok(!moreIds.includes('like') && !moreIds.includes('love') && !moreIds.includes('dislike'));
  const moreBtn = primary.children.find(c => c.id === 'detail-more-btn');
  moreBtn.click();
  assert.equal(more.hidden, false);
  assert.equal(moreBtn.getAttribute('aria-expanded'), 'true');
});

test('Back on Search returns directly to Home instead of stopping on the Search nav pill', () => {
  const s = richSandbox({onFetch: async () => ({ok: true, hero: [], rows: [], has_more: false})});
  s.ui.state.tab = 'search';
  s.ui.state.focusedEl = s.document.querySelector('#search-results');
  s.ui.handleBack();
  assert.equal(s.ui.state.tab, 'home');
});

test('a missing movie keeps My List and the trailer and never starts playback', () => {
  const s = richSandbox();
  const item = {id: 5, title: 'Sun Rock', media_type: 'movie', available: false, trailer_key: 'abcdefghijk'};
  s.ui.state.currentDetail = item;
  s.ui.renderDetailButtons(item);
  s.ui.updatePrimary(item);
  const play = s.document.querySelector('#detail-play');
  assert.equal(play.disabled, true);
  assert.match(play.innerHTML, /Not in your library/);
  const buttons = s.document.querySelector('#detail-actions').children;
  assert.ok(buttons.some(b => b.id === 'detail-trailer'));
  assert.ok(buttons.some(b => b.className.includes('watch')));
  s.ui.watch(item, play);
  assert.deepEqual(s.plays, []);
  item.available = true;
  s.ui.updatePrimary(item);
  assert.equal(play.disabled, false);
  assert.match(play.innerHTML, /Play/);
});

async function seriesPage({episodes, item = {}, seasons = [1]} = {}) {
  const show = {id: 5921, media_type: 'tv', title: 'Tim', seasons: seasons.map(n => ({season_number: n, episode_count: 3})),
    season_number: 1, episode_number: 1, ...item};
  const s = richSandbox({onFetch: async path => {
    if (path.includes('/detail/')) return {item: show};
    if (path.includes('/season/')) return {season: {episodes: episodes(Number(path.split('/').pop()))}};
    return {};
  }});
  const list = s.document.querySelector('#episodes-list');
  s.document.querySelectorAll = selector => selector === '#episodes-list .episode-row' ? [...list.children] : [];
  s.ui.state.config = {prefs: {}, tmdb: true};
  s.document.querySelector('#detail-overlay').contains = () => true;
  await s.ui.openDetail(show);
  await flush();
  s.ui.setFocus(s.document.querySelector('#detail-play'), false);
  return {...s, play: s.document.querySelector('#detail-play'), watch: s.document.querySelector('#detail-actions .watch'),
    notice: s.document.querySelector('#library-notice'), list, episodesButton: s.document.querySelector('#detail-episodes-btn'),
    states: () => list.children.map(row => row.querySelector('.ep-state').textContent)};
}
const aired = (...changes) => changes.map((change, i) => ({
  episode_number: i + 1, name: 'Episode ' + (i + 1), is_aired: true, available: false, play: {state: 'unavailable'}, ...change}));

test('late filler labels land in place, survive a revisit and never change a different season', async () => {
  const show = {id: 51, media_type: 'tv', title: 'Story', seasons: [{season_number: 1}, {season_number: 2}]};
  let answer;
  const s = richSandbox({webos: true, onFetch: async path => {
    if (path === '/api/tv/fillers/51') return new Promise(resolve => { answer = resolve; });
    return {season: {fillers_pending: true, episodes: aired({}, {}, {})}};
  }});
  const list = s.document.querySelector('#episodes-list');
  s.document.querySelectorAll = selector => selector === '#episodes-list .episode-row' ? [...list.children] : [];
  const load = async n => {
    s.ui.state.selectedSeason = n;
    await s.ui.loadEpisodes(show, n, ++s.ui.state.seasonSeq);
    for (const row of list.children) {
      row.querySelector('.ep-state').insertAdjacentHTML = (where, html) => {
        assert.equal(where, 'beforebegin');
        row.badge = html;
      };
    }
  };
  const tick = async delay => {
    const t = [...s.timers.keys()].find(t => t.delay === delay);
    assert(t, 'waiting for the labels');
    s.timers.delete(t);
    t.fn();
    await flush();
  };
  await load(1);
  const row = list.children[0];
  row.focus();
  list.scrollTop = 42;
  await tick(750);
  answer({kinds: null});
  await flush();
  await tick(1500);
  answer({kinds: {'1:1': 'full', '1:3': 'half'}});
  await flush();
  assert.equal(s.document.activeElement, row);
  assert.equal(list.scrollTop, 42);
  assert.equal(list.children[0], row);
  assert.match(row.badge, />Filler</);
  assert.equal(list.children[1].badge, undefined);
  assert.match(list.children[2].badge, />Half filler</);
  await load(2);
  await tick(750);
  await load(1);
  answer({kinds: {'2:2': 'full'}});
  await flush();
  assert.equal(s.requests.filter(r => r.path.includes('/season/')).length, 2);
  assert.match(list.children[0].innerHTML, />Filler</);
  assert.equal(list.children[1].episode.filler, null);
  assert.equal(s.ui.state.seasonData.fillers_pending, false);
  assert(![...s.timers.keys()].some(t => t.delay === 750));
});

test('on the TV a title of the disk is held once the focus stays on it, and let go when the page is left', async () => {
  const film = {id: 9, media_type: 'movie', title: 'Film', available: true, trailer_key: 'abcdef'};
  const open = async (item, options = {}) => {
    const s = richSandbox({webos: true, onFetch: async path => path.includes('/detail/') ? {item}
      : path.includes('/season/') ? {season: {episodes: options.episodes}} : {}, ...options});
    s.ui.state.config = {prefs: {}};
    s.document.querySelector('#detail-overlay').contains = s.document.querySelector('#episodes-overlay').contains = () => true;
    await s.ui.openDetail(item);
    await flush();
    s.holds.length = 0;
    s.ui.setFocus(s.document.querySelector('#detail-play'), false);
    return {...s, dwell() { for (const t of [...s.timers.keys()]) if (t.delay === 600) { s.timers.delete(t); t.fn(); } return JSON.parse(JSON.stringify(s.holds)); }};
  };
  let s = await open(film);
  assert.deepEqual(s.holds, [], 'not before the focus has settled');
  assert.deepEqual(s.dwell(), [{title: 'Film', local: true}]);
  s.ui.openTrailer(film);
  assert.equal(s.holds.at(-1), null, 'one picture at a time');
  s = await open(film);
  s.dwell();
  s.ui.closeDetail();
  assert.equal(s.holds.at(-1), null);
  assert.deepEqual((await open({...film, available: false})).dwell(), [], 'nothing on the disk, nothing to hold');
  assert.deepEqual((await open(film, {webos: false})).dwell(), []);
  // A series: the episode of the button, then the one under the focus, each only if it is here.
  const show = {id: 5, media_type: 'tv', title: 'Series', available: true, season_number: 1, episode_number: 2, seasons: [{season_number: 1}]};
  s = await open(show, {episodes: aired({available: true}, {available: true}, {})});
  assert.deepEqual(s.dwell(), [{title: 'Series', season: 1, episode: 2, local: true}]);
  s.document.querySelector('#episodes-overlay').classList.remove('hidden');
  const rows = s.document.querySelector('#episodes-list').children;
  s.ui.setFocus(rows[0], false);
  assert.deepEqual(s.dwell().at(-1), {title: 'Series', season: 1, episode: 1, local: true});
  s.ui.setFocus(rows[2], false);
  assert.equal(s.dwell().length, 2);
});

test('the notice under the buttons takes the space that is always there, so nothing below it moves', () => {
  assert.match(tv('index.html'), /id="detail-more-panel"[^\n]*\n\s*<p class="library-notice"[^\n]*\n\s*<\/div>/, 'placed from the row of buttons');
  assert.match(tv('tv.css'), /\.library-notice \{\s*position: absolute;[^}]*top: 100%;/);
});

test('the title page waits for its whole text instead of moving when it comes', async () => {
  let answer;
  const s = richSandbox({onFetch: path => path.includes('/detail/') ? new Promise(resolve => { answer = resolve; }) : {}});
  s.ui.state.config = {prefs: {}};
  const card = {id: 9, media_type: 'movie', title: 'Film', overview: 'Short.'};
  const opening = s.ui.openDetail(card);
  await flush();
  const page = s.document.querySelector('#detail-overlay');
  assert.equal(page.classList.contains('pending'), true);
  answer({item: {...card, overview: 'The full synopsis.', tagline: 'Tagline', director: 'Someone'}});
  await opening;
  assert.equal(page.classList.contains('pending'), false);
  s.ui.closeDetail();
  s.ui.openDetail(card);
  assert.equal(page.classList.contains('pending'), false, 'a page read a moment ago is complete at once');
  assert.match(tv('tv.css'), /\.pending :is\(\.detail-tagline,\.detail-meta,\.detail-overview,\.detail-credits-line,\.detail-actions-wrap\) \{ animation: late 160ms linear \.45s both; \}/);
});

test('a missing series keeps My List and the episode browser, including future air dates', async () => {
  const s = await seriesPage({episodes: () => aired({}, {}, {is_aired: false})});
  assert.match(s.play.innerHTML, /Not in your library$/);
  assert.deepEqual([s.play.disabled, s.play.hidden, s.play.classList.contains('btn-primary')], [true, false, false]);
  assert.deepEqual(s.states(), ['Not in your library', 'Not in your library', '']);
  assert.equal(s.notice.textContent, 'Add episodes to your library to watch them.');
  assert.equal(s.watch.classList.contains('btn-primary'), true);
  assert.equal(!!s.episodesButton.hidden, false);
});

test('after an episode the title page offers the next one only once it is out', async () => {
  const seen = {available: true, played: true}, here = {available: true}, later = {is_aired: false, air_date: '2027-01-03'};
  async function after(...changes) {
    const s = await seriesPage({episodes: () => aired(...changes),
      item: {available: true, next_up: true, episode_number: 2, episode_label: 'Next · S01 E02'}});
    const {querySelectorAll} = s.document;
    s.document.querySelectorAll = selector => selector === '.episode-row' ? [...s.list.children] : querySelectorAll(selector);
    const item = s.ui.state.currentDetail;
    assert.equal(text(s.play.innerHTML), 'Play S01·E02');
    s.ui.state.heroItem = {...item};
    const below = {...item};
    s.ui.state.rows = [{items: [below]}];
    s.ui.player.hooks.restore({item, advancing: false, origin: s.play, body: {season: 1, episode: 2}, play: {duration: 1000}}, {pos: 1000, ended: true});
    const [title, home] = ['#detail-meta', '#hero-meta'].map(id => text(s.document.querySelector(id).innerHTML));
    assert.equal(home, title === 'New episode on January 3' ? title : 'S01 · E02', 'the page behind says the same of the episode that was played');
    assert.equal(text(s.ui.cardMarkup(below, 'landscape')), 'Tim|' + home, 'and so do its other shelves');
    return [text(s.play.innerHTML), title, item.next_up];
  }
  assert.deepEqual(await after(seen, here, later, later), ['Watch again S01·E02', 'New episode on January 3', false]);
  assert.deepEqual(await after(seen, here, {is_aired: false, air_date: ''}), ['Watch again S01·E02', 'S01 · E02', false], 'no day known');
  assert.deepEqual(await after(here, here, later), ['Watch again S01·E02', 'S01 · E02', false], 'the first one was not seen');
  assert.deepEqual(await after(seen, here), ['Watch again S01·E02', 'S01 · E02', false], 'the last of the season');
  assert.deepEqual(await after(seen, here, here), ['Play S01·E03', 'S01 · E03', true]);
  assert.deepEqual(await after(seen, here, seen), ['Watch again S01·E03', 'S01 · E03', false], 'seen before');
});

test('marking the episode of the button as seen changes its word and its line', async () => {
  const s = await seriesPage({episodes: () => aired({available: true}, {available: true}),
    item: {available: true, next_up: true, episode_number: 2, episode_label: 'Next · S01 E02', next_air_date: '2027-01-03'}});
  const shown = () => [text(s.play.innerHTML), text(s.document.querySelector('#detail-meta').innerHTML)];
  const mark = s.document.querySelector('#detail-watched-btn');
  mark.click();
  await flush();
  assert.deepEqual(shown(), ['Watch again S01·E02', 'New episode on January 3']);
  mark.click();
  await flush();
  assert.deepEqual(shown(), ['Play S01·E02', 'S01 · E02']);
});

test('one missing episode does not close the rest of the season', async () => {
  const s = await seriesPage({episodes: () => aired({}, {available: true}, {})});
  assert.equal(s.play.disabled, true);
  assert.equal(s.episodesButton.classList.contains('btn-primary'), true);
  assert.deepEqual(s.states(), ['Not in your library', 'In library', 'Not in your library']);
});

test('a growing video can play and keeps its progress on the title page', async () => {
  const item = {status: 'downloading', download_progress: 12, available: true};
  const s = await seriesPage({item, episodes: () => aired(item)});
  assert.equal(s.play.disabled, false);
  assert.match(s.document.querySelector('#detail-meta').innerHTML, /12% ready/);
  assert.deepEqual(s.states(), ['12% ready']);
});

test('the verdict on the main button survives a look at another season', async () => {
  const s = await seriesPage({seasons: [1, 2], episodes: season => aired({available: season === 2}, {})});
  assert.match(s.play.innerHTML, /Not in your library$/);
  s.ui.state.selectedSeason = 2;
  await s.ui.loadSelection(s.ui.state.currentDetail);
  await flush();
  assert.match(s.play.innerHTML, /Not in your library$/, 'season 2 is available but the first episode is missing');
  assert.equal(s.play.disabled, true);
  assert.equal(s.list.children[0].querySelector('.ep-state').textContent, 'In library');
});

test('Series UI uses dedicated split-pane #episodes-overlay and infinite looping carousels', () => {
  const css = tv('tv.css');
  const html = tv('index.html');
  assert.ok(html.includes('id="episodes-overlay"'));
  assert.ok(!html.includes('id="detail-seasons-section"'));
  assert.ok(html.includes('class="episodes-split"'));
  assert.ok(html.includes('class="detail-actions-wrap"'));
  assert.ok(css.includes('.season-tabs .season-btn.active::before'));
  assert.ok(!css.includes('inset 0 -.15rem 0 var(--red)') && !css.includes('inset 0 -.16rem 0 var(--red)'));
  assert.match(css, /\.detail-more-panel\s*\{[^}]*position:\s*absolute/);
  assert.match(css, /\.episodes-split\s*\{[^}]*grid-template-columns:/);

  const s = richSandbox();
  const series = {
    id: 123, media_type: 'tv', title: 'Tulsa King', release_date: '2022-11-13',
    seasons: [{season_number: 1, episode_count: 9}, {season_number: 2, episode_count: 10}],
  };
  s.ui.state.tab = 'series';
  s.ui.state.currentDetail = series;
  s.ui.state.selectedSeason = 1;
  s.ui.renderDetailButtons(series);
  const epBtn = s.document.querySelector('#detail-actions').children.find(c => c.id === 'detail-episodes-btn');
  assert.ok(epBtn, 'Series Detail exposes dedicated Episodes button');
  epBtn.click();
  assert.equal(s.document.querySelector('#episodes-overlay').classList.contains('hidden'), false);
  s.ui.handleBack();
  assert.equal(s.document.querySelector('#episodes-overlay').classList.contains('hidden'), true);

  // Verify infinite looping shelf navigation in both directions.
  const firstCard = { column: 0, previousElementSibling: null, nextElementSibling: null, media: { title: 'A' } };
  const lastCard = { column: 2, previousElementSibling: firstCard, nextElementSibling: null, media: { title: 'C' } };
  firstCard.nextElementSibling = lastCard;
  const track = { firstElementChild: firstCard, lastElementChild: lastCard, children: [firstCard, lastCard] };
  const shelf = { data: { items: [{}, {}, {}] }, track, index: 0, first: 0, stride: 200, columns: 2, catalog: { shelves: [] } };
  shelf.catalog.shelves = [shelf];
  firstCard.shelf = shelf;
  lastCard.shelf = shelf;
  assert.equal(s.ui.browseTarget(lastCard, 'right'), firstCard, 'Right from last card loops to first');
  assert.equal(s.ui.browseTarget(firstCard, 'left'), lastCard, 'Left from first card loops to last');

  // Verify player.restore guards removed .ep-action, skeleton exclusion, and comingSoon hides #detail-more-btn.
  const jsSrc = tv('tv.js');
  assert.ok(!jsSrc.includes("$('.ep-action', epRow).innerHTML"), 'player.restore must not assume removed .ep-action exists');
  assert.ok(!jsSrc.includes('skeleton'), 'every wait shows the one circular loader');
  const futureItem = {
    id: 999, media_type: 'movie', title: 'Future Film', release_date: '2099-01-01',
    is_unreleased: true,
  };
  s.ui.state.currentDetail = futureItem;
  s.ui.renderDetailButtons(futureItem);
  s.ui.updatePrimary(futureItem);
  const moreBtn = s.document.querySelector('#detail-actions').children.find(c => c.id === 'detail-more-btn');
  assert.ok(moreBtn && moreBtn.hidden, 'comingSoon title with no secondary options hides #detail-more-btn');
});

test('restart buttons in … menu reset progress with exact scope and immediately launch playback', async () => {
  const s = richSandbox({
    async onFetch(path) {
      if (path === '/api/tv/progress') return {ok: true};
      if (path.startsWith('/api/tv/season/')) return {ok: true, season: {episodes: [{episode_number: 1, name: 'Ep 1', available: true, is_aired: true}]}};
      throw new Error('Unexpected ' + path);
    },
  });

  // 1. Movie in progress -> Start over
  const movie = {
    id: 401, media_type: 'movie', title: 'Interstellar', available: true,
    resume_ticks: 900e7, played_pct: 40, played: false,
  };
  s.ui.state.tab = 'home';
  s.ui.state.currentDetail = movie;
  s.ui.renderDetailButtons(movie);
  const more = s.document.querySelector('#detail-more-panel');
  const movieRestart = more.children.find(c => c.id === 'detail-restart-btn');
  assert.ok(movieRestart && movieRestart.innerHTML.includes('Start over'));
  more.hidden = false;
  movieRestart.click();
  await flush();
  await flush();
  assert.deepEqual(s.requests.at(-1), {
    path: '/api/tv/progress',
    method: 'POST',
    body: {media_type: 'movie', tmdb_id: 401, action: 'unwatched'},
  });
  assert.equal(more.hidden, true);
  assert.equal(movie.resume_ticks, 0);
  assert.equal(movie.played_pct, 0);
  assert.equal(s.plays.length, 1);
  assert.deepEqual({...s.plays[0].opts}, {local: true, season: null, episode: null});
  assert.equal(s.plays[0].origin, s.document.querySelector('#detail-play'));

  // Movie with no progress must not render restart button.
  const freshMovie = {id: 402, media_type: 'movie', title: 'Fresh', available: true, resume_ticks: 0, played: false};
  s.ui.state.currentDetail = freshMovie;
  s.ui.renderDetailButtons(freshMovie);
  assert.equal(more.children.find(c => c.id === 'detail-restart-btn'), undefined);

  // 2. Series with progress -> Restart season 2 & Restart series
  const show = {
    id: 808, media_type: 'tv', title: 'Severance', available: true,
    has_progress: true, season_has_progress: [1, 2],
    season_number: 2, episode_number: 5, episode_label: 'S02 · E05',
    seasons: [{season_number: 1, episode_count: 9}, {season_number: 2, episode_count: 10}],
  };
  s.ui.state.currentDetail = show;
  s.ui.state.selectedSeason = 2;
  s.ui.renderDetailButtons(show);
  const seasonBtn = more.children.find(c => c.id === 'detail-restart-season-btn');
  const seriesBtn = more.children.find(c => c.id === 'detail-restart-series-btn');
  assert.ok(seasonBtn && seasonBtn.innerHTML.includes('Restart season 2'));
  assert.ok(seriesBtn && seriesBtn.innerHTML.includes('Restart series'));

  // Click season restart -> sends season: 2, NO episode, reloads S2, plays S02E01
  more.hidden = false;
  s.requests.length = 0;
  s.plays.length = 0;
  seasonBtn.click();
  await flush();
  await flush();
  assert.deepEqual(s.requests.find(r => r.path === '/api/tv/progress'), {
    path: '/api/tv/progress',
    method: 'POST',
    body: {media_type: 'tv', tmdb_id: 808, action: 'unwatched', season: 2},
  });
  assert.equal('episode' in s.requests.find(r => r.path === '/api/tv/progress').body, false);
  assert.ok(s.requests.some(r => r.path === '/api/tv/season/808/2'), 'reloads episodes when selectedSeason === curSeason');
  assert.equal(more.hidden, true);
  assert.deepEqual([...show.season_has_progress], [1]);
  assert.equal(show.episode_number, 1);
  assert.equal(show.episode_label, 'S02 · E01');
  assert.equal(s.plays.length, 1);
  assert.deepEqual({...s.plays[0].opts}, {local: true, season: 2, episode: 1});

  // Click series restart -> sends NO season, NO episode, resets selectedSeason to 1, plays S01E01
  more.hidden = false;
  s.requests.length = 0;
  s.plays.length = 0;
  seriesBtn.click();
  await flush();
  await flush();
  assert.deepEqual(s.requests.find(r => r.path === '/api/tv/progress'), {
    path: '/api/tv/progress',
    method: 'POST',
    body: {media_type: 'tv', tmdb_id: 808, action: 'unwatched'},
  });
  assert.equal('season' in s.requests.find(r => r.path === '/api/tv/progress').body, false);
  assert.equal('episode' in s.requests.find(r => r.path === '/api/tv/progress').body, false);
  assert.equal(more.hidden, true);
  assert.equal(s.ui.state.selectedSeason, 1);
  assert.equal(show.has_progress, false);
  assert.deepEqual([...show.season_has_progress], []);
  assert.equal(show.season_number, 1);
  assert.equal(show.episode_number, 1);
  assert.equal(show.episode_label, 'S01 · E01');
  assert.equal(s.plays.length, 1);
  assert.deepEqual({...s.plays[0].opts}, {local: true, season: 1, episode: 1});

  // UpdatePrimary hides restart buttons when comingSoon flips true.
  const soonShow = {
    id: 809, media_type: 'tv', title: 'Soon', has_progress: true, season_has_progress: [1],
    seasons: [{season_number: 1}], available: true,
  };
  s.ui.state.currentDetail = soonShow;
  s.ui.renderDetailButtons(soonShow);
  assert.ok(more.children.find(c => c.id === 'detail-restart-series-btn'));
  soonShow.available = false;
  soonShow.is_unreleased = true;
  s.ui.updatePrimary(soonShow);
  assert.equal(s.document.querySelector('#detail-restart-series-btn').hidden, true);
  assert.equal(s.document.querySelector('#detail-restart-season-btn').hidden, true);
});

test('TV manifest is separately scoped and movie playback stays inline', () => {
  const html = tv('index.html');
  assert.match(html, /name="viewport" content="width=device-width, initial-scale=1\.0, viewport-fit=cover"/);
  for (const [name, content] of Object.entries({
    'theme-color': '#0b0c10', 'apple-mobile-web-app-capable': 'yes',
    'apple-mobile-web-app-status-bar-style': 'black-translucent',
    'apple-mobile-web-app-title': 'Spectre TV', 'mobile-web-app-capable': 'yes',
  })) assert.ok(html.includes('name="' + name + '" content="' + content + '"'));
  assert.ok(html.includes('rel="manifest" href="/tv/manifest.webmanifest"'));
  assert.ok(html.includes('rel="apple-touch-icon" sizes="180x180" href="/tv/tv-icon-180.png"'));
  assert.match(html, /<video id="screen"[^>]* playsinline webkit-playsinline/);
  const manifest = JSON.parse(tv('manifest.webmanifest'));
  assert.deepEqual([manifest.id, manifest.scope, manifest.start_url, manifest.display], ['/tv/', '/tv/', '/tv/', 'standalone']);
  for (const {src, sizes} of manifest.icons) {
    assert.match(src, /^\/tv\/tv-icon-/);
    const png = readFileSync(join(__dirname, '../web', src));
    assert.equal(png.readUInt32BE(16) + 'x' + png.readUInt32BE(20), sizes);
  }
});

test('TV virtualizes shelves and desktop and touch mount every shelf with native scrolling and no transforms', async () => {
  const items = Array.from({length: 24}, (_, i) => ({title: 'Film ' + i, media_type: 'movie', id: i + 1}));
  const rows = Array.from({length: 10}, (_, id) => ({id: 'shelf-' + id, title: 'Titles', items}));
  for (const [webos, touch] of [[true, false], [false, true], [false, false]]) {
    const s = richSandbox({webos, touch, onFetch: async () => ({rows})});
    s.ui.updateDeviceMode();
    const classes = s.document.documentElement.classList;
    assert.ok(classes.contains(webos ? 'is-webos' : touch ? 'is-touch' : 'is-desktop'));
    assert.equal(s.ui.kbHidden(), !webos);
    await s.ui.loadBrowseTab('home', 0);
    const catalog = s.document.querySelector('#rows-container').children[0];
    const shelf = catalog.children[0].shelf;
    assert.equal(shelf.catalog.mounted.size, webos ? 2 : rows.length);
    if (webos) {
      assert.match(catalog.style.transform, /^translate3d/);
      assert.match(shelf.track.style.transform, /^translate3d/);
      continue;
    }
    assert.equal(catalog.style.transform, undefined);
    assert.equal(shelf.track.style.transform, undefined);
    let scroll;
    Object.assign(shelf.frame, {clientWidth: 720, scrollWidth: 4800, scrollBy(opts) { scroll = opts; }});
    shelf.section.children.at(-1).click();
    assert.ok(scroll.left > 0);
    shelf.frame.scrollLeft = 5 * shelf.stride;
    shelf.frame.emit('scroll');
    assert.equal(shelf.first, 5);
    assert.equal(shelf.track.style.transform, undefined);
    if (touch) {
      s.window.innerWidth = 390;
      s.events.resize();
      assert.equal(classes.contains('is-mobile'), true);
      assert.equal(classes.contains('is-tablet'), false);
    }
  }
});

test('shelf layout resolves the CSS edge once per render or resize and uses the same stride for arrows', async () => {
  const items = Array.from({length: 16}, (_, id) => ({id, title: 'Film ' + id}));
  const rows = ['poster', 'landscape', 'top10'].map(style => ({id: style, style, items}));
  const s = richSandbox({onFetch: async () => ({rows})});
  const stage = s.document.querySelector('#stage');
  const probe = s.document.querySelector('#shelf-metrics');
  stage.appendChild(probe);
  stage.clientWidth = 1440;
  let reads = 0;
  s.window.getComputedStyle = node => {
    assert.equal(node, probe);
    reads++;
    return {width: '50.4px', fontSize: '15px'};
  };
  await s.ui.loadBrowseTab('home', 0);
  const sections = s.document.querySelector('#rows-container').firstElementChild.children;
  assert.equal(reads, 1);
  for (const section of sections) {
    const row = section.shelf;
    assert.equal(row.edge, 50.4);
    assert.equal(row.track.style.transform, undefined);
    let delta;
    row.frame.scrollBy = opts => { delta = opts.left; };
    section.children.at(-1).click();
    assert.equal(delta, row.columns * row.stride);
    assert.ok(Math.abs(delta - (1440 - 2 * row.edge + 17.25)) < .01);
  }
  s.document.querySelectorAll = selector => selector === '.media-row' ? sections : [];
  s.window.getComputedStyle = () => { reads++; return {width: '67.2px', fontSize: '20px'}; };
  stage.clientWidth = 1920;
  s.events.resize();
  assert.equal(reads, 2);
  assert.ok(sections.every(el => el.shelf.edge === 67.2 && !el.shelf.track.style.transform));
  s.window.getComputedStyle = () => ({width: 'auto'});
  s.events.resize();
  assert.equal(sections[0].shelf.edge, 1920 * .042);
});

test('My Spectre shows the one loader once the wait is felt, retries malformed and failed replies, and offers Home when empty', async () => {
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  const replies = [pending, {ok: false}, {rows: [{id: 'my-list', items: []}]}, {rows: []}];
  const s = richSandbox({onFetch: () => replies.shift()});
  const status = s.document.querySelector('#mylist-status');
  s.document.querySelector('#app').appendChild(status);
  s.document.querySelectorAll = selector => selector === '#view-mylist .focusable' ? status.children : [];
  s.ui.state.tab = 'mylist';
  const loader = s.document.querySelector('#page-loader');
  loader.hidden = true;
  const load = s.ui.loadMyListView(0);
  assert.deepEqual([status.hidden, status.innerHTML, loader.hidden], [true, '', true], 'nothing flashes on a fast reply');
  [...s.timers.keys()].find(t => t.delay === 300).fn();
  assert.equal(loader.hidden, false);
  finish({rows: {invalid: true}});
  await load;
  assert.equal(loader.hidden, true);
  for (let attempt = 0; attempt < 2; attempt++) {
    assert.match(status.innerHTML, /Could not load/);
    assert.equal(status.firstElementChild.innerHTML, 'Try again');
    assert.equal(s.ui.state.focusedEl, status.firstElementChild);
    status.firstElementChild.click();
    assert.equal(status.hidden, true);
    await flush();
  }
  assert.match(status.innerHTML, /Your list is empty/);
  assert.equal(status.firstElementChild.innerHTML, 'Browse the catalog');
  status.firstElementChild.click();
  await flush();
  assert.equal(s.ui.state.tab, 'home');
  assert.equal(s.requests.length, 4, 'a malformed successful response must not be replayed from cache');
});

test('My Spectre refresh preserves My List, favorites, library, focused media and scroll as Continue changes', async () => {
  const items = Array.from({length: 14}, (_, i) => ({id: i + 1, media_type: 'movie', title: 'Title ' + i}));
  const episode = {...items[1], media_type: 'tv', season_number: 1, episode_number: 4};
  const row = (id, titles = items) => ({id, title: id, items: titles});
  for (const webos of [false, true]) {
    const episodes = [items[0], {...episode, episode_number: 3}, episode, ...items.slice(3)];
    const original = [row('my-list'), row('continue-watching', episodes), row('loved'), row('spectre-library')];
    const reordered = [episodes[1], episode, episodes[0], ...items.slice(3)];
    const replies = [original, [row('continue-watching', reordered)], null, [], [row('continue-watching')]];
    const s = richSandbox({webos, onFetch: () => ({rows: replies.shift()})});
    const primary = s.document.querySelector('#resume-rows');
    const library = s.document.querySelector('#mylist-rows');
    const stage = s.document.querySelector('#stage');
    s.document.querySelector('#app').contains = () => true;
    s.ui.state.tab = 'mylist';
    await s.ui.loadMyListView(0);
    assert.equal(s.document.querySelector('#mylist-status').hidden, true);
    const [saved, resume, favorites] = primary.children;
    const files = library.firstElementChild;
    assert.equal(files.dataset.rowId, 'spectre-library');
    const refresh = async () => {
      s.ui.scheduleContinueRefresh();
      const timer = [...s.timers.keys()].find(t => t.delay === 450);
      s.timers.delete(timer);
      await timer.fn();
    };
    stage.scrollTop = 217;
    if (!webos) {
      saved.shelf.frame.scrollLeft = 74;
      resume.shelf.frame.scrollLeft = 31;
    }
    s.ui.setFocus(resume.shelf.track.children[2], false);
    await refresh();
    const restored = primary.children[1].shelf.track.children[1];
    assert.equal(s.ui.state.focusedEl, restored);
    assert.equal(restored.media.episode_number, 4);
    if (!webos) assert.equal(primary.children[1].shelf.frame.scrollLeft, 31);
    await refresh();
    assert.equal(s.ui.state.focusedEl, restored, 'a malformed refresh cannot clear any shelf');
    assert.equal(primary.children[1].shelf.track.children[1], restored);
    const selected = saved.shelf.track.children[3];
    s.ui.setFocus(selected, false);
    await refresh();
    assert.deepEqual(primary.children.map(el => el.dataset.rowId), ['my-list', 'loved']);
    await refresh();
    assert.deepEqual(primary.children.map(el => el.dataset.rowId), ['my-list', 'continue-watching', 'loved']);
    assert.equal(primary.children[0], saved);
    assert.equal(primary.children[2], favorites);
    assert.equal(library.firstElementChild, files);
    assert.equal(s.ui.state.focusedEl, selected);
    assert.equal(stage.scrollTop, 217);
    if (!webos) assert.equal(saved.shelf.frame.scrollLeft, 74);
  }
});

test('refreshing Continue requests only the first Home shelf', async () => {
  const s = richSandbox({onFetch: async () => ({rows: []})});
  s.ui.scheduleContinueRefresh();
  const timer = [...s.timers.keys()].find(t => t.delay === 450);
  await timer.fn();
  assert.equal(s.requests[0].path, '/api/tv/home?tab=home&limit=1&offset=0');
});

test('Back unwinds player, episodes and detail once each, and manual closes consume history without a second Back', () => {
  const s = richSandbox({onFetch: async () => ({rows: []})});
  const pushed = [], moves = [];
  s.window.history = {
    replaceState() {}, pushState(state) { pushed.push(state.spectreDepth); }, go(delta) { moves.push(delta); },
  };
  const detail = s.document.querySelector('#detail-overlay');
  const episodes = s.document.querySelector('#episodes-overlay');
  s.document.querySelector('#detail-more-panel').hidden = true;
  s.ui.bindHistory();
  const sync = s.observers[0];
  const pop = spectreDepth => { s.events.popstate({state: {spectreDepth}}); sync(); };
  detail.classList.remove('hidden');
  sync();
  episodes.classList.remove('hidden');
  sync();
  let closed = 0;
  s.ui.player.active = true;
  s.ui.player.close = () => { closed++; s.ui.player.active = false; };
  sync();
  assert.deepEqual(pushed, [1, 2, 3]);
  pop(2);
  assert.equal(closed, 1);
  assert.equal(episodes.classList.contains('hidden'), false);
  pop(1);
  assert.equal(episodes.classList.contains('hidden'), true);
  assert.equal(detail.classList.contains('hidden'), false);
  assert.deepEqual(moves, []);
  s.ui.closeDetail();
  sync();
  assert.deepEqual(moves, [-1]);
  pop(0);
  assert.equal(detail.classList.contains('hidden'), true);
  assert.deepEqual(pushed, [1, 2, 3]);
  assert.deepEqual(moves, [-1]);
});

test('desktop find shortcuts focus native search and passive movement leaves the input alone', async () => {
  for (const ev of [{key: 'F', metaKey: true}, {key: 'f', ctrlKey: true}, {key: '/'}]) {
    const s = richSandbox({onFetch: async () => ({items: []})});
    const input = s.document.querySelector('#search-input');
    s.ui.bindKeys();
    let prevented = false;
    s.events.keydown({...ev, preventDefault() { prevented = true; }});
    await flush();
    assert.equal(prevented, true);
    assert.equal(s.ui.state.tab, 'search');
    assert.equal(s.document.activeElement, input);
    input.matches = () => true;
    const hovered = s.document.querySelector('#search-clear');
    s.events.mousemove({movementX: 1, target: {closest: () => hovered}});
    assert.equal(s.document.activeElement, input);
    s.events.keydown({key: '/', preventDefault: assert.fail});
  }
});

test('Mac app runs the web intro and calls notifyReady with only same-origin script files', () => {
  const src = tv('tv.js');
  assert.match(src, /window\.spectreMac\?\.notifyReady\?\.\(\)/);
  assert.match(src, /window\.spectreMac\?\.isApp/);
  // The animation starts from the page itself, before the large scripts, and tv.js only takes it over.
  const page = tv('index.html');
  assert.ok(page.indexOf('/tv/intro.js') < page.indexOf('id="app"') && page.indexOf('id="launch"') < page.indexOf('/tv/intro.js'));
  assert.doesNotMatch(page, /<script(?! src="\/tv\/)/);
  assert.match(tv('launch.js'), /window\.createSpectreIntro && !matchMedia\('\(prefers-reduced-motion: reduce\)'\)\.matches/);
  assert.match(src, /launchScene\.finish = finishLaunchReveal;/);
  assert.match(src, /deferScroll = false/);
});

test('Search isolates TV chips from desktop matches, including Up from posters and horizontal TV reveal', async () => {
  const html = tv('index.html');
  assert.doesNotMatch(html.split('id="view-search"')[1].split('id="view-mylist"')[0], /view-title/);
  const results = Array.from({length: 9}, (_, i) => ({title: 'Film ' + i, id: i + 1, media_type: 'movie'}));
  const suggestions = results.map(({title}) => ({text: title}));
  for (const webos of [true, false]) {
    const s = richSandbox({webos, onFetch: () => ({results, suggestions})});
    const $ = sel => s.document.querySelector(sel);
    const app = $('#app'), bar = $('#search-suggest-bar'), wrap = $('#search-autocomplete');
    const grid = $('#search-results'), queries = $('#search-suggest-queries'), titles = $('#search-suggest-titles');
    for (const el of [grid, bar, wrap]) app.appendChild(el);
    wrap.appendChild(queries);
    wrap.appendChild(titles);
    s.ui.state.tab = 'search';
    await s.ui.runSearch('film');
    assert.equal(wrap.classList.contains('hidden'), webos);
    assert.equal(bar.classList.contains('hidden'), !webos);
    assert.equal(bar.children.length, webos ? 6 : 4);
    assert.equal(s.ui.visible(bar.firstElementChild), webos);
    assert.equal(s.ui.nextTarget(grid.firstElementChild, 'up'), webos ? bar.firstElementChild : $('.nav-btn.active'));
    if (webos) {
      const hidden = queries.appendChild(s.document.createElement('button'));
      s.ui.setFocus(hidden, false);
      assert.notEqual(s.ui.state.focusedEl, hidden);
      Object.assign(bar, {offsetLeft: 0, offsetWidth: 320, scrollWidth: 920});
      Object.assign(bar.lastElementChild, {offsetLeft: 760, offsetWidth: 140});
      s.ui.setFocus(bar.lastElementChild);
      assert.ok(bar.scrollLeft >= 580, 'last TV chip must be fully revealed');
    } else {
      assert.equal(queries.childElementCount, 4);
      assert.equal(titles.childElementCount, 4);
      s.ui.setFocus(queries.firstElementChild, false);
      s.ui.setFocus(bar.firstElementChild, false);
      assert.equal(s.ui.state.focusedEl, queries.firstElementChild);
    }
  }
});

test('TV opens a long Films catalogue in batches and stops when the viewer goes to Search', async () => {
  const rows = Array.from({length: 16}, (_, id) => ({id: 'row-' + id, title: 'Row ' + id,
    items: [{id: id + 1, title: 'Test', media_type: 'movie'}]}));
  const s = richSandbox({webos: true, manualFrames: true, onFetch: () => ({rows})});
  s.ui.state.tab = 'movies';
  await s.ui.loadBrowseTab('movies', 0);
  const track = s.document.querySelector('#rows-container').firstElementChild;
  const nextBatch = async () => {
    const timer = [...s.timers.keys()].find(t => t.delay === BREATH);
    assert.ok(timer);
    s.timers.delete(timer);
    timer.fn();
    await flush();
  };
  assert.equal(track.childElementCount, 4);
  await nextBatch();
  assert.equal(track.childElementCount, 8);
  s.ui.switchTab('search');
  await nextBatch();
  assert.equal(track.childElementCount, 8);
});

test('an isolated scroll stays native, reversal cancels it and repeats keep up with the remote', () => {
  let clock = 0;
  const s = richSandbox({webos: true, manualFrames: true, now: () => clock});
  s.window.onscrollend = null;
  s.ui.reducedMotion.matches = false;
  const calls = [], ends = new Set();
  const list = {scrollTop: 0, scrollLeft: 0, offsetHeight: 900, scrollHeight: 5000, scrollTo: options => calls.push(options),
    addEventListener(type, fn) { ends.add(fn); }, removeEventListener(type, fn) { ends.delete(fn); }};
  const tick = ms => {
    clock += ms;
    const frames = [...s.timers].filter(([, kind]) => kind === 'frame');
    assert.equal(frames.length, 1);
    for (const [fn] of frames) { s.timers.delete(fn); fn(clock); }
  };
  s.ui.scrollToPoint(list, {top: 500});
  assert.equal(calls[0].behavior, 'smooth');
  assert.equal(ends.size, 1);
  s.ui.scrollToPoint(list, {top: 0});
  assert.equal(calls.at(-1).behavior, 'instant');
  assert.equal(calls.at(-1).top, 0);
  assert.equal(ends.size, 0);
  s.ui.scrollToPoint(list, {top: 220});
  for (let i = 2; i <= 12; i++) {
    s.ui.scrollToPoint(list, {top: i * 220});
    tick(80);
    assert.ok(Math.abs(list.scrollTop - i * 220) < 20);
  }
  tick(40);
  assert.equal(list.scrollTop, 12 * 220);
  assert.deepEqual(calls.map(c => c.behavior), ['smooth','instant','smooth','instant']);
  s.ui.scrollToPoint(list, {top: 2500});
  s.ui.stopScroll(list);
  assert.equal(ends.size, 0);
});

test('a late shelf page updates data only when its track has been evicted', async () => {
  const s = richSandbox({webos: true, onFetch: () => ({items: [{id: 2, media_type: 'movie', title: 'Two'}]})});
  const row = {data: {id: 'a', expandable: true, has_more: true, items: [{id: 1, media_type: 'movie', title: 'One'}]},
    track: s.document.createElement('div'), section: s.document.createElement('section'), columns: 1, first: 0, index: 0};
  row.catalog = {shelves: [row], track: s.document.createElement('div'), mounted: new Set()};
  row.track.appendChild(s.document.createElement('button'));
  const loading = s.ui.maybeExtendShelf(row, 0);
  row.track.replaceChildren();
  await loading;
  assert.equal(row.max, 1);
  assert.equal(row.track.childElementCount, 0);
  s.ui.showWindow(row.catalog, 0);
  assert.deepEqual(row.track.children.map(b => b.media.id), [1, 2]);
});

test('a long season starts around the resume point and a same-season refresh supersedes old batches', async () => {
  const episodes = Array.from({length: 300}, (_, i) => ({episode_number: i + 1, is_aired: true, available: true}));
  const s = richSandbox({webos: true, manualFrames: true, onFetch: () => ({season: {episodes}})});
  const item = s.ui.state.currentDetail = {id: 5, media_type: 'tv', season_number: 1, episode_number: 250};
  s.ui.state.selectedSeason = 1;
  const list = s.document.querySelector('#episodes-list');
  const rows = () => list.children.filter(c => c.episode);
  const render = () => s.ui.loadEpisodes(item, 1, s.ui.state.seasonSeq);
  await render();
  assert.equal(rows().length, 10);
  assert.equal(list.children[249].episode.episode_number, 250);
  await render();
  for (let step = 0; step < 70; step++) {
    const timers = [...s.timers.keys()].filter(t => t.delay === BREATH);
    if (!timers.length) break;
    for (const t of timers) { s.timers.delete(t); t.fn(); }
    await flush();
  }
  assert.deepEqual(rows().map(c => c.episode.episode_number), episodes.map(e => e.episode_number));
  episodes[249].played = true;
  await render();
  assert.equal(rows().length, 7);
  assert.equal(list.firstElementChild.episode.episode_number, 1);
});

test('fast correction and deletion send only the final field value', async () => {
  const s = tvSearchKeyboard(() => ({results: []}));
  s.ui.setFocus(s.a, false);
  s.a.click();
  s.b.click();
  s.document.querySelector('#kb-backspace').click();
  assert.equal(s.field.value, 'a');
  assert.equal(s.requests.length, 0);
  await s.fire(180);
  await s.fire(340);
  assert.equal(s.requests.length, 1);
  assert.match(s.requests[0].path, /[?&]q=a&/);
  assert.equal(s.ui.state.focusedEl, s.a);
  assert.equal(s.grid.hasAttribute('aria-busy'), false);
});

function tvSearchKeyboard(onFetch) {
  const s = richSandbox({webos: true, onFetch});
  const $ = sel => s.document.querySelector(sel);
  s.ui.state.tab = 'search';
  s.ui.initSearchUI();
  const app = $('#app'), grid = $('#search-results'), kb = $('#tv-keyboard');
  const left = app.appendChild($('.search-left'));
  left.appendChild(kb);
  app.appendChild(grid);
  left.querySelectorAll = sel => kb.querySelectorAll(sel);
  const find = grid.querySelector;
  grid.querySelector = sel => sel === '.card' ? grid.firstElementChild : find(sel);
  const [a, b, , , , f] = kb.children;
  const fire = async delay => {
    const t = [...s.timers.keys()].find(t => t.delay === delay);
    assert.ok(t, 'expected a timer for ' + delay);
    s.timers.delete(t);
    t.fn();
    await flush();
  };
  return {...s, a, b, f, grid, field: $('#search-input'), fire};
}

test('TV typing updates letters immediately and only paints the latest answer after movement stops', async () => {
  const s = tvSearchKeyboard(path => ({results: [{id: 12, title: new URLSearchParams(path.split('?')[1]).get('q')}]}));
  await s.ui.runSearch('');
  const old = s.grid.firstElementChild;
  s.ui.setFocus(s.a, false);
  s.a.click();
  assert.equal(s.field.value, 'a');
  await s.fire(180);
  assert.equal(s.grid.firstElementChild, old, 'even an instant reply waits');
  const idle = [...s.timers.keys()].find(t => t.delay === 340);
  s.ui.setFocus(s.b, false);
  assert.ok(idle && !s.timers.has(idle), 'moving the focus prolongs the pause');
  s.b.click();
  assert.equal(s.field.value, 'ab');
  await s.fire(180);
  assert.equal(s.grid.firstElementChild, old);
  await s.fire(340);
  assert.equal(s.grid.firstElementChild.media.title, 'ab');
  assert.equal(s.ui.state.focusedEl, s.b);
  assert.ok(!s.grid.hasAttribute('aria-busy'));
});

test('Right at the edge requests the latest results immediately and a new key cancels the transfer of focus', async () => {
  for (const move of [false, true]) {
    let reply;
    const s = tvSearchKeyboard(() => new Promise(resolve => { reply = resolve; }));
    s.ui.setFocus(s.f, false);
    s.f.click();
    assert.equal(s.ui.nextTarget(s.f, 'right'), null);
    assert.equal(s.requests.length, 1);
    assert.match(s.requests[0].path, /[?&]q=f&/);
    assert.equal(s.ui.state.focusedEl, s.f);
    if (move) s.ui.setFocus(s.b, false);
    reply({results: [{id: 23, title: 'Film'}]});
    await flush();
    if (move) await s.fire(340);
    assert.equal(s.grid.firstElementChild.media.id, 23);
    assert.equal(s.ui.state.focusedEl, move ? s.b : s.grid.firstElementChild);
    assert.equal(s.requests.length, 1);
  }
});

test('Right can release a ready answer and Left returns to that letter', async () => {
  const s = tvSearchKeyboard(() => ({results: [{id: 15, title: 'Five'}]}));
  s.ui.setFocus(s.f, false);
  s.f.click();
  await s.fire(180);
  assert.equal(s.grid.children.length, 0);
  s.ui.nextTarget(s.f, 'right');
  await flush();
  assert.equal(s.ui.state.focusedEl, s.grid.firstElementChild);
  assert.equal(s.ui.nextTarget(s.grid.firstElementChild, 'left'), s.f);
  assert.equal(s.requests.length, 1);
});

test('leaving search discards a response waiting for keyboard idle and a scheduled deletion', async () => {
  for (const ready of [true, false]) {
    const s = tvSearchKeyboard(() => ({results: [{id: 24, title: 'Film'}]}));
    s.ui.setFocus(s.a, false);
    s.a.click();
    if (ready) await s.fire(180);
    else s.document.querySelector('#kb-backspace').click();
    s.ui.switchTab('home');
    await flush();
    assert.equal(s.grid.childElementCount, 0);
    assert.equal(s.grid.hasAttribute('aria-busy'), false);
    assert.ok(![...s.timers.values()].some(t => t === 180 || t === 340));
  }
});

test('Search keeps its current heading and posters until the latest response lands', async () => {
  const pending = new Map();
  const s = richSandbox({onFetch: path => new Promise(resolve => {
    pending.set(new URLSearchParams(path.split('?')[1]).get('q'), resolve);
  })});
  const head = s.document.querySelector('#search-results-head');
  const grid = s.document.querySelector('#search-results');
  s.ui.state.tab = 'search';
  const trending = s.ui.runSearch('');
  pending.get('')({results: [{id: 10, title: 'Current movie'}]});
  await trending;
  const old = grid.firstElementChild;
  const slow = s.ui.runSearch('a');
  const latest = s.ui.runSearch('abc');
  assert.equal(head.textContent, 'Trending now');
  assert.equal(s.ui.state.searchBaseTitle, head.textContent);
  assert.equal(head.getAttribute('aria-busy'), 'true');
  assert.equal(grid.getAttribute('aria-busy'), 'true');
  assert.equal(grid.firstElementChild, old);
  pending.get('abc')({results: [{id: 11, title: 'ABC'}]});
  await latest;
  assert.equal(head.textContent, 'Results for “abc”');
  assert.equal(grid.firstElementChild.media.id, 11);
  assert.equal(head.hasAttribute('aria-busy'), false);
  assert.equal(grid.hasAttribute('aria-busy'), false);
  pending.get('a')({results: []});
  await slow;
  assert.equal(head.textContent, 'Results for “abc”');
  assert.equal(grid.firstElementChild.media.id, 11);
});

test('Playback leads Settings and both layouts preserve vertical card navigation', () => {
  const settings = tv('index.html').split('class="settings-grid"')[1];
  assert.match(settings, /^>\s*<div class="settings-card">\s*<h2>Playback/);
  for (const columns of [1, 2]) {
    const s = richSandbox();
    const cards = Array.from({length: 4}, (_, i) => {
      const card = s.document.createElement('div');
      card.offsetTop = Math.floor(i / columns) * 200;
      card.appendChild(Object.assign(s.document.createElement('button'), {className: 'focusable'}));
      return card;
    });
    s.document.querySelectorAll = sel => sel === '.settings-card' ? cards : [];
    assert.equal(s.ui.settingsTarget(cards[columns].lastElementChild, 'up'), cards[0].lastElementChild);
  }
});

test('v53 search autocomplete renders highlighted query suggestions, direct title matches, applies selection, and clears cleanly', async () => {
  const html = tv('index.html');
  const css = tv('tv.css');
  const src = tv('tv.js');
  for (const id of ['search-autocomplete', 'search-suggest-queries', 'search-suggest-titles', 'search-suggest-bar', 'search-genres-wrap']) {
    assert.ok(html.includes('id="' + id + '"'), 'Search autocomplete missing #' + id);
  }
  assert.match(src, /if \(e\.target\.classList\.contains\('card-img'\)\)/);
  assert.match(src, /tmdbSize\(e\.target\.src, 'w500'\)/);
  assert.match(css, /\.search-autocomplete\s*\{/);
  assert.match(css, /\.search-suggest-bar\s*\{/);
  assert.doesNotMatch(css, /backdrop-filter/);
  assert.doesNotMatch(css, /:has\(/);

  const queries = [];
  const s = richSandbox({
    async onFetch(path) {
      if (path.startsWith('/api/tv/search')) {
        const qs = new URLSearchParams(path.split('?')[1] || '');
        const q = qs.get('q') || '';
        queries.push(q);
        return {
          ok: true, query: q,
          suggestions: q ? [
            {kind: 'query', text: 'Avengers', label: 'Avengers'},
            {kind: 'query', text: 'Avengers : Infinity War', label: 'Avengers : Infinity War'},
          ] : [],
          results: q ? [
            {id: 299536, media_type: 'movie', title: 'Avengers : Infinity War', year: 2018, available: true,
             poster: 'https://image.tmdb.org/t/p/w342/iw.jpg', backdrop: 'https://image.tmdb.org/t/p/w780/iwbg.jpg'},
          ] : [],
        };
      }
      return {ok: true};
    },
  });
  s.ui.state.tab = 'search';
  const field = s.document.querySelector('#search-input');
  field.value = 'avenger';
  await s.ui.runSearch('avenger');
  await flush();

  const acWrap = s.document.querySelector('#search-autocomplete');
  const qBox = s.document.querySelector('#search-suggest-queries');
  const tBox = s.document.querySelector('#search-suggest-titles');
  const bar = s.document.querySelector('#search-suggest-bar');
  const genresWrap = s.document.querySelector('#search-genres-wrap');
  assert.equal(acWrap.classList.contains('hidden'), false);
  assert.equal(genresWrap.classList.contains('hidden'), true);
  assert.equal(qBox.children.length, 2);
  assert.match(qBox.children[0].innerHTML, /<mark class="suggest-match">Avenger<\/mark>s/);
  assert.equal(tBox.children.length, 1);
  assert.match(tBox.children[0].innerHTML, /w185\/iw\.jpg/);
  assert.match(tBox.children[0].innerHTML, /In library/);
  assert.equal(bar.children.length, 2);

  // Clicking first query suggestion updates input and searches 'Avengers'.
  qBox.children[0].click();
  await flush();
  assert.equal(field.value, 'Avengers');
  assert.equal(queries[queries.length - 1], 'Avengers');

  // Clearing autocomplete hides panels and restores genres.
  s.ui.clearSearchAutocomplete();
  assert.equal(acWrap.classList.contains('hidden'), true);
  assert.equal(bar.classList.contains('hidden'), true);
  assert.equal(genresWrap.classList.contains('hidden'), false);
});

const premiere = () => ({
  slug: 'local-test', revision: 'ab0123456789', kicker: 'Premiere', countdown_to: '2026-12-25T12:00:00Z',
  item: {media_type: 'tv', id: 99, title: 'First Light', is_unreleased: true},
  audio: {src: 'theme.12345678.mp3', gain: .25, loop_samples: 1152000, sample_rate: 48000},
  fallback_palette: {base: '#000000', ambient: '#111111', highlight: '#aabbcc'},
});
const suite = () => ({...premiere(), audio: {...premiere().audio, loop_samples: 6024000}});
const eventClock = () => {
  const now_ms = Date.parse('2026-12-20T12:00:15Z');
  return {now_ms, next_change_ms: now_ms + 7 * 86400000};
};

function spotlightHome({active = true, delay, fail, booting = false, onDetail, runtime, webos = true, asleep = false,
                        manifest = premiere(), realPlayer = false} = {}) {
  const log = [], imports = [], mounts = [];
  let time = 0;
  const response = {
    rows: [{id: 'continue-watching', title: 'Continue Watching', items: [
      {media_type: 'movie', id: 99, title: 'Film', available: true, logo: ''},
      {...premiere().item, season_number: 3, episode_number: 5, resume_ticks: 120, logo: '', available: true},
    ]}],
    ...(active && {spotlight: manifest, spotlight_clock: eventClock()}),
  };
  const s = richSandbox({webos, realPlayer, now: () => time,
    onFetch: path => {
      if (path.includes('tab=home')) return response;
      if (path.includes('/detail/')) {
        if (onDetail) return onDetail(path);
        if (path.endsWith('/tv/99')) {
          const {item, ...campaign} = manifest;
          return {item, spotlight: {...campaign, media_type: 'tv', tmdb_id: 99}, spotlight_clock: eventClock()};
        }
        return {item: response.rows[0].items[0], spotlight_clock: eventClock()};
      }
      return {rows: []};
    },
    async loadRuntime(url) {
      imports.push(url);
      if (delay) await delay;
      return {mount(options) {
        mounts.push(options);
        if (runtime) return runtime.mount(options);
        log.push('mount');
        if (fail && mounts.length === 1) throw Error('Invalid scene');
        return {
          resume(master) { log.push('resume ' + master); },
          pause(seconds) { log.push('pause ' + seconds); },
          dispose() { log.push('dispose'); },
          setMuted(value) { log.push('mute ' + value); options.onMute(value); },
        };
      }};
    },
  });
  s.document.querySelector('#app').contains = () => true;
  s.document.querySelector('#detail-overlay').contains = () => true;
  const actions = s.document.querySelector('#hero-actions');
  const query = s.document.querySelector.bind(s.document);
  s.document.querySelector = selector => selector === '#hero-actions .focusable' ? actions.firstElementChild : query(selector);
  s.document.querySelector('#player').prepend = () => log.push('screen');
  if (!webos) s.window.spectreMac = {isApp: true, displayAsleep: asleep};
  s.ui.state.config = {prefs: {intro_sound: true}, tmdb: false};
  if (!booting) s.ui.bindKeys();
  return {...s, actions, log, imports, mounts, response, advance: ms => { time += ms; },
    async fire(delayMs) {
      const t = [...s.timers.keys()].find(timer => timer.delay === delayMs);
      assert.ok(t, 'expected timer ' + delayMs);
      s.timers.delete(t);
      await t.fn();
      await flush();
    },
    async load() { await s.ui.loadBrowseTab('home', 0); await flush(); },
  };
}

test('spotlight files stay off the ordinary Home, Movies and Seriess request path', async () => {
  const html = tv('index.html');
  assert.ok(html.indexOf('id="hero-bg"') < html.indexOf('id="hero-spotlight"'));
  assert.ok(html.indexOf('id="hero-spotlight"') < html.indexOf('class="hero-scrim-left"'));
  assert.match(html, /id="rows-container"><\/div>\s*<div id="hero-spotlight-over" aria-hidden="true" inert>/);
  assert.match(html, /id="detail-backdrop"><\/div>\s*<div id="detail-spotlight" aria-hidden="true" inert><\/div>\s*<div class="detail-scrim">/);
  assert.match(html, /id="detail-scroll"[\s\S]*id="detail-spotlight-over" aria-hidden="true" inert>[\s\S]*id="episodes-overlay"/);
  assert.match(html, /class="hero-kicker detail-kicker hidden" id="detail-kicker"><\/div>\s*<div class="detail-logo-wrap"/);
  assert.doesNotMatch(html, /src="[^"]*spotlights|href="[^"]*spotlights/);
  const s = spotlightHome({active: false});
  await s.load();
  for (const tab of ['movies', 'series', 'home']) { s.ui.switchTab(tab); await flush(); }
  assert.equal(s.imports.length, 0);
  assert.ok(s.requests.every(r => !r.path.includes('spotlights')));
  assert.equal(s.actions.children.some(b => b.id === 'hero-spotlight-mute'), false);
});

test('premiere action, D-pad mute, 170 ms browsing, same-title episode and Back to top preserve shelf focus', async () => {
  const s = spotlightHome();
  await s.load();
  assert.deepEqual(s.imports, ['/tv/spotlights/runtime.js?v=63']);
  assert.deepEqual(s.log, ['mount', 'resume true']);
  assert.equal(s.ui.state.focusedEl, s.actions.firstElementChild);
  assert.match(s.actions.firstElementChild.innerHTML, /My List/);
  const mute = s.actions.lastElementChild;
  assert.equal(mute.id, 'hero-spotlight-mute');
  assert.equal(mute.getAttribute('aria-label'), 'Unmute');
  s.ui.setFocus(mute, false);
  mute.click();
  assert.equal(mute.getAttribute('aria-pressed'), 'true');
  assert.equal(s.ui.state.focusedEl, mute);
  mute.click();
  assert.equal(mute.getAttribute('aria-pressed'), 'false');
  const first = s.ui.nextTarget(mute, 'down');
  assert.equal(first.shelf.data.id, 'continue-watching');
  s.ui.setFocus(first, false);
  assert.equal(s.log.at(-1), 'pause 0.18');
  assert.equal(s.ui.state.heroItem.title, 'First Light');
  await s.fire(170);
  assert.equal(s.ui.state.heroItem.title, 'Film');
  assert.ok(!s.actions.children.includes(mute));
  const featured = first.shelf.track.children[1];
  s.ui.setFocus(featured, false);
  await s.fire(170);
  assert.equal(s.log.at(-1), 'resume true');
  assert.equal(s.ui.state.heroItem.episode_number, 5);
  assert.match(s.actions.firstElementChild.innerHTML, /Resume S03·E05/);
  const primary = s.ui.nextTarget(featured, 'up');
  assert.equal(primary, s.actions.firstElementChild);
  assert.equal(s.ui.nextTarget(primary, 'down'), first);
  assert.equal(s.actions.lastElementChild, mute);
  s.ui.switchTab('movies');
  assert.equal(s.log.at(-1), 'dispose');
  assert.equal(s.imports.length, 1);
});

test('browsing never shows the plain title before the drawn one', async () => {
  const s = richSandbox({webos: true, onFetch: async path => ({ok: true, item: {logo: 'https://image.tmdb.org/t/p/w500/' + path.split('/').pop() + '.png', overview: 'x'}})});
  const fire = async delay => { for (const [fn, ms] of [...s.timers]) if (ms === delay) { s.timers.delete(fn); fn.fn ? fn.fn() : fn(); } await flush(); };
  s.ui.state.config = {tmdb: true};
  const wrap = s.document.querySelector('#hero-logo-wrap');
  const film = (id, more) => ({id, media_type: 'movie', title: 'Film ' + id, available: true, ...more});
  const card = media => ({media, isConnected: true, parentElement: null});
  const [first, second] = [card(film(1)), card(film(2))];
  first.nextElementSibling = second;
  s.ui.state.focusedEl = first;
  s.ui.previewSelection(first);
  await fire(170);
  const plain = wrap.children[0];
  assert.equal(plain.textContent, 'Film 1');
  assert.equal(plain.style.visibility, 'hidden', 'its drawn title is on the way');
  assert.equal(wrap.lastElementChild.src, 'https://image.tmdb.org/t/p/w500/1.png?ink');
  await fire(700);
  assert.equal(plain.style.visibility, '', 'a late one gives way to the text');
  await fire(140);
  assert.equal(second.media.logo, 'https://image.tmdb.org/t/p/w500/2.png', 'the next card is ready');
  // Without any drawn title the text shows at once.
  const bare = card(film(3, {logo: ''}));
  s.ui.state.focusedEl = bare;
  s.ui.previewSelection(bare);
  await fire(170);
  assert.ok(!wrap.children[0].style.visibility);
});

test('a film page never leaves an empty line between its text and its drawn title', async () => {
  const s = richSandbox({webos: true});
  s.ui.state.config = {tmdb: true};
  const wrap = s.document.querySelector('#detail-logo-wrap');
  const film = {media_type: 'movie', id: 1, title: 'Film'};
  const drawn = {...film, logo: 'https://image.tmdb.org/t/p/w500/1.png'};
  const fire = delay => { for (const [fn, ms] of [...s.timers]) if (ms === delay) { s.timers.delete(fn); fn.fn ? fn.fn() : fn(); } };
  s.ui.renderDetailContent(film);
  assert.equal(wrap.children[0].style.visibility, 'hidden', 'the page is on its way, maybe with a drawn title');
  fire(700);
  assert.equal(wrap.children[0].style.visibility, '', 'a late one gives way to the text');
  s.ui.renderDetailContent(drawn);
  assert.ok(!wrap.children[0].style.visibility, 'the text stays while the picture loads');
  const logo = wrap.lastElementChild;
  Object.assign(logo, {tagName: 'IMG', hidden: false, alt: 'Film'});
  s.ui.renderDetailContent(drawn);
  assert.equal(wrap.lastElementChild, logo, 'one already shown is not loaded again');
  s.ui.renderDetailContent({...film, id: 2, title: 'Autre', logo: ''});
  assert.ok(!wrap.children[0].style.visibility, 'no drawn title: the text at once');
  assert.equal(wrap.children.length, 1);
});

test('a card of a search has its page and its drawn title ready before OK', async () => {
  const asked = [];
  const s = richSandbox({webos: true, onFetch: async path => { asked.push(path); return {ok: true, item: {logo: 'https://image.tmdb.org/t/p/w500/7.png'}}; }});
  const card = {media: {id: 7, media_type: 'movie', title: 'Film 7'}};
  s.ui.state.focusedEl = card;
  s.ui.warmDetail(card);
  s.ui.state.focusedEl = null;
  for (const [fn, ms] of [...s.timers]) if (ms === 150) { s.timers.delete(fn); fn.fn ? fn.fn() : fn(); }
  await flush();
  assert.deepEqual(asked, [], 'only passed over');
  s.ui.state.focusedEl = card;
  s.ui.warmDetail(card);
  for (const [fn, ms] of [...s.timers]) if (ms === 150) { s.timers.delete(fn); fn.fn ? fn.fn() : fn(); }
  await flush();
  assert.deepEqual(asked, ['/api/tv/detail/movie/7']);
  assert.ok(s.ui.logos.has('https://image.tmdb.org/t/p/w500/7.png?ink'));
});

test('a title drawn in black shows in white, and one that cannot be seen leaves the text', () => {
  const s = richSandbox({webos: true});
  const make = s.document.createElement;
  let pixels;
  s.document.createElement = tag => tag !== 'canvas' ? make(tag) : {getContext: () => ({
    drawImage() {}, getImageData: (x, y, w, h) => ({data: Array.from({length: w * h}, (_, i) => pixels(i / (w * h))).flat()}),
  })};
  const wrap = s.document.querySelector('#detail-logo-wrap');
  const clear = [0, 0, 0, 0], black = [0, 0, 0, 255], red = [170, 0, 0, 255], white = [255, 255, 255, 255];
  const shown = (id, paint) => {
    pixels = paint;
    s.ui.renderDetailContent({media_type: 'movie', id, title: 'Film', logo: `https://image.tmdb.org/t/p/w500/${id}.png`});
    const logo = wrap.lastElementChild;
    let inked = false;
    Object.assign(logo, {naturalWidth: 500, naturalHeight: 120, classList: {toggle: (name, on) => { inked = on; }},
      remove() { wrap.children.splice(wrap.children.indexOf(logo), 1); }});
    logo.onload();
    return wrap.children.map(el => el === logo ? (inked ? 'white logo' : 'logo') : 'text' + (el.style.visibility || ''));
  };
  assert.deepEqual(shown(1, at => at < .3 ? white : clear), ['logo']);
  assert.deepEqual(shown(2, at => at < .3 ? black : clear), ['white logo']);
  assert.deepEqual(shown(3, at => at < .3 ? red : clear), ['logo'], 'a dark red is seen');
  assert.deepEqual(shown(4, at => at < .2 ? black : at < .3 ? white : clear), ['logo'], 'black with a light edge is seen');
  assert.deepEqual(shown(5, () => clear), ['text'], 'an empty picture');
  assert.deepEqual(shown(6, () => black), ['text'], 'a black block has no shape to show in white');
  s.document.createElement = tag => tag !== 'canvas' ? make(tag) : {getContext() { throw new Error('tainted'); }};
  assert.deepEqual(shown(7, () => clear), ['logo'], 'not readable: as it is');
});

test('Magic Remote requires an 8 px move and 150 ms dwell, with instant D-pad and mouse presses', async () => {
  const s = spotlightHome();
  await s.load();
  const {state} = s.ui;
  const hero = state.heroItem, first = state.heroCard, second = first.shelf.track.children[1];
  const home = Object.assign(s.document.createElement('button'), {className: 'focusable', dataset: {nav: 'home'}});
  const move = (target, clientX, clientY) => s.events.mousemove({target, clientX, clientY});
  const dwelling = () => [...s.timers.values()].includes(150);
  const press = key => s.events.keydown({key, preventDefault() {}});
  move(s.actions.firstElementChild, 101, 200);
  move(first, 105, 205);
  assert.equal(dwelling(), false);
  move(first, 109, 200);
  assert.equal(dwelling(), true);
  move(home, 110, 201);
  assert.equal(dwelling(), false, 'a small movement off the candidate cancels it');
  move(first, 120, 260);
  s.events.mouseout({relatedTarget: null});
  assert.equal(dwelling(), false);
  move(first, 130, 280);
  move(s.actions.lastElementChild, 250, 225);
  await s.fire(150);
  assert.equal(state.focusedEl, s.actions.lastElementChild);
  assert.deepEqual(s.log, ['mount', 'resume true']);
  move(first, 110, 420);
  move(first, 111, 421);
  assert.equal(state.heroItem, hero);
  assert.equal(s.log.length, 2);
  await s.fire(150);
  assert.equal(state.focusedEl, first);
  assert.equal(s.log.at(-1), 'pause 0.18');
  await s.fire(170);
  assert.equal(state.heroItem, first.media);
  move(home, 651, 40);
  await s.fire(150);
  assert.equal(state.focusedEl, home);
  await s.ui.recheckSpotlight();
  assert.equal(state.heroItem, first.media, 'passive Home focus and refresh keep the shelf preview');
  assert.equal(s.log.filter(event => event === 'resume true').length, 1);
  s.events.wheel({target: first, deltaY: -40, deltaX: 0, preventDefault() {}});
  assert.equal(state.heroItem, first.media, 'scrolling up keeps the current preview');
  move(second, 415, 425);
  s.events.mousedown({target: first});
  assert.equal(state.focusedEl, first);
  assert.equal(dwelling(), false);
  move(second, 480, 430);
  press('ArrowUp');
  assert.equal(dwelling(), false);
  assert.equal(state.focusedEl, s.actions.firstElementChild);
  assert.equal(state.heroItem, hero);
  assert.equal(s.log.at(-1), 'resume true');
  press('ArrowDown');
  assert.equal(state.focusedEl, first);
  assert.equal(s.log.at(-1), 'pause 0.18');
});

async function holdLaunch(s) {
  // The Home manifest arrives while the launch overlay still owns the screen.
  const query = s.document.querySelector;
  const launch = s.document.createElement('div');
  s.document.querySelector = selector => selector === '#launch' ? launch : query(selector);
  const loading = s.ui.loadBrowseTab('home', 0);
  await flush();
  return async () => {
    query('#hero-logo-wrap img').emit('load');
    await loading;
  };
}

test('Home warms frame zero behind the intro in either load order and defers webOS audio until reveal', async () => {
  for (const workerFirst of [true, false]) {
    const r = runtimeFixture();
    const s = spotlightHome({booting: true, runtime: r, manifest: suite()});
    const finish = await holdLaunch(s);
    const [{root, overRoot, prewarm}] = s.mounts;
    assert.equal(prewarm, true);
    assert.deepEqual(s.imports, ['/tv/spotlights/runtime.js?v=63']);
    assert.equal(r.workers.length, 1, 'the worker starts without waiting for CSS');
    const [worker] = r.workers;
    assert.equal(r.streams.length, 0, 'LG webOS must never allocate <audio> while the 3D launch video owns the single media pipeline');
    const link = root.shadowRoot.children[0];
    assert.equal(link.href, '/tv/spotlights/local-test/scene.css?v=ab0123456789');
    const loaded = () => worker.onmessage({data: {type: 'ready', changes: [{id: 0, className: 'ray'}]}});
    if (workerFirst) loaded();
    link.onload();
    assert.notEqual(root.shadowRoot.lastElementChild.className, 'ray');
    overRoot.shadowRoot.children[0].onload();
    if (!workerFirst) loaded();
    assert.equal(root.shadowRoot.lastElementChild.className, 'ray');
    assert.ok(root.classList.contains('visible') && overRoot.classList.contains('visible'));
    assert.deepEqual([root.style.transition, overRoot.style.transition], ['none', 'none']);
    s.ui.reconcileSpotlight(); // The bootstrap preference can arrive during the film.
    r.listeners.get('keydown')({isTrusted: true});
    r.advance(4200);
    assert.equal(r.frames.size + r.streams.length + r.requests.length + r.contexts.length, 0);
    assert.deepEqual(worker.messages.map(m => m.type), ['start']);
    assert.ok(![...s.timers.values()].includes(300000), 'idle starts after launch');
    s.ui.finishLaunchReveal();
    assert.deepEqual([root.style.transition, overRoot.style.transition], ['', '']);
    assert.equal(r.streams.length, 1, 'audio allocates lazily once the launch intro has released the decoder');
    const [audio] = r.streams;
    assert.equal(audio.src, '/tv/spotlights/local-test/theme.12345678.mp3');
    assert.deepEqual([audio.loop, audio.preload], [true, 'auto']);
    assert.equal(audio.plays, 1);
    assert.equal(r.frames.size, 1);
    assert.equal(worker.messages.filter(m => m.type === 'resume').length, 1);
    assert.equal(s.mounts.length, 1);
    r.tick(4200);
    assert.deepEqual([worker.messages.at(-1).time, worker.messages.at(-1).delta], [0, 0]);
    await finish();
    assert.equal(r.workers.length, 1);
    assert.equal(audio.plays, 1);
    s.ui.shutdownSpotlight();
    assert.equal(r.frames.size + r.resources.size + r.listeners.size + r.timers.size, 0);
  }
});

test('reveal never waits for late worker or styles, and a withdrawn warm campaign cannot start', async () => {
  for (const withdraw of [false, true]) {
    const r = runtimeFixture();
    const s = spotlightHome({booting: true, runtime: r});
    const finish = await holdLaunch(s);
    const [opts] = s.mounts;
    const [worker] = r.workers;
    const late = opts.root.shadowRoot.children[0].onload;
    assert.equal(r.contexts.length + r.requests.length, 0);
    if (withdraw) s.ui.applySpotlight({});
    await finish();
    assert.equal(r.frames.size, 0);
    if (withdraw) {
      late();
      assert.equal(worker.onmessage, null);
      assert.equal(r.resources.size + r.requests.length + r.timers.size, 0);
    } else {
      assert.equal(r.requests.length, 1);
      assert.equal(r.ready(opts), worker);
      assert.equal(r.frames.size, 1);
    }
    s.ui.shutdownSpotlight();
  }
});

test('webOS defers the link probe and both tab prefetches through launch and 4500 ms after reveal', async () => {
  const s = spotlightHome({booting: true, realPlayer: true});
  const finish = await holdLaunch(s);
  const paths = () => s.requests.slice(1).map(r => r.path.split(/\?(?:t|probe)=/)[0]);
  s.advance(5500);
  await s.fire(5500);
  assert.deepEqual(paths(), []);
  s.advance(600);
  await finish();
  s.advance(3900);
  await s.fire(4500); // First retry was scheduled during the intro.
  assert.deepEqual(paths(), []);
  s.advance(600);
  await s.fire(600);
  assert.deepEqual(paths(), ['/tv/brand-intro.mp4']);
  await s.fire(4500);
  assert.deepEqual(paths().slice(1), ['/api/tv/home?tab=movies', '/api/tv/home?tab=series']);
});

test('ordinary webOS and desktop launches keep the default probe and tab prefetch timing', async () => {
  for (const [webos, active] of [[true, false], [false, true]]) {
    const s = spotlightHome({booting: true, webos, active});
    const finish = await holdLaunch(s);
    assert.equal(s.ui.player.hooks.linkProbeDelay(), 0);
    if (!active) assert.equal(s.imports.length, 0);
    await finish();
    assert.equal(s.ui.player.hooks.linkProbeDelay(), 0);
    await s.fire(2500);
    assert.deepEqual(s.requests.slice(1).map(r => r.path), ['/api/tv/home?tab=movies', '/api/tv/home?tab=series']);
  }
});

test('early player mount disposes warm Spotlight before releasing launch, and only final restore resumes', async () => {
  const s = spotlightHome({booting: true});
  const finish = await holdLaunch(s);
  assert.deepEqual(s.log, ['mount']);
  s.ui.player.hooks.suspend();
  await finish();
  assert.deepEqual(s.log, ['mount', 'dispose', 'screen']);
  const session = {item: premiere().item, advancing: true, origin: s.actions.firstElementChild};
  s.ui.player.hooks.restore(session, {});
  await flush();
  assert.deepEqual(s.log, ['mount', 'dispose', 'screen']);
  session.advancing = false;
  s.ui.player.hooks.restore(session, {});
  await flush();
  assert.deepEqual(s.log.slice(-2), ['mount', 'resume true']);
  Object.assign(s.document.querySelector('#trailer-video'), {play: async () => {}, pause() {}, load() {}});
  s.ui.openTrailer(premiere().item);
  assert.equal(s.log.at(-1), 'pause 0');
  s.ui.closeTrailer();
  s.ui.player.hooks.suspend();
  assert.deepEqual(s.log.slice(-2), ['dispose', 'screen']);
});

test('stale runtime imports and failed scene mounts cannot take over a tab or remove Hero actions', async () => {
  let resolve;
  const slow = spotlightHome({delay: new Promise(done => { resolve = done; })});
  await slow.load();
  slow.ui.switchTab('series');
  resolve();
  await flush();
  assert.deepEqual(slow.log, []);
  const broken = spotlightHome({fail: true});
  await broken.load();
  assert.deepEqual(broken.log, ['mount']);
  assert.match(broken.actions.firstElementChild.innerHTML, /My List/);
  assert.equal(broken.actions.lastElementChild.getAttribute('aria-disabled'), 'true');
  await broken.ui.openDetail(broken.ui.state.heroItem);
  assert.deepEqual(broken.mounts.map(m => m.surface), ['home', 'detail']);
  assert.equal(broken.log.at(-1), 'resume true');
  broken.ui.closeDetail();
  await flush();
  assert.equal(broken.actions.lastElementChild.getAttribute('aria-disabled'), 'false');
  assert.equal(broken.imports.length, 1);
});

test('server-relative countdown aligns to minutes, never unlocks playback, and schedule changes yield to browsing', async () => {
  const s = spotlightHome();
  await s.load();
  const kicker = s.document.querySelector('#hero-kicker');
  assert.equal(kicker.textContent, 'PREMIERE · 5 DAYS TO GO');
  s.advance(4 * 86400000 + 45000);
  await s.fire(45000);
  assert.equal(kicker.textContent, 'OUT TOMORROW');
  s.advance(86400000);
  await s.fire(60000);
  assert.match(s.actions.firstElementChild.innerHTML, /My List/);
  assert.notEqual(kicker.textContent, 'NOW AVAILABLE');
  s.ui.state.heroItem.available = true;
  s.ui.reconcileSpotlight();
  assert.equal(kicker.textContent, 'NOW AVAILABLE');
  s.document.hidden = true;
  s.ui.reconcileSpotlight();
  assert.equal(s.log.at(-1), 'pause 0.15');
  s.document.hidden = false;
  s.ui.reconcileSpotlight();
  assert.equal(s.log.at(-1), 'resume true');
  const first = s.ui.state.heroCard;
  s.ui.setFocus(first, false);
  await s.fire(170);
  s.ui.applySpotlight({});
  s.ui.applySpotlight({spotlight: premiere(), spotlight_clock: eventClock()});
  assert.equal(s.ui.state.heroItem, first.media);
  assert.equal(s.ui.state.focusedEl, first);
  assert.equal(s.imports.length, 1);
  s.ui.shutdownSpotlight();
});

function runtimeFixture({deny = false, reduced = false, automatic = true, duration = 24,
                         media = true, holdPlay, webAudio = true} = {}) {
  const timers = new Map(), frames = new Set(), resources = new Set(), workers = [];
  const requests = [], states = [], gainEvents = [], storage = new Map();
  const sources = [], contexts = [], observers = [], listeners = new Map(), streams = [];
  let now = 0;
  function advance(ms) {
    while (ms > 0 && timers.size) {
      const step = Math.min(ms, ...timers.values());
      now += step;
      ms -= step;
      for (const [fn, delay] of [...timers]) {
        if (delay > step) timers.set(fn, delay - step);
        else if (timers.delete(fn)) fn();
      }
    }
    now += ms;
  }
  const s = richSandbox();
  function host(el = s.document.createElement('div')) {
    el.attachShadow = () => {
      const shadow = s.document.createElement('div');
      shadow.replaceChildren = (...nodes) => {
        shadow.children.length = 0;
        for (const node of nodes) {
          if (node.parentElement && node.parentElement !== shadow) node.remove();
          shadow.appendChild(node);
        }
      };
      return el.shadowRoot = shadow;
    };
    return el;
  }
  const root = host();
  const create = s.document.createElement;
  s.document.createElement = tag => {
    if (tag !== 'audio' || !media) return Object.assign(create(tag), {transferControlToOffscreen: () => ({})});
    const audio = {
      volume: 1, currentTime: 0, paused: true, plays: 0, pauses: 0, loads: 0,
      async play() {
        this.plays++;
        if (deny) { deny = false; throw Error('autoplay'); }
        this.paused = false;
        if (holdPlay) await holdPlay;
      },
      pause() { this.pauses++; this.paused = true; },
      removeAttribute(name) { if (name === 'src') this.src = ''; },
      load() { this.loads++; if (this.paused && !this.src) resources.delete(this); },
    };
    streams.push(audio);
    resources.add(audio);
    return audio;
  };
  class AudioContext {
    constructor() { this.state = 'suspended'; this.currentTime = 0; resources.add(this); contexts.push(this); }
    async resume() {
      if (deny) { deny = false; throw Error('autoplay'); }
      this.state = 'running';
    }
    createGain() {
      return {connect() {}, disconnect() {}, gain: {cancelScheduledValues() {}, setValueAtTime() {},
        linearRampToValueAtTime(value, time) { gainEvents.push([value, time]); }}};
    }
    createBufferSource() {
      return {connect() {}, disconnect() {}, start(when, offset) {
        this.offset = offset;
        sources.push(this);
        resources.add(this);
      }, stop() { resources.delete(this); }};
    }
    async decodeAudioData() { return {duration, length: duration * 48000, numberOfChannels: 2}; }
    async close() { resources.delete(this); }
  }
  class Worker {
    constructor(url, opts) {
      resources.add(this); workers.push(this); this.messages = [];
      this.url = url;
      this.kind = opts.type;
    }
    postMessage(data, transfers) {
      if (transfers) this.transfers = transfers;
      this.messages.push(data.pointer ? {...data, pointer: {...data.pointer}} : data);
      if (data.type === 'dispose') this.onmessage({data: {type: 'disposed'}});
    }
    terminate() { resources.delete(this); }
  }
  const sandbox = {
    window: {AudioContext: webAudio ? AudioContext : undefined, Worker, devicePixelRatio: 3, innerWidth: 1920, innerHeight: 1080,
      addEventListener(name, handle) { listeners.set(name, handle); },
      removeEventListener(name, handle) { if (listeners.get(name) === handle) listeners.delete(name); }},
    document: s.document, Worker, AbortController, performance: {now: () => now},
    localStorage: {getItem: key => storage.get(key), setItem: (k, value) => storage.set(k, value)},
    async fetch(path) { requests.push(path); return {ok: true, arrayBuffer: async () => new ArrayBuffer(4)}; },
    ResizeObserver: class {
      constructor(callback) { observers.push(this); this.callback = callback; this.targets = []; }
      observe(el) { resources.add(this); this.targets.push(el); }
      disconnect() { this.targets.length = 0; resources.delete(this); }
    },
    setTimeout(fn, ms) { timers.set(fn, ms); return fn; },
    clearTimeout: fn => timers.delete(fn),
    requestAnimationFrame(fn) { frames.add(fn); return fn; },
    cancelAnimationFrame: fn => frames.delete(fn),
  };
  vm.runInNewContext(tv('spotlights/runtime.js').replace('export function mount', 'function mount'), sandbox);
  const mount = (options = {}) => {
    if (options.root) host(options.root);
    if (options.overRoot) host(options.overRoot);
    return sandbox.mount({root, heroEl: {clientWidth: 3840, clientHeight: 2160},
      manifest: premiere(), item: premiere().item, autoplay: automatic, isTV: true, isMobile: false,
      onMute: (value, failed) => states.push([value, !!failed]), ...options, reducedMotion: reduced});
  };
  const ready = ({root: base = root, overRoot} = {}, changes = [], resizable = false) => {
    base.shadowRoot.children[0].onload();
    if (overRoot) overRoot.shadowRoot.children[0].onload();
    const worker = workers.at(-1);
    worker.onmessage({data: {type: 'ready', changes, resizable}});
    return worker;
  };
  function tick(time, changes = []) {
    const frame = [...frames][0];
    frames.delete(frame);
    const worker = workers.at(-1);
    const before = worker.messages.length;
    frame(time);
    if (worker.messages.length > before && worker.messages.at(-1).type === 'frame') {
      worker.onmessage({data: {type: 'paint', changes}});
    }
  }
  return {mount, ready, host, tick, timers, frames, resources, requests, states, gainEvents, storage, root, workers,
    sources, contexts, observers, listeners, streams, advance};
}

test('35 seconds stays sample-accurate, one more sample streams, and missing media APIs stay silent', async () => {
  for (const [extra, media] of [[0, true], [1, true], [1, false]]) {
    const r = runtimeFixture({media, reduced: true, duration: 35.07});
    const manifest = premiere();
    manifest.audio.loop_samples = 35 * manifest.audio.sample_rate + extra;
    const scene = r.mount({manifest});
    scene.resume(true);
    await flush();
    if (extra === 0) {
      assert.equal(r.sources[0].loopEnd, 35);
      assert.equal(r.streams.length, 0);
    } else {
      assert.equal(r.requests.length + r.contexts.length + r.sources.length, 0);
      assert.equal(r.streams.length, Number(media));
      assert.equal(r.states.at(-1)[0], !media);
    }
    scene.dispose();
    assert.equal(r.resources.size + r.timers.size + r.listeners.size, 0);
  }
});

test('a streaming suite keeps one cursor across Home, Detail, mute, rapid return and final cleanup', async () => {
  const r = runtimeFixture({webAudio: false, reduced: true});
  const s = spotlightHome({runtime: r, manifest: suite()});
  await s.load();
  const [audio] = r.streams;
  assert.deepEqual([audio.plays, audio.pauses, audio.volume], [1, 0, 0]);
  r.advance(450);
  assert.equal(audio.volume, .125);
  audio.currentTime = 17.625;
  await s.ui.openDetail(s.ui.state.heroItem);
  r.advance(450);
  assert.equal(audio.volume, .25);
  const mute = s.document.querySelector('#detail-spotlight-mute');
  assert.equal(mute.getAttribute('aria-pressed'), 'true');
  mute.click();
  assert.equal(r.storage.get('spectre_spotlight_muted'), '1');
  assert.equal(s.actions.lastElementChild.getAttribute('aria-pressed'), 'false');
  r.advance(90);
  assert.equal(audio.volume, .125);
  mute.click();
  r.advance(180);
  assert.equal(audio.volume, .25);
  s.ui.closeDetail();
  await flush();
  assert.equal(r.streams.length, 1);
  assert.deepEqual([audio.plays, audio.pauses, audio.currentTime], [1, 0, 17.625]);
  const heroMute = s.actions.lastElementChild;
  heroMute.click();
  r.advance(180);
  assert.ok(audio.paused && audio.volume === 0);
  r.listeners.get('click')({isTrusted: true});
  assert.equal(audio.plays, 1);
  heroMute.click();
  await flush();
  assert.equal(r.storage.get('spectre_spotlight_muted'), '0');
  assert.deepEqual([audio.plays, audio.currentTime], [2, 17.625]);
  r.advance(900);
  s.ui.state.config.prefs.intro_sound = false;
  s.ui.reconcileSpotlight();
  heroMute.click();
  assert.equal(heroMute.getAttribute('aria-disabled'), 'true');
  r.advance(180);
  assert.ok(audio.paused);
  s.ui.state.config.prefs.intro_sound = true;
  s.ui.reconcileSpotlight();
  await flush();
  assert.equal(audio.plays, 3);
  s.ui.switchTab('series');
  assert.deepEqual([audio.paused, audio.src, audio.loads], [true, '', 1]);
  assert.equal(r.resources.size + r.timers.size + r.listeners.size + r.requests.length + r.contexts.length, 0);
});

test('only trusted gestures retry long suites, and a stale play promise cannot undo mute or teardown', async () => {
  for (const automatic of [true, false]) {
    let release;
    const holdPlay = new Promise(resolve => { release = resolve; });
    const r = runtimeFixture({automatic, deny: automatic, holdPlay, reduced: true});
    const scene = r.mount({manifest: suite()});
    const [audio] = r.streams;
    const key = r.listeners.get('keydown');
    scene.resume(true);
    await flush();
    assert.equal(r.states.at(-1)[0], true);
    key({isTrusted: false});
    key({isTrusted: true, target: {closest: () => true}});
    scene.pause(0);
    key({isTrusted: true});
    scene.resume(false);
    key({isTrusted: true});
    assert.equal(audio.plays, Number(automatic));
    scene.resume(true);
    key({isTrusted: true});
    assert.equal(audio.plays, Number(automatic) + 1);
    scene.setMuted(true);
    if (!automatic) scene.dispose();
    release();
    await flush();
    assert.ok(audio.paused && audio.volume === 0);
    assert.equal(r.states.at(-1)[0], true);
    scene.dispose();
    const next = r.mount({manifest: suite()});
    next.resume(true);
    r.listeners.get('click')({isTrusted: true});
    assert.equal(r.streams[1].plays, 0, 'device mute persists across mounts');
    next.dispose();
    assert.equal(r.resources.size + r.timers.size + r.listeners.size, 0);
  }
});

test('streaming pauses on sleep, visibility, page cache, LG blur and five idle minutes without losing position', async () => {
  const r = runtimeFixture({reduced: true});
  const s = spotlightHome({manifest: suite(), runtime: r});
  await s.load();
  const [audio] = r.streams;
  audio.currentTime = 33.25;
  const sleep = asleep => s.events['spectremac:sleep']({detail: {asleep}});
  const hidden = value => { s.document.hidden = value; s.events.visibilitychange(); };
  for (const [pause, resume] of [
    [() => sleep(true), () => sleep(false)],
    [() => hidden(true), () => hidden(false)],
    [() => s.events.pagehide({persisted: true}), () => s.events.pageshow()],
    [() => s.events.blur(), () => s.events.focus()],
    [async () => { s.advance(300000); await s.fire(300000); }, () => s.events.pointermove({})],
  ]) {
    const plays = audio.plays;
    r.advance(900);
    assert.equal(audio.volume, .25);
    await pause();
    r.advance(60);
    assert.ok(audio.volume > 0 && audio.volume < .25);
    r.advance(90);
    assert.ok(audio.paused && audio.volume === 0);
    resume();
    await flush();
    assert.deepEqual([audio.paused, audio.currentTime, audio.plays], [false, 33.25, plays + 1]);
  }
  assert.equal(r.streams.length, 1);
  assert.equal(r.requests.length + r.contexts.length, 0);
  s.ui.shutdownSpotlight();
  assert.equal(r.resources.size + r.timers.size + r.listeners.size, 0);
});

test('ambient sound honors master, gesture-only browsers, device mute, denied autoplay and gain ramps', async () => {
  for (const automatic of [true, false]) {
    const s = runtimeFixture({deny: automatic, reduced: true, automatic});
    const controller = s.mount();
    controller.resume(false);
    controller.setMuted(false);
    await flush();
    assert.equal(s.requests.length, 0);
    controller.resume(true);
    await flush();
    assert.equal(s.requests.length, 0);
    assert.equal(s.states.at(-1)[0], true);
    controller.setMuted(false);
    await flush();
    assert.equal(s.requests.length, 1);
    assert.deepEqual(s.gainEvents.at(-1), [.25, .9]);
    controller.pause(.07);
    assert.deepEqual(s.gainEvents.at(-1), [0, .07]);
    controller.resume(true);
    controller.setMuted(true);
    assert.equal(s.storage.get('spectre_spotlight_muted'), '1');
    controller.setMuted(false);
    controller.pause(0);
    assert.equal(s.resources.size, 1, 'context remains, all sources stopped');
    assert.equal(s.requests.length, 1, 'one decode per theme');
    assert.equal(s.workers.length, 0, 'reduced motion has no worker');
    controller.dispose();
    assert.equal(s.resources.size + s.timers.size, 0);
  }
});

test('a padded loop wraps on the authored endpoint and a quick resume cancels the fade', async () => {
  for (const duration of [24.07, 23.98]) {
    const s = runtimeFixture({duration, reduced: true});
    const scene = s.mount();
    scene.resume(true);
    await flush();
    const end = Math.min(duration, 24);
    const source = s.sources[0];
    assert.deepEqual([source.loop, source.loopStart, source.loopEnd], [true, 0, end]);
    s.contexts[0].currentTime = end * 3 + .02;
    scene.pause(0);
    scene.resume(true);
    assert.ok(Math.abs(s.sources.at(-1).offset - .02) < .00001);
    s.contexts[0].currentTime += end - .021;
    scene.pause(0);
    scene.resume(true);
    assert.ok(s.sources.at(-1).offset >= 0 && s.sources.at(-1).offset < end - .01);
    scene.pause(.18);
    assert.ok([...s.timers.values()].includes(180));
    scene.resume(true);
    assert.equal(s.timers.size, 0);
    assert.ok(s.resources.has(s.sources.at(-1)));
    assert.equal(s.gainEvents.at(-1)[0], .25);
    scene.dispose();
  }
});

test('only a trusted gesture on an active, unmuted Spotlight retries denied autoplay', async () => {
  for (const type of ['keydown', 'pointerdown', 'click']) {
    const s = runtimeFixture({deny: true, reduced: true});
    const scene = s.mount();
    scene.resume(true);
    await flush();
    const gesture = s.listeners.get(type);
    gesture({isTrusted: false});
    scene.pause(0);
    gesture({isTrusted: true});
    scene.resume(false);
    gesture({isTrusted: true});
    await flush();
    assert.equal(s.sources.length, 0);
    scene.resume(true);
    gesture({isTrusted: true});
    await flush();
    assert.equal(s.sources.length, 1);
    assert.deepEqual(s.states.at(-1), [false, false]);
    scene.setMuted(true);
    gesture({isTrusted: true});
    await flush();
    assert.equal(s.sources.length, 1);
    assert.equal(s.storage.get('spectre_spotlight_muted'), '1');
    scene.dispose();
    assert.equal(s.listeners.size + s.resources.size, 0);
  }
});

test('worker errors and watchdog timeouts leave static ambience and a controllable loop', async () => {
  for (const failure of ['error', 'timeout', 'bad-response']) {
    const s = runtimeFixture();
    const scene = s.mount();
    scene.resume(true);
    const worker = s.ready();
    await flush();
    if (failure === 'error') worker.onerror();
    if (failure === 'timeout') {
      const frame = [...s.frames][0];
      s.frames.delete(frame);
      frame(100);
      [...s.timers.keys()][0]();
    }
    if (failure === 'bad-response') worker.onmessage({data: {type: 'failed'}});
    assert.deepEqual(s.states.at(-1), [false, false]);
    assert.equal(s.timers.size + s.frames.size, 0);
    assert.ok(!s.resources.has(worker) && s.resources.has(s.sources[0]));
    assert.match(s.root.style.background, /radial-gradient/);
    scene.setMuted(true);
    assert.deepEqual(s.states.at(-1), [true, false]);
    scene.setMuted(false);
    assert.deepEqual(s.states.at(-1), [false, false]);
    scene.pause(0);
    scene.resume(true);
    assert.ok(s.resources.has(s.sources.at(-1)));
    scene.dispose();
    assert.equal(s.resources.size + s.listeners.size + s.timers.size, 0);
  }
});

test('LG yields frames for 280 ms from the last D-pad or pointer input without a time jump or audio pause', async () => {
  for (const webos of [true, false]) {
    const r = runtimeFixture();
    const s = spotlightHome({webos, runtime: r});
    await s.load();
    const worker = r.ready(s.mounts[0]);
    const frames = () => worker.messages.filter(m => m.type === 'frame');
    r.tick(100);
    r.tick(150);
    const elapsed = frames().at(-1).time;
    s.advance(160);
    s.events.keydown({key: 'Shift', preventDefault() {}});
    r.tick(300);
    assert.equal(frames().length, webos ? 2 : 3);
    s.advance(250);
    s.events.pointermove({clientX: 400, clientY: 150});
    r.tick(450);
    r.tick(689);
    assert.equal(frames().length, webos ? 2 : 5);
    assert.ok(r.resources.has(r.sources[0]));
    assert.ok(!worker.messages.some(m => m.type === 'pause'));
    if (webos) {
      r.tick(690);
      assert.equal(frames().length, 3);
      assert.equal(frames().at(-1).time, elapsed);
      r.tick(732);
      assert.equal(frames().at(-1).delta, 42);
    }
    s.ui.shutdownSpotlight();
    assert.equal(r.frames.size + r.resources.size + r.timers.size + r.listeners.size, 0);
  }
});

test('static LG CSS skips empty paint batches across sampling windows and still applies real layer changes', () => {
  const r = runtimeFixture();
  const scene = r.mount();
  let scans = 0, iterations = 0;
  r.root.shadowRoot.getAnimations = () => { scans++; return []; };
  scene.resume(false);
  const worker = r.ready({}, [{id: 0, className: 'ray'}]);
  const empty = [];
  empty[Symbol.iterator] = function* () { iterations++; };
  for (let i = 0; i < 360; i++) r.tick(100 + i * 1000 / 60, empty);
  assert.equal(worker.messages.filter(m => m.type === 'frame').length, 144);
  assert.deepEqual([scans, iterations], [1, 0]);
  r.tick(6150, [{id: 0, opacity: .55}]);
  assert.equal(r.root.shadowRoot.lastElementChild.style.opacity, '0.55');
  scene.dispose();
});

test('TV ignores one slow window, steps down after consecutive misses and keeps the same loop at visual fallback', async () => {
  const r = runtimeFixture();
  const s = spotlightHome({runtime: r});
  await s.load();
  const worker = r.ready(s.mounts[0]);
  const mute = s.actions.lastElementChild;
  const source = r.sources[0];
  let now = 100;
  r.tick(now);
  function sample(step) {
    const until = now + 3000;
    while (now < until && r.frames.size) r.tick(now += step);
  }
  sample(125);
  sample(20);
  sample(125);
  assert.ok(!worker.messages.some(m => m.type === 'resize'));
  for (let i = 0; i < 7; i++) sample(125);
  assert.equal(worker.messages[0].size.maxFps, 24);
  assert.deepEqual(worker.messages.filter(m => m.type === 'resize').map(m => m.size.maxFps), [20, 15]);
  assert.equal(r.frames.size + r.timers.size, 0);
  assert.ok(r.resources.has(source) && !r.resources.has(worker));
  assert.equal(mute.getAttribute('aria-disabled'), 'false');
  assert.equal(mute.getAttribute('aria-pressed'), 'true');
  await s.ui.openDetail(s.ui.state.heroItem);
  r.ready(s.mounts.at(-1));
  s.ui.closeDetail();
  await flush();
  r.ready(s.mounts.at(-1));
  assert.equal(r.sources.length, 1);
  assert.ok(r.resources.has(source));
  assert.equal(r.frames.size, 1);
  s.ui.shutdownSpotlight();
  assert.equal(r.resources.size + r.timers.size + r.listeners.size + r.frames.size, 0);
});

test('display sleep, visibility, page cache and TV focus suspend both stages and resume only when fully awake', async () => {
  for (const webos of [false, true]) {
    const r = runtimeFixture();
    const s = spotlightHome({runtime: r, webos, asleep: true});
    const sleep = asleep => s.events['spectremac:sleep']({detail: {asleep}});
    await s.load();
    if (!webos) {
      assert.equal(s.mounts.length, 0, 'native display was asleep at launch');
      sleep(false);
      await flush();
    }
    const worker = r.ready(s.mounts[0]);
    const paused = () => {
      assert.equal(worker.messages.at(-1).type, 'pause');
      assert.equal(r.frames.size, 0);
      assert.deepEqual(r.gainEvents.at(-1), [0, .15]);
      const fade = [...r.timers.keys()].find(fn => r.timers.get(fn) === 150);
      assert.ok(fade);
      fade();
      assert.ok(!r.resources.has(r.sources.at(-1)));
    };
    const playing = () => {
      assert.ok(r.resources.has(r.sources.at(-1)));
      assert.equal(r.frames.size, 1);
      assert.equal(r.requests.length, 1);
    };
    playing();
    sleep(true);
    paused();
    s.document.hidden = true;
    s.events.visibilitychange();
    sleep(false);
    assert.equal(r.frames.size, 0, 'hidden document prevents a premature wake');
    s.document.hidden = false;
    s.events.visibilitychange();
    playing();
    await flush();
    s.document.webkitHidden = true;
    s.events.webkitvisibilitychange();
    paused();
    s.document.webkitHidden = false;
    s.events.webkitvisibilitychange();
    playing();
    await flush();
    s.events.blur();
    if (webos) {
      paused();
      s.events.focus();
    }
    playing();
    await flush();
    s.events.pagehide({persisted: true});
    paused();
    s.events.pageshow();
    playing();
    await flush();
    s.events.pagehide({persisted: false});
    paused();
    await s.fire(150);
    assert.equal(r.resources.size + r.listeners.size + r.frames.size, 0);
  }
});

test('Home and Detail pause at five idle minutes, ignore background refresh and wake on the next input', async () => {
  for (const type of ['keydown', 'pointermove', 'click', 'wheel']) {
    const s = spotlightHome();
    await s.load();
    if (type === 'click' || type === 'wheel') await s.ui.openDetail(s.ui.state.heroItem);
    const input = () => s.events[type]({key: 'Shift', target: s.actions, preventDefault() {}});
    s.advance(120000);
    input();
    s.advance(180000);
    await s.fire(300000);
    assert.equal(s.log.at(-1), 'resume true');
    s.ui.reconcileSpotlight();
    s.advance(120000);
    await s.fire(120000);
    assert.equal(s.log.at(-1), 'pause 0.15');
    s.ui.reconcileSpotlight();
    assert.equal(s.log.at(-1), 'pause 0.15');
    input();
    assert.equal(s.log.at(-1), 'resume true');
    s.ui.shutdownSpotlight();
    assert.ok(![...s.timers.values()].includes(300000));
  }
});

test('50 full spotlight cycles release timers, frames, observers, worker handlers and audio nodes', async () => {
  const s = runtimeFixture();
  for (let i = 0; i < 50; i++) {
    const scene = s.mount();
    scene.resume(true);
    const worker = s.ready();
    await flush();
    const {width, height, dpr, maxFps} = worker.messages[0].size;
    assert.deepEqual([width, height, dpr, maxFps], [1024, 576, 1, 24]);
    assert.equal(worker.messages[0].overCanvas, null);
    assert.equal(worker.messages[0].overSize, null);
    assert.equal(worker.messages[0].surface, 'home');
    assert.equal(worker.transfers.length, 1);
    scene.pause();
    scene.resume(true);
    scene.dispose();
    scene.dispose();
    assert.equal(s.root.shadowRoot.children.length, 0);
    assert.equal(s.frames.size + s.timers.size + s.resources.size, 0);
    assert.equal(worker.onmessage, null);
    assert.equal(worker.onerror, null);
    assert.equal(worker.onmessageerror, null);
    assert.equal(worker.messages.at(-1).type, 'dispose');
  }
});

test('clock boundaries refresh only the Home preview and expire it without remounting the shelf', async () => {
  const s = spotlightHome({active: false});
  const start = eventClock().now_ms;
  s.response.spotlight_clock = {now_ms: start, next_change_ms: start + 800};
  await s.load();
  assert.equal(s.imports.length, 0);
  const first = s.ui.state.heroCard;
  const home = Object.assign(s.document.createElement('button'), {dataset: {nav: 'home'}});
  s.ui.setFocus(home, false);
  s.response.spotlight = premiere();
  s.response.spotlight_clock = {now_ms: start + 800, next_change_ms: start + 2500};
  s.advance(800);
  await s.fire(800);
  assert.deepEqual(s.log.slice(-2), ['mount', 'resume true']);
  assert.equal(s.ui.state.heroItem.id, 99);
  assert.equal(s.ui.state.heroItem.media_type, 'tv');
  s.ui.setFocus(s.actions.firstElementChild, false);
  delete s.response.spotlight;
  delete s.response.spotlight_clock;
  s.advance(1700);
  await s.fire(1700);
  assert.equal(s.log.at(-1), 'dispose');
  assert.equal(s.ui.state.heroCard, first);
  assert.equal(s.ui.state.heroItem, first.media);
  assert.equal(s.ui.state.focusedEl, s.actions.firstElementChild);
  assert.ok(s.requests.every(r => r.path === '/api/tv/home?tab=home&limit=4&offset=0'));
});

test('late styles cannot create a worker after a pause, disposal or superseding navigation', () => {
  const s = runtimeFixture({automatic: false});
  const scene = s.mount();
  scene.resume(true);
  const link = s.root.shadowRoot.children[0];
  const loaded = link.onload;
  scene.pause();
  loaded();
  assert.equal(s.workers.length, 0);
  scene.resume(true);
  assert.equal(s.workers.length, 1);
  scene.dispose();
  assert.equal(link.onload, null);
  loaded();
  assert.equal(s.workers.length, 1);
  assert.equal(s.resources.size + s.frames.size + s.timers.size, 0);
});

test('isolated worker validates controllers, forwards capped frames, aborts on disposal and reports lost contexts', async () => {
  const source = tv('spotlights/worker.js').replace('export {};', '')
    .replace("import(base + 'scene.js?v=' + revision)", "load(base + 'scene.js?v=' + revision)");
  for (const broken of [false, true]) {
    const events = [], listeners = {}, replies = [];
    const self = {postMessage(data) { replies.push(data); }, close() { events.push('closed'); }};
    const canvas = {addEventListener(type, fn) { listeners[type] = fn; }};
    const load = async url => {
      assert.equal(url, '/tv/spotlights/local-test/scene.js?v=ab0123456789');
      return {
        mount(ctx) {
          if (broken) return {resume() {}, pause() {}};
          ctx.signal.addEventListener('abort', () => events.push('aborted'));
          const layer = ctx.root.layer('test');
          ctx.onFrame(ms => layer.update({opacity: ms / 100}));
          return {pause() { events.push('pause'); }, resume() { events.push('resume'); },
            dispose() { events.push('dispose'); }};
        },
        dispose() { events.push('cleanup'); },
      };
    };
    vm.runInNewContext(source, {self, load, AbortController});
    await self.onmessage({data: {type: 'start', base: '/tv/spotlights/local-test/', revision: premiere().revision,
      maxLayers: 4, canvas, size: {width: 960, height: 405}, manifest: premiere(), item: premiere().item, isTV: true}});
    if (broken) {
      assert.equal(replies[0].type, 'failed');
      continue;
    }
    assert.equal(replies[0].type, 'ready');
    await self.onmessage({data: {type: 'resume'}});
    await self.onmessage({data: {type: 'frame', time: 40, delta: 40}});
    assert.equal(replies.at(-1).changes[0].opacity, .4);
    listeners.webglcontextlost();
    assert.equal(replies.at(-1).type, 'failed');
    await self.onmessage({data: {type: 'dispose'}});
    assert.deepEqual(events, ['pause', 'resume', 'aborted', 'dispose', 'cleanup', 'closed']);
  }
});

test('a jittery 60 Hz clock keeps its cadence, while a 120 Hz panel stays capped', () => {
  for (const hz of [60, 120]) {
    const r = runtimeFixture();
    const scene = r.mount({isTV: false});
    scene.resume(false);
    const worker = r.ready();
    for (let i = 0; i < hz * 3; i++) r.tick(100 + i * 1000 / hz + (i % 2 ? 1.6 : 0));
    assert.equal(worker.messages.filter(m => m.type === 'frame').length, 180);
    assert.ok(!worker.messages.some(m => m.type === 'resize' && m.size.maxFps < 60));
    scene.dispose();
  }
});

test('both Spotlight stages share one worker, one layer budget and one capped frame clock', () => {
  for (const [isTV, isMobile, width, height, fps, limit] of [
    [true, false, 1024, 640, 24, 4], [false, true, 720, 480, 30, 3], [false, false, 1600, 1080, 60, 6],
  ]) {
    const r = runtimeFixture();
    const overRoot = r.host();
    const heroEl = {clientWidth: 3840, clientHeight: 2160};
    const overEl = {clientWidth: width * 2, clientHeight: height * 2};
    const options = {surface: 'detail', heroEl, overEl, overRoot, isTV, isMobile};
    const scene = r.mount(options);
    scene.resume(false);
    const worker = r.ready(options, [{id: 0, className: 'ray'}, {id: 1, className: 'rim', over: true},
      {id: 2, className: 'child', parent: 1}]);
    assert.equal(r.workers.length, 1);
    assert.equal(worker.url, '/tv/spotlights/worker.js?v=60');
    assert.equal(worker.kind, 'module');
    const init = worker.messages[0];
    assert.equal(init.surface, 'detail');
    assert.equal(init.maxLayers, limit);
    assert.equal(worker.transfers.length, isTV ? 1 : 2);
    if (isTV) assert.equal(init.canvas, null);
    else assert.equal(worker.transfers[0], init.canvas);
    assert.equal(worker.transfers.at(-1), init.overCanvas);
    assert.notEqual(init.canvas, init.overCanvas);
    assert.deepEqual([init.overSize.width, init.overSize.height, init.overSize.maxFps], [width, height, fps]);
    assert.equal(overRoot.shadowRoot.children[0].href, r.root.shadowRoot.children[0].href);
    assert.match(overRoot.shadowRoot.children[1].textContent, /pointer-events:none!important/);
    assert.equal(r.root.shadowRoot.lastElementChild.className, 'ray');
    assert.equal(overRoot.shadowRoot.lastElementChild.className, 'rim');
    assert.equal(overRoot.shadowRoot.lastElementChild.firstElementChild.className, 'child');
    assert.deepEqual(r.observers[0].targets, [heroEl, overEl]);
    overEl.clientWidth = overEl.clientHeight = 200;
    r.observers[0].callback();
    const resized = worker.messages.at(-1);
    assert.equal(resized.type, 'resize');
    assert.equal(resized.overSize.width, 200 * init.size.dpr);
    assert.equal(resized.size.width, init.size.width);
    const desktop = !isTV && !isMobile;
    const moved = r.listeners.get('pointermove');
    assert.equal(!!moved, desktop);
    const count = worker.messages.length;
    moved?.({clientX: 2500, clientY: 270});
    assert.equal(worker.messages.length, count);
    r.tick(100);
    assert.deepEqual(worker.messages.at(-1).pointer, desktop ? {x: 1, y: -.5} : {x: 0, y: 0});
    if (desktop) {
      moved({clientX: 0, clientY: 1080});
      r.tick(117);
      assert.deepEqual(worker.messages.at(-1).pointer, {x: 1, y: -.5});
      r.tick(134);
      assert.deepEqual(worker.messages.at(-1).pointer, {x: -1, y: 1});
      assert.equal(worker.messages.length, count + 3);
    }
    scene.dispose();
    assert.equal(overRoot.shadowRoot.children.length + r.root.shadowRoot.children.length, 0);
    assert.equal(r.listeners.size + r.resources.size + r.timers.size + r.frames.size, 0);
  }
});

test('Detail worker exposes live foreground dimensions, pointer and bounded nested layers', async () => {
  const source = tv('spotlights/worker.js').replace('export {};', '')
    .replace("import(base + 'scene.js?v=' + revision)", "load(base + 'scene.js?v=' + revision)");
  const replies = [], listeners = {};
  const self = {postMessage(data) { replies.push(data); }, close() {}};
  const overCanvas = {addEventListener(event, fn) { listeners[event] = fn; }};
  let ctx, observed, pointer;
  const load = async () => ({
    mount(context) {
      ctx = context;
      const parent = ctx.root.layer('plume', {over: true});
      ctx.root.layer('edge', parent);
      ctx.onResize((size, over) => { observed = [size.width, over.height, ctx.overCanvas.height]; });
      ctx.onFrame(() => { pointer = {...ctx.pointer}; });
      return {pause() {}, resume() {}, dispose() {}};
    },
    dispose() {},
  });
  vm.runInNewContext(source, {self, load, AbortController});
  await self.onmessage({data: {type: 'start', base: '/local/', revision: premiere().revision, surface: 'detail',
    maxLayers: 2, canvas: {addEventListener() {}}, overCanvas, overSize: {width: 1600, height: 1080},
    size: {width: 1600, height: 900}, manifest: premiere(), item: premiere().item, isTV: false, isMobile: false}});
  assert.equal(ctx.surface, 'detail');
  assert.equal(replies[0].resizable, true);
  assert.equal(ctx.overCanvas, overCanvas);
  assert.deepEqual({...ctx.pointer}, {x: 0, y: 0});
  assert.equal(replies[0].changes[0].over, true);
  assert.equal(replies[0].changes[1].parent, 0);
  assert.throws(() => ctx.root.layer('extra'), /Layer limit/);
  const item = {...premiere().item, season_number: 2};
  await self.onmessage({data: {type: 'resize', surface: 'home', item, manifest: {...premiere(), item},
    size: {width: 720, height: 405}, overSize: {width: 720, height: 480}}});
  assert.equal(ctx.surface, 'home');
  assert.equal(ctx.item, item);
  assert.equal(ctx.manifest.item, item);
  assert.deepEqual(observed, [720, 480, 480]);
  assert.equal(ctx.overSize.width, 720);
  await self.onmessage({data: {type: 'resume'}});
  await self.onmessage({data: {type: 'frame', time: 16, delta: 16, pointer: {x: .5, y: -.75}}});
  assert.deepEqual(pointer, {x: .5, y: -.75});
  listeners.contextlost();
  assert.equal(replies.at(-1).type, 'failed');
});

test('a live LG scene moves its canvas, layers and worker to Detail and back with no kit or soundtrack restart', async () => {
  const r = runtimeFixture();
  const s = spotlightHome({runtime: r, manifest: suite()});
  const query = s.document.querySelector;
  const detail = r.host(query('#detail-spotlight'));
  const over = r.host(query('#detail-spotlight-over'));
  await s.load();
  const [home] = s.mounts;
  home.root.shadowRoot.children[0].sheet = {cssRules: [{cssText: '.ray { opacity: .4; }'}]};
  const worker = r.ready(home, [{id: 0, className: 'ray'}], true);
  const [observer] = r.observers;
  const canvas = home.overRoot.shadowRoot.lastElementChild, ray = home.root.shadowRoot.lastElementChild;
  const [audio] = r.streams;
  r.tick(100);
  await s.ui.openDetail(s.ui.state.heroItem);
  assert.equal(detail.shadowRoot.lastElementChild, ray);
  for (const host of [detail, over]) {
    assert.ok(!host.shadowRoot.children.some(node => node.tagName === 'LINK'));
    assert.match(host.shadowRoot.firstElementChild.textContent, /\.ray .*opacity: \.4;.*\n.*pointer-events:none!important/);
  }
  assert.equal(over.shadowRoot.lastElementChild, canvas);
  assert.deepEqual(observer.targets, [query('#detail-overlay'), over]);
  assert.equal(home.root.shadowRoot.children.length + home.overRoot.shadowRoot.children.length, 0);
  assert.ok(detail.classList.contains('visible') && !home.root.classList.contains('visible'));
  observer.callback();
  s.ui.closeDetail();
  await flush();
  observer.callback();
  assert.equal(home.root.shadowRoot.lastElementChild, ray);
  assert.equal(home.overRoot.shadowRoot.lastElementChild, canvas);
  assert.deepEqual(observer.targets, [home.heroEl, home.overRoot]);
  assert.equal(detail.shadowRoot.children.length + over.shadowRoot.children.length, 0);
  assert.deepEqual(worker.messages.filter(m => m.type === 'resize').map(m => m.surface), ['detail', 'home']);
  assert.equal(worker.messages.filter(m => m.type === 'start').length, 1);
  assert.deepEqual([s.mounts.length, r.workers.length, r.frames.size, r.streams.length, audio.plays, audio.pauses],
    [1, 1, 1, 1, 1, 0]);
  s.actions.lastElementChild.click();
  assert.equal(s.actions.lastElementChild.getAttribute('aria-pressed'), 'false');
  s.ui.shutdownSpotlight();
  assert.equal(r.resources.size + r.timers.size + r.listeners.size + r.frames.size, 0);
});

test('a TV scene using relative assets retains its original stylesheet base', () => {
  const r = runtimeFixture();
  const options = {overRoot: r.host()};
  const scene = r.mount(options);
  scene.resume(false);
  const link = r.root.shadowRoot.firstElementChild;
  link.sheet = {cssRules: [{cssText: '.ray { background: url("assets/fog.12345678.png"); }'}]};
  r.ready(options, [], true);
  assert.equal(r.root.shadowRoot.firstElementChild, link);
  scene.dispose();
});

test('Home to Detail and Back leave the playing loop intact, even across a slow Detail response', async () => {
  const runtime = runtimeFixture();
  let finish;
  const s = spotlightHome({runtime, onDetail: () => new Promise(resolve => { finish = resolve; })});
  const query = s.document.querySelector;
  await s.load();
  const home = runtime.ready(s.mounts[0]);
  assert.equal(runtime.sources.length, 1);
  const original = runtime.sources[0];
  const heroMute = s.actions.lastElementChild;
  assert.equal(heroMute.getAttribute('aria-label'), 'Mute');
  s.actions.children[1].click();
  const detail = runtime.ready(s.mounts[1]);
  assert.equal(home.messages.at(-1).type, 'dispose');
  assert.equal(s.mounts[1].root.id, 'detail-spotlight');
  assert.equal(s.mounts[1].overEl.id, 'detail-spotlight-over');
  assert.equal(query('#detail-overlay').style['--spot-highlight'], '#aabbcc');
  assert.equal(query('#detail-kicker').textContent, 'PREMIERE · 5 DAYS TO GO');
  assert.ok(runtime.resources.has(original));
  const {item, ...manifest} = premiere();
  finish({item, spotlight: {...manifest, media_type: 'tv', tmdb_id: 99}, spotlight_clock: eventClock()});
  await flush();
  const mute = query('#detail-actions').children.find(b => b.id === 'detail-spotlight-mute');
  assert.equal(mute.getAttribute('aria-pressed'), 'true');
  s.ui.closeDetail();
  await flush();
  runtime.ready(s.mounts[2]);
  assert.deepEqual(s.mounts.map(m => m.surface), ['home', 'detail', 'home']);
  assert.equal(detail.messages.at(-1).type, 'dispose');
  assert.equal(query('#detail-kicker').classList.contains('hidden'), true);
  assert.equal(query('#detail-overlay').classList.contains('spotlight-active'), false);
  assert.equal(runtime.requests.length, 1);
  assert.equal(runtime.sources.length, 1);
  assert.ok(runtime.resources.has(original));
  assert.deepEqual(runtime.gainEvents, [[.25, .9]], 'no stop, fade or restart');
  await s.ui.openDetail(s.ui.state.heroItem);
  const secondMute = query('#detail-actions').children.find(b => b.id === 'detail-spotlight-mute');
  secondMute.click();
  assert.equal(heroMute.getAttribute('aria-label'), 'Unmute');
  s.ui.closeDetail();
  await flush();
  assert.equal(heroMute.getAttribute('aria-pressed'), 'false');
  assert.equal(runtime.storage.get('spectre_spotlight_muted'), '1');
  s.ui.switchTab('series');
  assert.equal(runtime.resources.size + runtime.timers.size + runtime.frames.size, 0);
});

test('direct Detail entrances and recommendations start, suspend, restore and release their own premiere', async () => {
  for (const tab of ['search', 'series', 'mylist']) {
    const runtime = runtimeFixture();
    const s = spotlightHome({active: false, runtime});
    s.ui.state.tab = tab;
    const query = s.document.querySelector;
    const ordinary = s.response.rows[0].items[0];
    await s.ui.openDetail(ordinary);
    assert.equal(s.imports.length, 0);
    await s.ui.openDetail(premiere().item);
    await flush();
    const worker = runtime.ready(s.mounts[0]);
    assert.equal(worker.messages[0].surface, 'detail');
    assert.equal(runtime.sources.length, 1);
    assert.equal(query('#detail-kicker').classList.contains('hidden'), false);
    s.advance(4 * 86400000 + 45000);
    await s.fire(45000);
    assert.equal(query('#detail-kicker').textContent, 'OUT TOMORROW');
    Object.assign(s.document.querySelector('#trailer-video'), {play: async () => {}, pause() {}, load() {}});
    s.ui.openTrailer(premiere().item);
    assert.equal(worker.messages.at(-1).type, 'pause');
    assert.equal(runtime.resources.has(runtime.sources[0]), false);
    s.ui.closeTrailer();
    assert.equal(runtime.sources.length, 2);
    s.ui.openEpisodesOverlay({...premiere().item, seasons: [{season_number: 1}]});
    assert.equal(worker.messages.at(-1).type, 'pause');
    assert.deepEqual(runtime.gainEvents.at(-1), [0, .07]);
    s.ui.closeEpisodesOverlay();
    s.ui.player.hooks.suspend();
    assert.equal(runtime.resources.size + runtime.frames.size + runtime.timers.size, 0);
    s.ui.player.hooks.restore({item: premiere().item, advancing: false}, {});
    await flush();
    assert.equal(s.mounts.at(-1).surface, 'detail');
    assert.equal(runtime.resources.has(runtime.sources.at(-1)), true);
    await s.ui.closeDetail();
    assert.equal(s.ui.state.currentDetail.title, 'Film');
    assert.equal(query('#detail-overlay').classList.contains('spotlight-active'), false);
    assert.equal(runtime.resources.size + runtime.frames.size + runtime.timers.size, 0);
    await s.ui.closeDetail();
    assert.equal(s.ui.state.tab, tab);
    await s.ui.openDetail(premiere().item);
    await flush();
    assert.equal(runtime.resources.has(runtime.sources.at(-1)), true);
    s.ui.closeDetail();
    assert.equal(runtime.resources.size + runtime.frames.size + runtime.timers.size, 0);
  }
});

test('Back to an ordinary Home shelf or a different Detail drops both stages and the soundtrack', async () => {
  const runtime = runtimeFixture();
  const s = spotlightHome({runtime});
  await s.load();
  const ordinary = s.ui.state.heroCard;
  s.ui.setFocus(ordinary, false);
  await s.fire(170);
  assert.equal(s.ui.state.heroItem.title, 'Film');
  await s.ui.openDetail(premiere().item);
  await flush();
  runtime.ready(s.mounts.at(-1));
  assert.ok(runtime.resources.has(runtime.sources.at(-1)));
  await s.ui.openDetail(ordinary.media);
  assert.equal(runtime.resources.size + runtime.timers.size + runtime.frames.size, 0);
  await s.ui.closeDetail();
  await flush();
  assert.equal(s.ui.state.currentDetail.title, 'First Light');
  runtime.ready(s.mounts.at(-1));
  s.ui.closeDetail();
  await flush();
  assert.equal(s.ui.state.focusedEl, ordinary);
  assert.equal(s.ui.state.heroItem, ordinary.media);
  assert.equal(runtime.resources.size + runtime.timers.size + runtime.frames.size, 0);
});

test('an open Detail follows its own schedule and ignores a late response after Back', async () => {
  const {item, ...manifest} = premiere();
  const now = eventClock().now_ms;
  let data = {item, spotlight_clock: {now_ms: now, next_change_ms: now + 800}};
  const s = spotlightHome({active: false, onDetail: () => data});
  s.ui.state.tab = 'search';
  await s.ui.openDetail(item);
  assert.equal(s.imports.length, 0);
  const original = s.ui.state.currentDetail;
  const scroll = s.document.querySelector('#detail-scroll');
  scroll.scrollTop = 321;
  data = {item: {...item, backdrop_hd: 'https://image.tmdb.org/t/p/original/scene.jpg'},
    spotlight: {...manifest, media_type: 'tv', tmdb_id: 99}, spotlight_clock: {now_ms: now + 800, next_change_ms: now + 1700}};
  s.advance(800);
  await s.fire(800);
  assert.equal(s.mounts[0].surface, 'detail');
  assert.equal(s.ui.state.currentDetail, original);
  assert.equal(scroll.scrollTop, 321);
  assert.equal(s.document.querySelector('#detail-backdrop').dataset.src, 'https://image.tmdb.org/t/p/w1280/scene.jpg');
  const mute = s.document.querySelector('#detail-spotlight-mute');
  s.ui.setFocus(mute, false);
  let finish;
  data = new Promise(resolve => { finish = resolve; });
  s.advance(900);
  const refreshing = s.fire(900);
  assert.equal(s.log.at(-1), 'dispose');
  assert.equal(s.ui.state.focusedEl.id, 'detail-back');
  assert.equal(s.document.querySelector('#detail-kicker').classList.contains('hidden'), true);
  s.ui.closeDetail();
  finish({item, spotlight: premiere(), spotlight_clock: eventClock()});
  await refreshing;
  assert.equal(s.mounts.length, 1);
  assert.equal(s.ui.state.currentDetail, null);
  assert.ok(s.requests.every(r => r.path === '/api/tv/detail/tv/99'));
});

test('a campaign handoff during audio unlock shares the pending work and a new revision starts fresh', async () => {
  const r = runtimeFixture({reduced: true});
  const first = r.mount();
  first.resume(true);
  const second = r.mount({surface: 'detail', root: r.host()});
  first.dispose();
  second.resume(true);
  await flush();
  assert.equal(r.sources.length, 1);
  assert.equal(r.requests.length, 1);
  const replacement = r.mount({manifest: {...premiere(), revision: 'aabbccddeeff'}});
  replacement.resume(true);
  second.dispose();
  await flush();
  assert.equal(r.sources.length, 2);
  assert.equal(r.resources.has(r.sources[0]), false);
  assert.equal(r.resources.has(r.sources[1]), true);
  replacement.dispose();
  assert.equal(r.resources.size + r.timers.size, 0);
});

test('Detail observes expiry while Episodes is open and restores ordinary Home on the final close', async () => {
  const s = spotlightHome();
  await s.load();
  const first = s.ui.state.heroCard;
  await s.ui.openDetail(s.ui.state.heroItem);
  assert.equal(s.mounts.at(-1).surface, 'detail');
  s.ui.openEpisodesOverlay({...premiere().item, seasons: [{season_number: 1}]});
  assert.equal(s.log.at(-1), 'pause 0.07');
  const delay = 7 * 86400000;
  delete s.response.spotlight;
  delete s.response.spotlight_clock;
  s.advance(delay);
  await s.fire(delay);
  await s.fire(delay);
  assert.equal(s.log.at(-1), 'dispose');
  assert.equal(s.document.querySelector('#detail-kicker').classList.contains('hidden'), true);
  const resumed = s.log.filter(v => v.startsWith('resume')).length;
  s.ui.closeEpisodesOverlay();
  assert.equal(s.log.at(-1), 'dispose');
  s.ui.closeDetail();
  await flush();
  assert.equal(s.ui.state.heroItem, first.media);
  assert.equal(s.log.filter(v => v.startsWith('resume')).length, resumed);
});

function trailerScreen({resolve, webos = true, clock, agent} = {}) {
  const calls = [];
  const s = richSandbox({webos, clock, agent, onFetch: (path, options) => {
    const body = options?.body ? JSON.parse(options.body) : null;
    calls.push([path.replace('/api/tv/stream/trailer/', ''), body]);
    if (path.endsWith('trailer/resolve')) return resolve ? resolve(body, calls.length) : version();
    if (path.includes('/detail/')) return {item: film};
    return {rows: []};
  }});
  const query = selector => s.document.querySelector(selector);
  const video = query('#trailer-video'), overlay = query('#trailer-overlay');
  const media = {log: [], range: 0};
  Object.assign(video, {
    paused: true, currentTime: 0, duration: Infinity,
    seekable: {get length() { return media.range ? 1 : 0; }, end: () => media.range},
    async play() { media.log.push('play ' + video.src); video.paused = false; },
    pause() { video.paused = true; }, load() { media.log.push('load'); },
  });
  for (const id of ['#trailer-overlay', '#detail-overlay', '#app']) query(id).contains = () => true;
  query('#detail-backdrop').dataset.src = 'https://image.tmdb.org/t/p/w1280/art.jpg';
  query('#detail-overlay').classList.remove('hidden');
  s.ui.bindTrailer();
  s.ui.bindKeys();
  const film = {media_type: 'movie', id: 5, title: 'Film', original_title: 'Movie', year: 2026, logo: '', trailer_keys: [{key: 'enKey00001', lang: 'en'}, {key: 'esKey00001', lang: 'es'}]};
  const key = keyCode => s.events.keydown({keyCode, key: '', target: {}, preventDefault() {}});
  return {...s, s, film, calls, video, overlay, media, query, key};
}
const version = (extra = {}) => ({ok: true, key: 'enKey00001', voice: 'English', duration: 143, here: true,
  stream_url: '/api/tv/stream/trailer/enKey00001.mp4', live_url: '/api/tv/stream/trailer/enKey00001.live.mp4', ...extra});

test('a television that ignores the place in the address is brought there', async () => {
  const t = trailerScreen({resolve: body => version({here: body.until === 'ready'})});
  t.ui.openTrailer(t.film);
  await flush();
  assert.match(t.video.src, /live\.mp4$/);
  t.video.currentTime = 5;
  t.video.emit('ended');
  await flush();
  assert.match(t.video.src, /Key00001\.mp4#t=5\.00$/);
  t.video.currentTime = .2;
  t.video.emit('timeupdate');
  assert.equal(t.video.currentTime, 5);
  t.video.currentTime = 6;
  t.video.emit('timeupdate');
  assert.equal(t.video.currentTime, 6, 'only once');
});

test('a trailer covers the video plane until its first frame, then shows controls that fade', async () => {
  const t = trailerScreen();
  t.ui.openTrailer(t.film);
  assert.equal(t.overlay.classList.contains('hidden'), false);
  assert.equal(t.query('#trailer-poster').src, 'https://image.tmdb.org/t/p/w1280/art.jpg');
  assert.equal(t.overlay.classList.contains('playing'), false);
  await flush();
  assert.deepEqual(t.media.log.at(-1), 'play /api/tv/stream/trailer/enKey00001.mp4');
  assert.equal(t.query('#trailer-kind').textContent, 'Trailer · English');
  t.video.currentTime = 71.5;
  t.video.emit('playing');
  assert(t.overlay.classList.contains('playing') && t.overlay.classList.contains('hud'));
  assert.deepEqual([t.query('#trailer-pos').textContent, t.query('#trailer-left').textContent], ['1:11', '−1:11']);
  assert.equal(t.query('#trailer-played').style.transform, 'scaleX(0.5)');
  const fade = [...t.timers.keys()].find(timer => timer.delay === 3500);
  fade.fn();
  assert.equal(t.overlay.classList.contains('hud'), false);
  t.key(13);
  assert.equal(t.video.paused, true, 'OK pauses, it never closes');
  assert(t.overlay.classList.contains('hud'));
  t.key(13);
  assert.equal(t.video.paused, false);
  t.key(461);
  assert(t.overlay.classList.contains('hidden'));
  assert.equal(t.media.log.at(-1), 'load', 'the TV gets its only decoder back');
  assert.equal(t.document.activeElement, t.query('#detail-trailer'));
});

test('quick presses of left and right make one jump, never past the ends', async () => {
  const t = trailerScreen(), bubble = t.query('#trailer-bubble');
  const settle = () => { const timer = [...t.timers.keys()].filter(t => t.delay === 250).at(-1); t.timers.delete(timer); timer.fn(); };
  t.ui.openTrailer(t.film);
  await flush();
  t.key(39);
  settle();
  assert.equal(t.video.currentTime, 10, 'even before the television knows the length');
  Object.assign(t.video, {duration: 143, currentTime: 60});
  t.video.emit('playing');
  for (let i = 0; i < 3; i++) t.key(37);
  assert.deepEqual([t.video.currentTime, t.query('#trailer-pos').textContent, bubble.textContent, bubble.hidden], [60, '0:30', '0:30', false]);
  assert.equal([...t.timers.keys()].filter(timer => timer.delay === 250).length, 1, 'the television seeks once');
  settle();
  assert.deepEqual([t.video.currentTime, bubble.hidden], [30, true]);
  for (let i = 0; i < 6; i++) t.key(37);
  settle();
  assert.equal(t.video.currentTime, 0);
  t.video.currentTime = 140;
  t.key(39);
  settle();
  assert.equal(t.video.currentTime, 142, 'never past the end');
});

test('the remote points at a minute of the trailer to read it, and a click goes there', async () => {
  const t = trailerScreen(), bar = t.query('#trailer-scrub'), bubble = t.query('#trailer-bubble');
  bar.getBoundingClientRect = () => ({left: 200, width: 1000});
  t.ui.openTrailer(t.film);
  await flush();
  Object.assign(t.video, {duration: 200, currentTime: 5});
  t.video.emit('playing');
  bar.onmousemove({clientX: 700});
  assert.deepEqual([bubble.hidden, bubble.textContent, bubble.style.left], [false, '1:40', '50%']);
  assert.equal(t.video.currentTime, 5, 'pointing alone moves nothing');
  bar.onclick({clientX: 700});
  assert.equal(t.video.currentTime, 100);
  assert.equal(t.query('#trailer-played').style.transform, 'scaleX(0.5)');
  assert.equal(t.query('#trailer-head').style.transform, 'translate3d(50%,0,0)');
  bar.onmouseleave();
  assert.equal(bubble.hidden, true);
  bar.onclick({clientX: 5000});
  assert.equal(t.video.currentTime, 199);
});

test('a trembling remote leaves the trailer bare, a sweep brings its controls back', async () => {
  let now = 1_000_000;
  const t = trailerScreen({clock: () => now});
  t.ui.openTrailer(t.film);
  await flush();
  t.video.emit('playing');
  const target = t.query('#trailer-video');
  target.closest = () => null;
  const move = (x, ms = 16) => { now += ms; t.events.mousemove({clientX: x, clientY: 500, target}); };
  t.overlay.classList.remove('hud');
  for (let i = 0; i < 100; i++) move(900 + (i % 2) * 40);
  assert.equal(t.overlay.classList.contains('hud'), false);
  for (let i = 0; i < 8; i++) move(900 + i * 20);
  assert(t.overlay.classList.contains('hud'));
});

test('a trailer cut before its end carries on, and closes at its real end', async () => {
  const t = trailerScreen();
  t.ui.openTrailer(t.film);
  await flush();
  // Runner, 21 December: the television said "ended" at 1:51 of 2:23.
  t.video.currentTime = 111;
  t.video.emit('ended');
  await flush();
  assert.equal(t.overlay.classList.contains('hidden'), false);
  assert.equal(t.video.src, '/api/tv/stream/trailer/enKey00001.mp4#t=111.00');
  t.video.currentTime = 142;
  t.query('#detail-play').className = 'focusable';
  t.video.emit('ended');
  assert(t.overlay.classList.contains('hidden'));
  assert.equal(t.document.activeElement, t.query('#detail-play'), 'after the last image comes the film');
});

test('a trailer plays while it is still arriving, and the whole file takes over at the first jump', async () => {
  let arrive;
  const t = trailerScreen({resolve: body => body.until === 'started' ? version({here: false})
    : new Promise(done => { arrive = () => done(version()); })});
  t.ui.openTrailer(t.film);
  await flush();
  assert.equal(t.media.log.at(-1), 'play /api/tv/stream/trailer/enKey00001.live.mp4');
  Object.assign(t.video, {currentTime: 4, duration: 5.2});      // What Chrome says of the part that has come.
  t.video.emit('playing');
  t.query('#trailer-scrub').getBoundingClientRect = () => ({left: 0, width: 1430});
  t.query('#trailer-scrub').onclick({clientX: 600});
  assert.deepEqual([t.video.currentTime, t.query('#trailer-pos').textContent], [4, '1:00'], 'the bar is already there');
  assert(t.overlay.classList.contains('waiting'));
  arrive();
  await flush();
  assert.equal(t.media.log.at(-1), 'play /api/tv/stream/trailer/enKey00001.mp4#t=60.00');
  Object.assign(t.video, {currentTime: 60, duration: 143});
  t.query('#trailer-scrub').onclick({clientX: 900});
  assert.equal(t.video.currentTime, 90, 'from then on it jumps like any file');
});

test('without a jump the arriving trailer plays to its end, and a cut carries on in the whole file', async () => {
  const live = {resolve: body => version({here: body.until === 'ready'})};
  const t = trailerScreen(live);
  t.ui.openTrailer(t.film);
  await flush();
  t.video.emit('playing');
  const plays = () => t.media.log.filter(line => line.startsWith('play')).length;
  assert.equal(plays(), 1, 'nothing is started twice when the file is complete');
  t.video.currentTime = 50;
  t.video.emit('error');
  await flush();
  assert.equal(t.media.log.at(-1), 'play /api/tv/stream/trailer/enKey00001.mp4#t=50.00');
  t.video.emit('error');
  await flush();
  assert.equal(plays(), 3, 'the whole file gets a second chance too');
  const phone = trailerScreen({...live, webos: false, agent: 'iPhone Safari'});
  phone.ui.openTrailer(phone.film);
  await flush();
  assert.equal(phone.media.log.at(-1), 'play /api/tv/stream/trailer/enKey00001.mp4', 'Apple waits for the whole file');
});

test('a title page asks ahead once, the button starts the download once, and the click joins it', async () => {
  const t = trailerScreen({resolve: body => version({here: body.until !== 'found'})});
  await t.ui.openDetail(t.film);
  await flush();
  const ahead = [...t.timers.keys()].find(timer => timer.delay === 800);
  assert(ahead, 'the lookup waits for the visitor to settle');
  ahead.fn();
  await flush();
  const sent = () => t.calls.filter(([path]) => path === 'resolve').map(([, body]) => body);
  const body = until => ({keys: t.film.trailer_keys, film: {title: 'Film', original_title: 'Movie', year: 2026}, until});
  assert.deepEqual(sent(), [body('found')]);
  const stay = [...t.timers.keys()].find(timer => timer.delay === 1500);
  stay.fn();
  await flush();
  assert.deepEqual(sent().slice(1), [body('idle')], 'whoever stays gets the file ahead');
  const button = t.query('#detail-trailer');
  button.emit('focus');
  button.emit('pointerenter');
  await flush();
  assert.deepEqual(sent().slice(2), [body('started')]);
  button.click();
  await flush();
  assert.deepEqual(sent().slice(3), [body('started')]);
  assert.equal(t.media.log.at(-1), 'play /api/tv/stream/trailer/enKey00001.mp4');
});

test('leaving the title page before the lookup answers downloads nothing', async () => {
  let release;
  const t = trailerScreen({resolve: () => new Promise(done => { release = () => done(version()); })});
  await t.ui.openDetail(t.film);
  await flush();
  [...t.timers.keys()].find(timer => timer.delay === 800).fn();
  await flush();
  t.ui.closeDetail();
  release();
  await flush();
  assert.equal([...t.timers.keys()].some(timer => timer.delay === 1500), false);
});

test('leaving before the answer plays nothing, and a broken link is asked again once from the same second', async () => {
  let release;
  const slow = trailerScreen({resolve: () => new Promise(done => { release = () => done(version()); })});
  slow.ui.openTrailer(slow.film);
  await flush();
  slow.key(461);
  release();
  await flush();
  assert(!slow.media.log.some(line => line.startsWith('play')));

  const t = trailerScreen();
  t.ui.openTrailer(t.film);
  await flush();
  t.video.currentTime = 12;
  t.video.emit('error');
  await flush();
  assert.equal(t.video.src, '/api/tv/stream/trailer/enKey00001.mp4#t=12.00');
  t.video.emit('error');
  await flush();
  assert(t.overlay.classList.contains('failed'));
  assert.equal(t.query('#trailer-message').textContent, 'No trailer available for this title.');
  assert.equal(t.document.activeElement, t.query('#trailer-close'));
  t.key(40);
  assert.equal(t.document.activeElement, t.query('#trailer-close'), 'the pause button is not on this screen');
});

test('an Home request that hangs is given up, and Try again asks again at once', async () => {
  const rows = [{id: 'r', title: 'Movies', style: 'landscape', items: [{id: 1, media_type: 'movie', title: 'Film'}]}];
  const launch = () => {
    const s = richSandbox({abort: true, onFetch(path, options) {
      if (options.signal?.aborted) throw new Error('aborted');
      return {ok: true, hero: [], rows};
    }});
    const stop = new AbortController();
    s.window.spectreHome = {stop, answer: new Promise(resolve => stop.signal.addEventListener('abort', () => resolve(undefined)))};
    s.ui.state.tab = 'home';
    s.ui.state.page = 1;
    s.loading = s.ui.loadBrowseTab('home', 1);
    s.fire = delay => [...s.timers.keys()].find(timer => timer.delay === delay).fn();
    return s;
  };
  const alone = launch();
  await flush();
  assert.equal(alone.requests.length, 0, 'the early request is still the only one');
  alone.fire(12000);
  await flush();
  alone.fire(550);
  await alone.loading;
  assert.deepEqual(alone.ui.state.rows.map(row => row.id), ['r']);

  const asked = launch();
  await flush();
  const box = asked.document.querySelector('.browse-error');
  asked.ui.renderBrowseError('home', 'Connecting to Spectre…');
  box.children.at(-1).click();
  await flush();
  assert.deepEqual(asked.requests.map(r => r.path), ['/api/tv/home?tab=home&limit=4&offset=0']);
  assert.deepEqual(asked.ui.state.rows.map(row => row.id), ['r']);
});

test('leaving the player lands on Play when the button that opened it is gone', () => {
  const s = richSandbox({webos: true, onFetch: async () => ({ok: true, rows: []})});
  const detail = s.document.querySelector('#detail-overlay');
  detail.classList.remove('hidden');
  const back = s.document.createElement('button'), play = s.document.createElement('button');
  back.className = play.className = 'focusable';
  detail.appendChild(back);
  detail.appendChild(play);
  detail.querySelectorAll = selector => selector === '#detail-actions .focusable' ? [play] : [];
  const origin = s.document.createElement('button');
  origin.isConnected = false;
  s.ui.player.hooks.restore({item: {media_type: 'movie', id: 5}, advancing: false, origin}, {});
  assert.equal(s.document.activeElement, play);
});

test('leaving before the last credit scene keeps the resume position on the title page', () => {
  for (const media_type of ['movie', 'tv']) {
    const s = richSandbox({webos: true, onFetch: async () => ({ok: true, rows: []})});
    const item = s.ui.state.currentDetail = {media_type, id: 9, title: 'Title', season_number: 1, episode_number: 2};
    const segments = {outro: {start: 800, end: 960}, post_credit_scenes: [{start: 960, end: 995}]};
    s.ui.player.hooks.restore({item, advancing: false, body: {season: 1, episode: 2},
      play: {duration: 1000, segments}}, {pos: 980, ended: false});
    assert.equal(item.played, false);
    assert.equal(item.resume_ticks, 980e7);
  }
});

test('a guessed marker never counts an episode as watched', () => {
  const restore = guess => {
    const s = richSandbox({webos: true, onFetch: async () => ({ok: true, rows: []})});
    const item = s.ui.state.currentDetail = {media_type: 'tv', id: 9, title: 'Series', season_number: 1, episode_number: 2};
    s.ui.player.hooks.restore({item, advancing: false, body: {season: 1, episode: 2},
      play: {duration: 1000, segments: {outro: {start: 800, end: 1000, guess}}}}, {pos: 850});
    return item;
  };
  assert.equal(restore(true).played, false);
  assert.equal(restore(true).resume_ticks, 850e7);
  assert.equal(restore(false).played, true);
});

test('search fills a tall window, and a phone whose page already scrolls asks for one page', async () => {
  const run = async page => {
    let id = 0;
    const s = richSandbox({onFetch: async () => ({ok: true, has_more: true,
      results: Array.from({length: 3}, () => ({id: ++id, media_type: 'movie', title: 'Film ' + id}))})});
    const grid = s.document.querySelector('#search-results');
    Object.assign(grid, {clientHeight: 900, scrollHeight: 900, insertAdjacentHTML() {}});
    Object.defineProperty(grid, 'childElementCount', {get: () => id});
    Object.assign(s.document.querySelector('.search-layout'), page);
    s.ui.state.tab = 'search';
    await s.ui.runSearch('film');
    for (let i = 0; i < 30; i++) await flush();
    return s.requests.length;
  };
  assert.equal(await run({clientHeight: 900, scrollHeight: 900}), 5);
  assert.equal(await run({clientHeight: 640, scrollHeight: 5600}), 1);
});

test('an absent first episode prevents a restart from clearing existing progress', async () => {
  const s = await seriesPage({item: {available: true, episode_number: 2, has_progress: true,
    season_has_progress: [1]}, episodes: () => aired({}, {available: true})});
  for (const id of ['#detail-restart-series-btn', '#detail-restart-season-btn']) {
    s.document.querySelector(id).click();
    await flush();
    assert.match(s.document.querySelector('#toast').textContent, /first episode/);
  }
  assert.equal(s.requests.some(r => r.path === '/api/tv/progress'), false);
  assert.deepEqual(s.plays, []);
  assert.equal(s.ui.state.currentDetail.episode_number, 2);
});

test('progress follows the exact episode and stops refreshing in Settings or after completion', async () => {
  const row = {tmdb_id: 42, media_type: 'tv', season: 3, episode: 2, progress: 41.4, status: 'downloading'};
  let active = [{...row, episode: 1, progress: 87}, row];
  const s = richSandbox({onFetch(path) {
    assert.equal(path, '/api/tv/downloads');
    return {active};
  }});
  const title = {media_type: 'tv', id: 42, available: true, season_number: 3, episode_number: 2};
  s.ui.state.currentDetail = title;
  await s.ui.pollDownloads();
  const meta = s.document.querySelector('#detail-meta');
  assert.match(meta.innerHTML, /41% ready/);
  assert.equal(title.download_progress, 41.4);
  assert.ok([...s.timers.values()].includes(5000));
  active = [];
  await s.ui.pollDownloads();
  assert.doesNotMatch(meta.innerHTML, /% ready/);
  assert.equal(title.status, 'available');
  assert.ok(![...s.timers.values()].includes(5000));
  s.ui.state.tab = 'settings';
  await s.ui.pollDownloads();
  assert.equal(s.requests.length, 2);
});

test('a late settings read cannot undo a newly saved subtitle size', async () => {
  let reply;
  const s = richSandbox({onFetch: (path, options, body) => body
    ? {config: {prefs: body.prefs}} : new Promise(resolve => { reply = resolve; })});
  s.ui.state.tab = 'settings';
  s.ui.initSettingsHandlers();
  const get = s.ui.loadSettingsView();
  const size = s.document.querySelector('#cfg-size strong');
  size.textContent = 'Normal';
  s.document.querySelector('#cfg-size').click();
  await flush();
  reply({config: {prefs: {subtitle_size: 'normal'}}});
  await get;
  assert.equal(size.textContent, 'Large');
  assert.deepEqual(s.requests.at(-1).body.prefs, {subtitle_size: 'large'});
});

test('the Android TV app gets the page of a television, with its keyboard and its way out', () => {
  const s = richSandbox({android: {}, onFetch: async () => ({rows: []})});
  s.ui.updateDeviceMode();
  assert.ok(s.document.documentElement.classList.contains('is-webos'));
  assert.equal(s.ui.kbHidden(), false);
  const home = s.document.querySelector('.nav-btn.active');
  home.dataset.nav = 'home';
  s.ui.state.focusedEl = home;
  s.ui.handleBack();
  assert(!s.document.querySelector('#exit-overlay').classList.contains('hidden'));
});

test('a television scrolls a list by itself, and forgets a movement that never ended', async () => {
  const src = tv('tv.js');
  assert.match(src, /motion\?\.until < performance\.now\(\)/);
  const css = tv('tv.css');
  const block = css.slice(css.lastIndexOf('html.is-webos {'));
  for (const list of ['#episodes-list', '#season-tabs', '#detail-scroll', '#search-results', '#releases-list']) {
    assert.match(block, new RegExp(list + '[^{]*\\{ will-change: transform; \\}'));
  }
  assert.match(block, /\.episode-row \{ content-visibility: auto; contain-intrinsic-block-size: auto 9\.45rem; \}/);
});

test('each cut says how long it is, and the page goes by the one picked', async () => {
  const cuts = [
    {id: 'cinema', label: 'Theatrical', note: '', on_disk: true, selected: true, names: ['cinema'], runtime: 153},
    {id: 'extended', label: 'Extended', note: '', on_disk: true, selected: false, names: ['extended'], runtime: 159},
    {id: 'final', label: 'Final Cut', note: '', on_disk: true, selected: false, names: ['final'], runtime: null},
  ];
  const film = {id: 502, media_type: 'movie', title: 'Film', available: true, runtime: 153, cuts};
  const s = richSandbox({onFetch: async path => path.includes('/detail/') ? {ok: true, item: film} : {ok: true}});
  s.ui.state.config = {prefs: {}};
  s.ui.state.tab = 'home';
  const page = s.document.querySelector('#detail-overlay');
  for (const id of ['#detail-actions', '#detail-cuts']) page.appendChild(s.document.querySelector(id));
  await s.ui.openDetail(film);
  await flush();
  const row = s.document.querySelector('#detail-cuts'), meta = s.document.querySelector('#detail-meta');
  const note = chip => (chip.innerHTML.match(/cut-note">([^<]*)/) || [])[1];
  const [usual, long, none] = row.children.map(note);
  assert.ok(usual && long.includes(' · +6'), long);
  assert.equal(none, undefined, 'never a guess');
  assert.ok(meta.innerHTML.includes(usual));
  row.children[1].click();
  assert.ok(meta.innerHTML.includes(long.split(' · ')[0]) && !meta.innerHTML.includes(usual));
});

test('a film kept in several cuts offers them under its buttons and plays the one picked', async () => {
  const cuts = [
    {id: 'cinema', label: 'Theatrical', note: '', on_disk: true, selected: true, names: ['cinema']},
    {id: 'extended', label: 'Extended', note: '', on_disk: true, selected: false, names: ['extended', 'director']},
  ];
  const film = {id: 501, media_type: 'movie', title: 'Film', available: true, cuts};
  const s = richSandbox({onFetch: async path => path.includes('/detail/') ? {ok: true, item: film} : {ok: true}});
  s.ui.state.config = {prefs: {}};
  s.ui.state.tab = 'home';
  const page = s.document.querySelector('#detail-overlay');
  for (const id of ['#detail-actions', '#detail-cuts']) page.appendChild(s.document.querySelector(id));
  await s.ui.openDetail(film);
  await flush();
  const row = s.document.querySelector('#detail-cuts'), play = s.document.querySelector('#detail-play');
  const chips = () => row.children.map(c => [c.dataset.cut, c.getAttribute('aria-checked')]);
  assert.equal(row.hidden, false);
  assert.deepEqual(chips(), [['cinema', 'true'], ['extended', 'false']]);
  s.ui.setFocus(row.children[1], false);
  row.children[1].click();
  assert.deepEqual(chips(), [['cinema', 'false'], ['extended', 'true']]);
  assert.equal(s.ui.state.focusedEl, play);
  s.ui.watch(s.ui.state.currentDetail, play);
  assert.deepEqual([s.plays[0].opts.cut, s.plays[0].opts.local], ['extended', true]);
  s.ui.state.cut = 'cinema';
  s.ui.player.hooks.restore({item: film, advancing: false, origin: play, body: {}, play: {duration: 7200, cut: 'director'}}, {pos: 2400});
  assert.deepEqual(chips(), [['cinema', 'false'], ['extended', 'true']], 'Resume goes on in the cut that played');
  s.ui.state.currentDetail = {...film, cuts: []};
  s.ui.updatePrimary(s.ui.state.currentDetail);
  assert.equal(row.hidden, true);
});

test('extras have a button and a list apart from the cuts, and playing one changes nothing of the film', async () => {
  const film = {id: 601, media_type: 'movie', title: 'Film', available: true, resume_ticks: 9e9, played: false, bonus: true, cuts: []};
  let items = [{id: 11, title: 'Making of', section: ''}, {id: 12, title: 'The door', section: 'Deleted Scenes'}]
    .map(i => ({...i, on_disk: true, played: false, played_pct: 0, resume_ticks: 0, remaining_min: 0}));
  const s = richSandbox({onFetch: async path => path.includes('/detail/') ? {ok: true, item: film} : path.includes('/bonus/') ? {ok: true, items} : {ok: true}});
  s.ui.state.config = {prefs: {}};
  s.ui.state.tab = 'home';
  const page = s.document.querySelector('#detail-overlay'), drawer = s.document.querySelector('#extras-overlay');
  for (const id of ['#detail-actions', '#detail-cuts', '#detail-bonus']) page.appendChild(s.document.querySelector(id));
  drawer.appendChild(s.document.querySelector('#extras-list'));
  await s.ui.openDetail(film);
  await flush();
  const button = s.document.querySelector('#detail-bonus'), list = s.document.querySelector('#extras-list');
  assert.deepEqual([button.hidden, s.document.querySelector('#detail-cuts').hidden], [false, true]);
  s.ui.setFocus(button, false);
  button.click();
  await flush();
  const rows = () => list.children.filter(el => el.dataset.extra);
  assert.deepEqual(rows().map(r => r.dataset.extra), ['11', '12']);
  assert.equal(list.children[1].textContent, 'Deleted Scenes');
  rows()[1].click();
  const {item} = s.plays.at(-1);
  assert.deepEqual([item.media_type, item.id, item.episode_number, item.title, item.film], ['bonus', 601, 12, 'The door', 'Film']);
  items = items.map(i => i.id === 12 ? {...i, resume_ticks: 6e9, played_pct: 50} : i);
  s.ui.player.hooks.restore({item, advancing: false, origin: rows()[1], body: {}, play: {duration: 1200}}, {pos: 600});
  await flush();
  assert.ok(rows()[1].innerHTML.includes('Resume'));
  assert.equal(s.ui.state.currentDetail.resume_ticks, 9e9, 'the position in the film is its own');
  s.ui.handleBack();
  assert.equal(s.ui.state.focusedEl, button);
});
