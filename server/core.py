"""Shared configuration, HTTP sessions and locks for a single household."""
import contextlib
import fcntl
import importlib
import logging
import os
import time

import requests
from requests.adapters import HTTPAdapter

from .config import Settings
from .sources import LocalFolderSource

settings = Settings.from_env()
STATE = settings.state
source = LocalFolderSource(settings.movies, settings.series)
extras = []    # (name, source) beside the folders, in the order they were named


def configure(config, adapter=None):
    global settings, STATE, source, extras
    settings = config
    STATE = config.state
    source = adapter if adapter is not None else (
        LocalFolderSource(config.movies, config.series) if config.local else None)
    extras = []
    names = [name.strip() for name in os.getenv('SPECTRE_SOURCES', '').split(',') if name.strip()]
    if os.getenv('SPECTRE_TORRENTS_DIR'):
        names.insert(0, 'server.sources.spectre_lt')
    for name in dict.fromkeys(names):
        try:
            extra = importlib.import_module(name).create_source()
            if extra is not None:
                extras.append((name.rpartition('.')[2], extra))
        except Exception as exc:    # One broken module must not take the library away.
            logging.getLogger(__name__).warning('Source %s is unavailable (%s: %s)', name, type(exc).__name__, exc)


def torrents():
    """The source that Settings can give a torrent to, if one is on."""
    return next((extra for _, extra in extras if extra.takes_torrents), None)


def http_session(local, pool=4):
    sess = getattr(local, 'session', None)
    if sess is None:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=pool, pool_maxsize=pool)
        sess.mount('http://', adapter)
        sess.mount('https://', adapter)
        local.session = sess
    return sess


@contextlib.contextmanager
def lock(name='worker', blocking=True, shared=False):
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(STATE / (name + '.lock'), 'a') as stream:
        fcntl.flock(stream, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | (0 if blocking else fcntl.LOCK_NB))
        yield


def setting(key, default=None):
    from .tv_db import kv_get
    return kv_get(key, default)


def set_setting(key, value):
    from .tv_db import kv_set
    kv_set(key, value)


def stream_active():
    state = setting('stream_active') or {}
    return state if time.time() - state.get('ts', 0) < 120 else {}


def pace():
    """Tell the sources what is playing. Called at each change and every few seconds."""
    if extras:
        playing = stream_active()
        for _, extra in extras:
            extra.pace(playing)


def picture_busy():
    """Background work yields during startup, seeks and short buffers."""
    state = stream_active()
    return any(state.get(k) for k in ('buffering', 'lt_opening', 'lt_attach_yield', 'lt_concurrent_opening'))
