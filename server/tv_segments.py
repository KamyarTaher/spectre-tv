"""Normalize timeline markers without making playback depend on a network lookup."""
import json
import math
import re
import sqlite3

import requests
from . import core, tv_db

PATTERNS = (
    ('recap', re.compile(r'\b(recap|previously)\b', re.I)),
    ('intro', re.compile(r"\b(opening|intro(?:duction)?|op)\b", re.I)),
    ('outro', re.compile(r'\b(credits|outro|ending)\b', re.I)),
    ('generic', re.compile(r'\btheme(?: music)?\b', re.I)),
)


def window(start, end, duration, confidence=1):
    try:
        start, end, confidence = map(float, (start, end, confidence))
    except (ValueError, TypeError, OverflowError):
        return None
    if not all(map(math.isfinite, (start, end, confidence))) or not 0 <= confidence <= 1:
        return None
    if 0 <= start < min(end, duration) - 1:
        return dict(start=start, end=min(end, duration), confidence=confidence)


def chapters(rows, duration):
    result = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        tags = row.get('tags') or {}
        if not isinstance(tags, dict):
            continue
        title = str(tags.get('title') or tags.get('TITLE') or '').replace('_', ' ')
        if re.search(r'\bpost[ -]?credits\b', title, re.I):
            continue
        kind = next((kind for kind, pattern in PATTERNS if pattern.search(title)), None)
        if not kind:
            continue
        marker = window(row.get('start_time'), row.get('end_time'), duration)
        if not marker:
            continue
        if kind == 'generic':
            kind = 'outro' if marker['start'] > duration / 2 else 'intro'
        if kind == 'outro' and marker['start'] <= duration / 2:
            continue
        if kind in ('recap', 'intro') and marker['start'] >= duration / 2:
            continue
        result.setdefault(kind, marker)
    return result


def introdb(imdb_id, season, episode):
    if not core.settings.introdb or not isinstance(imdb_id, str) or not re.fullmatch(r'tt[0-9]{5,12}', imdb_id):
        return {}
    key = f'introdb:{imdb_id}:{season}:{episode}'
    try:
        data = tv_db.cache_get('tmdb_cache', key)
        if data is None:
            response = requests.get('https://api.introdb.app/segments', timeout=(2, 3),
                                    params=dict(imdb_id=imdb_id, season=season, episode=episode))
            if response.status_code == 404:
                tv_db.cache_set('tmdb_cache', key, {}, 86400)
                return {}
            response.raise_for_status()
            data = response.json()
            if (not isinstance(data, dict) or data.get('imdb_id', imdb_id) != imdb_id
                    or data.get('season', season) != season or data.get('episode', episode) != episode):
                return {}
            tv_db.cache_set('tmdb_cache', key, data, 30 * 86400)
        return data if isinstance(data, dict) else {}
    except (requests.RequestException, ValueError, OSError, sqlite3.Error):
        try:
            stale = tv_db.cache_get('tmdb_cache', key, allow_stale=True)
        except (OSError, sqlite3.Error):
            return {}
        return stale if isinstance(stale, dict) else {}


def credits_length(imdb_id, tmdb_id, season):
    """How long the end credits of this season run, from its other episodes: the shortest of those
    known, in seconds. Only good for offering the next episode, never for cutting this one."""
    prefix = f'introdb:{imdb_id}:{season}:'
    with tv_db.tv_db() as c:
        runtimes = {r['episode']: r['runtime_ticks'] / 10_000_000 for r in c.execute(
            "SELECT episode, runtime_ticks FROM tv_progress WHERE media_type='tv' AND tmdb_id=? AND season=?",
            (tmdb_id, season))}
        rows = c.execute('SELECT cache_key, payload FROM tmdb_cache WHERE cache_key >= ? AND cache_key < ?',
                         (prefix, prefix[:-1] + ';')).fetchall()
    lengths = []
    for row in rows:
        try:
            runtime = runtimes[int(row['cache_key'].rsplit(':', 1)[1])]
            length = runtime - float(json.loads(row['payload'])['outro']['start_sec'])
        except (KeyError, TypeError, ValueError):
            continue
        if 5 <= length <= 180:
            lengths.append(length)
    return min(lengths, default=0)


def merge(local, remote, duration):
    # Chapters are timed for this particular cut. Community markers fill gaps.
    result = dict(local)
    for kind in ('recap', 'intro', 'outro', 'post_credits'):
        raw = remote.get(kind)
        if not isinstance(raw, dict) or remote.get('no_' + kind):
            continue
        marker = window(raw.get('start_sec'), raw.get('end_sec'), duration, raw.get('confidence', 1))
        if marker and (kind != 'outro' or marker['start'] > duration / 2):
            result.setdefault(kind, marker)
    return result
