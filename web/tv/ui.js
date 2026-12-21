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
  if (!response.ok || !data.ok) throw Error(data.error || 'Unable to reach Spectre TV.');
  return data;
}

export function time(seconds) {
  const n = Math.max(0, Math.floor(seconds || 0));
  const hrs = Math.floor(n / 3600);
  const mins = String(Math.floor(n / 60) % 60);
  return (hrs ? hrs + ':' + mins.padStart(2, '0') : mins) + ':' + String(n % 60).padStart(2, '0');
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
    target.scrollIntoView({block: 'nearest', inline: 'nearest'});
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
  back: '<path d="M4 12h16M4 12l7-7M4 12l7 7"/>',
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
