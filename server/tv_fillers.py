"""Which episodes of an anime are filler, and which scenes. Playback never waits for any of it.

The episodes come from Anime Filler List, one page per series. It counts them from the first to the last,
TMDB by season: the air dates prove that both count the same way, or the series gets no label at all.
The scenes come from Anime Skip, where viewers mark them by hand. Few episodes have them."""
import datetime
import difflib
import html
import logging
import math
import re
import threading
import time
import unicodedata

import requests

from . import core, tv_db
from .config import LANGUAGE

log = logging.getLogger('spectre.fillers')
GUIDE = 'https://www.animefillerlist.com/shows'
SCENES = 'https://api.anime-skip.com/graphql'
CLIENT = 'ZGfO0sMF3eCwLYf8yMSCJjlynwNGRXWE'      # The one Anime Skip publishes for everybody.
AGENT = {'User-Agent': 'Mozilla/5.0 (compatible; SpectreTV/1.0)'}
WEEK = 7 * 86400
PAUSE = 10                  # The delay its robots.txt asks for between two pages.
KINDS = {'filler': 'full', 'mixed_canon/filler': 'half'}
RETRY = 3600                # After a failure.
SHORTEST = 20               # Seconds. A shorter scene is not worth a button.
_lock = threading.Lock()
_running = {}


def plain(title):
    text = unicodedata.normalize('NFKD', (title or '').replace('×', 'x')).encode('ascii', 'ignore').decode()
    return re.sub(r'[^a-z0-9]+', ' ', text.lower()).strip()


def is_anime(raw):
    return core.settings.fillers and raw.get('original_language') == 'ja' and any(g.get('id') == 16 for g in raw.get('genres') or [])


def _page(url):
    with core.lock('filler-guide'):     # The delay holds for all our processes together.
        wait = PAUSE - (time.time() - tv_db.kv_get('filler_guide_asked', 0))
        if 0 < wait <= PAUSE:
            time.sleep(wait)
        tv_db.kv_set('filler_guide_asked', time.time())
        response = requests.get(url, headers=AGENT, timeout=(4, 15))
    response.raise_for_status()
    return response.text


def _index():
    """Every way the guide names a series, with its pages: {plain title: [slug, ...]}."""
    data = tv_db.cache_get('tmdb_cache', 'fillers:index')
    if data is None:
        data = {}
        try:
            for slug, name in re.findall(r'<a href="/shows/([a-z0-9-]+)"[^>]*>([^<]+)</a>', _page(GUIDE)):
                name = html.unescape(name)
                for title in (name, re.sub(r'\([^)]*\)', '', name), *re.findall(r'\(([^)]*)\)', name)):
                    known = data.setdefault(plain(title), [])
                    if slug not in known:
                        known.append(slug)
            if len(data) < 50:
                raise ValueError('unexpected index')
            tv_db.cache_set('tmdb_cache', 'fillers:index', data, WEEK)
        except Exception:
            data = tv_db.cache_get('tmdb_cache', 'fillers:index', allow_stale=True) or {}
            tv_db.cache_set('tmdb_cache', 'fillers:index', data, RETRY)
    if not data:
        raise ValueError('no index')
    return data


def parse(page):
    """{number: (kind or None, air date, title)} of a series."""
    found = {}
    for kinds, row in re.findall(r'<tr class="([^"]*)"[^>]*>(.*?)</tr>', page, re.S):
        number = re.search(r'class="Number">(\d+)<', row)
        if number:
            date = re.search(r'class="Date">(\d{4}-\d\d-\d\d)<', row)
            title = re.search(r'class="Title">(.*?)</td>', row, re.S)
            found[int(number[1])] = (
                next((KINDS[k] for k in kinds.split() if k in KINDS), None), date[1] if date else '',
                html.unescape(re.sub(r'<[^>]+>', '', title[1])).strip() if title else '')
    return found


def _apart(one, other):
    try:
        return abs((datetime.date.fromisoformat(one) - datetime.date.fromisoformat(other)).days)
    except (TypeError, ValueError):
        return None


def label(episodes, guide):
    """{'kinds': {'season:episode': kind}, 'numbers': {'season:episode': running number}} for the part of a series
    that both lists count alike. Between two episodes that agree on number and date nothing is missing or added, so
    a single wrong date there does no harm. After the last one that agrees nothing is known."""
    pairs = [(e, guide[n], n) for n, e in enumerate(episodes, 1) if n in guide]
    apart = [_apart(e['date'], g[1]) for e, g, _ in pairs]
    last = max((i for i, days in enumerate(apart) if days is not None and days <= 2), default=-1)
    dated = [days for days in apart[:last + 1] if days is not None]
    if not dated or len(dated) < min(3, len(pairs)) or sum(days <= 2 for days in dated) < .8 * len(dated):
        return {}
    proved = [(f"{e['season']}:{e['episode']}", g[0], n) for e, g, n in pairs[:last + 1]]
    return dict(kinds={at: k for at, k, _ in proved if k}, numbers={at: n for at, _, n in proved})


def _refresh(tmdb_id):
    from .tv_catalog import tmdb_get
    raw = tmdb_get(f'/tv/{tmdb_id}', {'language': 'en-US', 'append_to_response': 'alternative_titles'}, ttl=86400)
    known = {}
    if is_anime(raw):
        others = (raw.get('alternative_titles') or {}).get('results') or []
        titles = [raw.get('name'), raw.get('original_name'), *(a.get('title') for a in others)]
        index = _index()
        slugs = list(dict.fromkeys(s for t in titles if plain(t) for s in index.get(plain(t), ())))[:3]
        if slugs:
            episodes = [dict(season=s['season_number'], episode=e['episode_number'], date=e.get('air_date') or '')
                        for s in sorted(raw.get('seasons') or [], key=lambda s: s['season_number']) if s['season_number'] > 0
                        for e in sorted(tmdb_get(f"/tv/{tmdb_id}/season/{s['season_number']}", {'language': LANGUAGE},
                                                 ttl=43200).get('episodes') or [], key=lambda e: e['episode_number'])]
            for slug in slugs:
                known = label(episodes, parse(_page(f'{GUIDE}/{slug}')))
                if known:
                    break
    tv_db.cache_set('tmdb_cache', f'fillers:{tmdb_id}', known, WEEK)


def cached(tmdb_id):
    """What is known now, however old. None: never looked up."""
    if not core.settings.fillers:
        return {}
    return tv_db.cache_get('tmdb_cache', f'fillers:{tmdb_id}', allow_stale=True)


def _look_up(tmdb_id):
    store = f'fillers:{tmdb_id}'
    try:
        with core.lock('fillers'):
            if tv_db.cache_get('tmdb_cache', store) is not None:
                return                      # Another process was faster.
            try:
                _refresh(tmdb_id)
            except Exception as exc:
                log.info('No filler list tv=%s: %s', tmdb_id, type(exc).__name__)
                tv_db.cache_set('tmdb_cache', store, cached(tmdb_id) or {}, RETRY)
    finally:
        with _lock:
            _running.pop(tmdb_id, None)


def warm(tmdb_id, wait=0):
    """Refresh a missing or week-old guide. Only background tasks wait for it, never the episode list."""
    tmdb_id = int(tmdb_id)
    if tv_db.cache_get('tmdb_cache', f'fillers:{tmdb_id}') is not None:
        return
    with _lock:
        if tmdb_id not in _running:
            job = threading.Thread(target=_look_up, args=(tmdb_id,), daemon=True)
            _running[tmdb_id] = job
            job.start()
        job = _running[tmdb_id]
    if wait > 0:
        job.join(wait)


def kind(known, season, episode):
    return ((known or {}).get('kinds') or {}).get(f'{season}:{episode}')


def next_story(key, known, *, following):
    """The first episode after this one that is not filler from end to end."""
    for _ in range(150):
        found = following(key)
        if not found:
            return None
        key = (*key[:2], found['season'], found['episode'])
        if kind(known, *key[2:]) != 'full':
            return found
    return None


def runs(marks, duration):
    """[start, end] of the filler scenes. The title card and the break inside one belong to it."""
    marks = sorted(marks, key=lambda m: m[0])
    found, scene = [], None
    for i, (at, name) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else duration
        if name in ('Credits', 'New Credits', 'Mixed Credits', 'Preview'):
            break                # What follows is the end of the episode, which has a button of its own.
        if name == 'Filler':
            if scene:
                scene[1] = end
            else:
                scene = [max(0, at), end]
                found.append(scene)
        elif name not in ('Title Card', 'Transition', 'Branding'):
            scene = None
    return [[round(a, 2), round(b, 2)] for a, b in found if b - a >= SHORTEST]


def _ask(query, **variables):
    response = requests.post(SCENES, headers={**AGENT, 'X-Client-ID': CLIENT}, timeout=(4, 20),
                             json=dict(query=query, variables=variables))
    response.raise_for_status()
    found = next(iter((response.json().get('data') or {}).values()), None)
    if found is None:
        raise ValueError('no answer')
    return found


def ending(marks, duration):
    """A story after the credits, a preview only, or story mixed into the credits themselves."""
    ordered = sorted(marks)
    preview = next((at for at, name in reversed(ordered) if name == 'Preview'), None)
    if preview is not None and (not duration / 2 < preview < duration - 1 or
                                any(t > preview and kind != 'Branding' for t, kind in ordered)):
        preview = None
    for i, (at, name) in enumerate(ordered):
        if name not in ('Credits', 'New Credits', 'Mixed Credits') or not duration / 2 < at < duration:
            continue
        if name == 'Mixed Credits':
            return dict(start=at, end=duration, mixed=True, preview_start=preview)
        if i + 1 == len(ordered):
            return None
        back, kind = ordered[i + 1]
        if not at + 1 < back < duration - 1:
            return None
        if kind == 'Preview' and preview == back:
            return dict(start=at, end=back, preview_start=back)
        if kind in ('Canon', 'Must Watch'):
            # Keep later story too, even if there is a second break before it.
            stop = preview or duration
            if back + 1 < stop <= duration:
                return dict(start=at, end=back, scene_end=stop, preview_start=preview)
        return None
    if preview is not None:
        return dict(preview_start=preview)


def _marked(name):
    """One Anime Skip query for both filler and the return of the story after the credits."""
    found = []
    shows = _ask('query($s:String!){searchShows(search:$s,limit:10){id name}}', s=name)
    for show in [s for s in shows if plain(s['name']) == plain(name)][:3]:
        for e in _ask('query($i:ID!){findEpisodesByShowId(showId:$i){number absoluteNumber name baseDuration '
                      'timestamps{at type{name}}}}', i=show['id']):
            # An unknown boundary must never turn the following story into a filler scene.
            stamps = e.get('timestamps') or []
            if any(not isinstance(t, dict) or not isinstance(t.get('type'), dict) or not t['type'].get('name')
                   or not isinstance(t.get('at'), (int, float)) or not math.isfinite(t['at']) for t in stamps):
                continue
            marks = [(t['at'], t['type']['name']) for t in stamps]
            length, title = e.get('baseDuration') or 0, plain(e.get('name'))
            if not isinstance(length, (int, float)) or not math.isfinite(length) or length <= 0:
                continue
            marked = runs(marks, length)
            after = ending(marks, length)
            if (marked or after) and title and not re.fullmatch(r'episode \d+', title):
                found.append([title, e.get('absoluteNumber') or e.get('number'), length, marked, after])
    return found


def scenes(tmdb_id, season, episode, number):
    """The marked filler scenes of an episode and the length they were marked on. Its running number and its title
    must both be right: the two parts of a story have almost the same title, a remake has the same numbers."""
    from .tv_catalog import tmdb_get
    store = f'fillers:scenes:v3:{tmdb_id}'
    known = tv_db.cache_get('tmdb_cache', store)
    if known is None:
        with core.lock('filler-scenes'):
            known = tv_db.cache_get('tmdb_cache', store)
            if known is None:
                raw = tmdb_get(f'/tv/{tmdb_id}', {'language': 'en-US', 'append_to_response': 'alternative_titles'}, ttl=86400)
                try:
                    known = _marked(raw['name'])
                    tv_db.cache_set('tmdb_cache', store, known, WEEK)
                except Exception as exc:
                    log.info('No filler scenes tv=%s: %s', tmdb_id, type(exc).__name__)
                    known = tv_db.cache_get('tmdb_cache', store, allow_stale=True) or []
                    tv_db.cache_set('tmdb_cache', store, known, RETRY)
    known = [k for k in known if str(k[1]) == str(number)]
    if not known:
        return None
    listed = tmdb_get(f'/tv/{tmdb_id}/season/{season}', {'language': 'en-US'}, ttl=WEEK).get('episodes') or []
    title = plain(next((e.get('name') for e in listed if e.get('episode_number') == episode), ''))
    score, found = max(((difflib.SequenceMatcher(None, k[0], title).ratio(), k) for k in known), key=lambda pair: pair[0])
    if score < .8:
        return None
    result = dict(duration=found[2], scenes=found[3])
    if len(found) > 4 and found[4]:
        result['ending'] = found[4]
    return result


def fitting(marked, duration):
    """The scenes, when this file has the length they were marked on: another cut would hide the story."""
    length = marked.get('duration') if isinstance(marked, dict) else None
    if not isinstance(length, (int, float)) or not math.isfinite(length) or length <= 0:
        return []
    if not duration or abs(length - duration) > 2:
        return []
    return [dict(start=a, end=min(b, duration)) for a, b in marked['scenes'] if a < duration - SHORTEST]
