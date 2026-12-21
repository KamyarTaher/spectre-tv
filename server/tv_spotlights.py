"""Shared publication contract. Home reads only the last installed registry, never drafts."""
import copy
import datetime as dt
import functools
import json
import math
import os
from pathlib import Path
import re
import stat
import time

DEFAULT_REGISTRY = Path(__file__).resolve().parents[1] / 'web/tv/spotlights/registry.json'
FIELDS = {'schema_version', 'slug', 'enabled', 'media_type', 'tmdb_id', 'starts_at', 'ends_at',
          'priority', 'kicker', 'countdown_to', 'placement', 'entry', 'style', 'fallback_palette', 'audio'}
THEME = re.compile(r'theme\.([0-9a-f]{8,64})\.(mp3|m4a)')
MAX_REGISTRY = 512 * 1024


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), 'duplicate JSON key')
    return obj


def read_json(path, limit=16384):
    error = 'missing, linked or non-regular ' + path.name
    if not hasattr(os, 'O_NOFOLLOW'):
        require(not path.is_symlink(), error)
    # O_NONBLOCK avoids waiting for a writer if a FIFO replaces the registry.
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError(error) from exc
    try:
        require(stat.S_ISREG(os.fstat(fd).st_mode), error)
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            data = stream.read(limit + 1)
    finally:
        os.close(fd)
    require(len(data) <= limit, 'oversized ' + path.name)
    return json.loads(data.decode('utf-8'), object_pairs_hook=_unique)


def check_slug(slug):
    require(isinstance(slug, str) and len(slug) <= 80 and re.fullmatch('[a-z0-9]+(-[a-z0-9]+)*', slug),
            'invalid campaign slug')
    return slug


def instant(value):
    require(isinstance(value, str) and re.fullmatch(
        r'\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d{1,6})?)?(Z|[+-]\d\d:[0-5]\d)', value),
        'expected ISO-8601 date and time with explicit timezone')
    return dt.datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()


def validate_manifest(m, slug=None, *, published=False):
    fields = FIELDS | {'revision'} if published else FIELDS
    require(isinstance(m, dict) and fields - {'audio', 'countdown_to'} <= m.keys() <= fields,
            'missing or unknown manifest fields')
    require(type(m['schema_version']) is int and m['schema_version'] == 1 and type(m['enabled']) is bool,
            'invalid schema_version or enabled')
    require(check_slug(m['slug']) == (slug if slug is not None else m['slug']), 'slug differs from directory')
    require(m['media_type'] in ('movie', 'tv') and type(m['tmdb_id']) is int and 0 < m['tmdb_id'] < 2**53,
            'invalid TMDB target')
    require(m['placement'] == 'home-hero' and m['entry'] == 'scene.js' and m['style'] == 'scene.css',
            'invalid placement, entry or style')
    require(type(m['priority']) is int and 0 <= m['priority'] <= 1000, 'invalid priority')
    start, end = instant(m['starts_at']), instant(m['ends_at'])
    require(start < end, 'starts_at must precede ends_at')
    if m.get('countdown_to') is not None:
        require(start <= instant(m['countdown_to']) <= end, 'countdown outside schedule')
    text = m['kicker']
    require(isinstance(text, str) and text.strip() and len(text) <= 36 and text.isprintable()
            and not re.search(r'[<>]|://', text), 'invalid plain-text kicker')
    palette = m['fallback_palette']
    require(isinstance(palette, dict) and palette.keys() == {'base', 'ambient', 'highlight'}
            and all(isinstance(v, str) and re.fullmatch('#[0-9a-fA-F]{6}', v) for v in palette.values()),
            'invalid fallback_palette')
    audio = m.get('audio')
    if audio is not None:
        require(isinstance(audio, dict) and audio.keys() == {'src', 'origin', 'gain', 'sample_rate', 'loop_samples'},
                'audio required with src, origin, gain, sample_rate and loop_samples')
        require(isinstance(audio['src'], str) and THEME.fullmatch(audio['src'])
                and audio['origin'] == 'source'
                and type(audio['gain']) in (int, float) and 0 < audio['gain'] <= 1
                and type(audio['sample_rate']) is int and audio['sample_rate'] == 48000
                and type(audio['loop_samples']) is int and 15 * 48000 <= audio['loop_samples'] <= 150 * 48000,
                'invalid audio descriptor')
    if published:
        require(m['enabled'] and isinstance(m['revision'], str) and re.fullmatch('[0-9a-f]{12}', m['revision']),
                'expected enabled campaign with content revision')
    return start, end


def validate_registry(data):
    require(isinstance(data, dict) and data.keys() == {'version', 'spotlights'}
            and type(data['version']) is int and data['version'] == 1 and isinstance(data['spotlights'], list),
            'invalid registry')
    entries = []
    seen = set()
    for m in data['spotlights']:
        start, end = validate_manifest(m, published=True)
        require(m['slug'] not in seen, 'duplicate slug')
        seen.add(m['slug'])
        entries.append((start, end, m))
    return tuple(sorted(entries, key=lambda e: (-e[2]['priority'], -e[0], e[2]['slug'])))


@functools.lru_cache(maxsize=2)
def _load(path, identity):
    try:
        return validate_registry(read_json(path, MAX_REGISTRY))
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        return ()


def registry(default=DEFAULT_REGISTRY):
    if os.environ.get('SPECTRE_SPOTLIGHTS_ENABLED') == '0':
        return ()
    configured = os.environ.get('SPECTRE_SPOTLIGHTS_REGISTRY')
    path = Path(configured) if configured is not None else default
    try:
        if not path.is_absolute():
            return ()
        s = path.lstat()
        return _load(path, (s.st_dev, s.st_ino, s.st_mtime_ns, s.st_size))
    except (ValueError, OSError):
        return ()


def select(now=None, *, default=DEFAULT_REGISTRY):
    """Order is precomputed on publication. The end instant is inclusive."""
    entries = registry(default)
    if not entries:
        return None, None
    now = time.time() if now is None else now
    winner, boundaries = None, []
    for start, end, manifest in entries:
        if now < start:
            boundaries.append(math.ceil(start * 1000))
        elif now <= end and winner is None:
            winner = manifest
            boundaries.append(math.floor(end * 1000) + 1)
    if not boundaries:
        return None, None
    return copy.deepcopy(winner), {'now_ms': math.floor(now * 1000), 'next_change_ms': min(boundaries)}
