"""Index local media and keep playback history separate from the files."""
import hashlib
import datetime
import json
import logging
import re
import sqlite3
import stat
import threading
import time
import unicodedata
from pathlib import Path

from . import core, tv_cuts, tv_db, tv_stream_media
from .config import LANGUAGE
from .sources.base import file_identity
from .sources.local import extra_of

LOCAL_ID = 1 << 48
_SCAN_LOCK = threading.Lock()
changed = threading.Event()
_entries = {}
_aliases = {}    # The number a title had before TMDB knew it. A page that is open still asks for it.
TICKS = 10_000_000
GLANCE_SECONDS = 120
INDEX_CACHE_TTL = 2.0
_INDEX_LOCK = threading.Lock()
_INDEX_CACHE = {'key': None, 'until': 0.0, 'files': (), 'data': None}


def invalidate_index():
    with _INDEX_LOCK:
        _INDEX_CACHE['key'] = None
        _INDEX_CACHE['data'] = None


def norm(name):
    plain = unicodedata.normalize('NFKD', name or '')
    return ' '.join(re.findall(r'[^\W_]+', ''.join(c for c in plain if not unicodedata.combining(c)).casefold()))


def target(body):
    mt, tid = body.get('media_type'), body.get('tmdb_id')
    s, e = (body.get('season', 1), body.get('episode', 1)) if mt == 'tv' else (0, body.get('episode') if mt == 'bonus' else 0)
    if (mt not in ('movie', 'tv', 'bonus') or any(type(v) is not int or not 0 <= v < 2**53 for v in (tid, s, e))
            or not tid or (mt != 'movie' and not e)):
        raise ValueError('Invalid movie or episode')
    return mt, tid, s, e


def _identify(mt, title, year, lookup, known_ids):
    cache = 'library:' + json.dumps([mt, norm(title), year])
    known = known_ids.get(cache)
    if known or not lookup:
        return known
    from .tv_catalog import tmdb_get
    params = {'query': title, 'language': LANGUAGE}
    if year:
        params['year' if mt == 'movie' else 'first_air_date_year'] = year
    matches = tmdb_get('/search/' + mt, params, ttl=86400)['results']
    for row in matches:
        date = row.get('release_date') or row.get('first_air_date') or ''
        if year and date and date[:4] != str(year):
            continue
        if any(norm(title) == norm(row.get(k)) for k in ('title', 'name', 'original_title', 'original_name')):
            tv_db.kv_set(cache, row['id'])
            return row['id']


def _local_id(entry):
    # Keep IDs exactly representable in JavaScript and separate from TMDB IDs.
    name = entry.key if entry.media_type == 'movie' else f'tv:{norm(entry.title)}:{entry.year}'
    return LOCAL_ID + int.from_bytes(hashlib.sha256(name.encode()).digest()[:6], 'big')


def _sources(only_transfers):
    if only_transfers:
        # A transfer status update must not walk both folders again.
        for key, (adapter, entry, _, _) in _entries.items():
            if adapter is core.source:
                yield adapter, key, entry
    elif core.source:
        for entry in core.source.scan():
            yield core.source, 'library:' + entry.key, entry
    for name, extra in core.extras:
        if only_transfers and not extra.live:
            for key, (adapter, entry, _, _) in _entries.items():
                if adapter is extra:
                    yield adapter, key, entry
            continue
        try:
            for entry in extra.scan():
                yield extra, f'optional:{name}:{entry.key}', entry
        except Exception as exc:
            logging.getLogger(__name__).warning('Could not read the source %s (%s)', name, type(exc).__name__)


def scan(lookup=True, stop=None, *, only_transfers=False):
    """Resolve matches outside the transaction. Replace the whole index in one commit."""
    global _entries, _aliases
    with _SCAN_LOCK:
        entries, matches, rows, aliases, extras, films = {}, {}, [], {}, [], {}
        with tv_db.tv_db() as c:
            known_ids = {key: int(value) for key, value in c.execute(
                "SELECT key,value FROM kv WHERE key LIKE 'library:%'") if value.isdigit()}
        online = lookup and bool(tv_db.get_secret('tmdb_api_key'))
        for adapter, source_key, entry in _sources(only_transfers):
            if stop and stop.is_set():
                return 0
            if source_key in entries:
                raise ValueError('Duplicate source key')
            try:
                identity = entry.identity
                if not identity:
                    if entry.progress < 1:
                        identity = (0, 0, 0, 0)
                    else:
                        path = adapter.resolve(entry)
                        if not isinstance(path, Path) or not path.is_absolute():
                            raise FileNotFoundError
                        identity = file_identity(path.stat())
            except OSError:
                continue
            if entry.media_type == 'bonus':
                extras.append((source_key, adapter, entry, identity))
                continue
            mt = entry.media_type
            key = (mt, entry.title, entry.year)
            if not entry.tmdb_id and key not in matches:
                try:
                    matches[key] = _identify(*key, online, known_ids)
                except (RuntimeError, OSError, ValueError, KeyError):
                    matches[key] = None
            generated = _local_id(entry)
            tid = entry.tmdb_id or matches.get(key) or generated
            if tid != generated:
                aliases[mt, generated] = tid
            entries[source_key] = (adapter, entry, identity, tid)
            rows.append((source_key, mt, tid, entry.season, entry.episode, identity[2],
                         entry.modified, entry.title, entry.year, '{}'))
            if mt == 'movie':
                films.setdefault((norm(entry.title), entry.year), tid)
        for source_key, adapter, entry, identity in extras:
            # On the page of its film, by the same name and year. Without that film there is no page to show it on.
            tid = films.get((norm(entry.title), entry.year))
            if tid:
                entries[source_key] = (adapter, entry, identity, tid)
                rows.append((source_key, 'bonus', tid, 0, entry.episode, identity[2], entry.modified, entry.title, entry.year, '{}'))
        with tv_db.tv_db() as c:
            c.execute('BEGIN IMMEDIATE')
            previous = c.execute('SELECT * FROM tv_library ORDER BY file_path').fetchall()
            different = sorted(rows) != list(map(tuple, previous))
            if different:
                for (mt, old), new in aliases.items():
                    for table in ('tv_progress', 'watchlist', 'reactions'):
                        c.execute(f'UPDATE OR IGNORE {table} SET tmdb_id=? WHERE media_type=? AND tmdb_id=?',
                                  (new, mt, old))
                    if mt == 'movie':
                        c.execute("UPDATE OR IGNORE tv_progress SET tmdb_id=? WHERE media_type='bonus' AND tmdb_id=?", (new, old))
                    if mt == 'tv':
                        c.execute('UPDATE OR IGNORE series_media_prefs SET tmdb_id=? WHERE tmdb_id=?', (new, old))
                c.execute('DELETE FROM tv_library')
                c.executemany('INSERT INTO tv_library VALUES (?,?,?,?,?,?,?,?,?,?)', rows)
        _entries, _aliases = entries, aliases
        if different:
            from . import tv_catalog
            tv_catalog.invalidate_home_cache()
        return len(rows)


def refresh(stop):
    """Match outside the scan lock so slow metadata never holds up a manual rescan."""
    while not stop.is_set():
        changed.clear()
        try:
            if tv_db.get_secret('tmdb_api_key'):
                missing = {(e.media_type, e.title, e.year) for _, e, _, tid in _entries.values()
                           if tid >= LOCAL_ID and e.media_type != 'bonus'}
                matched = False
                for key in missing:
                    while not stop.is_set() and not changed.is_set() and core.picture_busy():
                        stop.wait(1)
                    if stop.is_set() or changed.is_set():
                        break
                    try:
                        if _identify(*key, True, {}):
                            matched = True
                    except (RuntimeError, OSError, ValueError, KeyError):
                        break  # Retry at the next scan, without a timeout for each title.
                if matched and not stop.is_set():
                    scan(lookup=False, stop=stop)
            tv_db.prune_expired_cache()
        except (OSError, ValueError, sqlite3.Error):
            logging.getLogger(__name__).warning('Could not refresh the local library')
        if not changed.wait(core.settings.scan_interval or None) and not stop.is_set():
            try:
                scan(lookup=False, stop=stop)
            except (OSError, ValueError, sqlite3.Error):
                logging.getLogger(__name__).warning('Could not rescan the local library')


def refresh_transfers(stop):
    failed = False
    while not stop.wait(3):
        try:
            scan(lookup=False, stop=stop, only_transfers=True)
            core.pace()
            failed = False
        except (OSError, ValueError, sqlite3.Error) as exc:    # A full disk must not stop the server.
            if not failed:
                logging.getLogger(__name__).warning('Could not update what is downloading (%s)', exc)
            failed = True


def current_id(media_type, tmdb_id):
    return _aliases.get((media_type, tmdb_id), tmdb_id)


def resolve(key):
    pair = _entries.get(key)
    if not pair:
        raise FileNotFoundError
    adapter, entry, identity, _ = pair
    if entry.progress < 1:
        raise FileNotFoundError
    path = adapter.resolve(entry)
    if not isinstance(path, Path) or not path.is_absolute() or file_identity(path.stat()) != identity:
        raise FileNotFoundError
    return path


def downloads():
    active = []
    snapshot = _entries
    complete = {(e.media_type, tid, e.season, e.episode) for _, e, _, tid in snapshot.values() if e.progress == 1}
    for _, entry, identity, tid in snapshot.values():
        if (entry.media_type, tid, entry.season, entry.episode) in complete:
            continue
        if entry.progress < 1:
            left = identity[2] * (1 - entry.progress)
            active.append(dict(media_type=entry.media_type, tmdb_id=tid, title=entry.title,
                               season=entry.season, episode=entry.episode, status='downloading',
                               progress=round(100 * entry.progress, 1), speed=entry.speed, size=identity[2],
                               eta=int(left / entry.speed) if entry.speed else 0))
    return active


def titles(adapter):
    """What a source has in the library, by its own keys."""
    return {entry.key: dict(media_type=entry.media_type, id=tid, title=entry.title, year=entry.year, season=entry.season,
                            episode=entry.episode, progress=entry.progress)
            for source, entry, _, tid in _entries.values() if source is adapter}


def _cut(source_key):
    """The cut a film file holds, by its name or its folder."""
    path = Path(source_key)
    return tv_cuts.of(path.stem, path.parent.name)


def watched_cut(key):
    """The cut this film was last watched in, None when it never was."""
    return tv_db.kv_get(f'cut:{key[1]}') if key[0] == 'movie' else None


def going_on(key):
    """The cut of a film left in the middle, None when there is nothing to resume."""
    return watched_cut(key) if key[0] == 'movie' and playback(progress(key))['resume_ticks'] else None


def _files(key, cut=None):
    """Every file of a title, or of this cut of a film. The one to open first: the cut it was watched in, then the largest."""
    with tv_db.tv_db() as c:
        files = [row['file_path'] for row in c.execute(
            """SELECT file_path FROM tv_library WHERE media_type=? AND tmdb_id=?
               AND season=? AND episode=? ORDER BY file_path LIKE 'optional:%', size DESC""", key)]
    if key[0] != 'movie':
        return files
    if cut:
        meant = tv_cuts.meant(cut, map(_cut, files))
        return [f for f in files if _cut(f) in meant]
    files = [f for f in files if _cut(f) != tv_cuts.BONUS] or files      # Extras are not the film.
    watched = watched_cut(key) if len(files) > 1 else None
    if watched:
        files.sort(key=lambda f: (_cut(f) != watched, not tv_cuts.same(_cut(f), watched)))
    return files


def cut_runtimes(key):
    """{cut: minutes} for the cuts of a film whose length is known, never an estimate. Playing a file analyses it: that is
    kept for good here, the analysis itself is not. Theatrical: what TMDB gives, unless it is another cut's."""
    kept = tv_db.kv_get(f'runtimes:{key[1]}', {})
    found = dict(kept)
    for source_key in _files(key):
        try:
            seen = tv_stream_media.cached_probe(tv_stream_media.cue_cache_key(resolve(source_key)))
        except (ValueError, OSError):
            continue
        minutes = seen and tv_stream_media.film_minutes(seen[0]['info'])
        if minutes:
            found[_cut(source_key)] = minutes
    if found != kept:
        tv_db.kv_set(f'runtimes:{key[1]}', found)
    listed = round(_listed_runtime(key) / 60)
    if listed and abs(found.get(tv_cuts.CINEMA, listed) - listed) <= 2:
        found[tv_cuts.CINEMA] = listed
    return found


def film_cuts(tmdb_id):
    """The cuts of a film to choose between on its page, [] when there is only one."""
    key = ('movie', int(tmdb_id), 0, 0)
    ready, growing = [], []
    for source_key in _files(key):
        pair = _entries.get(source_key)
        if pair:
            (ready if pair[1].progress >= 1 else growing).append(_cut(source_key))
    return tv_cuts.choices(ready, growing, (watched_cut(key),), going_on=going_on(key), runtimes=cut_runtimes(key))


def film_extras(tmdb_id):
    """The videos that come with a film, each one played on its own and with its own position."""
    items = {}
    with tv_db.tv_db() as c:
        rows = c.execute("""SELECT * FROM tv_library LEFT JOIN tv_progress USING(media_type,tmdb_id,season,episode)
                            WHERE media_type='bonus' AND tmdb_id=? ORDER BY file_path""", (int(tmdb_id),)).fetchall()
    for row in _present(rows):
        _, title, section = extra_of(Path(row['file_path'].partition('bonus/')[2]))
        items.setdefault(row['episode'], dict(id=row['episode'], title=title, section=section, on_disk=True, **playback(dict(row))))
    return sorted(items.values(), key=lambda item: item['section'] != '')


def source_cut(key, path=None, cut=None):
    """The cut of the film about to play, None for an episode."""
    if key[0] != 'movie':
        return None
    if path:
        for source_key in _files(key):
            try:
                if resolve(source_key) == path:
                    return _cut(source_key)
            except (ValueError, OSError):
                continue
    return next(map(_cut, _files(key, cut)), tv_cuts.CINEMA)


def same_moment(saved, key, cut):
    """Where to go on in this cut, in seconds, when the film was left in another. Scenes were added all along, so a
    shorter one is entered in proportion, and a minute early: seeing a little again is better than missing some."""
    pos, watched = playback(saved)['resume_ticks'] / TICKS, watched_cut(key)
    if not pos or not watched or tv_cuts.same(cut, watched):
        return pos
    runtime = _listed_runtime(key) if cut == tv_cuts.CINEMA else 0        # The runtime TMDB gives is that of cinemas.
    return max(0, pos * min(1, (runtime or float('inf')) / (saved['runtime_ticks'] / TICKS)) - 60)


def lookup(key, cut=None):
    for source_key in _files(key, cut):
        try:
            return resolve(source_key)
        except (ValueError, OSError):
            continue


def growing_entry(source_key):
    pair = _entries.get(source_key)
    return pair and pair[1].progress < 1


def playable(key, cut=None):
    return lookup(key, cut) or any(growing_entry(k) for k in _files(key, cut))


def open_video(key, cut=None):
    if path := lookup(key, cut):
        return path
    for source_key in _files(key, cut):
        pair = _entries.get(source_key)
        if pair and pair[1].progress < 1:
            adapter, entry, _, _ = pair
            return adapter.resolve(entry)
    raise FileNotFoundError


def progress(key):
    with tv_db.tv_db() as c:
        row = c.execute('SELECT * FROM tv_progress WHERE media_type=? AND tmdb_id=? AND season=? AND episode=?', key).fetchone()
        return dict(row) if row else {}


def known_runtime(key):
    """Seconds, from an earlier viewing or from TMDB data already here, 0 when neither tells. Not from the file."""
    return (progress(key).get('runtime_ticks') or 0) / TICKS or _listed_runtime(key)


def _listed_runtime(key):
    if key[0] == 'bonus':
        return 0
    if key[0] == 'tv':
        episodes = (_season_data(key[1], key[2]) or {}).get('episodes') or []
        minutes = next((e.get('runtime') for e in episodes if e.get('episode_number') == key[3]), 0)
    else:
        # Whatever the language and the fields asked for. tv_catalog knows the exact keys, and takes 0.4 s to load.
        with tv_db.tv_db() as c:
            path = f'/movie/{int(key[1])}'              # The keys go on with "?", and "@" comes next.
            rows = c.execute('SELECT payload FROM tmdb_cache WHERE cache_key>=? AND cache_key<?', (path + '?', path + '@')).fetchall()
        minutes = next(filter(None, (json.loads(row[0]).get('runtime') for row in rows)), 0)
    return 60 * (minutes or 0)


def glanced(pos, duration):
    """A title opened for a moment, in any one unit of TICKS: nothing to resume, not a second viewing."""
    limit = GLANCE_SECONDS * TICKS
    return pos < (min(limit, duration * .05) if duration else limit)


def save(key, pos, duration, ended=False, *, pending_scene=False, cut=None):
    if duration <= 0:
        return
    pos = min(max(0, pos), duration)
    pct = 100 * pos / duration
    watched = not pending_scene and (ended or pct >= (90 if key[0] == 'tv' else 92)
               or (key[0] == 'tv' and duration >= 1200 and duration - pos <= 150))
    with tv_db.tv_db() as c:
        if not watched and glanced(pos * TICKS, duration * TICKS):
            # Back at the start for a moment: what was watched, or half watched, stays so.
            row = c.execute('SELECT played, position_ticks, runtime_ticks FROM tv_progress '
                            'WHERE media_type=? AND tmdb_id=? AND season=? AND episode=?', key).fetchone()
            if row and (row['played'] or not glanced(row['position_ticks'], row['runtime_ticks'])):
                return
        c.execute('INSERT OR REPLACE INTO tv_progress VALUES (?,?,?,?,?,?,?,?,?)',
                  (*key, round(pos * TICKS), round(duration * TICKS), int(watched), pct, time.time()))
        if cut and key[0] == 'movie':
            c.execute('INSERT OR REPLACE INTO kv (key, value, updated) SELECT ?1,?2,?3 WHERE NOT EXISTS '
                      '(SELECT 1 FROM kv WHERE key=?1 AND value=?2)', (f'cut:{key[1]}', json.dumps(cut), time.time()))
    invalidate_index()


def _clear_dismissed(c, dkey, now):
    row = c.execute("SELECT value FROM kv WHERE key='dismissed_continue'").fetchone()
    dismissed = json.loads(row[0]) if row else {}
    if isinstance(dismissed, dict) and dkey in dismissed:
        del dismissed[dkey]
        c.execute("INSERT OR REPLACE INTO kv (key, value, updated) VALUES ('dismissed_continue', ?, ?)",
                  (json.dumps(dismissed), now))


def mark_progress(body):
    """Explicitly mark a title/episode/season watched or unwatched, or dismiss from Continue Watching."""
    if not isinstance(body, dict):
        raise ValueError('Invalid request')
    action = body.get('action')
    if action not in ('watched', 'unwatched', 'dismiss'):
        raise ValueError('Unknown progress action')
    mt = body.get('media_type')
    tid = body.get('tmdb_id')
    if mt not in ('movie', 'tv') or type(tid) is not int or not 0 < tid < 2**53:
        raise ValueError('Invalid title')
    now = time.time()
    dkey = f'{mt}:{tid}'
    if action == 'dismiss':
        with tv_db.tv_db() as c:
            c.execute('BEGIN IMMEDIATE')
            if mt == 'movie':
                c.execute(
                    "DELETE FROM tv_progress WHERE media_type='movie' AND tmdb_id=? AND season=0 AND episode=0",
                    (tid,),
                )
                _clear_dismissed(c, dkey, now)
            else:
                row = c.execute("SELECT value FROM kv WHERE key='dismissed_continue'").fetchone()
                dismissed = json.loads(row[0]) if row else {}
                if not isinstance(dismissed, dict):
                    dismissed = {}
                dismissed[dkey] = now
                if len(dismissed) > 256:
                    for old in sorted(dismissed, key=dismissed.get)[:-256]:
                        del dismissed[old]
                c.execute("INSERT OR REPLACE INTO kv (key, value, updated) VALUES ('dismissed_continue', ?, ?)",
                          (json.dumps(dismissed), now))
        invalidate_index()
        return {'action': 'dismiss', 'dismissed': True}

    season = body.get('season')
    episode = body.get('episode')
    if mt == 'tv':
        if season is not None and (type(season) is not int or not 0 <= season < 2**31):
            raise ValueError('Invalid season')
        if episode is not None and (type(episode) is not int or not 0 < episode < 2**31 or season is None):
            raise ValueError('Invalid episode')

    if action == 'unwatched':
        with tv_db.tv_db() as c:
            c.execute('BEGIN IMMEDIATE')
            if mt == 'movie':
                cur = c.execute(
                    "DELETE FROM tv_progress WHERE media_type='movie' AND tmdb_id=? AND season=0 AND episode=0",
                    (tid,),
                )
            elif season is None:
                cur = c.execute("DELETE FROM tv_progress WHERE media_type='tv' AND tmdb_id=?", (tid,))
            elif episode is None:
                cur = c.execute(
                    "DELETE FROM tv_progress WHERE media_type='tv' AND tmdb_id=? AND season=?",
                    (tid, season),
                )
            else:
                cur = c.execute(
                    "DELETE FROM tv_progress WHERE media_type='tv' AND tmdb_id=? AND season=? AND episode=?",
                    (tid, season, episode),
                )
            updated = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            _clear_dismissed(c, dkey, now)
        invalidate_index()
        return {'action': action, 'updated': updated}

    targets = []
    if mt == 'movie':
        targets = [('movie', tid, 0, 0)]
    elif season is not None and episode is not None:
        targets = [('tv', tid, season, episode)]
    elif season is not None:
        cached = tv_db.cache_get('tmdb_cache', f'/tv/{tid}/season/{season}?language={LANGUAGE}', allow_stale=True) or {}
        today = datetime.date.today().isoformat()
        eps = [int(ep['episode_number']) for ep in (cached.get('episodes') or [])
               if ep.get('episode_number') and (not ep.get('air_date') or ep['air_date'] <= today)]
        if not eps:
            with tv_db.tv_db() as c:
                eps = sorted({r[0] for r in c.execute(
                    "SELECT episode FROM tv_library WHERE media_type='tv' AND tmdb_id=? AND season=?", (tid, season)
                )} | {r[0] for r in c.execute(
                    "SELECT episode FROM tv_progress WHERE media_type='tv' AND tmdb_id=? AND season=?", (tid, season)
                )})
        targets = [('tv', tid, season, e) for e in eps]
    else:
        with tv_db.tv_db() as c:
            pairs = sorted({(r[0], r[1]) for r in c.execute(
                "SELECT season, episode FROM tv_library WHERE media_type='tv' AND tmdb_id=?", (tid,)
            )} | {(r[0], r[1]) for r in c.execute(
                "SELECT season, episode FROM tv_progress WHERE media_type='tv' AND tmdb_id=?", (tid,)
            )})
        targets = [('tv', tid, s, e) for s, e in pairs]
    with tv_db.tv_db() as c:
        c.execute('BEGIN IMMEDIATE')
        for k in targets:
            prev = c.execute(
                'SELECT runtime_ticks FROM tv_progress WHERE media_type=? AND tmdb_id=? AND season=? AND episode=?', k
            ).fetchone()
            runtime = int(prev[0]) if prev and prev[0] else (45 * 60 * TICKS if mt == 'tv' else 100 * 60 * TICKS)
            c.execute('INSERT OR REPLACE INTO tv_progress VALUES (?,?,?,?,?,?,?,?,?)',
                      (*k, runtime, runtime, 1, 100.0, now))
        _clear_dismissed(c, dkey, now)
    invalidate_index()
    return {'action': action, 'updated': len(targets)}


def playback(row):
    ticks = row.get('position_ticks') or 0
    duration = row.get('runtime_ticks') or 0
    played = bool(row.get('played'))
    started = not played and not glanced(ticks, duration)
    return dict(played=played, played_pct=round(row.get('played_pct') or 0, 1) if played or started else 0,
                resume_ticks=ticks if started else 0,
                remaining_min=max(0, (duration - ticks + 599999999) // 600000000) if started else 0,
                updated=row.get('updated') or 0)


def _season_data(tid, s, *, fetch=False, season_cache=None):
    path = f'/tv/{tid}/season/{s}'
    cache_key = path + f'?language={LANGUAGE}'
    cached = (tv_db.cache_get('tmdb_cache', cache_key, allow_stale=True)
              if season_cache is None else season_cache.get(cache_key))
    if fetch and not cached and tv_db.get_secret('tmdb_api_key'):
        from .tv_catalog import tmdb_get
        cached = tmdb_get(path, {'language': LANGUAGE}, ttl=43200)
    return cached


def next_episode(key, fetch=False, *, season_cache=None):
    """Never offer an episode that cannot play, or skip a known gap."""
    if key[0] != 'tv':
        return None
    _, tid, season, episode = key
    for s, e in ((season, episode + 1), (season + 1, 1)):
        cached = _season_data(tid, s, fetch=fetch and tid < LOCAL_ID, season_cache=season_cache)
        episodes = (cached or {}).get('episodes') or []
        ep = next((ep for ep in episodes if ep.get('episode_number') == e), {})
        if playable(('tv', tid, s, e)):
            return dict(season=s, episode=e, name=ep.get('name') or f'Episode {e}', ready=True)
        if any((ep.get('episode_number') or 0) >= e for ep in episodes):
            return None
        with tv_db.tv_db() as c:
            if c.execute("SELECT 1 FROM tv_library WHERE media_type='tv' AND tmdb_id=? AND season=? AND episode>?",
                         (tid, s, e)).fetchone():
                return None


_SEASON_DATES = {}  # Cached season -> the expiry of its row and what the index reads of it.


def _season_dates(keys):
    """The numbers and days of cached seasons. A whole season is big: it is parsed again only when its row changed."""
    keys = list(dict.fromkeys(keys))
    rows = {}
    with tv_db.tv_db() as c:
        for start in range(0, len(keys), 400):
            batch = keys[start:start + 400]
            rows.update(c.execute(f"""SELECT cache_key,expires_at FROM tmdb_cache
                                      WHERE cache_key IN ({','.join('?' * len(batch))})""", batch).fetchall())
    changed = [key for key, expiry in rows.items() if _SEASON_DATES.get(key, (None,))[0] != expiry]
    for key, season in tv_db.tmdb_many(changed, allow_stale=True).items():
        _SEASON_DATES[key] = rows[key], {'episodes': [
            {k: ep[k] for k in ('episode_number', 'air_date') if k in ep} for ep in season.get('episodes') or []]}
    return {key: _SEASON_DATES[key][1] for key in rows if key in _SEASON_DATES}


def _next_air_date(tid, season, watched, seasons):
    """The day of the next episode, once all that came out in this season and the one after has been seen."""
    today = datetime.date.today().isoformat()
    coming = []
    for s in (season, season + 1):
        for ep in (_season_data(tid, s, season_cache=seasons) or {}).get('episodes') or []:
            date = ep.get('air_date') or ''
            if date > today:
                coming.append(date)
            elif date and not (watched.get((s, ep.get('episode_number'))) or {}).get('played'):
                return ''
    return min(coming, default='')


def _snapshot_entry(key):
    pair = _entries.get(key)
    # The optional source publishes checked identities every three seconds.
    # Browsing hundreds of titles must never require one RPC per file.
    return pair and (pair[0].live or pair[1].progress < 1)


def _present(rows):
    for row in rows:
        try:
            if not _snapshot_entry(row['file_path']):
                resolve(row['file_path'])
            yield row
        except (OSError, ValueError):
            continue


def count_titles():
    with tv_db.tv_db() as c:
        rows = c.execute("SELECT media_type,tmdb_id,file_path,size FROM tv_library WHERE media_type<>'bonus'").fetchall()
    return len({(r['media_type'], r['tmdb_id']) for r in _present(rows)})


def _episode(row, meta):
    return dict(season_number=row['season'], episode_number=row['episode'],
                name=meta.get('episode_name', ''), **playback(dict(row)))


def season_state(tid, season):
    """Fetch local available episodes and season progress in a single DB connection."""
    with tv_db.tv_db() as c:
        lib_rows = c.execute('''SELECT * FROM tv_library LEFT JOIN tv_progress USING(media_type,tmdb_id,season,episode)
                                WHERE media_type='tv' AND tmdb_id=? AND season=? ORDER BY mtime DESC''',
                             (tid, season)).fetchall()
        prog_rows = c.execute('''SELECT * FROM tv_progress
                                 WHERE media_type='tv' AND tmdb_id=? AND season=?''',
                              (tid, season)).fetchall()
    available = {}
    for r in _present(lib_rows):
        if r['episode'] not in available:
            available[r['episode']] = _episode(r, json.loads(r['metadata']))
    prog = {r['episode']: playback(dict(r)) for r in prog_rows}
    return available, prog


def _files_unchanged(files):
    for path_str, size in files:
        try:
            if _snapshot_entry(path_str):
                continue
            st = resolve(path_str).lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_size != size:
                return False
        except OSError:
            return False
    return True


def index():
    cache_key = (str(tv_db.db_path()), id(core.source))
    now_mono = time.monotonic()
    with _INDEX_LOCK:
        if (_INDEX_CACHE['key'] == cache_key and now_mono < _INDEX_CACHE['until']
                and _INDEX_CACHE['data'] is not None and _files_unchanged(_INDEX_CACHE['files'])):
            return _INDEX_CACHE['data']

    titles, episodes, all_progress = {}, {}, {}
    present_files = []
    with tv_db.tv_db() as c:
        # What comes with a film stays on the page of that film.
        rows = c.execute('''SELECT * FROM tv_library LEFT JOIN tv_progress USING(media_type,tmdb_id,season,episode)
                            WHERE media_type<>'bonus' ORDER BY mtime DESC''').fetchall()
        prog_rows = c.execute("SELECT * FROM tv_progress WHERE media_type<>'bonus' ORDER BY updated DESC").fetchall()
        drow = c.execute("SELECT value FROM kv WHERE key='dismissed_continue'").fetchone()
        dismissed = json.loads(drow[0]) if drow else {}
        if not isinstance(dismissed, dict):
            dismissed = {}

        for row in _present(rows):
            present_files.append((row['file_path'], row['size']))
            key = row['media_type'], row['tmdb_id']
            meta = json.loads(row['metadata'])
            item = titles.setdefault(key, dict(media_type=key[0], tmdb_id=key[1], title=row['title'], year=row['year'],
                                               overview='', genres=[], vote_average=0, played=False, runtime=None))
            item.update(meta)
            if key[0] == 'movie':
                item.update(playback(dict(row)), runtime=(row['runtime_ticks'] or 0) // 600000000 or None)
            elif (row['season'], row['episode']) not in episodes.get(key[1], {}):
                episodes.setdefault(key[1], {})[(row['season'], row['episode'])] = _episode(row, meta)

        for p in prog_rows:
            key = p['media_type'], p['tmdb_id']
            all_progress.setdefault(key, {})[(p['season'], p['episode'])] = dict(p)

    # Identify series whose latest episode was finished and needs cached TMDB season metadata
    # to resolve the exact chronological next episode (without skipping missing local gaps),
    # or the day it comes out.
    need_next = []
    series_latest = {}
    series_keys = {k for k in titles if k[0] == 'tv'} | {k for k in all_progress if k[0] == 'tv'}
    for key in series_keys:
        tid = key[1]
        eps = episodes.get(tid, {})
        pmap = all_progress.get(key, {})
        item = titles.get(key)
        if item and any(v['played'] for v in eps.values()):
            item['played'] = True
        elif item and any(r['played'] for r in pmap.values()):
            item['played'] = True
        # Pick the single most recently updated progress entry for this series.
        # An episode opened for a few seconds must not replace the one being watched.
        candidates = [r for r in pmap.values() if r['played'] or not glanced(r['position_ticks'], r['runtime_ticks'])]
        if not candidates:
            if item and eps:
                item['target'] = eps[min(eps)]
            continue
        latest = max(candidates, key=lambda r: (r['updated'], r['season'], r['episode']))
        series_latest[key] = latest
        if latest['played']:
            s, e = latest['season'], latest['episode']
            following = eps.get((s, e + 1))
            if not following or following['played']:
                need_next.append((key, (s, e)))

    seasons = _season_dates(f'/tv/{key[1]}/season/{s}?language={LANGUAGE}'
                            for key, (season, _) in need_next for s in (season, season + 1))

    resumes_by_key = {}
    progress_targets = {}
    next_air_dates = {}

    def is_dismissed(key, updated):
        return float(dismissed.get(f'{key[0]}:{key[1]}') or 0) >= float(updated or 0)

    # Movies: at most one resume card per movie.
    movie_keys = {k for k in titles if k[0] == 'movie'} | {k for k in all_progress if k[0] == 'movie'}
    for key in movie_keys:
        item = titles.get(key)
        if item and item['resume_ticks'] and not is_dismissed(key, item['updated']):
            resumes_by_key[key] = playback_from_item(item)

    # Series: strictly ONE card per series based on the most recently interacted episode.
    for key, latest in series_latest.items():
        tid = key[1]
        eps = episodes.get(tid, {})
        s, e = latest['season'], latest['episode']
        if not latest['played'] and latest['position_ticks'] > 0:
            local_ep = eps.get((s, e))
            if not local_ep:
                if key in titles and eps:
                    titles[key]['target'] = eps[min(eps)]
                continue
            target_info = dict(local_ep)
            if key in titles:
                titles[key]['target'] = target_info
            progress_targets[key] = target_info
            if not is_dismissed(key, target_info['updated']):
                resumes_by_key[key] = target_info
        elif latest['played']:
            # Always follow exact chronological order (s, e+1) -> (s+1, 1); never skip a gap.
            following = None
            candidate = (s, e + 1)
            if candidate not in eps and (s + 1, 1) in eps:
                season = _season_data(tid, s, season_cache=seasons) or {}
                gap = any(n == s and ep > e for n, ep in eps) or any(
                    ep.get('episode_number', 0) > e for ep in season.get('episodes', ()))
                if not gap:
                    candidate = (s + 1, 1)
            if candidate in eps and not eps[candidate]['played']:
                following = dict(eps[candidate], next_up=True, remaining_min=0, updated=latest['updated'])
            if following:
                if key in titles:
                    titles[key]['target'] = following
                progress_targets[key] = following
                if not is_dismissed(key, following['updated']):
                    resumes_by_key[key] = following
            else:
                if key in titles and eps:
                    titles[key]['target'] = eps[min(eps)]
                date = _next_air_date(tid, s, all_progress[key], seasons)
                if date:
                    next_air_dates[key] = date

    resumes = sorted(resumes_by_key.items(), key=lambda p: -p[1]['updated'])
    progress_seasons = {
        key[1]: sorted({int(s) for s, _ in pmap})
        for key, pmap in all_progress.items()
        if key[0] == 'tv' and pmap
    }
    result = dict(items=list(titles.values()), by_tmdb=titles, episodes=episodes,
                  resumes=resumes, progress_targets=progress_targets,
                  progress_seasons=progress_seasons, next_air_dates=next_air_dates,
                  watched_episodes={(*key, *ep) for key, pmap in all_progress.items()
                                    if key[0] == 'tv' for ep, p in pmap.items() if p['played']},
                  watched={key for key, pmap in all_progress.items()
                           if key[0] == 'movie' and any(p['played'] for p in pmap.values())})
    with _INDEX_LOCK:
        _INDEX_CACHE.update(key=cache_key, until=time.monotonic() + INDEX_CACHE_TTL,
                            files=tuple(present_files), data=result)
    return result


def playback_from_item(item):
    return {k: item[k] for k in ('played', 'played_pct', 'resume_ticks', 'remaining_min', 'updated')}
