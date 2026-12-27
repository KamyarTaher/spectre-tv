"""Normalize timeline markers without making playback depend on a network lookup."""
import json
import math
import re
import sqlite3

import requests
from . import core, tv_db

PATTERNS = (
    ('preview', re.compile(r'^(?:(?:chapter|chapitre)\s+)?(?:\d+\s*[-:.]\s*)?'
                           r'(?:(?:next episode |episode )?preview|next episode|(?:dans le )?prochain épisode|'
                           r'aperçu(?: du prochain épisode)?|次回予告|yokoku)(?:\s*[:–-]|$)', re.I)),
    ('recap', re.compile(r'\b(recap|previously)\b', re.I)),
    ('intro', re.compile(r"\b(opening|intro(?:duction)?|op)\b", re.I)),
    ('outro', re.compile(r'\b(cr[ée]dits|générique de fin|outro|ending)\b|^ED(?:\s*\d+|\s*[-:] .*)?$', re.I)),
    ('generic', re.compile(r'\btheme(?: music)?\b', re.I)),
)
AFTER_CREDITS = re.compile(
    r'\b(?:(?:post|mid|after|during|après|pendant)[\s-]*(?:(?:the|le|les)[\s-]+)?'
    r'(?:cr[ée]dits?|g[ée]n[ée]rique|ending|ED)|stinger)\b', re.I)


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
    scenes, credits = [], []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        tags = row.get('tags') or {}
        if not isinstance(tags, dict):
            continue
        title = str(tags.get('title') or tags.get('TITLE') or '').replace('_', ' ').strip()
        kind = 'scene' if AFTER_CREDITS.search(title) else next(
            (kind for kind, pattern in PATTERNS if pattern.search(title)), None)
        if not kind:
            continue
        marker = window(row.get('start_time'), row.get('end_time'), duration)
        if not marker:
            continue
        if kind == 'generic':
            kind = 'outro' if marker['start'] > duration / 2 else 'intro'
        if kind == 'preview' and (marker['start'] <= duration / 2 or marker['end'] - marker['start'] > 180):
            continue
        if kind in ('outro', 'scene'):
            if marker['start'] > duration / 2:
                (scenes if kind == 'scene' else credits).append(marker)
            continue
        if kind in ('recap', 'intro') and marker['start'] >= duration / 2:
            if re.fullmatch(r'ending theme(?: \d+)?', title, re.I):
                credits.append(marker)
            continue
        result.setdefault(kind, marker)
    if credits:
        credits.sort(key=lambda m: m['start'])
        result['outro'] = credits[0]
        if len(credits) > 1:
            result['credit_chapters'] = credits
    if scenes:
        result['post_credit_scenes'] = sorted(scenes, key=lambda m: m['start'])
    return result


def introdb(imdb_id, season=None, episode=None):
    if not core.settings.introdb or not isinstance(imdb_id, str) or not re.fullmatch(r'tt[0-9]{5,12}', imdb_id):
        return {}
    movie = season is None and episode is None
    key = f'introdb:{imdb_id}:movie' if movie else f'introdb:{imdb_id}:{season}:{episode}'
    try:
        data = tv_db.cache_get('tmdb_cache', key)
        if data is None:
            params = dict(imdb_id=imdb_id, is_movie='true') if movie else dict(
                imdb_id=imdb_id, season=season, episode=episode)
            response = requests.get('https://api.introdb.app/segments', timeout=(2, 3), params=params)
            if response.status_code == 404:
                tv_db.cache_set('tmdb_cache', key, {}, 86400)
                return {}
            response.raise_for_status()
            data = response.json()
            if (not isinstance(data, dict) or data.get('imdb_id', imdb_id) != imdb_id
                    or data.get('is_movie', movie) is not movie
                    or data.get('media_type', 'movie' if movie else 'tv') != ('movie' if movie else 'tv')
                    or (not movie and (data.get('season', season) != season or data.get('episode', episode) != episode))):
                return {}
            if movie:
                # The movie feed sometimes tags a scene at the very end as an intro.
                data = {k: v for k, v in data.items() if k in ('outro', 'post_credits', 'no_outro', 'no_post_credits')}
                data['is_movie'] = True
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


def _anime_ending(result, anime, duration, scenes):
    """Align with the file's credits. A logo at the start can shift both boundaries and the runtime equally."""
    ending = (anime or {}).get('ending')
    if not ending:
        return False
    shift = duration - anime['duration']
    credit = result.get('outro')
    preview = ending.get('preview_start')

    def add_preview(at):
        marker = window(at, duration, duration)
        if marker and not any(s['end'] > at + .5 for s in scenes):
            result.setdefault('preview', marker)

    if 'start' not in ending:
        if preview is not None and abs(shift) <= 2:
            add_preview(preview)
        return False
    if credit:
        if abs(shift) > 15 or abs(ending['start'] + shift - credit['start']) > 2:
            return False
        if not ending.get('mixed') and abs(ending['end'] + shift - credit['end']) > 2:
            return False
    elif abs(shift) <= 2:
        credit = window(ending['start'], ending['end'], duration)
        if not credit:
            return False
        result['outro'] = credit
    else:
        return False
    offset = credit['start'] - ending['start'] if ending.get('mixed') else credit['end'] - ending['end']
    if preview is not None and credit.get('confidence', 1) >= .8:
        add_preview(preview + offset)
    if scenes or 'credit_chapters' in result:
        return False  # Keep the file's own scenes, even when Anime Skip supplies the preview.
    if ending.get('mixed'):
        scene = dict(start=credit['start'], end=(result.get('preview') or {}).get('start', duration))
    elif 'scene_end' in ending:
        stop = ending['scene_end'] + offset
        scene = window(credit['end'], stop, duration)
        if not scene:
            return False
        if credit.get('confidence', 1) >= .8:
            scene['seek_from'] = credit['start']
    else:
        return True  # Only a trailer for the next episode.
    result['post_credits'] = scene
    result['post_credit_scenes'] = [scene]
    return True


def _credit_scenes(result, remote, duration, anime, episode):
    """Only jump across a marked stretch of credits. An unlabelled return may be a preview or more story."""
    scenes = list(result.get('post_credit_scenes', ()))
    if not scenes and not remote.get('no_post_credits'):
        raw = remote.get('post_credits')
        for row in raw if isinstance(raw, list) else [raw]:
            if not isinstance(row, dict):
                continue
            scene = window(row.get('start_sec'), row.get('end_sec'), duration, row.get('confidence', 1))
            if scene and scene['start'] > duration / 2:
                scenes.append(scene)
    if episode and _anime_ending(result, anime, duration, scenes):
        return
    # Overlapping chapter names refer to the same stretch of story. Never seek into its middle.
    ordered = []
    for scene in sorted(scenes, key=lambda m: m['start']):
        if ordered and scene['start'] <= ordered[-1]['end']:
            ordered[-1]['end'] = max(ordered[-1]['end'], scene['end'])
        else:
            ordered.append(dict(scene))
    credits = result.pop('credit_chapters', None) or ([result['outro']] if 'outro' in result else [])
    for i, credit in enumerate(credits):
        start, end = credit['start'], credit['end']
        stop = credits[i + 1]['start'] if i + 1 < len(credits) else duration
        reliable = not credit.get('guess') and credit.get('confidence', 1) >= .8
        for scene in ordered:
            if scene['end'] <= start or scene['start'] > end + 2 or scene['start'] >= stop:
                continue
            if reliable and scene.get('confidence', 1) >= .8 and start < scene['start']:
                scene['seek_from'] = start
            start = max(start, scene['end'])
        if not episode and start < end and stop - end > 4:
            # An unlabelled tail on a TV episode could be a spoiler. Only offer it for a film.
            tail = dict(start=end, end=stop, tail=True)
            if reliable and stop - end <= min(300, duration * .2):
                tail['seek_from'] = start
            ordered.append(tail)
    if ordered:
        ordered.sort(key=lambda m: m['start'])
        result['post_credit_scenes'] = ordered
        result['post_credits'] = ordered[0]  # Older players know one marker.


def merge(local, remote, duration, anime=None, *, episode=False):
    # Chapters are timed for this particular cut. Community markers fill gaps.
    result = dict(local)
    if not episode:
        result.pop('preview', None)
    if remote.get('is_movie'):
        # The movie feed has no edition ID. Ignore timings that end far from the end of this cut.
        scenes = remote.get('post_credits')
        rows = [remote.get('outro'), *(scenes if isinstance(scenes, list) else [scenes])]
        ends = [m.get('end_sec') for m in rows if isinstance(m, dict)]
        if (not ends or any(not isinstance(n, (int, float)) or not math.isfinite(n) for n in ends)
                or abs(max(ends) - duration) > 12):
            remote = {}
    for kind in ('recap', 'intro', 'outro'):
        raw = remote.get(kind)
        if not isinstance(raw, dict) or remote.get('no_' + kind):
            continue
        marker = window(raw.get('start_sec'), raw.get('end_sec'), duration, raw.get('confidence', 1))
        if marker and (kind != 'outro' or marker['start'] > duration / 2):
            result.setdefault(kind, marker)
    _credit_scenes(result, remote, duration, anime, episode)
    return result
