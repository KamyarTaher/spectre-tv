"""TV catalog, live library state, personalized rows and search."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import copy
import datetime
import difflib
import functools
import hashlib
import json
import math
import os
import re
import threading
import time
import requests
from . import core, tv_db, tv_fillers, tv_library, tv_spotlights
from .config import LANGUAGE, LANG, REGION

TMDB_BASE = os.environ.get('SPECTRE_TMDB_URL', 'https://api.themoviedb.org/3')
TMDB_IMG = 'https://image.tmdb.org/t/p'
_TMDB_LOCAL = threading.local()
_HOME_CACHE = {}
_HOME_LOCK = threading.Lock()
_HOME_REFRESHING = set()
_VOCAB_LOCK = threading.Lock()
_VOCAB_BUILD = threading.Lock()
_VOCAB_CACHE = {}
VOCAB_TTL = 600
# A ranked search is kept without any live state: cards are rebuilt from it on every request.
SEARCH_TTL = 600
SEARCH_SCHEMA = 3
SEARCH_MEMORY = 128
_SEARCH_LOCK = threading.Lock()
_SEARCH_PLANS = OrderedDict()
_SEARCH_FLIGHTS = {}
_SEARCH_STATE = {'index': None, 'day': '', 'sig': '', 'prune': 0.0}
# Long-lived threads keep their TMDB connection open between two searches. A pool per request
# opened a new TLS session for every keystroke.
_SEARCH_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix='tv-search')
# Only the deployed API writes behind a response: tests tear their state directory down.
HOME_SCHEMA_VERSION = 11
_NON_SCRIPTED_GENRE_IDS = frozenset({10763, 10764, 10766, 10767})
HOME_FRESH_TTL = 180
HOME_STALE_TTL = 3600


def _tmdb_session():
    return core.http_session(_TMDB_LOCAL, pool=6)

MOVIE_GENRES = {
    28: 'Action', 12: 'Adventure', 16: 'Animation', 35: 'Comedy', 80: 'Crime',
    99: 'Documentary', 18: 'Drama', 10751: 'Family', 14: 'Fantasy',
    36: 'History', 27: 'Horror', 10402: 'Music', 9648: 'Mystery',
    10749: 'Romance', 878: 'Science fiction', 53: 'Thriller', 10752: 'War', 37: 'Western',
}
TV_GENRES = {
    10759: 'Action & Adventure', 16: 'Animation', 35: 'Comedy', 80: 'Crime',
    99: 'Documentary', 18: 'Drama', 10751: 'Family', 10762: 'Kids',
    9648: 'Mystery', 10765: 'Sci-Fi & Fantasy', 10768: 'War & Politics', 37: 'Western',
}

_norm = tv_library.norm
_fold = functools.lru_cache(maxsize=16384)(tv_library.norm)


def _tmdb_headers_params(api_key=None):
    key = (api_key or tv_db.get_secret('tmdb_api_key')).strip()
    if not key:
        raise ValueError('No TMDB key configured')
    if len(key) > 50 or key.startswith('eyJ'):
        return {'Authorization': f'Bearer {key}', 'Accept': 'application/json'}, {}
    return {'Accept': 'application/json'}, {'api_key': key}


def _tmdb_cache_key(path, params=None):
    p = dict(params or {})
    return path + '?' + '&'.join(f'{k}={p[k]}' for k in sorted(p))


def tmdb_get(path, params=None, ttl=21600, api_key=None, bypass_cache=False):
    p = dict(params or {})
    cache_key = _tmdb_cache_key(path, p)
    if not bypass_cache and not api_key:
        cached = tv_db.cache_get('tmdb_cache', cache_key)
        if cached is not None:
            return cached

    headers, auth_params = _tmdb_headers_params(api_key=api_key)
    req_params = {**auth_params, **p}

    def ask():
        return _tmdb_session().get(f'{TMDB_BASE}/{path.lstrip("/")}', headers=headers, params=req_params, timeout=(3, 6))

    try:
        try:
            r = ask()
            again = r.status_code >= 500
        except (requests.ConnectionError, requests.Timeout):
            again = True
        if again:
            time.sleep(.15)
            r = ask()
        if r.status_code == 401:
            raise PermissionError('Invalid TMDB key (401)')
        r.raise_for_status()
        data = r.json()
        if not api_key and ttl > 0:
            tv_db.cache_set('tmdb_cache', cache_key, data, ttl)
        return data
    except Exception as exc:
        if not api_key:
            stale = tv_db.cache_get('tmdb_cache', cache_key, allow_stale=True)
            if stale is not None:
                return stale
        if isinstance(exc, requests.RequestException):
            raise RuntimeError('TMDB is unavailable') from None
        raise


def test_tmdb_connection(api_key=None):
    try:
        key = (api_key or tv_db.get_secret('tmdb_api_key')).strip()
        mode = 'v4 Bearer' if (len(key) > 50 or key.startswith('eyJ')) else 'v3 API Key'
        data = tmdb_get('/configuration', api_key=key, bypass_cache=True)
        if 'images' in data:
            return {'ok': True, 'mode': mode, 'message': f'Connected to TMDB ({mode})'}
        return {'ok': False, 'message': 'Unexpected TMDB response'}
    except PermissionError:
        return {'ok': False, 'message': 'Invalid TMDB key'}
    except Exception:
        return {'ok': False, 'message': 'Could not connect to TMDB'}


def _get_live_downloads():
    active = tv_library.downloads()
    return {(r['media_type'], r['tmdb_id'], r['season'], r['episode']): r for r in active}, active


def _get_user_signals():
    with tv_db.tv_db() as c:
        wl = {(r['media_type'], int(r['tmdb_id'])): dict(r)
              for r in c.execute('SELECT * FROM watchlist ORDER BY added_at DESC').fetchall()}
        reacts = {(r['media_type'], int(r['tmdb_id'])): dict(r)
                  for r in c.execute('SELECT * FROM reactions ORDER BY updated_at DESC').fetchall()}
    return wl, reacts


def _build_taste_profile(library_index, reacts, watchlist):
    """Build genre affinity weights and top seed items from Spectre + user reactions."""
    genre_weights = {}
    name_to_ids = {}
    for gid, gname in {**MOVIE_GENRES, **TV_GENRES}.items():
        name_to_ids.setdefault(gname.lower(), []).append(gid)
    extra_map = {'science fiction': [878, 10765], 'fantasy': [14, 10765],
                 'action': [28, 10759], 'adventure': [12, 10759]}

    def add_genre_name(gname, w):
        gn = (gname or '').strip().lower()
        ids = extra_map.get(gn) or name_to_ids.get(gn) or []
        for gid in ids:
            genre_weights[gid] = genre_weights.get(gid, 0.0) + w

    seeds = []
    disliked = set()
    watched = library_index.get('watched') or set()

    for (mt, tid), r in reacts.items():
        rv = r['reaction']
        if rv == 'dislike':
            disliked.add((mt, tid))
            w = -3.0
        elif rv == 'love':
            w = 4.0
            seeds.append((10.0, mt, tid, r.get('title', ''), 'loved'))
        elif rv == 'like':
            w = 2.5
            seeds.append((7.0, mt, tid, r.get('title', ''), 'loved'))
        else:
            continue
        try:
            for gid in json.loads(r.get('genres_json') or '[]'):
                if isinstance(gid, int):
                    genre_weights[gid] = genre_weights.get(gid, 0.0) + w
        except ValueError:
            pass

    for item in library_index['items']:
        key = (item['media_type'], item['tmdb_id'])
        if not item['tmdb_id'] or key in disliked:
            continue
        played = item['played'] or key in watched
        # A file on the disk says little until somebody watches it.
        for g in item['genres']:
            add_genre_name(g, 2.2 if played else 0.4)
        score = (6.0 if played else 3.5) + (item['vote_average'] or 6.0) * 0.2
        seeds.append((score, *key, item['title'], 'played' if played else 'owned'))

    # Preserve taste signals for titles that have left the library.
    gone = [k for k in watched if k not in disliked and k not in library_index.get('by_tmdb', {})]
    for (mt, tid), raw in (_title_metadata(gone, offline=True) if gone else {}).items():
        for g in raw.get('genres') or []:
            genre_weights[g['id']] = genre_weights.get(g['id'], 0.0) + 2.2
        seeds.append((6.0 + (raw.get('vote_average') or 6.0) * 0.2, mt, tid, _titles(raw)[0], 'played'))

    for (mt, tid), w_item in watchlist.items():
        if (mt, tid) not in disliked:
            seeds.append((5.0, mt, tid, w_item.get('title', ''), 'listed'))

    # Deduplicate seeds keeping highest priority.
    best_seeds = {}
    for seed in seeds:
        k = seed[1:3]
        if k not in best_seeds or seed[0] > best_seeds[k][0]:
            best_seeds[k] = seed
    ordered_seeds = sorted(best_seeds.values(), key=lambda x: x[0], reverse=True)
    return {
        'genre_weights': genre_weights,
        'seeds': ordered_seeds[:6],
        'disliked': disliked,
    }


def _compute_match_score(genre_ids, vote_avg, profile):
    """How much a title suits this household: half its rating, half its genres. The same in every row."""
    score = 55.0
    if vote_avg:
        score += max(-20.0, min(20.0, (float(vote_avg) - 6.0) * 10.0))
    weights = profile['genre_weights']
    if genre_ids and weights:
        top = max(abs(v) for v in weights.values()) or 1.0
        score += max(-20.0, min(20.0, 20.0 * sum(weights.get(g, 0.0) for g in genre_ids) / len(genre_ids) / top))
    return int(max(30, min(98, round(score))))


def _img(path, size='w500'):
    return f'{TMDB_IMG}/{size}{path}' if path else ''


def _release_state(raw, media_type):
    current = datetime.date.today()
    today = current.isoformat()
    date = raw.get('release_date' if media_type == 'movie' else 'first_air_date') or ''
    planned = raw.get('status') in ('Planned', 'In Production')
    if media_type == 'tv':
        # Search/trending responses omit episode data. Absence of the field
        # there is different from an explicitly empty broadcast history.
        pending = (raw.get('number_of_episodes') == 0 or raw.get('aired_episodes_count') == 0
                   or ('last_episode_to_air' in raw and not raw['last_episode_to_air']))
        seasons = [s for s in raw.get('seasons') or [] if s.get('season_number') != 0]
        if seasons and all((s.get('air_date') or '') > today or s.get('episode_count') == 0 for s in seasons):
            pending = True
        # On the day of an episode TMDB still calls it the next one, and a new series planned. The date decides.
        if '' < ((raw.get('next_episode_to_air') or {}).get('air_date') or '') <= today:
            planned = pending = False
    else:
        pending = raw.get('status') == 'Post Production'
    return {
        'is_unreleased': bool(planned or pending or date > today),
        'in_theaters': media_type == 'movie' and (
            (current - datetime.timedelta(days=90)).isoformat() <= date <= today
        ),
    }


def _season_state(total, aired, ongoing=False):
    return {
        'total_episodes_count': total, 'aired_episodes_count': aired,
        'is_season_unreleased': aired == 0,
        'is_season_ongoing': aired > 0 and (aired < total or ongoing),
    }


def _season_summary(season, series):
    today = datetime.date.today().isoformat()
    number = season['season_number']
    upcoming = series.get('next_episode_to_air') or {}
    last = upcoming if '' < (upcoming.get('air_date') or '') <= today else series.get('last_episode_to_air') or {}
    count = season.get('episode_count') or 0
    aired = count
    if (season.get('air_date') or '') > today or _release_state(series, 'tv')['is_unreleased']:
        aired = 0
    elif number == last.get('season_number'):
        aired = min(count, last.get('episode_number') or 0)
    elif number > (last.get('season_number') or number) or not (season.get('air_date') or last):
        aired = 0
    return _season_state(count, aired, upcoming.get('season_number') == number)


def _apply_play(card, info):
    for field in ('resume_ticks', 'played_pct', 'remaining_min', 'played'):
        if field in info:
            card[field] = info[field]
    card['next_up'] = bool(info.get('next_up'))
    if card['next_up'] or not card.get('resume_ticks'):
        card.pop('remaining_min', None)
    if info.get('name') and card['media_type'] == 'tv':
        card['episode_name'] = info['name']
    if card['media_type'] == 'tv':
        s = info.get('season_number', info.get('season', 1))
        e = info.get('episode_number') or info.get('episode') or 1
        card.update(season_number=s, episode_number=e)
        card['episode_label'] = (f'Next · S{s:02d} E{e:02d}' if info.get('next_up') else f'S{s:02d} · E{e:02d}')
    state = 'resume' if card.get('resume_ticks') else 'ready'
    card['play'] = {'state': state if card.get('available') else 'unavailable'}
    return card


def _short_overview(text, limit=240):
    s = (text or '').strip()
    if len(s) <= limit:
        return s
    cut = s[:limit].rsplit(' ', 1)[0].rstrip(' ,;:-')
    return (cut or s[:limit]) + '…'


def _titles(raw):
    title = raw.get('title') or raw.get('name') or raw.get('original_title') or raw.get('original_name') or ''
    return title, raw.get('original_title') or raw.get('original_name') or title


def _normalize_tmdb_item(raw, media_type, ctx, rank=None):
    mt = raw.get('media_type') or media_type
    if mt not in ('movie', 'tv'):
        mt = 'tv' if raw.get('first_air_date') or raw.get('name') else 'movie'
    tid = int(raw['id'])
    title, orig_title = _titles(raw)
    rel_date = raw.get('release_date') or raw.get('first_air_date') or ''
    year = int(rel_date[:4]) if len(rel_date) >= 4 and rel_date[:4].isdigit() else None
    g_map = TV_GENRES if mt == 'tv' else MOVIE_GENRES
    g_ids = raw.get('genre_ids') or [g['id'] for g in (raw.get('genres') or []) if isinstance(g, dict)]
    g_names = ([g_map.get(g.get('id'), g['name']) for g in (raw.get('genres') or []) if isinstance(g, dict)]
               or [g_map[g] for g in g_ids if g in g_map])

    key = (mt, tid)
    local = ctx['library']['by_tmdb'].get(key)
    vote_avg = round(float(raw.get('vote_average') or 0), 1)
    match_score = _compute_match_score(g_ids, vote_avg, ctx['profile'])

    card = {
        'id': tid,
        'media_type': mt,
        'title': title,
        'original_title': orig_title,
        'overview': _short_overview(raw.get('overview')),
        'year': year,
        'release_date': rel_date,
        **_release_state(raw, mt),
        'runtime': raw.get('runtime') or (local or {}).get('runtime'),
        'seasons_count': raw.get('number_of_seasons'),
        'certification': _extract_certification(raw, mt) or _rating('', (local or {}).get('certification')),
        'vote_average': vote_avg,
        'genre_ids': g_ids,
        'genres': g_names[:3],
        'poster': _img(raw.get('poster_path'), 'w342'),
        'backdrop': _img(raw.get('backdrop_path'), 'w780'),
        'backdrop_hd': _img(raw.get('backdrop_path'), 'w1280'),
        'match_score': match_score,
    }
    if rank is not None:
        card['rank'] = rank
    if raw.get('last_air_date'):
        card['last_air_date'] = raw['last_air_date']
    return _overlay_card(card, ctx['library']['by_tmdb'], ctx['downloads'],
                         ctx['watchlist'], ctx['reactions'], ctx['library'])


def _normalize_local(item, ctx):
    mt = item['media_type']
    tid = item['tmdb_id']
    card = {
        'id': tid,
        'media_type': mt,
        'title': item['title'],
        'original_title': item['title'],
        'overview': _short_overview(item['overview']),
        'year': item['year'],
        'release_date': str(item['year'] or ''),
        'vote_average': item['vote_average'],
        'genre_ids': [],
        'genres': item['genres'][:3],
        'poster': '',
        'backdrop': '',
        'backdrop_hd': '',
        'match_score': _compute_match_score((), item['vote_average'], ctx['profile']),
        'runtime': item.get('runtime'),
        'certification': _rating('', item.get('certification')),
    }
    return _overlay_card(card, ctx['library']['by_tmdb'], ctx['downloads'],
                         ctx['watchlist'], ctx['reactions'], ctx['library'], loc_override=item)


def _pick_logo(images_obj, localized_title='', original_title=''):
    logos = (images_obj or {}).get('logos') or []
    if not logos:
        return ''
    lang_order = (LANG, 'en', None, '')
    for lang in lang_order:
        matches = [l for l in logos if l.get('iso_639_1') == lang and str(l.get('file_path', '')).endswith('.png')]
        if not matches:
            matches = [l for l in logos if l.get('iso_639_1') == lang]
        if matches:
            matches.sort(key=lambda l: (l.get('vote_count', 0) > 0, l.get('vote_average', 0), l.get('width', 0)), reverse=True)
            return _img(matches[0]['file_path'], 'w500')
    return _img(logos[0]['file_path'], 'w500')


def _overview(raw, media_type, tmdb_id):
    """Keep the same English fallback on the preview and the full detail."""
    if (raw.get('overview') or '').strip() or LANGUAGE == 'en-US':
        return raw.get('overview') or ''
    try:
        en = tmdb_get(f'/{media_type}/{tmdb_id}', {'language': 'en-US'}, ttl=43200)
        return en.get('overview') or ''
    except Exception:
        return ''


# TMDB only answers for the languages it is asked about. A film nobody dubbed has a trailer in its own.
_VIDEO_LANGUAGES = 'fr,en,it,es,de,pt,ja,ko,zh,cn,hi,sv,da,no,fi,is,nl,pl,cs,hu,ro,el,tr,ru,uk,ar,he,fa,th,id,vi,null'

_DETAIL_TMDB_PARAMS = {
    'language': LANGUAGE,
    'append_to_response': 'credits,videos,images,recommendations,similar,release_dates,content_ratings,external_ids',
    'include_image_language': f'{LANG},en,null' if LANG != 'en' else 'en,null',
    'include_video_language': ','.join(dict.fromkeys((LANG, *_VIDEO_LANGUAGES.split(',')))),
}


_PREVIEW_TMDB_PARAMS = {
    'language': LANGUAGE,
    'append_to_response': 'images,videos,release_dates,content_ratings',
    'include_image_language': f'{LANG},en,null' if LANG != 'en' else 'en,null',
    'include_video_language': ','.join(dict.fromkeys((LANG, *_VIDEO_LANGUAGES.split(',')))),
}


def get_preview(media_type, tmdb_id):
    """Only hydrate a focused card, not every title in the catalog.
    Reuse fresh full detail metadata from cache when already available."""
    if tmdb_id >= tv_library.LOCAL_ID or not tv_db.get_secret('tmdb_api_key'):
        local = tv_library.index()['by_tmdb'].get((media_type, tmdb_id)) or {}
        return dict(runtime=local.get('runtime'), overview=local.get('overview', ''), trailer_key='', trailer_keys=[])
    detail = tv_db.cache_get('tmdb_cache', _tmdb_cache_key(f'/{media_type}/{int(tmdb_id)}', _DETAIL_TMDB_PARAMS))
    if detail is None:
        detail = tmdb_get(f'/{media_type}/{tmdb_id}', _PREVIEW_TMDB_PARAMS, ttl=86400)
    title = detail.get('title') or detail.get('name')
    original = detail.get('original_title') or detail.get('original_name')
    trailers = _extract_trailers(detail.get('videos'), original=detail.get('original_language'))
    return {
        'logo': _pick_logo(detail.get('images'), title, original),
        'certification': _extract_certification(detail, media_type),
        'runtime': detail.get('runtime'), 'seasons_count': detail.get('number_of_seasons'),
        'overview': _overview(detail, media_type, tmdb_id),
        'trailer_key': trailers[0]['key'] if trailers else '',
        'trailer_keys': trailers,
        **_release_state(detail, media_type),
    }


def _enrich_hero(card):
    try:
        preview = get_preview(card['media_type'], card['id'])
        return {**card, **{k: v for k, v in preview.items() if v or k not in card}}
    except Exception:
        return card


def _rating(country, value):
    return str(value or '').strip().upper()


def _extract_certification(detail, media_type):
    if media_type == 'movie':
        rows = (detail.get('release_dates') or {}).get('results') or []
        rated = [(r.get('iso_3166_1'), rd.get('certification')) for r in rows for rd in r.get('release_dates') or []]
    else:
        rows = (detail.get('content_ratings') or {}).get('results') or []
        rated = [(r.get('iso_3166_1'), r.get('rating')) for r in rows]
    for country in (REGION, 'US'):
        for origin, value in rated:
            if origin == country and _rating(country, value):
                return _rating(country, value)
    return ''


def _extract_trailers(videos_obj, limit=6, original=''):
    """Prefer official trailers in the configured language, then in English, then in the film's own."""
    if not core.settings.trailers:
        return []
    vids = (videos_obj or {}).get('results') or []
    spoken = (LANG, 'en', '', str(original or '').lower())
    yt = [v for v in vids if v.get('site') == 'YouTube' and v.get('key') and str(v.get('iso_639_1') or '').lower() in spoken]
    if not yt:
        return []

    def rank(v):
        vtype = str(v.get('type') or '')
        lang = str(v.get('iso_639_1') or '').lower()
        official = bool(v.get('official'))
        if vtype == 'Trailer':
            t_score = 0
        elif vtype == 'Teaser':
            t_score = 2
        elif vtype == 'Clip':
            t_score = 4
        else:
            t_score = 5
        l_score = 0 if lang == LANG else (1 if lang == 'en' else 2)
        off_score = 0 if official else 1
        tier = (t_score + off_score, l_score)
        size = int(v.get('size') or 0)
        pub = str(v.get('published_at') or '')
        return (tier, -size, pub)

    ordered = sorted(yt, key=rank)
    seen = set()
    out = []
    for v in ordered:
        key = str(v['key']).strip()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append({
            'key': key,
            'lang': str(v.get('iso_639_1') or '').lower(),
            'type': str(v.get('type') or ''),
            'official': bool(v.get('official')),
            'name': str(v.get('name') or '')[:120],
        })
        if len(out) >= limit:
            break
    return out


def _title_metadata(keys, *, offline=False):
    """Read all cache hits on this thread. Only network misses need a worker pool."""
    paths = {k: f'/{k[0]}/{k[1]}' for k in keys if k[1] and k[1] < tv_library.LOCAL_ID}
    cached = tv_db.tmdb_many((path + f'?language={LANGUAGE}' for path in paths.values()), allow_stale=offline)
    data = {k: cached[path + f'?language={LANGUAGE}'] for k, path in paths.items()
            if path + f'?language={LANGUAGE}' in cached}
    missing = [k for k in paths if k not in data]
    if missing and not offline:
        def fetch(key):
            try:
                return tmdb_get(paths[key], {'language': LANGUAGE}, ttl=86400)
            except Exception:
                return None
        with ThreadPoolExecutor(max_workers=6) as pool:
            data.update((k, raw) for k, raw in zip(missing, pool.map(fetch, missing)) if raw)
    return data


def _context():
    local = tv_library.index()
    dl_map, active_dl = _get_live_downloads()
    wl, reacts = _get_user_signals()
    profile = _build_taste_profile(local, reacts, wl)
    return {
        'library': local,
        'downloads': dl_map,
        'active_downloads': active_dl,
        'watchlist': wl,
        'reactions': reacts,
        'profile': profile,
    }


def _filter_disliked(cards, ctx):
    disliked = ctx['profile']['disliked']
    return [c for c in cards if (c['media_type'], c['id']) not in disliked]


_MOVIE_GENRE_EXCLUSIONS = {
    35: '27,53,80,10752,99,16',   # Pure comedies: no horror, thriller, crime, war, doc, animation
    28: '16,99,10751',
    878: '16,99',
    53: '16,99,10751',
    27: '16,99,10751,35',
    16: '99',
}
_TV_GENRE_EXCLUSIONS = {
    35: '10767,10763,10764,10766,16,80,9648',
    18: '10767,10763,10764,10766,16,35',
    80: '10767,10763,10764,10766',
    10765: '10767,10763,10764,10766',
    16: '10767,10763,10764,10766',
}
_COMEDY_COMPAT_PRIMARY = {
    'movie': frozenset((10749, 10751, 10402, 12)),
    'tv': frozenset((10751, 10762)),
}
_MAX_ROW_PAGE = 15


def _filter_primary_genre(cards, gid, media_type='movie'):
    """A row holds the titles whose first genre is its own. Comedies also welcome, at the end,
    the romances, family and adventure films whose second genre is comedy."""
    compat = _COMEDY_COMPAT_PRIMARY.get(media_type, frozenset()) if gid == 35 else ()
    genres = [(card, (card.get('genre_ids') or [None])) for card in cards]
    return ([card for card, gids in genres if gids[0] == gid]
            + [card for card, gids in genres if gids[0] in compat and gids[1:2] == [gid]])


# A documentary about the subject stays in search, not in a family row.
_ADULT_TITLE_RE = re.compile(r'(?i)\b(?:x-rated|porn\w*|adult (?:movies?|films?)|erotic\w*)\b')


def _expandable_row_spec(row_id):
    """Map an expandable carousel row_id to its TMDB endpoint, params, and purity rules."""
    m = re.fullmatch(r'(?:genre-m|movie-g)-(\d+)', str(row_id or ''))
    if m:
        gid = int(m[1])
        params = {'with_genres': str(gid), 'sort_by': 'popularity.desc', 'vote_count.gte': 120}
        excl = _MOVIE_GENRE_EXCLUSIONS.get(gid)
        if excl:
            params['without_genres'] = excl
        return {'path': '/discover/movie', 'media_type': 'movie', 'params': params, 'primary_gid': gid}
    m = re.fullmatch(r'tv-g-(\d+)', str(row_id or ''))
    if m:
        gid = int(m[1])
        params = {'with_genres': str(gid), 'sort_by': 'popularity.desc', 'vote_count.gte': 80}
        excl = _TV_GENRE_EXCLUSIONS.get(gid)
        if excl:
            params['without_genres'] = excl
        return {'path': '/discover/tv', 'media_type': 'tv', 'params': params, 'primary_gid': gid}
    if row_id == 'trending-week':
        return {'path': '/trending/all/week', 'media_type': 'movie', 'params': {}}
    # /top_rated only asks for a few hundred votes: it opened on titles nobody here knows.
    if row_id == 'top-rated-movies':
        return {'path': '/discover/movie', 'media_type': 'movie',
                'params': {'sort_by': 'vote_average.desc', 'vote_count.gte': 3000, 'without_genres': '99'}}
    if row_id == 'top-rated-tv':
        return {'path': '/discover/tv', 'media_type': 'tv',
                'params': {'sort_by': 'vote_average.desc', 'vote_count.gte': 1500,
                           'without_genres': '10767,10763,10764,10766'}}
    if row_id == 'on-air':
        today = datetime.date.today()
        return {
            'path': '/discover/tv', 'media_type': 'tv',
            'params': {
                'air_date.gte': str(today - datetime.timedelta(days=14)),
                'air_date.lte': str(today + datetime.timedelta(days=7)),
                'without_genres': '10767,10763,10764,10766',
                'vote_count.gte': 40, 'sort_by': 'popularity.desc',
            },
        }
    if row_id == 'cult-tv-2000s':
        return {
            'path': '/discover/tv', 'media_type': 'tv',
            'params': {
                'first_air_date.gte': '2000-01-01', 'first_air_date.lte': '2009-12-31',
                'without_genres': '10767,10763,10764,10766,16',
                'vote_count.gte': 1000, 'vote_average.gte': 7.5, 'sort_by': 'vote_count.desc',
            },
        }
    if row_id == 'cult-tv-comedies':
        return {
            'path': '/discover/tv', 'media_type': 'tv', 'primary_gid': 35,
            'params': {
                'with_genres': '35',
                'first_air_date.gte': '1990-01-01', 'first_air_date.lte': '2015-12-31',
                'without_genres': '10767,10763,10764,10766,16,10759,10765',
                'vote_count.gte': 800, 'vote_average.gte': 7.5, 'sort_by': 'vote_count.desc',
            },
        }
    return None


def _fetch_expandable_cards(row_id, ctx, start_page=1, target=18, max_hops=3):
    """A clean batch for an expandable row: whole TMDB pages until target titles are in, so that
    the next page starts exactly where this one ends."""
    spec = _expandable_row_spec(row_id)
    if not spec:
        return [], start_page, False
    mt = spec['media_type']
    primary_gid = spec.get('primary_gid')
    page = max(1, int(start_page))
    seen = set()
    collected = []
    total_pages = _MAX_ROW_PAGE
    hops = 0
    while page <= min(_MAX_ROW_PAGE, total_pages) and hops < max_hops and len(collected) < target:
        hops += 1
        data = tmdb_get(spec['path'], {'language': LANGUAGE, **spec['params'], 'page': page}, ttl=21600)
        total_pages = int(data.get('total_pages') or page)
        raw_items = data.get('results') or []
        if not raw_items:
            page += 1
            break
        batch = []
        for raw in raw_items:
            if raw.get('media_type') == 'person':
                continue
            if not raw.get('poster_path') and not raw.get('backdrop_path'):
                continue
            card = _normalize_tmdb_item(raw, mt, ctx)
            key = (card['media_type'], card['id'])
            if key in seen or key in ctx['profile']['disliked']:
                continue
            if primary_gid == 99 and (not card['overview'] or _ADULT_TITLE_RE.search(
                    card['title'] + ' / ' + card['original_title'])):
                continue
            if _deferred_movie(card):
                continue
            if card['media_type'] == 'tv' and not _is_scripted_tv(card):
                continue
            seen.add(key)
            batch.append(card)
        if primary_gid is not None:
            batch = _filter_primary_genre(batch, primary_gid, mt)
        collected.extend(batch)
        page += 1
    if primary_gid is not None and len(collected) > 1:
        # Keep pure primary-genre titles at the front across multi-page hops too.
        collected = _filter_primary_genre(collected, primary_gid, mt)
    has_more = page <= min(_MAX_ROW_PAGE, total_pages)
    return collected, page, has_more


def get_row_page(row_id, page=2):
    """On-demand horizontal pagination for expandable genre and curated carousels."""
    if not tv_db.get_secret('tmdb_api_key'):
        raise PermissionError('TMDB key required')
    spec = _expandable_row_spec(row_id)
    if not spec:
        raise KeyError(row_id)
    p = max(1, min(_MAX_ROW_PAGE, int(page)))
    ctx = _context()
    items, next_page, has_more = _fetch_expandable_cards(row_id, ctx, start_page=p, target=12, max_hops=4)
    return {
        'row_id': row_id,
        'items': items,
        'page': p,
        'next_page': next_page,
        'has_more': has_more,
    }


def _trending_cards(path, media_type, ctx, limit=40):
    data = tmdb_get(path, {'language': LANGUAGE, 'region': REGION}, ttl=21600)
    cards = [_normalize_tmdb_item(raw, media_type, ctx) for raw in data.get('results') or []
             if raw.get('media_type') != 'person' and (raw.get('poster_path') or raw.get('backdrop_path'))]
    return _filter_disliked(cards, ctx)[:limit]


_LATIN_RE = re.compile(r'[A-Za-zÀ-ÿ]')


def _top10_series(ctx):
    """The ten series people watch this week: out, scripted, and with something to read in the selected language."""
    top, seen = [], set()
    for page in (1, 2):
        params = {'language': LANGUAGE, 'region': REGION, **({'page': page} if page > 1 else {})}
        for raw in tmdb_get('/trending/tv/week', params, ttl=21600).get('results') or []:
            if not raw.get('poster_path') and not raw.get('backdrop_path'):
                continue
            card = _normalize_tmdb_item(raw, 'tv', ctx)
            if (card['id'] not in seen and _is_scripted_tv(card) and not card['is_unreleased'] and card['overview']
                    and (LANG != 'en' or _LATIN_RE.search(card['title'])) and ('tv', card['id']) not in ctx['profile']['disliked']):
                seen.add(card['id'])
                top.append(dict(card, rank=len(top) + 1))
                if len(top) == 10:
                    return top
    return top


def _personalized_rows(ctx, media_filter=None):
    seeds = [s for s in ctx['profile']['seeds'] if s[2] < tv_library.LOCAL_ID and (not media_filter or s[1] == media_filter)]
    if not seeds:
        return None, []

    owned_played = {(i['media_type'], i['tmdb_id']) for i in ctx['library']['items'] if i['tmdb_id'] and i['played']}
    owned_played |= ctx['library'].get('watched') or set()
    agg_scores = {}
    agg_raw = {}
    because_rows = []

    def fetch_recs(seed):
        _, mt, tid, *_ = seed
        try:
            res = tmdb_get(f'/{mt}/{tid}/recommendations', {'language': LANGUAGE}, ttl=43200).get('results') or []
            if len(res) < 6:
                sim = tmdb_get(f'/{mt}/{tid}/similar', {'language': LANGUAGE}, ttl=43200).get('results') or []
                seen = {r['id'] for r in res}
                res.extend([r for r in sim if r['id'] not in seen])
            return seed, res
        except Exception:
            return seed, []

    with ThreadPoolExecutor(max_workers=4) as pool:
        seed_results = list(pool.map(fetch_recs, seeds[:4]))

    for seed, recs in seed_results:
        score_w, mt, tid, title, origin = seed
        why = {'loved': f'Because you liked {title}',
               'played': f'Because you watched {title}',
               'listed': f'{title} is on your list'}.get(origin)
        row_cards = []
        for idx, raw in enumerate(recs[:20]):
            if not raw.get('poster_path') and not raw.get('backdrop_path'):
                continue
            rmt = raw.get('media_type') or mt
            if media_filter and rmt != media_filter:
                continue
            key = (rmt, int(raw['id']))
            votes, rating = raw.get('vote_count') or 0, raw.get('vote_average') or 0
            if key in ctx['profile']['disliked'] or key in owned_played or votes < 120 or rating < 6:
                continue
            date = raw.get('release_date') or raw.get('first_air_date') or ''
            classic = votes >= 1500 and rating >= 7.5
            if date and date < '2000' and not classic:
                continue
            boost = max(1.0, (20 - idx) * 0.25) * (score_w / 6.0)
            if date >= '2018':
                boost *= 1.4
            if key in ctx['library']['by_tmdb']:
                boost *= 1.5
            agg_scores[key] = agg_scores.get(key, 0.0) + boost
            agg_raw[key] = (raw, rmt)
            row_cards.append((boost, _normalize_tmdb_item(raw, rmt, ctx)))
        row_cards = [card for _, card in sorted(row_cards, key=lambda pair: -pair[0])[:16]]
        if len(row_cards) >= 5 and len(because_rows) < 2 and title and why:
            because_rows.append({
                'id': f'because-{mt}-{tid}',
                'title': why,
                'style': 'landscape',
                'items': row_cards,
            })

    ranked = sorted(agg_scores.items(), key=lambda kv: kv[1], reverse=True)
    for_you = []
    for key, _ in ranked[:40]:
        raw, rmt = agg_raw[key]
        for_you.append(_normalize_tmdb_item(raw, rmt, ctx))

    rec_row = {
        'id': 'recommended-for-you',
        'title': 'Recommended for you',
        'style': 'landscape',
        'items': for_you,
    } if len(for_you) >= 4 else None

    return rec_row, because_rows


def _library_row(ctx, media_filter=None, *, all_titles=False, offline=False):
    items = [i for i in ctx['library']['items'] if not media_filter or i['media_type'] == media_filter]
    if not items:
        return None
    if not all_titles:
        items = items[:24]
    has_tmdb = not offline and bool(tv_db.get_secret('tmdb_api_key'))
    cards = []
    if has_tmdb:
        metadata = _title_metadata((i['media_type'], i['tmdb_id']) for i in items)
        def hydrate_local(it):
            if it['tmdb_id']:
                try:
                    raw = metadata[it['media_type'], it['tmdb_id']]
                    return _normalize_tmdb_item(raw, it['media_type'], ctx)
                except Exception:
                    pass
            return _normalize_local(it, ctx)
        cards = list(map(hydrate_local, items))
    else:
        cards = [_normalize_local(it, ctx) for it in items]
    return {
        'id': 'spectre-library',
        'title': 'In your library',
        'style': 'landscape',
        'items': cards,
    }


def _continue_row(ctx, library, *, offline=False, media_filter=None):
    parents = {(c['media_type'], c['id']): c for c in (library or {}).get('items', [])}
    disliked = (ctx.get('profile') or {}).get('disliked') or set()
    resumes = [(k, info) for k, info in ctx['library']['resumes']
               if (not media_filter or k[0] == media_filter) and k not in disliked]
    if not resumes:
        return None
    # Hydrate every resume title missing from `parents` (even if locally owned past
    # the first 24 items of _library_row) so cards never render pitch-black.
    missing = [key for key, _ in resumes if key not in parents]
    metadata = _title_metadata(missing, offline=offline)
    season_keys = [f'/tv/{key[1]}/season/{info.get("season_number") or 1}?language={LANGUAGE}'
                   for key, info in resumes if key[0] == 'tv' and not info.get('name')]
    season_meta = tv_db.tmdb_many(season_keys, allow_stale=True) if season_keys else {}
    cards = []
    for key, info in resumes:
        parent = parents.get(key)
        if not parent:
            raw = metadata.get(key)
            if raw:
                parent = _normalize_tmdb_item(raw, key[0], ctx)
            else:
                item = ctx['library']['by_tmdb'].get(key)
                if item:
                    parent = _normalize_local(item, ctx)
                else:
                    parent = _normalize_tmdb_item({'id': key[1], 'title': info.get('title', '')}, key[0], ctx)
            parents[key] = parent
        card = dict(parent)
        info_use = dict(info)
        if key[0] == 'tv' and not info_use.get('name'):
            s_num = info_use.get('season_number') or 1
            e_num = info_use.get('episode_number') or 1
            s_raw = season_meta.get(f'/tv/{key[1]}/season/{s_num}?language={LANGUAGE}') or {}
            ep_match = next((ep for ep in (s_raw.get('episodes') or []) if ep.get('episode_number') == e_num), None)
            if ep_match and ep_match.get('name'):
                info_use['name'] = ep_match['name']
        _apply_play(card, info_use)
        cards.append(card)
    if cards:
        return {'id': 'continue-watching', 'title': 'Continue Watching', 'style': 'landscape', 'items': cards}


def _watchlist_row(ctx, *, all_titles=False, offline=False):
    entries = list(ctx['watchlist'].values())
    if not all_titles:
        entries = entries[:24]
    if not entries:
        return None
    has_tmdb = not offline and bool(tv_db.get_secret('tmdb_api_key'))
    metadata = _title_metadata((e['media_type'], e['tmdb_id']) for e in entries) if has_tmdb else {}
    cards = []
    for e in entries:
        if has_tmdb:
            try:
                raw = metadata[e['media_type'], e['tmdb_id']]
                cards.append(_normalize_tmdb_item(raw, e['media_type'], ctx))
                continue
            except Exception:
                pass
        key = (e['media_type'], int(e['tmdb_id']))
        if key in ctx['library']['by_tmdb']:
            cards.append(_normalize_local(ctx['library']['by_tmdb'][key], ctx))
            continue
        card = _normalize_tmdb_item(dict(id=key[1], title=e['title']), key[0], ctx)
        card.update(poster=e['poster_path'], backdrop=e['backdrop_path'], backdrop_hd=e['backdrop_path'])
        cards.append(card)
    return {'id': 'my-list', 'title': 'My List', 'style': 'poster', 'items': cards} if cards else None


def _movie_sources():
    """Release windows, not upload dates. A new encode of an old film is not a premiere."""
    today = datetime.date.today()
    since = str(today - datetime.timedelta(days=90))
    # TMDB release types 4 and 5 are digital and physical. Include all SVOD
    # providers in the current catalogue region, including streaming originals.
    common = {'region': REGION, 'sort_by': 'popularity.desc'}
    feeds = (
        ('/trending/movie/week', {}),
        ('/discover/movie', {**common, 'with_release_type': '4|5', 'release_date.gte': since, 'release_date.lte': str(today)}),
        ('/discover/movie', {**common, 'watch_region': REGION, 'with_watch_monetization_types': 'flatrate',
                             'primary_release_date.gte': since, 'primary_release_date.lte': str(today)}),
        ('/movie/now_playing', {'region': REGION}),
        ('/movie/upcoming', {'region': REGION}),
    )

    def fetch(feed):
        path, params = feed
        try:
            return tmdb_get(path, {'language': LANGUAGE, 'region': REGION, **params}, ttl=21600).get('results') or []
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=5) as pool:
        return list(pool.map(fetch, feeds))


def _on_video():
    """Films out on disc, for sale or on a streaming service. Without this a recent film counts as still in theaters."""
    _, digital, streaming, _, _ = _movie_sources()
    return {int(r['id']) for r in (*digital, *streaming)}


def _unique_movies(*groups):
    seen = set()
    for group in groups:
        for film in group:
            if film['id'] not in seen:
                seen.add(film['id'])
                yield film


def _deferred_movie(card):
    return (card.get('media_type') == 'movie' and not card.get('available') and
            (card.get('is_unreleased') or card.get('in_theaters') or card.get('awaiting_video')))


_NON_SCRIPTED_TV_RE = re.compile(r'(?i)\b(?:wrestling|wwe|aew|ufc|smackdown|monday night raw)\b')


def _upcoming_series_top10(ctx, days=15):
    """Top 10 most anticipated series premiering or returning in the next 15 days."""
    today = datetime.date.today()
    start = str(today + datetime.timedelta(days=1))
    end = str(today + datetime.timedelta(days=days))
    # Exclude Talk (10767), News (10763), Reality (10764), Soap (10766).
    base = {'language': LANGUAGE, 'sort_by': 'popularity.desc', 'without_genres': '10767,10763,10764,10766'}
    feeds = (
        ('premiere', '/discover/tv', {
            **base, 'first_air_date.gte': start, 'first_air_date.lte': end,
        }),
        ('returning', '/discover/tv', {
            **base, 'air_date.gte': start, 'air_date.lte': end,
            'first_air_date.gte': '2018-01-01',
            'watch_region': REGION, 'with_watch_monetization_types': 'flatrate',
            'vote_count.gte': 80,
        }),
    )

    def fetch(spec):
        kind, path, params = spec
        try:
            return kind, tmdb_get(path, params, ttl=21600).get('results') or []
        except Exception:
            return kind, []

    with ThreadPoolExecutor(max_workers=2) as pool:
        fetched = list(pool.map(fetch, feeds))

    scored = {}
    for kind, items in fetched:
        for raw in items:
            if not raw.get('poster_path') and not raw.get('backdrop_path'):
                continue
            name = str(raw.get('name') or raw.get('original_name') or '')
            if _NON_SCRIPTED_TV_RE.search(name):
                continue
            tid = int(raw.get('id') or 0)
            if not tid or ('tv', tid) in ctx['profile']['disliked']:
                continue
            first_air = str(raw.get('first_air_date') or '')
            is_premiere = kind == 'premiere' or (start <= first_air <= end)
            pop = float(raw.get('popularity') or 0.0)
            # Filter unlocalized zero-hype premiere stubs unless popularity is already high.
            if is_premiere and not (raw.get('overview') or '').strip() and pop < 15.0:
                continue
            votes = int(raw.get('vote_count') or 0)
            lang = str(raw.get('original_language') or '').lower()
            lang_mult = 1.15 if lang in (LANG, 'en') else 0.72
            # Major brand-new premieres lack cumulative vote_count before launch;
            # promote high-anticipation premieres (pop >= 10) above ongoing returning episodes.
            tier = 1 if (is_premiere and pop >= 10.0) else 0
            score = pop * (2.5 if is_premiere else 1.0) * lang_mult + min(votes, 4000) * 0.015
            rank_key = (tier, score)
            prev = scored.get(tid)
            if prev is None or rank_key > prev[0]:
                scored[tid] = (rank_key, is_premiere, raw)

    ranked = sorted(scored.values(), key=lambda entry: entry[0], reverse=True)[:10]
    metadata = _title_metadata([('tv', int(raw['id'])) for _, is_premiere, raw in ranked if not is_premiere])
    out = []
    for idx, (_, is_premiere, raw) in enumerate(ranked, 1):
        card = _normalize_tmdb_item(raw, 'tv', ctx)
        card['rank'] = idx
        returns = ((metadata.get(('tv', card['id'])) or {}).get('next_episode_to_air') or {}).get('air_date') or ''
        if start <= returns <= end:
            card['next_air_date'] = returns
        out.append(card)
    return out


def _extract_earliest_home_release(rd):
    dates = [
        (x.get('release_date') or '')[:10]
        for entry in ((rd or {}).get('results') or [])
        if entry.get('iso_3166_1') in (None, REGION)
        for x in (entry.get('release_dates') or [])
        if x.get('type') in (4, 5) and len((x.get('release_date') or '')[:10]) == 10
    ]
    return min(dates) if dates else ''


def _earliest_home_release_date(tmdb_id):
    """Return the earliest regional Digital (4) or Physical (5) release date YYYY-MM-DD from TMDB, or ''."""
    try:
        rd = tmdb_get(f'/movie/{int(tmdb_id)}/release_dates', {}, ttl=43200)
    except Exception:
        return ''
    return _extract_earliest_home_release(rd)


def _upcoming_movies_top10(ctx, days=15):
    """Top 10 movies hitting Digital / Streaming / Blu-ray for the FIRST time soon (not already out digitally)."""
    today = datetime.date.today()
    start = str(today + datetime.timedelta(days=1))
    near_end = str(today + datetime.timedelta(days=days))
    wide_end = str(today + datetime.timedelta(days=max(days, 30)))
    min_year_date = str(today - datetime.timedelta(days=400))
    feeds = (
        (REGION, '/discover/movie', {
            'language': LANGUAGE, 'region': REGION, 'with_release_type': '4|5',
            'release_date.gte': start, 'release_date.lte': wide_end,
            'sort_by': 'popularity.desc', 'without_genres': '99',
        }),
    )

    def fetch(spec):
        reg, path, params = spec
        try:
            return reg, tmdb_get(path, params, ttl=21600).get('results') or []
        except Exception:
            return reg, []

    with ThreadPoolExecutor(max_workers=2) as pool:
        fetched = list(pool.map(fetch, feeds))

    candidates = {}
    for reg, items in fetched:
        for raw in items:
            if not raw.get('poster_path') and not raw.get('backdrop_path'):
                continue
            tid = int(raw.get('id') or 0)
            if not tid or ('movie', tid) in ctx['profile']['disliked']:
                continue
            rdate = str(raw.get('release_date') or '')
            if rdate and rdate < min_year_date:
                continue  # Ignore old catalog Blu-ray reissues.
            pop = float(raw.get('popularity') or 0.0)
            votes = int(raw.get('vote_count') or 0)
            if pop < 2.5 and votes < 20:
                continue
            if not (raw.get('overview') or '').strip() and pop < 15.0:
                continue
            card = _normalize_tmdb_item(raw, 'movie', ctx)
            if card.get('available'):
                continue
            lang = str(raw.get('original_language') or '').lower()
            lang_mult = 1.15 if lang in (LANG, 'en') else 0.8
            reg_mult = 1.2 if reg == REGION else 1.0
            score = pop * reg_mult * lang_mult + min(votes, 6000) * 0.008
            prev = candidates.get(tid)
            if prev is None or score > prev[0]:
                candidates[tid] = (score, card)

    top_cands = sorted(candidates.items(), key=lambda kv: kv[1][0], reverse=True)[:32]
    rd_keys = {tid: f'/movie/{int(tid)}/release_dates?' for tid, _ in top_cands}
    cached_rd = tv_db.tmdb_many(rd_keys.values())
    first_dates = {}
    missing_tids = []
    for tid, _ in top_cands:
        rd = cached_rd.get(rd_keys[tid])
        if rd is not None:
            first_dates[tid] = _extract_earliest_home_release(rd)
        else:
            missing_tids.append(tid)
    if missing_tids:
        with ThreadPoolExecutor(max_workers=6) as pool:
            first_dates.update(zip(missing_tids, pool.map(_earliest_home_release_date, missing_tids)))

    verified = []
    for tid, (score, card) in top_cands:
        earliest = first_dates.get(tid) or ''
        if not earliest or not (start <= earliest <= wide_end):
            continue
        in_near = earliest <= near_end
        verified.append((in_near, score, earliest, card))

    verified.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)
    out = []
    for idx, (_, _, earliest, card) in enumerate(verified[:10], 1):
        c = dict(card, rank=idx, release_date=earliest, awaiting_video=True)
        out.append(c)
    return out


def _is_scripted_tv(card):
    if set(card.get('genre_ids') or ()) & _NON_SCRIPTED_GENRE_IDS:
        return False
    return not (_NON_SCRIPTED_TV_RE.search(card.get('title') or '')
                or _NON_SCRIPTED_TV_RE.search(card.get('original_title') or ''))


def _just_dropped_series(ctx, days=14):
    today = datetime.date.today()
    raw = tmdb_get('/discover/tv', {
        'language': LANGUAGE, 'air_date.gte': str(today - datetime.timedelta(days=days)),
        'air_date.lte': str(today), 'sort_by': 'popularity.desc',
        'without_genres': '10767,10763,10764,10766',
    })
    cards = [_normalize_tmdb_item(r, 'tv', ctx) for r in raw.get('results') or [] if r.get('poster_path')]
    return _filter_disliked([c for c in cards if _is_scripted_tv(c)], ctx)


def _movie_rows(ctx, *, return_cached=False):
    trending, digital, streaming, cinemas, upcoming = _movie_sources()

    def cards(raw):
        return [_normalize_tmdb_item(r, 'movie', ctx) for r in raw
                if (r.get('poster_path') or r.get('backdrop_path')) and
                ('movie', int(r['id'])) not in ctx['profile']['disliked']]

    out = {int(r['id']) for r in (*digital, *streaming)}
    ranked, digital, streaming, cinemas, upcoming = map(cards, (trending, digital, streaming, cinemas, upcoming))
    # A classic comes out on disc again and again. That is no premiere.
    recent = str(datetime.date.today() - datetime.timedelta(days=400))
    video = [c for c in _unique_movies(streaming, digital) if (c.get('release_date') or '') >= recent]
    popular = [c for c in ranked if c['id'] in out or not _deferred_movie(c)]
    top = list(_unique_movies(popular, video))[:10]
    top = [dict(c, rank=n) for n, c in enumerate(top, 1)]
    in_cinemas = {c['id'] for c in cinemas}
    future, waiting = [], []
    for c in _unique_movies(ranked, upcoming, cinemas, streaming, digital):
        if c.get('available') or c['id'] in out:
            continue
        if c.get('is_unreleased'):
            future.append(c)
        elif _deferred_movie(c) or c['id'] in in_cinemas:
            waiting.append(dict(c, awaiting_video=True))
    # Keep room for future favourites even when there are many theatrical releases.
    later = list(_unique_movies(waiting[:4], future[:6], waiting[4:], future[6:]))[:24]
    result = (
        {'id': 'new-on-video', 'title': 'New movies', 'style': 'landscape', 'items': video[:40]},
        {'id': 'top10-movies', 'title': 'Top 10 movies', 'style': 'top10', 'items': top},
        {'id': 'coming-to-video', 'title': 'Coming soon and in theaters', 'style': 'poster', 'items': later},
    )
    if return_cached:
        return (*result, popular)
    return result


def _filter_movie_rows(rows, waiting_ids=None):
    later = next((r for r in rows if r and r['id'] == 'coming-to-video'), None)
    waiting = set(waiting_ids or ())
    if later:
        waiting.update(c['id'] for c in later['items'])
    out = _on_video()
    for row in rows:
        if not row or row['id'] in ('coming-to-video', 'top10-upcoming-movies', 'continue-watching', 'my-list', 'spectre-library', 'loved'):
            continue
        row['items'] = [c for c in row['items'] if c['media_type'] != 'movie' or
                        c['id'] in out or (not _deferred_movie(c) and c['id'] not in waiting)]


# These rows draw from the same few feeds. The others promise a complete list.
_SPREAD_ROWS = frozenset(('new-on-video', 'popular-movies', 'recommended-for-you', 'trending-week', 'popular-series'))


def _spread_rows(rows, size=18, floor=10):
    """Leave out of a promotional row what one of the three rows above already shows, or a ranking
    or a "Parce que" row within the next three, unless it would hold fewer than ten titles."""
    titles = lambda group: {(c['media_type'], c['id']) for row in group for c in row['items']}
    rows = [row for row in rows if row]
    for i, row in enumerate(rows):
        if row['id'] in _SPREAD_ROWS:
            shown = titles(rows[max(0, i - 3):i]) | titles(
                r for r in rows[i + 1:i + 4] if r['id'].startswith(('top10-', 'because-')))
            fresh = [c for c in row['items'] if (c['media_type'], c['id']) not in shown]
            again = [c for c in row['items'] if (c['media_type'], c['id']) in shown]
            row['items'] = fresh[:size] + again[:max(0, floor - len(fresh))]
    return rows


def _home_snap_gen():
    try:
        return int(tv_db.kv_get('home_snap_gen', 0) or 0)
    except Exception:
        return 0


def invalidate_home_cache():
    tv_library.invalidate_index()
    db_key = str(tv_db.db_path())
    with _HOME_LOCK:
        for k in [k for k in _HOME_CACHE if k[0] == db_key]:
            del _HOME_CACHE[k]
    try:
        with tv_db.tv_db() as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute("SELECT value FROM kv WHERE key='home_snap_gen'").fetchone()
            nxt = (int(json.loads(row[0])) if row else 0) + 1
            c.execute("INSERT OR REPLACE INTO kv (key, value, updated) VALUES ('home_snap_gen', ?, ?)",
                      (json.dumps(nxt), time.time()))
    except Exception:
        pass


def _home_fingerprint():
    today = datetime.date.today().isoformat()
    with tv_db.tv_db() as c:
        row = c.execute('''SELECT
            (SELECT COALESCE(value, '0') FROM kv WHERE key='home_snap_gen'),
            (SELECT COUNT(*) FROM watchlist),
            (SELECT COALESCE(MAX(added_at), 0) FROM watchlist),
            (SELECT COUNT(*) FROM reactions),
            (SELECT COALESCE(MAX(updated_at), 0) FROM reactions),
            (SELECT COALESCE(GROUP_CONCAT(key || '=' || value, '|'), '') FROM (SELECT key, value FROM tv_prefs ORDER BY key))
        ''').fetchone()
        return (HOME_SCHEMA_VERSION, LANGUAGE, core.settings.trailers, today, *(tuple(row) if row else ()))


def slice_home(data, offset=0, limit=None):
    """Return a shallow sliced copy of a home payload without mutating cached data."""
    all_rows = data.get('rows') or []
    total_rows = len(all_rows)
    off = max(0, int(offset or 0))
    lim = None if limit is None else max(1, min(50, int(limit)))
    sliced = list(all_rows[off:] if lim is None else all_rows[off:off + lim])
    out = dict(data)
    out['rows'] = sliced
    out['total_rows'] = total_rows
    out['has_more'] = (off + len(sliced)) < total_rows
    if off > 0:
        out['hero'] = []
        out.pop('spotlight', None)
        out.pop('spotlight_clock', None)
    return out


def _clone_home(data):
    out = dict(data)
    if 'hero' in out:
        out['hero'] = [dict(c) for c in (out['hero'] or ())]
    if 'rows' in out:
        out['rows'] = [
            dict(r, items=[dict(c) for c in (r.get('items') or ())])
            for r in (out['rows'] or ())
        ]
    return out


def _overlay_card(card, by_tmdb, dl_map, wl, reacts, local, *, loc_override=None):
    mt = card.get('media_type')
    tid = card.get('id')
    if not mt or not tid:
        return _apply_play(card, loc_override.get('target', loc_override)) if loc_override else card
    key = (mt, int(tid))
    loc = loc_override if loc_override is not None else by_tmdb.get(key)
    target = (loc or {}).get('target') or {}
    dl = dl_map.get((*key, target.get('season_number', 0), target.get('episode_number', 0))) or {}
    card.update(status='downloading' if dl else 'available' if loc else 'none',
                download_progress=dl.get('progress', 0), download_speed=dl.get('speed', 0),
                download_eta=dl.get('eta', 0))
    if loc and not dl:
        frame = f"/api/tv/frame/{mt}-{tid}-{target.get('season_number', 0)}-{target.get('episode_number', 0)}"
        for field in ('poster', 'backdrop', 'backdrop_hd'):
            if not card.get(field):
                card[field] = frame
    card['available'] = bool(loc)
    card['in_library'] = bool(loc)
    for stale in ('played', 'remaining_min'):
        card.pop(stale, None)
    card['resume_ticks'] = loc.get('resume_ticks', 0) if loc and mt == 'movie' else 0
    card['played_pct'] = loc.get('played_pct', 0) if loc and mt == 'movie' else 0
    card['in_watchlist'] = key in wl
    card['reaction'] = (reacts.get(key) or {}).get('reaction')
    prog_t = (local.get('progress_targets') or {}).get(key) if isinstance(local, dict) else None
    _apply_play(card, (loc or {}).get('target') or prog_t or loc or dl or {})
    if isinstance(local, dict) and (key in (local.get('watched') or ()) or
            (*key, card.get('season_number'), card.get('episode_number')) in (local.get('watched_episodes') or ())):
        card['played'] = True
    returns = (local.get('next_air_dates') or {}).get(key) if isinstance(local, dict) else None
    if returns:
        card['next_air_date'] = returns
    elif card.get('next_air_date', '') <= datetime.date.today().isoformat():
        card.pop('next_air_date', None)  # The day has come since this row was built.
    return card


def _overlay_live_state(data, tab, offset=None, limit=None):
    """Apply current library and household state to cached rows."""
    sliced = offset is not None or limit is not None
    if not data.get('configured', {}).get('tmdb'):
        out = _clone_home(data)
        return slice_home(out, offset=offset or 0, limit=limit) if sliced else out
    out = dict(data)
    local = tv_library.index()
    dl_map, active_dl = _get_live_downloads()
    wl, reacts = _get_user_signals()
    by_tmdb = local['by_tmdb']

    # Only the selected row/card dictionaries change. Skip the old resume row altogether.
    base_rows = [r for r in (out.get('rows') or [])
                 if r and r.get('id') != 'continue-watching' and r.get('items')]
    mf = 'movie' if tab == 'movies' else ('tv' if tab == 'series' else None)
    disliked = {k for k, r in reacts.items() if r.get('reaction') == 'dislike'}
    resume_entries = ([(k, info) for k, info in local['resumes']
                       if (not mf or k[0] == mf) and k not in disliked]
                      if tab in ('home', 'movies', 'series') else [])
    has_resume = bool(resume_entries)
    total_rows = len(base_rows) + (1 if has_resume else 0)

    if sliced:
        off = max(0, int(offset or 0))
        lim = None if limit is None else max(1, min(50, int(limit)))
        end = total_rows if lim is None else min(total_rows, off + lim)
        need_resume = has_resume and off == 0 and end > 0
        if has_resume:
            base_start = max(0, off - 1)
            base_end = max(0, end - 1)
        else:
            base_start = off
            base_end = end
        selected_raw = base_rows[base_start:base_end]
    else:
        off = 0
        need_resume = has_resume
        selected_raw = base_rows

    rows = [dict(r, items=[_overlay_card(dict(c), by_tmdb, dl_map, wl, reacts, local)
                           for c in r['items']])
            for r in selected_raw]

    if need_resume:
        lib_row = next((r for r in rows if r.get('id') == 'spectre-library'), None)
        if lib_row is None:
            raw_lib = next((r for r in base_rows if r.get('id') == 'spectre-library'), None)
            if raw_lib:
                resume_keys = {k for k, _ in resume_entries}
                lib_row = {
                    'id': 'spectre-library',
                    'items': [
                        _overlay_card(dict(c), by_tmdb, dl_map, wl, reacts, local)
                        for c in (raw_lib.get('items') or [])
                        if c.get('id') and (c.get('media_type'), int(c['id'])) in resume_keys
                    ],
                }
        live_ctx = {'library': local, 'downloads': dl_map, 'active_downloads': active_dl,
                    'watchlist': wl, 'reactions': reacts,
                    'profile': {'genre_weights': {}, 'seeds': [], 'disliked': disliked}}
        resume = _continue_row(live_ctx, lib_row, offline=True, media_filter=mf)
        if resume:
            rows.insert(0, resume)

    if off == 0 and rows:
        prev_hero = (out.get('hero') or [None])[0]
        top_card = rows[0]['items'][0]
        if prev_hero and (prev_hero.get('media_type'), prev_hero.get('id')) == (top_card.get('media_type'), top_card.get('id')):
            for field in ('logo', 'tagline', 'overview', 'runtime', 'seasons_count', 'certification', 'trailer_key', 'trailer_keys'):
                if field in prev_hero:
                    top_card[field] = prev_hero[field]
        # A changed hero without a logo is enriched by /preview on focus. Never
        # hold an otherwise warm response behind a remote TMDB request.
        out['hero'] = rows[0]['items'][:1]
    else:
        out['hero'] = []

    out['rows'] = rows
    out['active_downloads'] = active_dl
    if sliced:
        out['total_rows'] = total_rows
        out['has_more'] = (off + len(rows)) < total_rows
    return out


def get_home(tab='home', offset=None, limit=None):
    try:
        data = _browse_snapshot(tab, offset, limit)
    except (OSError, RuntimeError):
        data = _build_home(tab, offline=True)
        if offset is not None or limit is not None:
            data = slice_home(data, offset=offset or 0, limit=limit)
    if tab == 'home' and not offset:
        try:
            event = home_spotlight(data)
            if event:
                return {**data, **event}
        except Exception:
            # Optional editorial content must never fail a successful catalog read.
            pass
    return data


def _warm_spotlight(key):
    try:
        if not core.stream_active() and tv_db.get_secret('tmdb_api_key'):
            with core.lock(f'spotlight-{key[0]}-{key[1]}'):
                detail_metadata(*key)
    except Exception:
        pass


def _schedule_spotlight(key):
    token = (str(tv_db.db_path()), 'spotlight', *key)
    with _HOME_LOCK:
        if token in _HOME_REFRESHING:
            return
        _HOME_REFRESHING.add(token)

    def run():
        try:
            _warm_spotlight(key)
        finally:
            with _HOME_LOCK:
                _HOME_REFRESHING.discard(token)

    threading.Thread(target=run, daemon=True).start()


def _upgrade_spotlight_art(card, raw=None):
    """Use TMDB originals only for the premiere. Leave shelf and external art alone."""
    raw = raw or {}
    path = raw.get('backdrop_path') or card.get('backdrop_path')
    if not path:
        prefix = f'{TMDB_IMG}/w1280'
        for field in ('backdrop_hd', 'backdrop'):
            url = card.get(field) or ''
            if url.startswith(prefix + '/'):
                path = url[len(prefix):]
                break
    if path and path.startswith('/'):
        card['backdrop'] = _img(path, 'w1280')
        card['backdrop_hd'] = _img(path, 'original')
    logo = card.get('logo') or _pick_logo(raw.get('images'), card.get('title'), card.get('original_title'))
    if logo.startswith(f'{TMDB_IMG}/w500/'):
        # TMDB serves a PNG rendition of vector logos under the same image ID.
        original = logo.replace('/t/p/w500/', '/t/p/original/', 1)
        card['logo'] = original[:-4] + '.png' if original.endswith('.svg') else original


def detail_spotlight(media_type, tmdb_id, item=None, now=None):
    """The full item is already returned alongside the manifest on Detail."""
    try:
        manifest, clock = tv_spotlights.select(now)
        if not clock:
            return {}
        event = {'spotlight_clock': clock}
        if manifest and (manifest['media_type'], manifest['tmdb_id']) == (media_type, tmdb_id):
            if item is not None:
                if item.get('reaction') == 'dislike':
                    return event
                _upgrade_spotlight_art(item)
            event['spotlight'] = manifest
        return event
    except Exception:
        return {}


def home_spotlight(data, now=None):
    manifest, clock = tv_spotlights.select(now)
    if not clock:
        return {}
    event = {'spotlight_clock': clock}
    if not manifest:
        return event
    key = mt, tid = manifest['media_type'], manifest['tmdb_id']
    # A resume card takes precedence over a generic series card. Its play target
    # is already overlaid, and may differ from the library's default episode.
    card = next((copy.deepcopy(c) for r in [*data.get('rows', ()), {'items': data.get('hero') or ()}]
                 for c in r['items'] if (c.get('media_type'), c.get('id')) == key), None)
    path = f'/{mt}/{tid}'
    keys = [_tmdb_cache_key(path, params) for params in (_DETAIL_TMDB_PARAMS, _PREVIEW_TMDB_PARAMS)]
    cached = tv_db.tmdb_many(keys, allow_stale=True)
    raw = next((cached[k] for k in keys if k in cached and cached[k].get('id') == tid), None)
    if card:
        if card.get('reaction') == 'dislike':
            return event
    else:
        raw = raw or _title_metadata([key], offline=True).get(key)
        if not raw:
            _schedule_spotlight(key)
            clock['next_change_ms'] = min(clock['next_change_ms'], clock['now_ms'] + 30000)
            return event
        if raw.get('id') != tid or raw.get('media_type', mt) != mt:
            return event
        ctx = _context()
        if key in ctx['profile']['disliked']:
            return event
        card = _normalize_tmdb_item(raw, mt, ctx)
    if raw:
        trailers = _extract_trailers(raw.get('videos'), original=raw.get('original_language'))
        extra = {'certification': _extract_certification(raw, mt),
                 'runtime': raw.get('runtime'), 'seasons_count': raw.get('number_of_seasons'),
                 'overview': _short_overview(raw.get('overview')),
                 'trailer_key': trailers[0]['key'] if trailers else '',
                 'trailer_keys': trailers}
        card.update({k: v for k, v in extra.items() if v and not card.get(k)})
    if card.get('title') and card.get('reaction') != 'dislike':
        _upgrade_spotlight_art(card, raw)
        event['spotlight'] = {**manifest, 'item': card}
    return event


def _browse_snapshot(tab, offset, limit):
    """Return instant stale-while-revalidate curated rows with live state overlay."""
    sliced = offset is not None or limit is not None
    has_tmdb = bool(tv_db.get_secret('tmdb_api_key'))
    if not has_tmdb or tab not in ('home', 'movies', 'series'):
        res = _build_home(tab)
        return slice_home(res, offset=offset or 0, limit=limit) if sliced else res
    db_key = str(tv_db.db_path())
    fp = _home_fingerprint()
    now = time.time()
    cache_key = (db_key, tab)
    with _HOME_LOCK:
        entry = _HOME_CACHE.get(cache_key)
    if not (entry and entry['fp'] == fp and now - entry['ts'] < HOME_STALE_TTL):
        # Cross-worker SQLite snapshot fallback so cold workers stay instant too.
        snap = tv_db.cache_get('tmdb_cache', f'home_snap:{tab}')
        if isinstance(snap, dict) and snap.get('data') and (not entry or float(snap.get('ts') or 0) >= entry['ts']):
            entry = {'ts': float(snap.get('ts') or 0), 'fp': tuple(snap.get('fp') or ()), 'data': snap['data']}
            with _HOME_LOCK:
                _HOME_CACHE[cache_key] = entry
    if entry and entry['fp'] == fp and now - entry['ts'] < HOME_STALE_TTL:
        if now - entry['ts'] >= HOME_FRESH_TTL:
            _schedule_home_refresh(db_key, tab, fp)
        return _overlay_live_state(entry['data'], tab, offset=offset, limit=limit)
    res = _refresh_home(db_key, tab, expected_fp=fp)[0]
    return slice_home(res, offset=offset or 0, limit=limit) if sliced else res


def _schedule_home_refresh(db_key, tab, fp):
    key = (db_key, tab)
    with _HOME_LOCK:
        if key in _HOME_REFRESHING:
            return
        _HOME_REFRESHING.add(key)

    def run():
        try:
            # Another request may have refreshed while we waited on the file lock.
            _refresh_home(db_key, tab, expected_fp=fp)
        except Exception:
            pass
        finally:
            with _HOME_LOCK:
                _HOME_REFRESHING.discard(key)

    threading.Thread(target=run, daemon=True).start()


def _refresh_home(db_key, tab, expected_fp=None, force_rebuild=False):
    """Deduplicate cold/stale builds across workers and reject obsolete publications."""
    with core.lock(f'home-snap-{tab}'):
        cur_fp = _home_fingerprint()
        if not force_rebuild:
            with _HOME_LOCK:
                entry = _HOME_CACHE.get((db_key, tab))
            if entry and entry['fp'] == cur_fp and time.time() - entry['ts'] < HOME_FRESH_TTL:
                return _overlay_live_state(entry['data'], tab), True
            snap = tv_db.cache_get('tmdb_cache', f'home_snap:{tab}')
            if isinstance(snap, dict) and tuple(snap.get('fp') or ()) == cur_fp and snap.get('data'):
                ts = float(snap.get('ts') or 0)
                if time.time() - ts < HOME_FRESH_TTL:
                    with _HOME_LOCK:
                        _HOME_CACHE[(db_key, tab)] = {'ts': ts, 'fp': cur_fp, 'data': snap['data']}
                    return _overlay_live_state(snap['data'], tab), True

        gen_before = _home_snap_gen()
        data = _build_home(tab)
        now = time.time()
        fp_after = _home_fingerprint()
        gen_after = _home_snap_gen()
        persisted = False
        if gen_after == gen_before and fp_after == cur_fp:
            with _HOME_LOCK:
                _HOME_CACHE[(db_key, tab)] = {'ts': now, 'fp': fp_after, 'data': data}
            try:
                tv_db.cache_set('tmdb_cache', f'home_snap:{tab}',
                                {'ts': now, 'fp': list(fp_after), 'data': data}, HOME_STALE_TTL)
                persisted = True
            except Exception:
                persisted = False
        return (_clone_home(data) if persisted else data), persisted


def warm_next_episodes():
    """Refresh the seasons that Continue Watching reads: without their dates, a weekly series would leave
    the row on the day its new episode comes out."""
    if not tv_db.get_secret('tmdb_api_key'):
        return 0
    with tv_db.tv_db() as c:
        latest = c.execute('''SELECT tmdb_id, season, played, MAX(updated) FROM tv_progress
                              WHERE media_type='tv' AND tmdb_id<? GROUP BY tmdb_id''', (tv_library.LOCAL_ID,)).fetchall()
    warmed, began = 0, time.monotonic()
    for row in latest:
        for season in (row['season'], row['season'] + 1) if row['played'] else ():
            try:
                tmdb_get(f"/tv/{row['tmdb_id']}/season/{season}", {'language': LANGUAGE}, ttl=43200)
                warmed += 1
            except Exception:
                pass  # A season that does not exist yet answers 404.
        if is_anime(row['tmdb_id']) and time.monotonic() - began < 120:
            tv_fillers.warm(row['tmdb_id'], wait=40)
    return warmed


def warm_home_snapshots():
    """Pre-build SQLite snapshots for browse tabs so cold TV launches stay instant."""
    if not tv_db.get_secret('tmdb_api_key') or core.stream_active():
        return 0
    db_key = str(tv_db.db_path())
    persisted_count = 0
    for tab in ('home', 'movies', 'series'):
        try:
            _, ok = _refresh_home(db_key, tab, force_rebuild=True)
            if ok:
                persisted_count += 1
        except Exception:
            continue
    now = time.time()
    for start, end, m in tv_spotlights.registry():
        if end >= now and start <= now + 86400:
            _warm_spotlight((m['media_type'], m['tmdb_id']))
    return persisted_count


def trailer_shelf(limit=60):
    """The titles seen first on each tab, the nearest first, as the trailer screen asks for them."""
    if not tv_db.get_secret('tmdb_api_key') or core.stream_active():
        return []
    places = {}
    for tab in ('home', 'movies', 'series', 'mylist'):
        for r, row in enumerate(get_home(tab).get('rows') or ()):
            for c, item in enumerate(row['items']):
                key, rank = (item['media_type'], int(item['id'])), r * 2 + c
                places[key] = min(rank, places.get(key, rank))
    ctx, shelf = _context(), []
    for media_type, tmdb_id in sorted(places, key=places.get):
        if tmdb_id >= tv_library.LOCAL_ID:
            continue
        if len(shelf) >= limit:
            break
        try:
            raw = detail_metadata(media_type, tmdb_id)
        except PermissionError:
            break
        except Exception:
            continue
        keys = _extract_trailers(raw.get('videos'), original=raw.get('original_language'))
        if keys:
            card = _normalize_tmdb_item(raw, media_type, ctx)
            shelf.append({'keys': keys, 'film': {k: card.get(k) for k in ('title', 'original_title', 'year')}})
    return shelf


def _build_home(tab='home', *, offline=False):
    """Build the initial preview and curated rows for the selected tab."""
    ctx = _context()
    has_tmdb = not offline and bool(tv_db.get_secret('tmdb_api_key'))

    if not has_tmdb and tab != 'mylist':
        mf = {'movies': 'movie', 'series': 'tv'}.get(tab)
        library_row = _library_row(ctx, media_filter=mf, all_titles=True, offline=True)
        resume = _continue_row(ctx, library_row, offline=True, media_filter=mf)
        wl = _watchlist_row(ctx, offline=True) if not mf else None
        order = [resume, library_row, wl]
        rows = [r for r in order if r]
        return {
            'tab': tab,
            'configured': {'tmdb': False},
            'hero': rows[0]['items'][:1] if rows else [],
            'rows': rows,
            'active_downloads': ctx['active_downloads'],
        }

    rows = []
    waiting_movie_ids = set()

    if tab == 'home':
        genre_specs = [(28, 'Action & adventure'), (878, 'Science fiction'),
                       (53, 'Suspenseful thrillers'), (35, 'Comedies'), (16, 'Animation')]
        with ThreadPoolExecutor(max_workers=6) as pool:
            f_trending = pool.submit(_trending_cards, '/trending/all/week', 'movie', ctx)
            f_movies = pool.submit(_movie_rows, ctx, return_cached=True)
            f_top10_tv = pool.submit(_top10_series, ctx)
            f_upcoming_tv = pool.submit(_upcoming_series_top10, ctx)
            f_upcoming_movies = pool.submit(_upcoming_movies_top10, ctx)
            f_just_tv = pool.submit(_just_dropped_series, ctx)
            f_popular_tv = pool.submit(_trending_cards, '/tv/popular', 'tv', ctx)
            f_recs = pool.submit(_personalized_rows, ctx)
            f_wl = pool.submit(_watchlist_row, ctx)
            f_lib = pool.submit(_library_row, ctx)
            f_genres = [(gid, gtitle, pool.submit(_fetch_expandable_cards, f'genre-m-{gid}', ctx, 1, 12, 6))
                        for gid, gtitle in genre_specs]
            trending_all = f_trending.result()
            video, top10_movies, upcoming, cached_popular_movies = f_movies.result()
            top10_tv = f_top10_tv.result()
            upcoming_tv = f_upcoming_tv.result()
            upcoming_movies = f_upcoming_movies.result()
            just_tv = f_just_tv.result()
            popular_movies = cached_popular_movies
            popular_tv = [c for c in f_popular_tv.result() if _is_scripted_tv(c)]
            rec_row, because_rows = f_recs.result()
            wl_row = f_wl.result()
            library_row = f_lib.result()
            genre_rows = [(gid, gtitle, fut.result()) for gid, gtitle, fut in f_genres]

        rows.append(video)
        if just_tv:
            rows.append({'id': 'just-dropped-tv', 'title': 'New episodes', 'style': 'landscape', 'items': just_tv})
        if popular_movies:
            rows.append({'id': 'popular-movies', 'title': 'Popular movies', 'style': 'landscape', 'items': popular_movies})
        if rec_row:
            rows.append(rec_row)
        rows.append(top10_movies)
        if trending_all:
            rows.append({'id': 'trending-week', 'title': 'Trending this week', 'style': 'landscape',
                         'items': trending_all, 'expandable': True, 'next_page': 2, 'has_more': True})
        if popular_tv:
            rows.append({'id': 'popular-series', 'title': 'Popular series', 'style': 'landscape', 'items': popular_tv})
        if wl_row:
            rows.append(wl_row)
        for br in because_rows[:1]:
            rows.append(br)
        if top10_tv:
            rows.append({'id': 'top10-tv', 'title': 'Top 10 series this week', 'style': 'top10', 'items': top10_tv})
        if upcoming_tv:
            rows.append({'id': 'top10-upcoming-tv', 'title': 'Series coming in the next 15 days', 'style': 'landscape', 'items': upcoming_tv})
        if upcoming_movies:
            rows.append({'id': 'top10-upcoming-movies', 'title': 'Coming soon to streaming', 'style': 'landscape', 'items': upcoming_movies})
        if upcoming:
            waiting_movie_ids.update(c['id'] for c in (upcoming.get('items') or []))
        for br in because_rows[1:2]:
            rows.append(br)
        if library_row:
            rows.append(library_row)

        for gid, gtitle, gres in genre_rows:
            gcards, gnext, gmore = gres
            if gcards:
                rows.append({'id': f'genre-m-{gid}', 'title': gtitle, 'style': 'landscape',
                             'items': gcards, 'expandable': True, 'next_page': gnext, 'has_more': gmore})

    elif tab == 'movies':
        m_genres = [(28, 'Action'), (53, 'Thriller & Suspense'), (878, 'Science fiction'),
                    (27, 'Horror'), (35, 'Comedy'), (99, 'Documentaries')]
        with ThreadPoolExecutor(max_workers=6) as pool:
            f_movies = pool.submit(_movie_rows, ctx, return_cached=True)
            f_upcoming_movies = pool.submit(_upcoming_movies_top10, ctx)
            f_top_rated = pool.submit(_fetch_expandable_cards, 'top-rated-movies', ctx, 1, 12)
            f_recs = pool.submit(_personalized_rows, ctx, 'movie')
            f_genres = [(gid, gtitle, pool.submit(_fetch_expandable_cards, f'movie-g-{gid}', ctx, 1, 12, 6))
                        for gid, gtitle in m_genres]
            video, top10, upcoming, cached_popular_movies = f_movies.result()
            upcoming_movies = f_upcoming_movies.result()
            popular_movies = cached_popular_movies
            top_rated, top_next, top_more = f_top_rated.result()
            rec_row, because_rows = f_recs.result()
            genre_rows = [(gid, gtitle, fut.result()) for gid, gtitle, fut in f_genres]
        if popular_movies:
            rows.append({'id': 'popular-movies', 'title': 'Popular movies', 'style': 'landscape', 'items': popular_movies})
        rows.append(video)
        if rec_row:
            rows.append(rec_row)
        rows.append(top10)
        if upcoming_movies:
            rows.append({'id': 'top10-upcoming-movies', 'title': 'Coming soon to streaming', 'style': 'landscape', 'items': upcoming_movies})
        if upcoming:
            waiting_movie_ids.update(c['id'] for c in (upcoming.get('items') or []))
        rows.extend(because_rows[:1])
        rows.append({'id': 'top-rated-movies', 'title': 'Critically acclaimed movies', 'style': 'landscape',
                     'items': top_rated, 'expandable': True, 'next_page': top_next, 'has_more': top_more})
        for gid, gtitle, gres in genre_rows:
            gcards, gnext, gmore = gres
            if gcards:
                rows.append({'id': f'movie-g-{gid}', 'title': gtitle, 'style': 'landscape',
                             'items': gcards, 'expandable': True, 'next_page': gnext, 'has_more': gmore})

    elif tab == 'series':
        s_genres = [(10765, 'Sci-Fi & Fantasy'), (80, 'Crime & mystery'), (18, 'Dramas'),
                    (35, 'Comedies'), (16, 'Animation & Anime')]
        curated = [('on-air', 'On the air', 'poster'),
                   ('top-rated-tv', 'Must-see series', 'landscape'),
                   ('cult-tv-2000s', 'Cult series of the 2000s', 'landscape'),
                   ('cult-tv-comedies', 'Cult comedies of the 1990s and 2000s', 'landscape')]
        with ThreadPoolExecutor(max_workers=6) as pool:
            f_just_tv = pool.submit(_just_dropped_series, ctx)
            f_popular_tv = pool.submit(_trending_cards, '/tv/popular', 'tv', ctx)
            f_top10 = pool.submit(_top10_series, ctx)
            f_upcoming_tv = pool.submit(_upcoming_series_top10, ctx)
            f_curated = [(row_id, title, style, pool.submit(_fetch_expandable_cards, row_id, ctx, 1, 12))
                         for row_id, title, style in curated]
            f_recs = pool.submit(_personalized_rows, ctx, 'tv')
            f_genres = [(gid, gtitle, pool.submit(_fetch_expandable_cards, f'tv-g-{gid}', ctx, 1, 12, 6))
                        for gid, gtitle in s_genres]
            just_tv = f_just_tv.result()
            popular_tv = [c for c in f_popular_tv.result() if _is_scripted_tv(c)]
            top10 = f_top10.result()
            upcoming_tv = f_upcoming_tv.result()
            curated_rows = []
            for row_id, title, style, future in f_curated:
                cards, following, more = future.result()
                if cards:
                    curated_rows.append({'id': row_id, 'title': title, 'style': style, 'items': cards,
                                         'expandable': True, 'next_page': following, 'has_more': more})
            rec_row, because_rows = f_recs.result()
            genre_rows = [(gid, gtitle, fut.result()) for gid, gtitle, fut in f_genres]
        if just_tv:
            rows.append({'id': 'just-dropped-tv', 'title': 'New episodes', 'style': 'landscape', 'items': just_tv})
        if popular_tv:
            rows.append({'id': 'popular-series', 'title': 'Popular series', 'style': 'landscape', 'items': popular_tv})
        if rec_row:
            rows.append(rec_row)
        rows.append({'id': 'top10-tv', 'title': 'Top 10 series', 'style': 'top10', 'items': top10})
        if upcoming_tv:
            rows.append({'id': 'top10-upcoming-tv', 'title': 'Series coming in the next 15 days', 'style': 'landscape', 'items': upcoming_tv})
        rows.extend(curated_rows[:1])
        rows.extend(because_rows[:1])
        rows.extend(curated_rows[1:])
        for gid, gtitle, gres in genre_rows:
            gcards, gnext, gmore = gres
            if gcards:
                rows.append({'id': f'tv-g-{gid}', 'title': gtitle, 'style': 'landscape',
                             'items': gcards, 'expandable': True, 'next_page': gnext, 'has_more': gmore})

    elif tab == 'mylist':
        wl_row = _watchlist_row(ctx, all_titles=True, offline=offline)
        library_row = _library_row(ctx, all_titles=True, offline=offline)
        resume = _continue_row(ctx, library_row, offline=not has_tmdb)
        loved = []
        favorites = [k for k, r in ctx['reactions'].items() if r['reaction'] in ('love', 'like')]
        metadata = _title_metadata(favorites, offline=not has_tmdb)
        for mt, tid in favorites:
            if (mt, tid) in metadata:
                loved.append(_normalize_tmdb_item(metadata[mt, tid], mt, ctx))
            elif (mt, tid) in ctx['library']['by_tmdb']:
                loved.append(_normalize_local(ctx['library']['by_tmdb'][mt, tid], ctx))
        if wl_row:
            rows.append(wl_row)
        if resume:
            rows.append(resume)
        if loved:
            rows.append({'id': 'loved', 'title': 'Your favorites', 'style': 'poster', 'items': loved})
        if library_row:
            rows.append(library_row)

    if tab in ('home', 'movies', 'series'):
        mf = 'movie' if tab == 'movies' else ('tv' if tab == 'series' else None)
        if tab != 'home':
            library_row = _library_row(ctx, media_filter=mf)
            if library_row:
                rows.insert(0, library_row)
        resume = _continue_row(ctx, library_row, media_filter=mf)
        if resume:
            rows.insert(0, resume)
    if has_tmdb:
        _filter_movie_rows(rows, waiting_ids=waiting_movie_ids)
    if tab in ('home', 'movies', 'series'):
        _spread_rows([r for r in rows if r and r['id'] != 'continue-watching'])
    rows = [r for r in rows if r and r.get('items')]
    if rows and tab != 'mylist':
        rows[0]['items'][0] = _enrich_hero(rows[0]['items'][0])

    return {
        'tab': tab,
        'configured': {'tmdb': has_tmdb},
        'hero': rows[0]['items'][:1] if rows else [],
        'rows': rows,
        'active_downloads': ctx['active_downloads'],
    }


def detail_metadata(media_type, tmdb_id):
    return tmdb_get(f'/{media_type}/{int(tmdb_id)}', _DETAIL_TMDB_PARAMS, ttl=43200)


def _tv_progress_seasons(ctx, tmdb_id):
    prog_map = ctx['library'].get('progress_seasons')
    if prog_map is not None:
        return list(prog_map.get(int(tmdb_id), ()))
    with tv_db.tv_db() as c:
        return [int(r[0]) for r in c.execute(
            "SELECT DISTINCT season FROM tv_progress WHERE media_type='tv' AND tmdb_id=? ORDER BY season",
            (int(tmdb_id),),
        )]


def _character(name):
    name = name or ''
    name = re.sub(r'(?i)\s*\((?:uncredited|archive footage)\)', '', name)
    return '' if re.match(r'(?i)(?:self|himself|herself)\b', name) else name.strip()


def _announced_date(raw, tmdb_id):
    """The day of the next episode as the series announces it, once its running season has been seen."""
    date = (raw.get('next_episode_to_air') or {}).get('air_date') or ''
    last = raw.get('last_episode_to_air') or {}
    if date <= datetime.date.today().isoformat() or not last.get('episode_number'):
        return ''
    seen = tv_library.season_state(int(tmdb_id), last.get('season_number') or 0)[1]
    return date if all((seen.get(e) or {}).get('played') for e in range(1, last['episode_number'] + 1)) else ''


def get_details(media_type, tmdb_id, *, offline=False):
    if media_type not in ('movie', 'tv'):
        raise ValueError('Invalid media type')
    has_tmdb = bool(tv_db.get_secret('tmdb_api_key'))
    if offline or not has_tmdb or tmdb_id >= tv_library.LOCAL_ID:
        ctx = _context()
        local = ctx['library']['by_tmdb'].get((media_type, int(tmdb_id)))
        if local:
            card = _normalize_local(local, ctx)
            card.update({'cast': [], 'director': '', 'seasons': [], 'similar': [], 'trailer_key': '', 'trailer_keys': [], 'imdb_id': local.get('imdb_id')})
            if media_type == 'tv':
                seasons = ctx['library']['episodes'].get(int(tmdb_id), {})
                card['seasons'] = []
                for s in sorted({k[0] for k in seasons}):
                    count = sum(n == s for n, _ in seasons)
                    card['seasons'].append(dict(season_number=s, name=f'Season {s}', episode_count=count,
                                                **_season_state(count, count)))
                card.update(seasons_count=len(card['seasons']), episodes_count=len(seasons))
                prog_seasons = _tv_progress_seasons(ctx, tmdb_id)
                card['has_progress'] = bool(prog_seasons)
                card['season_has_progress'] = prog_seasons
            return card
        saved = ctx['watchlist'].get((media_type, tmdb_id))
        if saved:
            card = _normalize_tmdb_item(dict(id=tmdb_id, title=saved['title']), media_type, ctx)
            card.update(poster=saved['poster_path'],backdrop=saved['backdrop_path'],
                        backdrop_hd=saved['backdrop_path'], cast=[], director='', seasons=[], similar=[],
                        trailer_key='',trailer_keys=[])
            return card
        raise ValueError('Title not in your library')

    with ThreadPoolExecutor(max_workers=2) as pool:
        ctx_future = pool.submit(_context)
        try:
            raw = detail_metadata(media_type, tmdb_id)
        except Exception:
            # Every card on screen left its own short metadata here: enough to play the title.
            key = (media_type, int(tmdb_id))
            raw = _title_metadata([key], offline=True).get(key)
            if not raw:
                ctx = ctx_future.result()
                if key in ctx['library']['by_tmdb'] or key in ctx['watchlist']:
                    return get_details(media_type, tmdb_id, offline=True)
                raise
        ctx = ctx_future.result()
    card = _normalize_tmdb_item(raw, media_type, ctx)
    card['overview'] = _overview(raw, media_type, tmdb_id).strip()
    card['tagline'] = raw.get('tagline') or ''
    card['logo'] = _pick_logo(raw.get('images'), card.get('title'), card.get('original_title'))
    trailers = _extract_trailers(raw.get('videos'), original=raw.get('original_language'))
    card['trailer_key'] = trailers[0]['key'] if trailers else ''
    card['trailer_keys'] = trailers
    card['imdb_id'] = (raw.get('external_ids') or {}).get('imdb_id') or raw.get('imdb_id') or ''
    if media_type == 'tv':
        card['runtime'] = (raw.get('episode_run_time') or [None])[0]
        if card.get('played') and not card['next_up'] and not card.get('next_air_date'):
            card['next_air_date'] = _announced_date(raw, tmdb_id)
    card['status_text'] = raw.get('status') or ''

    credits = raw.get('credits') or {}
    directors = [c['name'] for c in (credits.get('crew') or []) if c.get('job') == 'Director']
    if not directors and media_type == 'tv':
        directors = [c['name'] for c in (raw.get('created_by') or []) if c.get('name')]
    card['director'] = ', '.join(directors[:3])
    card['cast'] = [{
        'name': c.get('name') or c.get('original_name') or '',
        'character': _character(c.get('character')),
        'photo': _img(c.get('profile_path'), 'w185'),
    } for c in (credits.get('cast') or [])[:12]]

    if media_type == 'tv':
        if tv_fillers.is_anime(raw):
            tv_fillers.warm(tmdb_id)        # The page asks for the episodes next.
        card['seasons_count'] = raw.get('number_of_seasons') or 0
        card['episodes_count'] = raw.get('number_of_episodes') or 0
        card['seasons'] = [{
            'season_number': s.get('season_number'),
            'name': s.get('name') or f"Season {s.get('season_number')}",
            'episode_count': s.get('episode_count') or 0,
            'air_date': s.get('air_date') or '',
            'overview': s.get('overview') or '',
            'poster': _img(s.get('poster_path'), 'w342'),
            **_season_summary(s, raw),
        } for s in (raw.get('seasons') or []) if (s.get('season_number') or 0) > 0]
        listed = {s['season_number'] for s in card['seasons']}
        episodes = ctx['library']['episodes'].get(tmdb_id, {})
        for number in sorted({s for s, _ in episodes} - listed):
            count = sum(s == number for s, _ in episodes)
            card['seasons'].append(dict(season_number=number, name=f'Season {number}', episode_count=count,
                                        **_season_state(count, count)))
        card['seasons'].sort(key=lambda season: season['season_number'])
        card['seasons_count'] = max(card['seasons_count'], len(card['seasons']))
        card['episodes_count'] = max(card['episodes_count'], len(episodes))
        prog_seasons = _tv_progress_seasons(ctx, tmdb_id)
        card['has_progress'] = bool(prog_seasons)
        card['season_has_progress'] = prog_seasons
    else:
        card['seasons'] = []

    rec_items = ((raw.get('recommendations') or {}).get('results') or [])[:14]
    if len(rec_items) < 8:
        sim_items = ((raw.get('similar') or {}).get('results') or [])[:12]
        seen = {r['id'] for r in rec_items}
        rec_items.extend([r for r in sim_items if r['id'] not in seen])
    card['similar'] = _filter_disliked(
        [_normalize_tmdb_item(r, media_type, ctx) for r in rec_items if r.get('poster_path') or r.get('backdrop_path')],
        ctx,
    )[:14]

    return card


def is_anime(tmdb_id):
    """From what the pages left behind, without asking TMDB."""
    key = ('tv', int(tmdb_id))
    keys = [_tmdb_cache_key(f'/tv/{key[1]}', params) for params in (_DETAIL_TMDB_PARAMS, _PREVIEW_TMDB_PARAMS)]
    seen = [*tv_db.tmdb_many(keys, allow_stale=True).values(), *_title_metadata([key], offline=True).values()]
    return any(tv_fillers.is_anime(raw) for raw in seen)


def get_season_episodes(tmdb_id, season_number):
    available, prog_map = tv_library.season_state(int(tmdb_id), int(season_number))
    try:
        raw = (tv_library._season_data(tmdb_id, season_number, fetch=True) or {}
               if tmdb_id < tv_library.LOCAL_ID and tv_db.get_secret('tmdb_api_key') else {})
    except Exception:
        if not available:
            raise
        raw = {}
    listed = {e['episode_number']: e for e in raw.get('episodes') or []}
    for n, local in available.items():
        listed.setdefault(n, local)
    raw['episodes'] = [listed[n] for n in sorted(listed)]
    today = datetime.date.today().isoformat()
    transfers = _get_live_downloads()[0]
    raw_eps = raw.get('episodes') or []
    season_started = bool((raw.get('air_date') or '') and raw['air_date'] <= today)
    episodes = []
    for e in raw_eps:
        ep_num = e.get('episode_number')
        local = available.get(ep_num) or {}
        prog = local if local else (prog_map.get(ep_num) or {})
        date = e.get('air_date') or ''
        dl = transfers.get(('tv', tmdb_id, season_number, ep_num)) or {}
        later_aired = any((other.get('episode_number') or 0) > (ep_num or 0)
                          and (other.get('air_date') or '') and other['air_date'] <= today for other in raw_eps)
        aired = bool(local or (date and date <= today) or (not date and (later_aired or season_started)))
        state = ('resume' if prog.get('resume_ticks') else 'ready') if local else 'unavailable'
        episodes.append({
            'episode_number': ep_num,
            'name': e.get('name') or f"Episode {ep_num}",
            'overview': e.get('overview') or '',
            'runtime': e.get('runtime'),
            'air_date': date, 'is_aired': aired,
            'still': _img(e.get('still_path'), 'w500') or (
                f'/api/tv/frame/tv-{tmdb_id}-{season_number}-{ep_num}' if local and not dl else ''),
            'vote_average': round(float(e.get('vote_average') or 0), 1),
            'available': bool(local), 'play': {'state': state},
            'status': 'downloading' if dl else 'available' if local else 'none',
            'download_progress': dl.get('progress', 0), 'download_speed': dl.get('speed', 0),
            'download_eta': dl.get('eta', 0),
            **{k: prog.get(k, 0) for k in ('played', 'played_pct', 'remaining_min', 'resume_ticks')},
        })
    anime = is_anime(tmdb_id)
    if anime:
        tv_fillers.warm(tmdb_id)
    labels = tv_fillers.cached(tmdb_id)
    for e in episodes:
        e['filler'] = tv_fillers.kind(labels, int(season_number), e['episode_number'])
    aired = sum(e['is_aired'] for e in episodes)
    watched_count = sum(1 for e in episodes if e.get('played'))
    available_count = sum(1 for e in episodes if e.get('available'))
    return {
        'season_number': int(season_number),
        'name': raw.get('name') or f'Season {season_number}',
        'overview': raw.get('overview') or '',
        'air_date': raw.get('air_date') or '',
        'watched_count': watched_count,
        'available_count': available_count,
        'fillers_pending': anime and labels is None,
        'episodes': episodes, **_season_state(len(episodes), aired),
    }


_STOPWORDS = frozenset('the of and in to a an for with on at or by'.split())
_GLUED_PREFIXES = ('the', 'an')


def _toggle_plural(word):
    if len(word) < 4 or word in _STOPWORDS:
        return word
    if word.endswith('s') and not word.endswith('ss'):
        return word[:-1]
    if word.endswith(('e', 'a', 'o', 'u', 'i', 'r', 't', 'n', 'l', 'c', 'd', 'f', 'g', 'm', 'p')):
        return word + 's'
    return word


def _relaxed_queries(q):
    """Try alternate spellings, plurals and partial words."""
    folded = _fold(q)
    if not folded:
        return []
    tokens = folded.split()
    variants = []
    seen = {folded}

    def add(candidate):
        c = ' '.join(candidate.split()).strip()
        if c and len(c) >= 2 and c not in seen:
            seen.add(c)
            variants.append(c)

    # Split a leading article typed without a space.
    expanded = list(tokens)
    if len(expanded) == 1 and len(expanded[0]) >= 6:
        w = expanded[0]
        for pref in _GLUED_PREFIXES:
            if w.startswith(pref) and len(w) - len(pref) >= 4:
                expanded = [pref, w[len(pref):]]
                add(' '.join(expanded))
                break

    # 2. Trim trailing 1-2 char partial fragment or trailing preposition, and toggle plural.
    trimmed = list(expanded)
    while len(trimmed) > 1 and (len(trimmed[-1]) <= 2 or trimmed[-1] in _STOPWORDS):
        trimmed.pop()
    toggled = [_toggle_plural(w) for w in trimmed]
    add(' '.join(toggled))
    add(' '.join(trimmed))

    # 3. Core content words only (plural-toggled first, then raw).
    core_words = [w for w in trimmed if w not in _STOPWORDS and len(w) >= 3]
    if core_words:
        add(' '.join(_toggle_plural(w) for w in core_words[:3]))
        add(' '.join(core_words[:3]))
    return variants[:2]


def _plural_query(q):
    """For 1-3 word singular queries like 'avenger' or 'stranger thing', return the
    pluralized last-word variant so TMDB does not miss famous plural titles."""
    folded = _fold(q)
    tokens = folded.split()
    if not tokens or len(tokens) > 3:
        return None
    last = tokens[-1]
    if len(last) < 4 or last in _STOPWORDS or last.endswith('s'):
        return None
    toggled = _toggle_plural(last)
    if toggled == last:
        return None
    return ' '.join(tokens[:-1] + [toggled])


def _slim_tmdb_raw(raw, media_type):
    g_ids = raw.get('genre_ids') or [g['id'] for g in (raw.get('genres') or []) if isinstance(g, dict) and g.get('id')]
    return {
        'id': int(raw['id']),
        'media_type': media_type,
        'title': raw.get('title') or raw.get('name') or '',
        'name': raw.get('name') or raw.get('title') or '',
        'original_title': raw.get('original_title') or raw.get('original_name') or '',
        'original_name': raw.get('original_name') or raw.get('original_title') or '',
        'overview': raw.get('overview') or '',
        'release_date': raw.get('release_date') or '',
        'first_air_date': raw.get('first_air_date') or '',
        'vote_average': raw.get('vote_average') or 0,
        'vote_count': int(raw.get('vote_count') or 0),
        'popularity': float(raw.get('popularity') or 0.0),
        'genre_ids': g_ids,
        'poster_path': raw.get('poster_path') or '',
        'backdrop_path': raw.get('backdrop_path') or '',
        'status': raw.get('status') or '',
        'number_of_seasons': raw.get('number_of_seasons'),
        'runtime': raw.get('runtime'),
    }


def _catalog_vocab():
    """Prefix index over the TMDB titles and notable cast and crew already in cache.
    Only the first search of a worker waits for it. Past VOCAB_TTL the index is still served
    while one thread reads the table again."""
    db_key = str(tv_db.db_path())
    with _VOCAB_LOCK:
        cached = _VOCAB_CACHE.get(db_key)
        if cached:
            if time.monotonic() >= cached['until'] and not cached['refreshing']:
                cached['refreshing'] = True
                threading.Thread(target=_refresh_vocab, args=(db_key,), daemon=True).start()
            return cached['titles'], cached['people']
    return _refresh_vocab(db_key)


def _refresh_vocab(db_key):
    try:
        with _VOCAB_BUILD:
            with _VOCAB_LOCK:
                cached = _VOCAB_CACHE.get(db_key)
                if cached and time.monotonic() < cached['until']:
                    return cached['titles'], cached['people']
            if str(tv_db.db_path()) != db_key:
                return [], []
            try:
                titles, people = _read_vocab()
            except Exception:
                return (cached['titles'], cached['people']) if cached else ([], [])
            with _VOCAB_LOCK:
                _VOCAB_CACHE[db_key] = {'until': time.monotonic() + VOCAB_TTL, 'refreshing': False,
                                        'titles': titles, 'people': people}
            return titles, people
    finally:
        with _VOCAB_LOCK:
            if db_key in _VOCAB_CACHE:
                _VOCAB_CACHE[db_key]['refreshing'] = False


def _tmdb_rows():
    """TMDB responses only, one row at a time. The table also holds probes, cue tables and home
    snapshots, and loading it whole cost a worker tens of megabytes."""
    with tv_db.tv_db() as c:
        yield from c.execute("SELECT cache_key, payload FROM tmdb_cache WHERE cache_key >= '/' AND cache_key < '0'")


def _read_vocab():
    titles = {}
    people = {}
    for cache_key, raw_json in _tmdb_rows():
        try:
            d = json.loads(raw_json)
        except Exception:
            continue
        if not isinstance(d, dict):
            continue
        if isinstance(d.get('results'), list):
            for r in d['results']:
                if not isinstance(r, dict):
                    continue
                mt = r.get('media_type') or ('tv' if '/tv' in cache_key else 'movie' if '/movie' in cache_key else None)
                if mt == 'person':
                    name = (r.get('name') or '').strip()
                    pop = float(r.get('popularity') or 0.0)
                    if name and pop >= 6.0:
                        fn = _fold(name)
                        if fn and pop > (people.get(fn) or ('', 0.0))[1]:
                            people[fn] = (name, pop)
                elif mt in ('movie', 'tv') and r.get('id') and (r.get('poster_path') or r.get('backdrop_path')):
                    key = (mt, int(r['id']))
                    vc = int(r.get('vote_count') or 0)
                    pop = float(r.get('popularity') or 0.0)
                    prev = titles.get(key)
                    if not prev or (vc, pop) > (prev[2], prev[3]):
                        title = r.get('title') or r.get('name') or ''
                        orig = r.get('original_title') or r.get('original_name') or title
                        titles[key] = (_fold(title), _fold(orig), vc, pop, _slim_tmdb_raw(r, mt))
        elif d.get('id') and (d.get('title') or d.get('name')) and (d.get('poster_path') or d.get('backdrop_path')):
            mt = 'tv' if '/tv/' in cache_key else 'movie' if '/movie/' in cache_key else None
            if mt:
                key = (mt, int(d['id']))
                vc = int(d.get('vote_count') or 0)
                pop = float(d.get('popularity') or 0.0)
                prev = titles.get(key)
                if not prev or (vc, pop) > (prev[2], prev[3]):
                    title = d.get('title') or d.get('name') or ''
                    orig = d.get('original_title') or d.get('original_name') or title
                    titles[key] = (_fold(title), _fold(orig), vc, pop, _slim_tmdb_raw(d, mt))
                if vc >= 150:
                    credits = d.get('credits') or {}
                    for member in (credits.get('cast') or [])[:8]:
                        name = (member.get('name') or '').strip()
                        if not name:
                            continue
                        fn = _fold(name)
                        score = float(member.get('popularity') or 0.0) + min(25.0, math.log1p(vc) * 2.0)
                        if fn and score > (people.get(fn) or ('', 0.0))[1]:
                            people[fn] = (name, score)
                    for member in (credits.get('crew') or []):
                        if (member.get('job') or '').casefold() != 'director':
                            continue
                        name = (member.get('name') or '').strip()
                        if not name:
                            continue
                        fn = _fold(name)
                        score = float(member.get('popularity') or 0.0) + min(22.0, math.log1p(vc) * 1.8)
                        if fn and score > (people.get(fn) or ('', 0.0))[1]:
                            people[fn] = (name, score)
    # A search only ever proposes a known title. Keep those, and split every name once.
    known = [(mt, tid, ft, fo, frozenset(ft.split() + fo.split()), vc, pop, raw)
             for (mt, tid), (ft, fo, vc, pop, raw) in titles.items() if vc >= 50 or pop >= 12.0]
    return known, [(fn, fn.split(), name, score) for fn, (name, score) in people.items()]


@functools.lru_cache(maxsize=32768)
def _letters(text):
    counts = {}
    for char in text:
        counts[char] = counts.get(char, 0) + 1
    return counts


@functools.lru_cache(maxsize=16384)
def _stems(folded):
    """Words of a folded title with their singular form."""
    return tuple((word, word[:-1] if len(word) >= 4 and word.endswith('s') else word) for word in folded.split())


def _ratio(a, b, floor, scale=1.0):
    """difflib's ratio of a and b, or 0.0 once an upper bound of it shows that ratio * scale stays
    under floor: the lengths, then the letters in common (difflib's own real_quick_ratio and
    quick_ratio). Most pairs never reach the quadratic comparison. One that does gets the exact value."""
    length = len(a) + len(b)
    if not length:
        return 1.0
    if 2.0 * min(len(a), len(b)) / length * scale < floor:
        return 0.0
    counts, other = _letters(a), _letters(b)
    if len(other) < len(counts):
        counts, other = other, counts
    common = 0
    for char, count in counts.items():
        seen = other.get(char)
        if seen:
            common += count if count < seen else seen
    if 2.0 * common / length * scale < floor:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def _fuzzy_score(q_folded, title, orig_title, popularity=0.0, rank_idx=50, vote_count=0):
    if not q_folded:
        return 0.0
    q_tokens = _stems(q_folded)
    best = 0.0
    scored = None
    # "the life and times of tim" is how one types "The Life & Times of Tim".
    ampersand = next((word for word, _ in q_tokens if word == 'and'), None)
    for cand in (title, orig_title):
        cf = _fold(cand.replace('&', f' {ampersand} ') if ampersand and cand and '&' in cand else cand)
        if not cf or cf == scored:
            continue  # A library title is its own original title.
        scored = cf
        score = 0.0
        if cf == q_folded:
            score = 114.0
        elif len(q_folded) >= 4 and (cf == q_folded + 's' or q_folded == cf + 's'):
            score = 109.0
        elif cf.startswith(q_folded):
            score = 98.0
        elif q_folded in cf:
            score = 86.0
        t_tokens = _stems(cf)
        if q_tokens and t_tokens:
            matched = 0.0
            for qt, q_stem in q_tokens:
                tok_best = 0.0
                for tt, t_stem in t_tokens:
                    if tt == qt or t_stem == q_stem:
                        tok_best = 1.0
                        break
                    if tt.startswith(qt) or t_stem.startswith(q_stem):
                        tok_best = max(tok_best, 0.92)
                    elif len(qt) >= 3 and len(tt) >= 3 and tok_best < 0.9:
                        # A near match is worth 0.9 at most: nothing to gain after a prefix match.
                        ratio = _ratio(q_stem, t_stem, 0.78)
                        if ratio >= 0.78:
                            tok_best = max(tok_best, ratio * 0.9)
                matched += tok_best
            score = max(score, 76.0 * (matched / len(q_tokens)))
        score = max(score, _ratio(q_folded, cf, score, 55.0) * 55.0)
        if score > best:
            best = score
    pop_bonus = min(16.0, math.log1p(max(0.0, float(popularity or 0.0))) * 2.5)
    vote_bonus = min(22.0, math.log1p(max(0, int(vote_count or 0))) * 2.1)
    return best + pop_bonus + vote_bonus - min(10.0, rank_idx * 0.18)


def _one_slip(a, b):
    """The same word but for one letter added, missing, wrong or swapped with its neighbour; two in
    a word of eight letters or more. The first letter is trusted, which spares most comparisons."""
    allowed = 2 if min(len(a), len(b)) >= 8 else 1
    if a == b:
        return True
    if len(a) < 4 or a[0] != b[0] or abs(len(a) - len(b)) > allowed:
        return False
    before, row = None, list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        current = [i]
        for j, y in enumerate(b, 1):
            cost = min(row[j] + 1, current[-1] + 1, row[j - 1] + (x != y))
            if before and j > 1 and x == b[j - 2] and a[i - 2] == y:
                cost = min(cost, before[j - 2] + 1)
            current.append(cost)
        if min(current) > allowed:
            return False
        before, row = row, current
    return row[-1] <= allowed


def _mistyped(query_words, words):
    """Every word of the query is one of words, spelt right or nearly. The last may be unfinished."""
    return all(any(w == q or _one_slip(q, w) for w in words)
               or (i == len(query_words) - 1 and any(w.startswith(q) for w in words))
               for i, q in enumerate(query_words))


_SEARCH_GENRE_SUGGESTIONS = (
    (28, 'Action', 'movie'),
    (12, 'Adventure', 'movie'),
    (878, 'Science fiction', 'movie'),
    (53, 'Thriller', 'movie'),
    (35, 'Comedy', 'movie'),
    (27, 'Horror', 'movie'),
    (16, 'Animation', 'movie'),
    (80, 'Crime', 'movie'),
    (99, 'Documentary', 'movie'),
    (18, 'Drama', 'movie'),
    (14, 'Fantasy', 'movie'),
    (10751, 'Family', 'movie'),
    (9648, 'Mystery', 'movie'),
    (10749, 'Romance', 'movie'),
    (10752, 'War', 'movie'),
    (10765, 'Sci-Fi series', 'tv'),
)


def _person_prefix_match(qf, folded_name):
    if not qf or not folded_name or len(qf) < 2:
        return False
    if folded_name.startswith(qf):
        return True
    q_toks = qf.split()
    p_toks = folded_name.split()
    if len(q_toks) >= 2 and len(p_toks) >= len(q_toks):
        return all(p_toks[i].startswith(q_toks[i]) for i in range(len(q_toks)))
    return False


def _build_search_suggestions(q, qf, results, media_type, people_candidates, limit=6):
    """Build query, franchise, actor and genre autocomplete completions."""
    if not qf:
        return []
    out = []
    seen = {qf}

    def add(item):
        key = _fold(item.get('text') or '')
        if not key or key in seen or len(out) >= limit:
            return False
        seen.add(key)
        out.append(item)
        return True

    # 1. Extract a shared franchise root (e.g. 'Avengers' from 'Avengers : Infinity War' + 'Avengers : Endgame').
    roots = {}
    for card in results[:12]:
        title = (card.get('title') or '').strip()
        for sep in (' : ', ': ', ' - ', ' – '):
            if sep in title:
                root = title.split(sep, 1)[0].strip()
                rf = _fold(root)
                if len(rf) >= 3 and (rf.startswith(qf) or qf.startswith(rf) or rf == qf + 's'):
                    roots[rf] = (root, roots.get(rf, (root, 0))[1] + 1)
                break
    for rf, (root, count) in sorted(roots.items(), key=lambda kv: (-kv[1][1], len(kv[0]))):
        if count >= 2:
            add({'kind': 'query', 'text': root, 'label': root})
            if len(out) >= 2:
                break

    # 2. Matching notable people (e.g. 'tom h' -> 'Tom Holland', 'Tom Hanks').
    ranked_people = sorted(people_candidates.values(), key=lambda pair: -pair[1])
    people_added = 0
    for name, _ in ranked_people:
        if people_added >= 2 or len(out) >= limit:
            break
        if _person_prefix_match(qf, _fold(name)):
            if add({'kind': 'person', 'text': name, 'label': name, 'sub': 'Actor or director'}):
                people_added += 1

    # 3. Matching genres when the user starts typing a genre name (len >= 3).
    if len(qf) >= 3 and len(out) < limit:
        for gid, gname, gmt in _SEARCH_GENRE_SUGGESTIONS:
            if media_type in ('movie', 'tv') and gmt != media_type:
                continue
            if _fold(gname).startswith(qf):
                add({'kind': 'genre', 'text': gname, 'label': gname, 'sub': 'Genre', 'genre_id': gid, 'media_type': gmt})
                break

    # 4. Top title query completions from ranked results (prefix matches first, then contains).
    prefix_titles = []
    other_titles = []
    for card in results[:16]:
        title = (card.get('title') or '').strip()
        tf = _fold(title)
        if not tf or tf in seen:
            continue
        if tf.startswith(qf) or (len(qf) >= 4 and tf.startswith(qf + 's')):
            prefix_titles.append(title)
        elif qf in tf or _fold(card.get('original_title') or '').startswith(qf):
            other_titles.append(title)
    for title in prefix_titles + other_titles:
        if len(out) >= limit:
            break
        add({'kind': 'query', 'text': title, 'label': title})

    return out


SURNAME_SCORE = .8  # Under every match of a full name.
_PART_WORDS = {n: frozenset(words.split()) for n, words in {
    2: '2 ii second two', 3: '3 iii three third', 4: '4 iv four fourth',
    5: '5 v five fifth', 6: '6 vi six', 7: '7 vii seven seventh', 8: '8 viii eight eighth', 9: '9 ix nine ninth'}.items()}
_SELF_ROLE_RE = re.compile(r'\b(?:self|himself|herself|archive|guest|host|presenter|narrator|uncredited)\b', re.I)
_JUNK_PERSON_GENRES = frozenset({10767, 10763})  # Talk, News


def _person_match_score(qf, name, person=None):
    pf = _fold(name)
    if not qf or not pf:
        return 0.0
    q_toks, p_toks = qf.split(), pf.split()
    fame = float((person or {}).get('popularity') or 0)
    if pf == qf:
        # Plenty of unknown people are listed under one word: they must not hide Hayao Miyazaki.
        return 1.0 if not person or len(q_toks) > 1 or fame >= 1 else 0.0
    if (len(qf) >= 4 and ''.join(q_toks) == p_toks[-1]
            and fame >= {'Directing': 3, 'Acting': 6}.get((person or {}).get('known_for_department'), math.inf)):
        return SURNAME_SCORE
    if len(q_toks) >= 2 and len(p_toks) >= 2:
        ratio = difflib.SequenceMatcher(None, qf, pf).ratio()
        if ratio >= 0.84:
            return ratio
    return 0.0


def _person_filmography(person, media_type):
    """Clean full filmography of a matched actor or director, without talk shows and self
    appearances, as (prominence, media type, TMDB item). Second value: the credits were read."""
    pid = int(person['id'])
    known_ids = {(kf.get('media_type') or ('tv' if kf.get('first_air_date') or kf.get('name') else 'movie'),
                  int(kf['id'])) for kf in (person.get('known_for') or []) if kf.get('id')}
    complete = True
    try:
        credits = tmdb_get(f'/person/{pid}/combined_credits', {'language': LANGUAGE}, ttl=43200)
    except Exception:
        credits, complete = {}, False
    dept = (person.get('known_for_department') or '').casefold()
    raw_entries = []
    for c in credits.get('cast') or []:
        if _SELF_ROLE_RE.search(c.get('character') or ''):
            continue
        raw_entries.append((c, 'cast'))
    for c in credits.get('crew') or []:
        job = (c.get('job') or '').casefold()
        if job in ('director', 'creator') or (dept in ('directing', 'writing') and job in ('writer', 'screenplay')):
            raw_entries.append((c, 'crew'))
    # Fallback to known_for if combined_credits failed or was empty.
    if not raw_entries:
        for kf in person.get('known_for') or []:
            raw_entries.append((kf, 'cast'))

    today = datetime.date.today().isoformat()
    dedup = {}
    for raw, kind in raw_entries:
        rmt = raw.get('media_type') or ('tv' if raw.get('first_air_date') or raw.get('name') else 'movie')
        if rmt not in ('movie', 'tv'):
            continue
        if media_type in ('movie', 'tv') and rmt != media_type:
            continue
        if not raw.get('poster_path') and not raw.get('backdrop_path'):
            continue
        genres = set(raw.get('genre_ids') or [])
        if genres & _JUNK_PERSON_GENRES:
            continue
        vc = int(raw.get('vote_count') or 0)
        pop = float(raw.get('popularity') or 0.0)
        date = raw.get('release_date') or raw.get('first_air_date') or ''
        upcoming = bool(date and date > today)
        if not upcoming and vc < 15 and pop < 8.0 and (rmt, int(raw['id'])) not in known_ids:
            continue
        order = int(raw.get('order') if raw.get('order') is not None else 12)
        prominence = (
            135.0
            + min(28.0, math.log1p(max(0, vc)) * 2.5 + math.log1p(max(0.0, pop)) * 2.2)
            + (14.0 if (rmt, int(raw['id'])) in known_ids else 0.0)
            + (6.0 if kind == 'crew' else max(0.0, 6.0 - order * 0.6))
            + (4.0 if upcoming else 0.0)
        )
        k = (rmt, int(raw['id']))
        prev = dedup.get(k)
        if not prev or prominence > prev[0]:
            dedup[k] = (prominence, rmt, raw)
    return sorted(dedup.values(), key=lambda entry: -entry[0]), complete


def _nth_film(bare, number, merged):
    """'fast and furious 9' when no known title carries the number: the ninth film of the collection
    of the best known match, in order of release."""
    known = [raw for (kind, _), (raw, _, _) in merged.items() if kind == 'movie' and int(raw.get('vote_count') or 0) >= 500
             and any(_fold(name).startswith(bare) for name in _titles(raw))]
    if not known or any(_PART_WORDS[number] & set(_fold(name).split()) for raw in known for name in _titles(raw)):
        return None
    best = max(known, key=lambda raw: int(raw.get('vote_count') or 0))
    try:
        collection = tmdb_get(f"/movie/{int(best['id'])}", {'language': LANGUAGE}, ttl=86400).get('belongs_to_collection')
        parts = tmdb_get(f"/collection/{int(collection['id'])}", {'language': LANGUAGE}, ttl=7 * 86400)['parts'] if collection else []
    except Exception:
        return None
    dated = sorted((p for p in parts if p.get('release_date')), key=lambda p: p['release_date'])
    # A side story may sit between two episodes: the number in a title beats the count.
    named = [p for p in dated if any(_PART_WORDS[number] & set(_fold(name).split()) for name in _titles(p))]
    return (named or dated[number - 1:number] or [None])[0]


def _search_fetch(path, term):
    """An optional TMDB search. None when it failed: the caller ranks what it has."""
    try:
        return tmdb_get(path, {'query': term, 'language': LANGUAGE, 'include_adult': 'false'}, ttl=1800)
    except Exception:
        return None


def _search_answer(future):
    try:
        return future.result(timeout=15)
    except Exception:
        return None  # TMDB is stalling every thread of the pool: rank without this answer.


def _search_rank(q, media_type, ctx):
    """Rank one query. Returns (plan, complete): the ordered TMDB items and library titles and
    the completions, with nothing in them that changes while the titles are watched or
    downloaded. complete is False when an optional upstream call failed, so the plan is
    served once and not kept."""
    qf = _fold(q)
    merged = {}
    matched_people = []
    people_candidates = {}
    corrected = set()
    sequel = None
    complete = True

    def ingest(raw_list, rank_offset=0, fallback_mt=None, collect_people=True):
        for idx, raw in enumerate(raw_list or []):
            rmt = raw.get('media_type') or fallback_mt or (media_type if media_type in ('movie', 'tv') else 'movie')
            if rmt == 'person':
                if collect_people:
                    pname = (raw.get('name') or '').strip()
                    ppop = float(raw.get('popularity') or 0.0)
                    if pname and ppop >= 6.0:
                        pfn = _fold(pname)
                        if pfn and ppop > (people_candidates.get(pfn) or ('', 0.0))[1]:
                            people_candidates[pfn] = (pname, ppop)
                    pscore = _person_match_score(qf, pname, raw)
                    if pscore > 0 and raw.get('id'):
                        matched_people.append((pscore, ppop, raw))
                    else:
                        for kf in raw.get('known_for') or []:
                            kmt = kf.get('media_type') or ('tv' if kf.get('first_air_date') or kf.get('name') else 'movie')
                            if media_type in ('movie', 'tv') and kmt != media_type:
                                continue
                            if kmt not in ('movie', 'tv') or (not kf.get('poster_path') and not kf.get('backdrop_path')):
                                continue
                            k = (kmt, int(kf['id']))
                            if k not in merged:
                                merged[k] = (kf, kmt, rank_offset + idx + 6)
                continue
            if rmt not in ('movie', 'tv'):
                continue
            if media_type in ('movie', 'tv') and rmt != media_type:
                continue
            if not raw.get('poster_path') and not raw.get('backdrop_path'):
                continue
            k = (rmt, int(raw['id']))
            if k not in merged:
                merged[k] = (raw, rmt, rank_offset + idx)

    # Always start with /search/multi. Asked at the same time, on connections that stay open:
    # the plural form of a singular query like 'avenger' or 'stranger thing', so TMDB does not
    # hide blockbuster plural franchises, and the dedicated endpoint of a Movies or Series filter.
    plural_q = _plural_query(q)
    # 'matrix 1999' also means Matrix, released in 1999, and 'dune 2' the second part of Dune.
    # The full text still wins: 'Blade Runner 2049'.
    numbered = re.fullmatch(r'(.*\S)\s+((?:19|20)\d\d|[2-9])', qf)
    bare, number = (numbered[1], int(numbered[2])) if numbered else ('', 0)
    f_bare = _SEARCH_POOL.submit(_search_fetch, '/search/multi', bare) if bare else None
    spec_path = {'movie': '/search/movie', 'tv': '/search/tv'}.get(media_type)
    f_plural = _SEARCH_POOL.submit(_search_fetch, '/search/multi', plural_q) if plural_q else None
    f_spec = _SEARCH_POOL.submit(_search_fetch, spec_path, q) if spec_path else None
    data = tmdb_get('/search/multi', {'query': q, 'language': LANGUAGE, 'include_adult': 'false'}, ttl=1800)
    ingest(data.get('results'), rank_offset=0)
    if f_plural:
        plural_data = _search_answer(f_plural)
        complete = complete and plural_data is not None
        if plural_data and not matched_people:
            ingest(plural_data.get('results'), rank_offset=2, collect_people=False)

    if f_bare:
        bare_data = _search_answer(f_bare)
        complete = complete and bare_data is not None
        if bare_data:
            ingest(bare_data.get('results'), rank_offset=2, collect_people=False)
    if bare and number < 10 and media_type != 'tv':
        nth = _nth_film(bare, number, merged)
        if nth:
            merged['movie', int(nth['id'])] = (nth, 'movie', 0)
            sequel = int(nth['id'])
    # 'king' or 'stone' is a word of known titles before it is anybody's name.
    if matched_people and max(m[0] for m in matched_people) == SURNAME_SCORE and (
            any(int(raw.get('vote_count') or 0) >= 500 and any(qf in _fold(name).split() for name in _titles(raw))
                for raw, _, _ in merged.values())
            or any(vc >= 500 and qf in words for _, _, _, _, words, vc, _, _ in _catalog_vocab()[0])):
        matched_people.clear()

    # If a specific media_type filter was chosen and no strong person matched, also use the dedicated endpoint.
    if f_spec and not matched_people and len(merged) < 8:
        sdata = _search_answer(f_spec)
        complete = complete and sdata is not None
        if sdata:
            ingest(sdata.get('results'), rank_offset=4, fallback_mt=media_type)
    elif f_spec:
        f_spec.cancel()

    # When a clear actor/director name matches, expand their full clean filmography first.
    person_entries = []
    if matched_people:
        matched_people.sort(key=lambda item: (-item[0], -item[1]))
        person_entries, credited = _person_filmography(matched_people[0][2], media_type)
        complete = complete and credited
    person_keys = {(rmt, int(raw['id'])) for _, rmt, raw in person_entries}

    if not person_entries and len(merged) < 4:
        rel_path = spec_path or '/search/multi'
        variants = [(v_idx, _SEARCH_POOL.submit(_search_fetch, rel_path, variant))
                    for v_idx, variant in enumerate(_relaxed_queries(q)) if not (plural_q and variant == plural_q)]
        for v_idx, future in variants:
            if len(merged) >= 8:
                future.cancel()
                continue
            vdata = _search_answer(future)
            complete = complete and vdata is not None
            if vdata:
                ingest(vdata.get('results'), rank_offset=12 + v_idx * 8)

    # Augment partial prefixes ('ave', 'stran', 'tom h') from the cached TMDB vocabulary (0 ms, no extra HTTP).
    if len(qf) >= 2:
        vocab_titles, vocab_people = _catalog_vocab()
        q_words = qf.split()
        several = len(q_words) >= 2
        for pfn, p_words, pname, pscore in vocab_people:
            # _person_prefix_match, with both names already split.
            if (pfn.startswith(qf) or (several and len(p_words) >= len(q_words)
                                       and all(p_words[i].startswith(w) for i, w in enumerate(q_words)))) \
                    and pscore > (people_candidates.get(pfn) or ('', 0.0))[1]:
                people_candidates[pfn] = (pname, pscore)
        if not person_entries:
            vocab_hits = []
            for vmt, vtid, ft, fo, words, vc, pop, raw_slim in vocab_titles:
                if (vmt, vtid) in merged:
                    continue
                if media_type in ('movie', 'tv') and vmt != media_type:
                    continue
                if ft.startswith(qf) or fo.startswith(qf):
                    vocab_hits.append((2, vc, pop, vmt, vtid, raw_slim))
                elif len(qf) >= 3 and any(w.startswith(qf) for w in words):
                    vocab_hits.append((1, vc, pop, vmt, vtid, raw_slim))
            vocab_hits.sort(key=lambda item: (-item[0], -item[1], -item[2]))
            for idx, (_, _, _, vmt, vtid, raw_slim) in enumerate(vocab_hits[:12]):
                merged[(vmt, vtid)] = (raw_slim, vmt, 4 + idx)

        # A title nobody rated may well be spelt like the mistake.
        if not person_entries and len(qf) >= 4 and not any(
                int(raw.get('vote_count') or 0) >= 50 and qf in _fold(name)
                for raw, _, _ in merged.values() for name in _titles(raw)):
            near = [(vc, vmt, vtid, raw_slim) for vmt, vtid, ft, fo, words, vc, _, raw_slim in vocab_titles
                    if media_type in ('all', None, '', vmt) and _mistyped(q_words, words)]
            for idx, (_, vmt, vtid, raw_slim) in enumerate(sorted(near, key=lambda hit: -hit[0])[:8]):
                merged[(vmt, vtid)] = (raw_slim, vmt, idx)
                corrected.add((vmt, vtid))
            name = max(((score, pname) for _, p_words, pname, score in vocab_people
                        if several and not near and _mistyped(q_words, p_words)), default=None)
            if name:
                found = _search_fetch('/search/person', name[1])
                complete = complete and found is not None
                person = next((p for p in (found or {}).get('results') or []
                               if _fold(p.get('name') or '') == _fold(name[1])), None)
                if person:
                    person_entries, credited = _person_filmography(person, media_type)
                    complete = complete and credited
                    person_keys = {(rmt, int(raw['id'])) for _, rmt, raw in person_entries}
                    qf = _fold(name[1])

    # Include local Spectre library matches that match fuzzily, hydrated with TMDB artwork so posters never go blank.
    local_candidates = []
    for it in ctx['library']['items']:
        if media_type in ('movie', 'tv') and it['media_type'] != media_type:
            continue
        k = (it['media_type'], it['tmdb_id'])
        if k in merged or k in person_keys:
            continue
        sc = _fuzzy_score(qf, it['title'], it['title'], popularity=8.0, rank_idx=20)
        if sc >= (90.0 if person_entries else 44.0):
            local_candidates.append((sc, it))
    wanted = {(it['media_type'], it['tmdb_id']) for _, it in local_candidates if it.get('tmdb_id')}
    local_meta = _title_metadata(wanted) if wanted else {}
    complete = complete and len(local_meta) == len(wanted)
    local_matches = []
    for sc, it in local_candidates:
        raw = local_meta.get((it['media_type'], it['tmdb_id'])) if it.get('tmdb_id') else None
        if raw:
            title = raw.get('title') or raw.get('name') or it['title']
            orig = raw.get('original_title') or raw.get('original_name') or title
            sc = _fuzzy_score(
                qf, title, orig,
                popularity=raw.get('popularity') or 8.0,
                rank_idx=8,
                vote_count=raw.get('vote_count') or 0,
            )
            local_matches.append((sc, ['tmdb', it['media_type'], raw]))
        else:
            local_matches.append((sc, ['local', it['media_type'], it['tmdb_id'], it['title']]))

    scored = [(prominence, ['tmdb', rmt, raw]) for prominence, rmt, raw in person_entries]
    for (rmt, tid), (raw, _, r_idx) in merged.items():
        if (rmt, tid) in person_keys:
            continue
        title = raw.get('title') or raw.get('name') or ''
        orig = raw.get('original_title') or raw.get('original_name') or ''
        sc = _fuzzy_score(
            qf, title, orig,
            popularity=raw.get('popularity') or 0.0,
            rank_idx=r_idx,
            vote_count=raw.get('vote_count') or 0,
        )
        if (rmt, tid) in corrected and int(raw.get('vote_count') or 0) >= 1000:
            sc += 25
        if rmt == 'movie' and tid == sequel:
            sc = max(sc, 150)
        if bare:
            released = (raw.get('release_date') or raw.get('first_air_date') or '')[:4]
            part = number < 10
            fits = (bool(_PART_WORDS[number] & {*_fold(title).split(), *_fold(orig).split()}) if part
                    else released.isdigit() and abs(int(released) - number) <= 1)
            if fits or part:
                sc = max(sc, 20 * fits + _fuzzy_score(bare, title, orig, popularity=raw.get('popularity') or 0.0,
                                                      rank_idx=r_idx, vote_count=raw.get('vote_count') or 0))
        # When an actor/director matched, drop partial-word noise ('Holland', 'Tom & Jerry')
        # and keep only titles that genuinely contain the full query.
        if person_entries and qf not in _fold(title) and qf not in _fold(orig):
            continue
        scored.append((sc, ['tmdb', rmt, raw]))
    scored.extend(local_matches)
    scored.sort(key=lambda pair: -pair[0])
    entries = [entry for _, entry in scored]
    # The completions read the titles of the first cards, which no live state changes.
    named = []
    for entry in entries[:16]:
        title, orig = _titles(entry[2]) if entry[0] == 'tmdb' else (entry[3], entry[3])
        named.append({'title': title, 'original_title': orig})
    suggestions = _build_search_suggestions(q, qf, named, media_type, people_candidates)
    # Track whether TMDB has more pages or actor filmography has overflow beyond page 1.
    total_pages = int((data or {}).get('total_pages') or 1)
    if person_entries:
        all_entries = [e[:3] for e in entries[:120]]
        return {
            'entries': all_entries[:32],
            'overflow': all_entries[32:],
            'suggestions': suggestions,
            'has_more': len(all_entries) > 32,
            'total_pages': 1,
        }, complete
    return {
        'entries': [e[:3] for e in entries[:32]],
        'overflow': [],
        'suggestions': suggestions,
        'has_more': total_pages > 1,
        'total_pages': min(10, total_pages),
    }, complete


def _search_cards(entries, ctx):
    """Overlay current library and watchlist state on a ranked search."""
    by_tmdb = ctx['library']['by_tmdb']
    cards = []
    for kind, mt, payload in entries:
        if kind == 'tmdb':
            cards.append(_normalize_tmdb_item(payload, mt, ctx))
        elif (mt, payload) in by_tmdb:
            cards.append(_normalize_local(by_tmdb[mt, payload], ctx))
    return cards


def _search_signature(ctx):
    """What a ranking depends on besides TMDB: the day (upcoming titles) and the library titles."""
    local = ctx['library']
    day = datetime.date.today().isoformat()
    with _SEARCH_LOCK:
        if _SEARCH_STATE['index'] is local and _SEARCH_STATE['day'] == day:
            return _SEARCH_STATE['sig']
    titles = sorted((it['media_type'], it['tmdb_id'] or 0, it['title']) for it in local['items'])
    sig = LANGUAGE + day + ':' + hashlib.blake2b(repr(titles).encode(), digest_size=8).hexdigest()
    with _SEARCH_LOCK:
        _SEARCH_STATE.update(index=local, day=day, sig=sig)
    return sig


def _search_cached(ident, sig):
    now = time.time()
    with _SEARCH_LOCK:
        plan = _SEARCH_PLANS.get(ident)
        if plan and plan['sig'] == sig and now - plan['ts'] < SEARCH_TTL:
            _SEARCH_PLANS.move_to_end(ident)
            return plan
    try:
        # The other API worker may already have ranked this query.
        plan = tv_db.cache_get('tmdb_cache', ident[1])
    except Exception:
        return None
    if not (isinstance(plan, dict) and plan.get('sig') == sig and isinstance(plan.get('ts'), (int, float))
            and now - plan['ts'] < SEARCH_TTL and isinstance(plan.get('suggestions'), list)
            and isinstance(plan.get('entries'), list)
            and all(isinstance(e, list) and len(e) == 3 and e[0] in ('tmdb', 'local')
                    and (isinstance(e[2], int) if e[0] == 'local' else isinstance(e[2], dict) and 'id' in e[2])
                    for e in plan['entries'])):
        return None
    _search_remember(ident, plan)
    return plan


def _search_remember(ident, plan):
    with _SEARCH_LOCK:
        _SEARCH_PLANS[ident] = plan
        _SEARCH_PLANS.move_to_end(ident)
        while len(_SEARCH_PLANS) > SEARCH_MEMORY:
            _SEARCH_PLANS.popitem(last=False)


def _search_store(ident, plan):
    _search_remember(ident, plan)
    _search_persist(ident, plan)


def _search_persist(ident, plan):
    now = time.time()
    with _SEARCH_LOCK:
        prune = now >= _SEARCH_STATE['prune']
        if prune:
            _SEARCH_STATE['prune'] = now + 60
    try:
        with tv_db.tv_db() as c:
            c.execute('INSERT OR REPLACE INTO tmdb_cache (cache_key, payload, expires_at) VALUES (?,?,?)',
                      (ident[1], json.dumps(plan), now + SEARCH_TTL))
            if prune:
                # Every keystroke is a query: drop the expired ones instead of keeping them a week.
                c.execute("DELETE FROM tmdb_cache WHERE cache_key >= 'search:' AND cache_key < 'search;' "
                          'AND expires_at < ?', (now,))
    except Exception:
        pass  # The other worker ranks it again.


def _search_plan(q, media_type, ctx):
    """One ranking per query for SEARCH_TTL, shared by both API workers through SQLite.
    Requests for a query that is being ranked wait for that ranking instead of asking TMDB again."""
    if len(q) > 120:
        return _search_rank(q, media_type, ctx)[0]
    kind = media_type if media_type in ('movie', 'tv') else 'all'
    ident = (str(tv_db.db_path()), f"search:{SEARCH_SCHEMA}:{kind}:{' '.join(q.split()).casefold()}")
    sig = _search_signature(ctx)
    plan = _search_cached(ident, sig)
    if plan:
        return plan
    with _SEARCH_LOCK:
        flight = _SEARCH_FLIGHTS.get(ident)
        leader = flight is None
        if leader:
            flight = _SEARCH_FLIGHTS[ident] = threading.Event()
    if not leader:
        flight.wait(20)
        plan = _search_cached(ident, sig)
        if plan:
            return plan
        # The other request failed, or ranked for another library: rank for this one.
        return _search_rank(q, media_type, ctx)[0]
    try:
        plan, complete = _search_rank(q, media_type, ctx)
        if complete:
            plan.update(sig=sig, ts=time.time())
            _search_store(ident, plan)
        return plan
    finally:
        with _SEARCH_LOCK:
            _SEARCH_FLIGHTS.pop(ident, None)
        flight.set()


_SEARCH_GENRE_ALIASES = {
    'comedy': (35, 35), 'comedies': (35, 35), 'humor': (35, 35),
    'action': (28, 10759),
    'horror': (27, 9648),
    'thriller': (53, 9648), 'thrillers': (53, 9648), 'suspense': (53, 9648),
    'scifi': (878, 10765), 'sci fi': (878, 10765), 'science fiction': (878, 10765), 'sf': (878, 10765),
    'fantasy': (14, 10765), 'animation': (16, 16), 'anime': (16, 16), 'drama': (18, 18),
    'crime': (80, 80), 'romance': (10749, 18), 'documentary': (99, 99), 'documentaries': (99, 99),
    'adventure': (12, 10759), 'family': (10751, 10751), 'war': (10752, 10768),
    'western': (37, 37),
    'mystery': (9648, 9648),
}


def _match_search_genre(query):
    qf = _fold(query)
    if not qf:
        return None
    return _SEARCH_GENRE_ALIASES.get(qf)


def _search_genre_page(movie_gid, tv_gid, media_type, ctx, page=1, target=24):
    """Paginated pure-genre search for both genre chips and typed genre queries (e.g. 'comedy')."""
    p = max(1, min(_MAX_ROW_PAGE, int(page)))
    want_movie = media_type in ('all', 'movie') and movie_gid is not None
    want_tv = media_type in ('all', 'tv') and tv_gid is not None
    if want_movie and not want_tv:
        cards, next_p, more = _fetch_expandable_cards(f'movie-g-{int(movie_gid)}', ctx, start_page=p, target=target, max_hops=3)
        return cards, next_p, more
    if want_tv and not want_movie:
        cards, next_p, more = _fetch_expandable_cards(f'tv-g-{int(tv_gid)}', ctx, start_page=p, target=target, max_hops=3)
        return cards, next_p, more
    if want_movie and want_tv:
        # Both lists advance by the same two TMDB pages: one page number describes them both.
        with ThreadPoolExecutor(max_workers=2) as pool:
            fm = pool.submit(_fetch_expandable_cards, f'movie-g-{int(movie_gid)}', ctx, p, 1000, 2)
            ft = pool.submit(_fetch_expandable_cards, f'tv-g-{int(tv_gid)}', ctx, p, 1000, 2)
            m_cards, _, m_more = fm.result()
            t_cards, _, t_more = ft.result()
        # Interleave 2 movies + 1 series so browsing feels varied and pure.
        out = []
        mi = ti = 0
        while mi < len(m_cards) or ti < len(t_cards):
            for _ in range(2):
                if mi < len(m_cards):
                    out.append(m_cards[mi])
                    mi += 1
            if ti < len(t_cards):
                out.append(t_cards[ti])
                ti += 1
        return out, p + 2, bool(m_more or t_more)
    return [], p + 1, False


def _search_text_page(q, media_type, ctx, page):
    """Fetch TMDB search page N >= 2 cleanly for infinite search scrolling."""
    p = max(2, min(10, int(page)))
    spec_path = {'movie': '/search/movie', 'tv': '/search/tv'}.get(media_type) or '/search/multi'
    data = tmdb_get(spec_path, {'query': q, 'language': LANGUAGE, 'include_adult': 'false', 'page': p}, ttl=1800)
    total_pages = min(10, int(data.get('total_pages') or p))
    cards = []
    seen = set()
    for raw in data.get('results') or []:
        rmt = raw.get('media_type') or (media_type if media_type in ('movie', 'tv') else ('tv' if raw.get('first_air_date') or raw.get('name') else 'movie'))
        if rmt not in ('movie', 'tv'):
            continue
        if media_type in ('movie', 'tv') and rmt != media_type:
            continue
        if not raw.get('poster_path') and not raw.get('backdrop_path'):
            continue
        card = _normalize_tmdb_item(raw, rmt, ctx)
        key = (card['media_type'], card['id'])
        if key in seen or key in ctx['profile']['disliked']:
            continue
        seen.add(key)
        cards.append(card)
    return cards, p + 1, p < total_pages


def search_catalog(query='', media_type='all', genre_id=None, page=1):
    try:
        return _search(query, media_type, genre_id, page)
    except (OSError, RuntimeError):
        if not tv_library.index()['items']:
            raise
        return _search(query, media_type, genre_id, page, offline=True)


def _search(query, media_type, genre_id, page, *, offline=False):
    ctx = _context()
    q = (query or '').strip()
    p = max(1, min(_MAX_ROW_PAGE, int(page or 1)))
    if offline or not tv_db.get_secret('tmdb_api_key'):
        qf = _fold(q)
        scored = []
        for it in ctx['library']['items']:
            if media_type in ('movie', 'tv') and it['media_type'] != media_type:
                continue
            sc = _fuzzy_score(qf, it['title'], it['title']) if qf else 1.0
            if not qf or sc >= 28.0:
                scored.append((sc, _normalize_local(it, ctx)))
        scored.sort(key=lambda pair: -pair[0])
        res_cards = [c for _, c in scored[(p-1)*30:p*30]]
        sugs = _build_search_suggestions(q, qf, res_cards, media_type, {}) if qf else []
        return {'query': q, 'results': res_cards, 'suggestions': sugs, 'page': p, 'next_page': p+1,
                'has_more': len(scored)>p*30 and p<_MAX_ROW_PAGE, 'configured': {'tmdb': False}}

    typed_genre = _match_search_genre(q) if (q and not genre_id) else None
    if typed_genre:
        m_gid, t_gid = typed_genre
        results, next_page, has_more = _search_genre_page(m_gid, t_gid, media_type, ctx, page=p, target=24)
        return {'query': q, 'results': results, 'suggestions': [], 'page': p, 'next_page': next_page,
                'has_more': has_more, 'configured': {'tmdb': True}}

    if q:
        if p == 1:
            plan = _search_plan(q, media_type, ctx)
            return {
                'query': q,
                'results': _search_cards(plan['entries'], ctx),
                'suggestions': plan['suggestions'],
                'page': 1,
                'next_page': 2,
                'has_more': bool(plan.get('has_more')),
                'configured': {'tmdb': True},
            }
        plan = _search_plan(q, media_type, ctx)
        overflow = plan.get('overflow') or []
        if overflow:
            chunk_size = 24
            start = (p - 2) * chunk_size
            slice_entries = overflow[start:start + chunk_size]
            has_more = (start + chunk_size) < len(overflow)
            return {
                'query': q,
                'results': _search_cards(slice_entries, ctx),
                'suggestions': [],
                'page': p,
                'next_page': p + 1,
                'has_more': has_more,
                'configured': {'tmdb': True},
            }
        results, next_page, has_more = _search_text_page(q, media_type, ctx, page=p)
        return {'query': q, 'results': results, 'suggestions': [], 'page': p, 'next_page': next_page,
                'has_more': has_more, 'configured': {'tmdb': True}}

    if genre_id:
        gid = int(genre_id)
        results, next_page, has_more = _search_genre_page(gid, gid, media_type, ctx, page=p, target=24)
        return {'query': q, 'results': results, 'suggestions': [], 'page': p, 'next_page': next_page,
                'has_more': has_more, 'configured': {'tmdb': True}}

    trend_path = {'movie': '/trending/movie/week', 'tv': '/trending/tv/week'}.get(media_type, '/trending/all/week')
    trend_mt = 'tv' if media_type == 'tv' else 'movie'
    data = tmdb_get(trend_path, {'language': LANGUAGE, 'region': REGION, 'page': p}, ttl=21600)
    total_pages = min(10, int(data.get('total_pages') or p))
    results = []
    for raw in data.get('results') or []:
        if raw.get('media_type') == 'person':
            continue
        if not raw.get('poster_path') and not raw.get('backdrop_path'):
            continue
        card = _normalize_tmdb_item(raw, trend_mt, ctx)
        if (card['media_type'], card['id']) in ctx['profile']['disliked']:
            continue
        results.append(card)
        if len(results) >= 24:
            break
    return {'query': q, 'results': results, 'suggestions': [], 'page': p, 'next_page': p + 1,
            'has_more': p < total_pages, 'configured': {'tmdb': True}}


def spotlight_radar(days, region, limit):
    """Rank cached discovery, trending and detail results without starting TMDB traffic."""
    today = datetime.date.today()
    horizon = (today + datetime.timedelta(days=days)).isoformat()
    wl, reacts = _get_user_signals()
    titles, dates = {}, {}
    with tv_db.tv_db() as c:
        rows = c.execute("""SELECT cache_key, payload FROM tmdb_cache WHERE expires_at >= ?
                            AND (cache_key LIKE '/discover/%' OR cache_key LIKE '/trending/%'
                              OR cache_key LIKE '/movie/%' OR cache_key LIKE '/tv/%')""", (time.time(),))
        for path, payload in rows:
            try:
                data = json.loads(payload)
            except ValueError:
                continue
            if not isinstance(data, dict):
                continue
            rd = re.fullmatch(r'/movie/(\d+)/release_dates\?.*', path)
            if rd:
                dates[int(rd[1])] = data
                continue
            if not (path.startswith(('/discover/', '/trending/', '/movie/upcoming?'))
                    or re.fullmatch(r'/(movie|tv)/\d+\?.*', path)):
                continue
            if 'language=' in path and f'language={LANGUAGE}' not in path:
                continue
            for rank, raw in enumerate(data.get('results') or [data], 1):
                if not isinstance(raw, dict) or not raw.get('id'):
                    continue
                mt = raw.get('media_type') or ('tv' if '/tv' in path else 'movie')
                key = mt, raw['id']
                if mt not in ('movie', 'tv') or (reacts.get(key) or {}).get('reaction') == 'dislike':
                    continue
                if mt == 'tv' and (_NON_SCRIPTED_GENRE_IDS.intersection(raw.get('genre_ids') or ())
                                   or _NON_SCRIPTED_TV_RE.search(raw.get('name') or '')):
                    continue
                title = titles.setdefault(key, {})
                # Discard credits, casts, recommendations and unrelated image lists.
                for field in ('title', 'original_title', 'name', 'original_name', 'first_air_date',
                              'next_episode_to_air', 'seasons', 'release_dates', 'release_date',
                              'poster_path', 'backdrop_path', 'popularity'):
                    if raw.get(field):
                        title[field] = raw[field]
                if any(i.get('iso_639_1') == LANG for i in (raw.get('images') or {}).get('logos') or []):
                    title['localized_logo'] = True
                if path.startswith('/trending/'):
                    title['trend'] = min(rank, title.get('trend', rank))
    candidates = []
    for (mt, tid), raw in titles.items():
        events = set()
        if mt == 'tv':
            events.add(('new-series', raw.get('first_air_date'), 'TMDB'))
            episode = raw.get('next_episode_to_air') or {}
            if episode.get('episode_number') == 1 and (episode.get('season_number') or 0) > 1:
                events.add(('returning-season', episode.get('air_date'), 'TMDB'))
            for season in raw.get('seasons') or []:
                if (season.get('season_number') or 0) > 1:
                    events.add(('returning-season', season.get('air_date'), 'TMDB'))
        else:
            releases = raw.get('release_dates') or dates.get(tid) or {}
            for territory in releases.get('results') or []:
                if territory.get('iso_3166_1') != region:
                    continue
                for release in territory.get('release_dates') or []:
                    kind = {2: 'theatrical', 3: 'theatrical', 4: 'digital', 5: 'physical'}.get(release.get('type'))
                    if kind:
                        events.add((kind, (release.get('release_date') or '')[:10], region))
            if not releases:
                events.add(('release', raw.get('release_date'), 'TMDB'))
        art = [k for k in ('poster', 'backdrop') if raw.get(k + '_path')]
        if raw.get('localized_logo'):
            art.append('logo-' + LANG)
        trend = raw.get('trend')
        interest = (mt, tid) in wl or (mt, tid) in reacts
        popularity = float(raw.get('popularity') or 0)
        score = popularity + max(0, 25 - (trend or 25)) + 5 * len(art) + 25 * interest
        for kind, date, territory in events:
            if not date or not today.isoformat() < date <= horizon:
                continue
            try:
                datetime.date.fromisoformat(date)
            except ValueError:
                continue
            candidates.append(dict(media_type=mt, tmdb_id=tid, title=raw.get('title') or raw.get('name'),
                                   original_title=raw.get('original_title') or raw.get('original_name'),
                                   date=date, territory=territory, event=kind, artwork=art, score=round(score, 2),
                                   rationale=dict(popularity=popularity, trending=trend, interest=interest)))
    return sorted(candidates, key=lambda x: (-x['score'], x['date'], x['tmdb_id'], x['event']))[:limit]
