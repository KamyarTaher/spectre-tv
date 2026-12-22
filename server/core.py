"""Shared configuration, HTTP sessions and locks for a single household."""
import contextlib
import fcntl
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
growing = None


def configure(config, adapter=None):
    global settings, STATE, source, growing
    settings = config
    STATE = config.state
    source = adapter if adapter is not None else (
        LocalFolderSource(config.movies, config.series) if config.local else None)
    growing = None
    if os.getenv('SPECTRE_TORRENTS_DIR'):
        try:
            from .sources.spectre_lt import create_source
            growing = create_source()
        except (ImportError, OSError, ValueError, RuntimeError):
            logging.getLogger(__name__).warning('Optional spectre-lt source unavailable. Check its installation and socket.')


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
    """Tell the source of growing videos what is playing. Called at each change and every few seconds."""
    if growing is not None:
        growing.pace(stream_active())


def picture_busy():
    """Background work yields during startup, seeks and short buffers."""
    state = stream_active()
    return any(state.get(k) for k in ('buffering', 'lt_opening', 'lt_attach_yield', 'lt_concurrent_opening'))
