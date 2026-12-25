"""SQLite storage and 0600 secrets helper for Spectre TV."""
import contextlib
import json
import os
import sqlite3
import tempfile
import threading
import time
import re
from . import core

_tv_initialized = set()
_tv_schema_lock = threading.Lock()
_secrets_lock = threading.Lock()

DEFAULT_PREFS = {
    'audio_language': '',
    'subtitle_language': '',
    'prefetch': True,
    'intro_sound': True,
    'subtitle_size': 'normal',
}


def db_path():
    return core.STATE / 'tv.sqlite3'


def secrets_path():
    return core.STATE / 'tv-secrets.json'


@contextlib.contextmanager
def tv_db():
    core.STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = db_path()
    # Include schema setup in the close guarantee, even on a busy or damaged DB.
    with contextlib.closing(sqlite3.connect(path, timeout=15)) as conn:
        _initialize(conn, path)
        yield conn
        conn.commit()


def _initialize(conn, path):
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA busy_timeout=15000')
    conn.execute('PRAGMA synchronous=NORMAL')
    conn.execute('PRAGMA temp_store=MEMORY')
    conn.execute('PRAGMA cache_size=-8000')
    with _tv_schema_lock:
        identity = str(path.resolve())
        if identity not in _tv_initialized:
            conn.execute('PRAGMA journal_mode=WAL')
            conn.executescript('''
            CREATE TABLE IF NOT EXISTS kv (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS tmdb_cache (
                cache_key TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                expires_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_tmdb_cache_exp ON tmdb_cache(expires_at);
            CREATE TABLE IF NOT EXISTS watchlist (
                media_type TEXT NOT NULL,
                tmdb_id INTEGER NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                poster_path TEXT NOT NULL DEFAULT '',
                backdrop_path TEXT NOT NULL DEFAULT '',
                added_at REAL NOT NULL,
                PRIMARY KEY (media_type, tmdb_id)
            );
            CREATE TABLE IF NOT EXISTS reactions (
                media_type TEXT NOT NULL,
                tmdb_id INTEGER NOT NULL,
                reaction TEXT NOT NULL,
                genres_json TEXT NOT NULL DEFAULT '[]',
                title TEXT NOT NULL DEFAULT '',
                updated_at REAL NOT NULL,
                PRIMARY KEY (media_type, tmdb_id)
            );
            CREATE TABLE IF NOT EXISTS tv_library (
                file_path TEXT PRIMARY KEY,
                media_type TEXT NOT NULL, tmdb_id INTEGER NOT NULL,
                season INTEGER NOT NULL, episode INTEGER NOT NULL,
                size INTEGER NOT NULL, mtime REAL NOT NULL,
                title TEXT NOT NULL, year INTEGER, metadata TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_tv_library_target
                ON tv_library(media_type, tmdb_id, season, episode);
            CREATE INDEX IF NOT EXISTS idx_tv_library_mtime
                ON tv_library(mtime DESC);
            CREATE TABLE IF NOT EXISTS tv_progress (
                media_type TEXT NOT NULL, tmdb_id INTEGER NOT NULL,
                season INTEGER NOT NULL, episode INTEGER NOT NULL,
                position_ticks INTEGER NOT NULL, runtime_ticks INTEGER NOT NULL,
                played INTEGER NOT NULL, played_pct REAL NOT NULL, updated REAL NOT NULL,
                PRIMARY KEY (media_type, tmdb_id, season, episode)
            );
            CREATE INDEX IF NOT EXISTS idx_tv_progress_updated
                ON tv_progress(updated DESC);
            CREATE TABLE IF NOT EXISTS series_media_prefs (
                tmdb_id INTEGER PRIMARY KEY, audio TEXT, subtitle TEXT
            );
            CREATE TABLE IF NOT EXISTS tv_prefs (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            ''')
            _tv_initialized.add(identity)


def kv_get(key, default=None):
    with tv_db() as c:
        row = c.execute('SELECT value FROM kv WHERE key=?', (key,)).fetchone()
        return json.loads(row['value']) if row else default


def kv_set(key, value):
    with tv_db() as c:
        c.execute('INSERT OR REPLACE INTO kv (key, value, updated) VALUES (?,?,?)',
                  (key, json.dumps(value), time.time()))


def get_prefs():
    with tv_db() as c:
        return _read_prefs(c)


def _read_prefs(c):
    prefs = dict(DEFAULT_PREFS)
    for row in c.execute('SELECT key, value FROM tv_prefs'):
        try:
            if row['key'] in DEFAULT_PREFS:
                prefs[row['key']] = json.loads(row['value'])
        except (ValueError, TypeError):
            pass
    return prefs


def series_prefs(tmdb_id):
    with tv_db() as c:
        row = c.execute('SELECT * FROM series_media_prefs WHERE tmdb_id=?', (tmdb_id,)).fetchone()
        return {k: json.loads(row[k]) for k in ('audio', 'subtitle') if row and row[k]}


def remember_series(tmdb_id, audio, subtitle):
    with tv_db() as c:
        c.execute('INSERT OR REPLACE INTO series_media_prefs VALUES (?,?,?)',
                  (tmdb_id, json.dumps(audio), json.dumps(subtitle)))


def set_prefs(updates):
    if 'subtitle_size' in updates and updates['subtitle_size'] not in ('normal', 'large'):
        raise ValueError('Invalid subtitle size')
    for k in ('audio_language', 'subtitle_language'):
        if k in updates and (not isinstance(updates[k], str) or not re.fullmatch(r'(?:[a-zA-Z]{2,3})?', updates[k])):
            raise ValueError('Expected a language code')
    for k in ('prefetch', 'intro_sound'):
        if k in updates and type(updates[k]) is not bool:
            raise ValueError('Expected true or false')
    with tv_db() as c:
        c.execute('BEGIN IMMEDIATE')
        prefs = {**_read_prefs(c), **{k: v for k, v in updates.items() if k in DEFAULT_PREFS}}
        for key, value in updates.items():
            if key in DEFAULT_PREFS:
                c.execute('INSERT OR REPLACE INTO tv_prefs (key, value) VALUES (?,?)',
                          (key, json.dumps(value)))
    return prefs


_secrets_cache = {'sig': None, 'data': {}}


def _read_secrets_file():
    path = secrets_path()
    try:
        st = path.stat()
    except OSError:
        _secrets_cache['sig'] = None
        _secrets_cache['data'] = {}
        return {}
    sig = (str(path), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
    if _secrets_cache['sig'] == sig:
        return dict(_secrets_cache['data'])
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        clean = data if isinstance(data, dict) else {}
        _secrets_cache['sig'] = sig
        _secrets_cache['data'] = clean
        return dict(clean)
    except (OSError, ValueError):
        return {}


def get_secret(name):
    if name != 'tmdb_api_key' or not core.settings.tmdb:
        return ''
    if core.settings.tmdb_key:
        return core.settings.tmdb_key
    with _secrets_lock:
        val = _read_secrets_file().get(name, '')
        return val.strip() if isinstance(val, str) else ''


def set_secrets(updates):
    core.STATE.mkdir(parents=True, exist_ok=True)
    path = secrets_path()
    with _secrets_lock:
        data = {}
        for key, val in updates.items():
            if key != 'tmdb_api_key':
                continue
            if val is None or str(val).strip() == '':
                data.pop(key, None)
            else:
                data[key] = str(val).strip()
        fd, tmp = tempfile.mkstemp(prefix='.tv-secrets-', dir=str(core.STATE))
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2)
                f.write('\n')
            os.replace(tmp, path)
            os.chmod(path, 0o600)
            _secrets_cache['sig'] = None
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def config_summary():
    return dict(tmdb=bool(get_secret('tmdb_api_key')), prefs=get_prefs(), torrents=core.torrents() is not None,
                folders={'movies': core.settings.movies.name, 'series': core.settings.series.name})


def cache_get(table, cache_key, allow_stale=False):
    if table != 'tmdb_cache':
        raise ValueError('Unknown cache table')
    now = time.time()
    with tv_db() as c:
        row = c.execute(f'SELECT payload, expires_at FROM {table} WHERE cache_key=?', (cache_key,)).fetchone()
    if not row:
        return None
    if not allow_stale and row['expires_at'] < now:
        return None
    try:
        return json.loads(row['payload'])
    except ValueError:
        return None


def tmdb_many(keys, *, allow_stale=False):
    """Batch a shelf's cached metadata. A malformed row is a miss for that title only."""
    keys = list(dict.fromkeys(keys))
    result = {}
    if not keys:
        return result
    cutoff = 0 if allow_stale else time.time()
    with tv_db() as c:
        for start in range(0, len(keys), 400):
            batch = keys[start:start + 400]
            marks = ','.join('?' for _ in batch)
            for key, raw in c.execute(
                    f'SELECT cache_key,payload FROM tmdb_cache WHERE cache_key IN ({marks}) AND expires_at>=?',
                    (*batch, cutoff)):
                try:
                    value = json.loads(raw)
                    if isinstance(value, dict):
                        result[key] = value
                except (TypeError, ValueError):
                    continue
    return result


def cache_set(table, cache_key, payload, ttl_seconds):
    if table != 'tmdb_cache':
        raise ValueError('Unknown cache table')
    expires_at = time.time() + ttl_seconds
    with tv_db() as c:
        c.execute(f'INSERT OR REPLACE INTO {table} (cache_key, payload, expires_at) VALUES (?,?,?)',
                  (cache_key, json.dumps(payload), expires_at))


def prune_expired_cache(max_stale_days=7):
    cutoff = time.time() - max_stale_days * 86400
    with tv_db() as c:
        removed = c.execute('DELETE FROM tmdb_cache WHERE expires_at < ?', (cutoff,)).rowcount
        c.commit()
        c.execute('PRAGMA optimize')
        # Leave busy readers and writers alone.
        c.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchone()
    return removed
