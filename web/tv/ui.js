/** @returns {HTMLElement} */
export function byId(id) {
  return document.getElementById(id);
}

export const isTV = () => !!window.webOSSystem || /Web0S|webOS/i.test(navigator.userAgent);

export function element(tag, className = '', text = '') {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  return node;
}

export function button(label, action, className = '', glyph = '') {
  const node = document.createElement('button');
  node.type = 'button';
  node.className = className;
  node.textContent = label;
  if (glyph) node.prepend(icon(glyph));
  node.onclick = action;
  return node;
}

export async function api(path, body = undefined, signal = undefined) {
  const response = await fetch('/api/tv/' + path, {
    method: body === undefined ? 'GET' : 'POST', signal,
    ...(body === undefined ? {} : {
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body), keepalive: true,
    }),
  });
  if (response.status === 429) throw Error('Two streams are already playing. Stop one and try again.');
  const data = await response.json();
  if (!response.ok || !data.ok) {
    throw Object.assign(Error(data.error || 'Unable to reach Spectre TV.'), {status: response.status});
  }
  return data;
}

export function time(seconds) {
  const n = Math.max(0, Math.floor(seconds || 0));
  const hrs = Math.floor(n / 3600);
  const mins = String(Math.floor(n / 60) % 60);
  return (hrs ? hrs + ':' + mins.padStart(2, '0') : mins) + ':' + String(n % 60).padStart(2, '0');
}

export function remainingTime(position, duration) {
  const total = Math.max(0, Number(duration) || 0);
  const pos = Math.max(0, Math.min(total, Number(position) || 0));
  return '-' + time(Math.max(0, total - pos));
}

export function formatRuntime(seconds) {
  const n = Number(seconds);
  if (!Number.isFinite(n) || n <= 0) return '';
  const totalMins = Math.max(1, Math.round(n / 60));
  const hrs = Math.floor(totalMins / 60);
  const mins = totalMins % 60;
  if (hrs && mins) return `${hrs}h ${mins}m`;
  return hrs ? `${hrs}h` : `${mins}m`;
}

function normalizeCodec(raw) {
  const clean = String(raw || '').trim();
  if (!clean) return '';
  const key = clean.toLowerCase().replace(/[\s._-]+/g, '');
  if (key === 'hevc' || key === 'h265' || key === 'hvc1' || key === 'hev1') return 'HEVC';
  if (key === 'h264' || key === 'avc' || key === 'avc1') return 'H.264';
  if (key === 'av1' || key === 'av01') return 'AV1';
  if (key === 'vp9') return 'VP9';
  return clean.toUpperCase();
}

function normalizeResolution(specs) {
  if (typeof specs.resolution === 'string' && specs.resolution.trim()) {
    const val = specs.resolution.trim();
    return /^2160p$/i.test(val) ? '4K' : val;
  }
  const h = Number(specs.height) || 0, w = Number(specs.width) || 0;
  if (h >= 2100 || w >= 3800) return '4K';
  if (h >= 1000 || w >= 1900) return '1080p';
  if (h >= 700 || w >= 1200) return '720p';
  return h > 0 ? 'SD' : '';
}

function normalizeAudio(specs) {
  if (typeof specs.channels === 'number' && Number.isFinite(specs.channels)) {
    if (specs.channels >= 8) return '7.1';
    if (specs.channels >= 6) return '5.1';
    if (specs.channels === 2) return '2.0';
    if (specs.channels === 1) return '1.0';
  }
  if (typeof specs.channels === 'string' && specs.channels.trim()) return specs.channels.trim();
  if (typeof specs.audio === 'string' && specs.audio.trim()) return specs.audio.trim();
  if (typeof specs.audio_codec === 'string' && specs.audio_codec.trim()) return specs.audio_codec.trim().toUpperCase();
  return '';
}

export function specPills(item) {
  const specs = item?.specs;
  if (!specs) return [];
  const raw = [];
  if (Array.isArray(specs)) {
    for (const entry of specs) {
      if (typeof entry === 'string' && entry.trim()) raw.push(entry.trim());
    }
  } else if (typeof specs === 'object') {
    const res = normalizeResolution(specs);
    if (res) raw.push(res);
    if (typeof specs.hdr === 'string' && specs.hdr.trim()) raw.push(specs.hdr.trim());
    else if (specs.hdr === true) raw.push('HDR');
    const codec = normalizeCodec(specs.video_codec || specs.video || specs.codec);
    if (codec) raw.push(codec);
    const audio = normalizeAudio(specs);
    if (audio) raw.push(audio);
    if (typeof specs.runtime === 'string' && specs.runtime.trim()) raw.push(specs.runtime.trim());
    else if (typeof specs.duration === 'number' && specs.duration > 0) raw.push(formatRuntime(specs.duration));
    else if (typeof specs.runtime === 'number' && specs.runtime > 0) raw.push(formatRuntime(specs.runtime * 60));
    else if (typeof item.duration === 'number' && item.duration > 0) raw.push(formatRuntime(item.duration));
  }
  const seen = new Set();
  const out = [];
  for (const label of raw) {
    const key = label.toLowerCase();
    if (!label || seen.has(key)) continue;
    seen.add(key);
    out.push(label);
    if (out.length >= 5) break;
  }
  return out;
}

export function cardBadge(item) {
  if (!item) return null;
  if (!item.ended && item.position > 0 && item.duration > item.position) {
    const left = formatRuntime(item.duration - item.position);
    if (left) return {label: left + ' left', tone: 'resume'};
  }
  if (item.media_type === 'tv' && item.count > 0) {
    return {label: item.count + ' ep.', tone: 'series'};
  }
  const res = specPills(item).find(pill => /^(?:4K|8K|1080p|720p|HDR|DV)/i.test(pill));
  if (res) return {label: res, tone: 'spec'};
  return null;
}

export function groupSeasons(episodes) {
  if (!Array.isArray(episodes) || !episodes.length) return [];
  const map = new Map();
  for (const ep of episodes) {
    const num = Number.isFinite(Number(ep?.season)) ? Number(ep.season) : 1;
    let bucket = map.get(num);
    if (!bucket) {
      bucket = {season: num, episodes: [], watched: 0, total: 0};
      map.set(num, bucket);
    }
    bucket.episodes.push(ep);
    bucket.total += 1;
    if (ep?.progress?.ended) bucket.watched += 1;
  }
  return Array.from(map.values()).sort((a, b) => a.season - b.season);
}

export function defaultSeason(seasons, item) {
  if (!Array.isArray(seasons) || !seasons.length) return null;
  const preferred = Number(item?.season);
  if (Number.isFinite(preferred) && seasons.some(s => s.season === preferred)) return preferred;
  return seasons[0].season;
}

export function resolveSkipMarker(pos, segments) {
  if (!segments || typeof segments !== 'object') return null;
  const checks = [
    {kind: 'intro', label: 'Skip Intro', marker: segments.intro},
    {kind: 'recap', label: 'Skip Recap', marker: segments.recap},
    {kind: 'credits', label: 'Skip Credits', marker: segments.outro || segments.credits},
  ];
  for (const {kind, label, marker} of checks) {
    if (marker && marker.start <= pos && pos < marker.end) {
      return {kind, label, end: marker.end};
    }
  }
  return null;
}

export function shouldShowNextEpisode(pos, duration, segments, nextEpisode) {
  if (!nextEpisode) return false;
  const credits = segments?.outro || segments?.credits;
  if (credits && credits.start <= pos && pos < credits.end) return true;
  return Number.isFinite(duration) && duration > 0 && pos >= 0 && (duration - pos) <= 20;
}

export function episode(item) {
  if (!item.episode) return '';
  return 'S' + String(item.season).padStart(2, '0') + ' · E' + String(item.episode).padStart(2, '0');
}

export function playLabel(item) {
  if (item.ended) return 'Play again';
  if (item.position) return 'Resume at ' + time(item.position);
  return 'Play';
}

export const controls = 'button:not(:disabled), input:not(:disabled), select:not(:disabled)';

/** Prefer controls in the same row or column before diagonal moves. */
export function nextFocus(boxes, active, direction) {
  const from = boxes[active];
  if (!from) return boxes.length ? 0 : -1;
  const horizontal = ['ArrowLeft', 'ArrowRight'].includes(direction);
  const sign = ['ArrowLeft', 'ArrowUp'].includes(direction) ? -1 : 1;
  const point = r => horizontal
    ? [r.left + r.width / 2, r.top + r.height / 2]
    : [r.top + r.height / 2, r.left + r.width / 2];
  const [origin, cross] = point(from);
  let best = Infinity, index = -1;
  boxes.forEach((r, i) => {
    const [pos, side] = point(r);
    const distance = (pos - origin) * sign;
    const perpendicular = Math.abs(side - cross);
    if (distance < 2 || (horizontal && perpendicular > Math.max(from.height, r.height) / 2)) return;
    const score = distance + 2 * perpendicular;
    if (score < best) { best = score; index = i; }
  });
  return index;
}

export function moveFocus(scope, direction) {
  const targets = Array.from(scope.querySelectorAll(controls)).filter(el => el.getClientRects().length);
  const index = nextFocus(targets.map(el => el.getBoundingClientRect()),
                          targets.indexOf(document.activeElement), direction);
  const target = targets[index];
  if (target) {
    target.focus({preventScroll: true});
    const inTrack = Boolean(target.closest?.('.track'));
    target.scrollIntoView({block: 'nearest', inline: inTrack ? 'center' : 'nearest'});
  }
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
  next: '<path fill="currentColor" d="m4 5 10 7-10 7z"/><path d="M18 5v14"/>',
  back: '<path d="M4 12h16M4 12l7-7M4 12l7 7"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
};

export function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', 'icon');
  const known = Object.hasOwn ? Object.hasOwn(icons, name) : Object.prototype.hasOwnProperty.call(icons, name);
  if (known) svg.innerHTML = icons[name];
  return svg;
}
