/* Loopback-only catalog for browser checks. No external image or media requests. */
const http = require('node:http');
const {readFileSync} = require('node:fs');
const {join, extname} = require('node:path');

const names = ['Northbound', 'Still Valley', 'The Last Beacon', 'Golden Hours', 'Out on the Ice',
  'In the Shallows', 'Midnight Coast', 'No Fixed Route', 'Red Harbor', 'Under Two Moons', 'West of Dawn', 'Low Tide'];
const episodeNames = ['The crossing', 'Signal at dusk', 'The visitor', 'A second map', 'After the frost', 'Open water'];
const art = id => '/pictures/' + id + '.svg';

function landscape(id) {
  const hue = (id * 49 + 160) % 360;
  const ridge = n => Array.from({length: 25}, (_, i) =>
    (i * 40) + ',' + Math.round(218 + 61 * n + 60 * Math.sin((i + id) / 3 + n) - 65 * Math.cos(i * .7 * n + id))).join(' ');
  return `<svg xmlns="http://www.w3.org/2000/svg" width="960" height="540" viewBox="0 0 960 540" preserveAspectRatio="xMidYMid slice">
    <linearGradient id="sky" x2="0" y2="1">
      <stop stop-color="hsl(${hue},48%,18%)"/><stop offset=".56" stop-color="hsl(${hue - 36},55%,69%)"/>
      <stop offset="1" stop-color="#ffddb0"/></linearGradient>
    <rect width="960" height="540" fill="url(#sky)"/>
    <circle fill="#fff7d5" cx="${465 + id * 87 % 320}" cy="${120 + id * 53 % 120}" r="${58 + id % 5 * 12}"/>
    ${[1,2,3,4].map(n => `<polygon fill="hsl(${hue},${38 + n}%,${55 - 12 * n}%)" points="0,540 ${ridge(n)} 960,540"/>`).join('')}
  </svg>`;
}

const titles = names.map((title, i) => ({
  id: i + 1, title, media_type: i % 3 ? 'movie' : 'tv', year: 2025, runtime: 48 + i,
  poster: art(i + 1), backdrop: art(i + 1), logo: '', certification: 'PG', genres: ['Adventure', 'Mystery'],
  overview: 'A cartographer returns to a remote island to find the lighthouse still sending a signal long after the last boat left.',
  tagline: 'The map ends where the ice begins.', director: 'Alex Vale', match_score: 96, vote_average: 8.4,
  status: i === 10 ? 'none' : 'available', available: i !== 10, in_library: i !== 10,
  ...(!i ? {resume_ticks: 180000000, played_pct: 20, remaining_min: 38} : {}),
  ...(!(i % 3) ? {season_number: 1, episode_number: 2, episode_label: 'S01 · E02',
    seasons_count: 2, seasons: [1, 2].map(season_number => ({season_number, episode_count: 6}))} : {}),
}));
const rows = [
  {id: 'continue-watching', title: 'Continue Watching', style: 'landscape', items: titles.slice(0, 7)},
  {id: 'top', title: 'Top 10 this week', style: 'top10', items: titles.slice(2).map((item, i) => ({...item, rank: i + 1}))},
  {id: 'trending', title: 'Trending now', style: 'poster', items: titles.slice(3)},
  {id: 'more', title: 'Because you watched Northbound', style: 'landscape', items: titles.slice(1)},
];
const myRows = [rows[0], {id: 'my-list', title: 'My List', style: 'poster', items: titles.slice(2)},
  {id: 'favorites', title: 'Favorites', style: 'landscape', items: titles.slice(4)},
  {id: 'spectre-library', title: 'Library', style: 'landscape', items: titles.filter(item => item.available)}];

const policy = "default-src 'self'; img-src 'self' https://image.tmdb.org data:; style-src 'self' 'unsafe-inline'; " +
  "media-src 'self' blob:; worker-src 'self' blob:; frame-src https://www.youtube.com; frame-ancestors 'none'; object-src 'none'; base-uri 'none'";
const types = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css',
  '.png': 'image/png', '.webp': 'image/webp', '.mp4': 'video/mp4', '.webmanifest': 'application/manifest+json'};

async function startFixture(root, {reference = false, video, preferences} = {}) {
  const prefs = {intro_sound: true, prefetch: true, audio_language: '', subtitle_language: '', subtitle_size: 'normal', ...preferences};
  const config = {prefs, folders: {movies: 'Movies', series: 'Series'}, tmdb: false};
  const requests = [];
  const server = http.createServer(async (req, res) => {
    const {pathname, searchParams} = new URL(req.url, 'http://127.0.0.1');
    function send(data, type, status = 200) {
      res.writeHead(status, {'Content-Type': type, 'Cache-Control': 'no-store'});
      res.end(data);
    }
    function json(data) { send(JSON.stringify({ok: true, ...data}), 'application/json'); }
    const picture = /^\/pictures\/(\d+)\.svg$/.exec(pathname);
    if (picture) return send(landscape(Number(picture[1])), 'image/svg+xml');
    if (pathname === '/tv/ping') return send('ok', 'text/plain');
    if (/^\/tv\/(?:[\w-]+\.[\w]+|vendor\/hls.light.min.js)?$/.test(pathname)) {
      const file = pathname.slice(4) || 'index.html';
      if (file === 'index.html' && !reference) res.setHeader('Content-Security-Policy', policy);
      try { if (types[extname(file)]) return send(readFileSync(join(root, file)), types[extname(file)]); } catch {}
    }
    const path = pathname.replace(/^\/api\/tv\//, '');
    requests.push(path);
    const item = titles[Number(path.split('/').at(-1)) - 1];
    if (path === 'bootstrap') return json({config, active_downloads: []});
    if (path === 'home') {
      const tab = searchParams.get('tab');
      return json({rows: tab === 'mylist' ? myRows : rows, hero: [titles[0]], has_more: false});
    }
    if (path.startsWith('preview/')) return json({item});
    if (path.startsWith('detail/') && item) return json({item: {...item, trailer_key: 'mock0000000',
      similar: titles.slice(2, 8), cast: ['Sam Hale', 'Jo Lee', 'Ash Neal', 'Mira Ray'].map((name, i) =>
        ({name, character: ['Kai', 'June', 'Finn', 'Rae'][i], photo: art(14 + i)}))}});
    if (path.startsWith('season/')) return json({season: {episodes: episodeNames.map((name, i) => ({
      episode_number: i + 1, name, is_aired: true, available: true, still: art(i + 2), played: !i,
      runtime: 48, overview: 'The crew reaches an uncharted inlet and finds a trail of lights leading into the hills.',
    }))}});
    if (path === 'search') return json({results: titles, suggestions: [{kind: 'query', text: 'Northbound'}]});
    if (path === 'downloads') return json({active: []});
    if (path === 'config') {
      if (req.method === 'POST') {
        let data = '';
        for await (const chunk of req) data += chunk;
        Object.assign(prefs, JSON.parse(data).prefs);
      }
      return json({config});
    }
    if (path === 'scan') return json({files: titles.length});
    if (path === 'stream/m/sample/clip.webm' && video) {
      const bytes = readFileSync(video);
      const range = /^bytes=(\d+)-(\d*)/.exec(req.headers.range || '');
      const start = range ? Number(range[1]) : 0;
      const end = range?.[2] ? Math.min(bytes.length - 1, Number(range[2])) : bytes.length - 1;
      res.setHeader('Accept-Ranges', 'bytes');
      res.setHeader('Content-Length', end - start + 1);
      if (range) res.setHeader('Content-Range', 'bytes ' + start + '-' + end + '/' + bytes.length);
      return send(bytes.subarray(start, end + 1), 'video/webm', range ? 206 : 200);
    }
    if (path.endsWith('/keys.json')) return send('[0, 18, 36, 54, 72]', 'application/json');
    if (path === 'stream/open' || path === 'stream/status') return json({
      sid: 'sample', source: 'disk', phase: 'ready', extent_t: 90,
      play: {mode: 'A', url: '/api/tv/stream/m/sample/clip.webm', duration: 90, t0: 0, start: 18,
        next: {season: 1, episode: 3, name: 'The visitor'}, audio_sel: 0, sub_sel: -1,
        audio: [{i: 0, language: 'en', label: 'English · 5.1'}, {i: 1, language: 'ja', label: 'Japanese · Stereo'},
          {i: 2, language: 'es', ad: true, label: 'Spanish · Audio description'}],
        subs: [{i: 0, language: 'en', label: 'English · SDH', sdh: true},
          {i: 1, language: 'de', label: 'German · Forced', forced: true}], subtitle_size: prefs.subtitle_size},
    });
    if (['stream/beat', 'stream/stop', 'stream/preferences', 'progress', 'react', 'watchlist'].includes(path)) return json({});
    if (path === 'stream/trailer/resolve') return json({ok: false});
    return send('Not found', 'text/plain', 404);
  });
  await new Promise((resolve, reject) => server.once('error', reject).listen(0, '127.0.0.1', resolve));
  return {origin: 'http://127.0.0.1:' + server.address().port, requests, prefs,
    close: () => new Promise(resolve => { server.close(resolve); server.closeAllConnections(); })};
}
module.exports = {startFixture};
