"""Resolve trailers with yt-dlp and stream the first pictures during remux.

Bounded reads keep both tracks moving. FFmpeg produces a fragmented live
copy alongside an ordinary MP4 for subsequent playback and seeking.
"""
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as Late
import hashlib
import itertools
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, urlsplit

import requests

from . import core, tv_library, tv_stream_media
from .config import LANG, LANGUAGE

log = logging.getLogger('spectre.trailer')

ROOT = core.STATE / 'trailers'
YT_KEY_RE = re.compile(r'^[A-Za-z0-9_-]{6,20}$')
YTDLP_CANDIDATES = (os.environ.get('SPECTRE_YTDLP', ''),)
_FORMAT_SPEC = (
    'bv[vcodec^=avc1][height<=1080]+ba[acodec^=mp4a]/'
    'b[ext=mp4][height<=1080]/best[height<=1080]'
)
_EXPIRE_RE = re.compile(r'[?&]expire=(\d{9,11})')
_POS_TTL = 5 * 3600.0     # Direct URLs last about six hours; their own expiry can shorten this.
_NEG_TTL = 6 * 3600.0     # Skip confirmed geo-blocked / unavailable keys for 6h.
_HUNT_TTL = 24 * 3600.0
_MAX_POS = 64
_MAX_NEG = 256
_CHOICE_TTL = 14 * 86400  # A better version may have come out since.
_NOTHING_TTL = 86400
RANGE = 8 << 20
MAX_BYTES = 400 << 20     # One trailer never needs more.
KEEP_BYTES = 3 << 30      # About ninety trailers.
TIGHT = 60 << 30          # With less free disk than this the films come first: only MAX_BYTES of trailers stay.
WAIT = 40.0

_lock = threading.Lock()
_pos_cache = {}   # key -> entry {'tracks', 'duration', 'year', 'exp'}
_neg_cache = {}   # key -> {'reason', 'exp'}
_hunts = {}       # (title, year) -> {'found', 'exp'}
_lookups = {}     # key -> Future shared by everyone who asks while yt-dlp runs
_jobs = OrderedDict()  # key -> Fetch, the one used longest ago first
_choices = {}     # title -> {'key', 'voice', 'name', 'duration', 'at'}. An empty key: nothing plays here.
_slots = threading.BoundedSemaphore(2)  # Downloads at once. A third one waits for its turn.
_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix='trailer')


def find_ytdlp():
    # Installed beside this Python, which is not on the PATH when nobody activated the environment.
    for candidate in (*YTDLP_CANDIDATES, os.path.join(os.path.dirname(sys.executable), 'yt-dlp')):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return shutil.which('yt-dlp') or ''


def clean_key(key):
    s = str(key or '').strip()
    return s if YT_KEY_RE.fullmatch(s) else ''


def _prune(cache, limit, now):
    if len(cache) > limit:
        for k in [k for k, v in cache.items() if v['exp'] <= now]:
            del cache[k]
        while len(cache) > limit:
            del cache[next(iter(cache))]


def _hosts(url):
    """The edge YouTube chose, then the spares it names in the same URL. An edge can go silent for hours
    while its neighbours serve the same bytes."""
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    turn, names = query.get('fvip', [''])[0], query.get('mn', [''])[0].split(',')
    spares = [f'rr{turn}---{name}.googlevideo.com' for name in reversed(names)
              if turn.isdigit() and re.fullmatch(r'sn-[a-z0-9-]+', name)]
    return list(dict.fromkeys([parts.netloc, *spares]))


class Resident:
    """The yt-dlp that stays in memory, see tv_ytdlp.py. Started by the first question, again after an update."""

    def __init__(self):
        self.lock, self.numbers = threading.Lock(), itertools.count()
        self.proc, self.stamp, self.waiting = None, None, {}

    def _start(self):
        binary = find_ytdlp()
        stamp = (binary, os.stat(binary).st_mtime_ns)
        if self.proc and self.proc.poll() is None and self.stamp == stamp:
            return
        if self.proc:
            self.proc.stdin.close()         # The old one answers what it was asked, then leaves.
        self.stamp, self.waiting = stamp, {}
        self.proc = subprocess.Popen([sys.executable, str(Path(__file__).with_name('tv_ytdlp.py')), binary],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        threading.Thread(target=self._listen, args=(self.proc, self.waiting), daemon=True).start()

    @staticmethod
    def _listen(proc, waiting):
        with proc.stdout:
            for line in proc.stdout:
                reply = json.loads(line)
                waiting.pop(reply['id']).set_result(reply)
        proc.wait()
        for future in list(waiting.values()):
            future.set_exception(OSError('yt-dlp stopped'))

    def ask(self, timeout, **question):
        future, number = Future(), next(self.numbers)
        with self.lock:
            self._start()
            self.waiting[number] = future
            self.proc.stdin.write(json.dumps(dict(question, id=number)).encode() + b'\n')
            self.proc.stdin.flush()
        return future.result(timeout=timeout)


_resident = Resident()


def _ask(ytdlp_bin, key, skip, timeout):
    """(info, None) or (None, reason) for one video. Without the resident, a new process answers the same."""
    url = f'https://www.youtube.com/watch?v={key}'
    try:
        reply = _resident.ask(timeout, url=url, options={
            'format': _FORMAT_SPEC, **({'extractor_args': {'youtube': {'skip': ['hls', 'dash', 'translated_subs']}}} if skip else {})})
        return reply.get('info'), reply.get('error')
    except Late:
        return None, 'Trailer request timed out'
    except OSError as exc:
        log.info('yt-dlp is not resident (%s)', type(exc).__name__)
    proc = subprocess.run([ytdlp_bin, '--no-warnings', '--no-playlist', '--socket-timeout', '6', '-f', _FORMAT_SPEC,
                           *(['--extractor-args', 'youtube:skip=hls,dash,translated_subs'] if skip else []), '-J', url],
                          capture_output=True, text=True, timeout=timeout)
    return (json.loads(proc.stdout), None) if proc.returncode == 0 else (None, (proc.stderr or proc.stdout or '').strip() or 'unavailable')


def _extract(ytdlp_bin, key, timeout=15.0):
    """Ask yt-dlp for the tracks of one video. Returns (entry, None) or (None, reason)."""
    # The HLS and DASH manifests cost 0.4 s and are only needed when no direct file exists.
    info, reason = _ask(ytdlp_bin, key, True, timeout)
    if not info and 'format is not available' in reason:
        info, reason = _ask(ytdlp_bin, key, False, timeout)
    if info:
        try:
            tracks = []
            for fmt in (info.get('requested_formats') or [info])[:2]:
                url = str(fmt.get('url') or '')
                if not url.startswith(('http://', 'https://')):
                    raise ValueError('no direct URL')
                headers = fmt.get('http_headers') or info.get('http_headers') or {}
                tracks.append({'url': url, 'hosts': _hosts(url), 'ua': str(headers.get('User-Agent') or ''),
                               'size': fmt.get('filesize'), 'ranged': str(fmt.get('protocol') or '') in ('http', 'https')})
            duration, uploaded = info.get('duration'), str(info.get('upload_date') or '')[:4]
            return {'tracks': tracks, 'duration': duration if isinstance(duration, (int, float)) else None,
                    'year': int(uploaded) if uploaded.isdigit() else None}, None
        except (ValueError, AttributeError):
            reason = 'unavailable'
    return None, reason.splitlines()[-1][:180]


def _whole(entry):
    """Does YouTube serve these tracks to their end? It marks one session in four and cuts all its links after
    their first megabyte (403). Only a new session clears it. Known now, nobody waits for it later."""
    with requests.Session() as http:
        for track in entry['tracks']:
            if not track['ranged'] or not track.get('size'):
                continue
            last = track['size'] - 1
            try:
                with http.get(track['url'], stream=True, timeout=(1.5, 4), headers={
                        'User-Agent': track['ua'], 'Range': f'bytes={last}-{last}'}) as r:
                    if r.status_code == 403:
                        return False
            except requests.RequestException:
                pass    # A silent host says nothing about the link: the download tries the others.
    return True


def _lookup(key):
    try:
        for _ in range(4):
            entry, reason = _extract(find_ytdlp(), key)
            if not entry or _whole(entry):
                break
    except subprocess.TimeoutExpired:
        return None, 'Trailer request timed out'
    except Exception as exc:
        return None, type(exc).__name__
    now = time.monotonic()
    if entry:
        ttl = _POS_TTL
        for track in entry['tracks']:
            match = _EXPIRE_RE.search(track['url'])
            if match:
                ttl = min(ttl, int(match[1]) - time.time() - 600)
        with _lock:
            _neg_cache.pop(key, None)
            _pos_cache[key] = dict(entry, exp=now + max(60, ttl))
            _prune(_pos_cache, _MAX_POS, now)
            return _pos_cache.get(key), None
    permanent = any(word in reason.lower() for word in (
        'country', 'unavailable', 'private', 'removed', 'copyright', 'blocked', 'terminated',
    ))
    with _lock:
        _neg_cache[key] = {'reason': reason, 'exp': now + (_NEG_TTL if permanent else 120.0)}
        _prune(_neg_cache, _MAX_NEG, now)
    return None, reason


def lookup(key):
    """Future of (entry, reason). A page that prepares a trailer and the click that follows share one run."""
    now = time.monotonic()
    with _lock:
        hit, miss = _pos_cache.get(key), _neg_cache.get(key)
        known = (hit, None) if hit and hit['exp'] > now else (None, miss['reason']) if miss and miss['exp'] > now else None
        if known:
            future = Future()
            future.set_result(known)
            return future
        future = _lookups.get(key)
        if future is None:
            future = _lookups[key] = _pool.submit(_lookup, key)
        else:
            return future
    future.add_done_callback(lambda _: _forget_lookup(key, future))
    return future


def _forget_lookup(key, future):
    with _lock:
        if _lookups.get(key) is future:
            del _lookups[key]


# ------------------------------------------------------------------ the right voice
_ANNOUNCE = re.compile(r'\btrailers?\b')
_SUBTITLED = re.compile(r'\b(?:subtitled|subtitles|subs)\b')
_YEAR = re.compile(r'\b((?:19|20)\d\d)\b')
_FILLER = re.compile(r'\b(?:official|new|final|teaser|trailer|hd|4k|film|series|season 1|(?:19|20)\d\d)\b')


def _voice(item, spoken=LANG):
    if item['lang'] != spoken:
        return 2
    return 1 if _SUBTITLED.search(tv_library.norm(item['name'])) else 0


def _bare(name):
    plain = tv_library.norm(name)
    return ' '.join(_FILLER.sub(' ', plain).split()) or plain


def _subject(video_title):
    head, *rest = _ANNOUNCE.split(tv_library.norm(video_title), maxsplit=1)
    return _bare(head) if rest else ''


def _search(query):
    try:
        reply = _resident.ask(12, url='ytsearch8:' + query, flat=True)
        return (reply.get('info') or {}).get('entries') or []
    except Late:
        return []
    except OSError as exc:
        log.info('yt-dlp is not resident (%s)', type(exc).__name__)
    proc = subprocess.run([find_ytdlp(), '--no-warnings', '--socket-timeout', '6', '--flat-playlist', '-J', '--',
                           'ytsearch8:' + query], capture_output=True, text=True, timeout=12)
    return json.loads(proc.stdout).get('entries') or [] if proc.returncode == 0 else []


def _hunt(film, local_names):
    """Find an alternate trailer only for the same title and year."""
    year = film.get('year') if type(film.get('year')) is int else None
    names = [str(film.get(k) or '')[:120] for k in ('title', 'original_title')]
    names += [_subject(n) for n in local_names if _subject(n)]
    subjects = {_bare(n) for n in names} - {''}
    queries = list(dict.fromkeys([names[0], *names[2:3]]))
    found = {}
    for answer in _pool_map(_search, [f'{q} {year or ""} official trailer {LANGUAGE}' for q in queries if q]):
        for video in answer or ():
            title, key = str(video.get('title') or ''), clean_key(video.get('id'))
            plain, years = tv_library.norm(title), {int(y) for y in _YEAR.findall(title)}
            if (not key or not 30 <= (video.get('duration') or 0) <= 300
                    or _SUBTITLED.search(plain) or _subject(title) not in subjects
                    or (years and year and not any(abs(y - year) <= 1 for y in years))
                    or (not years and (not year or year < 2006))):
                continue
            found[key] = {'key': key, 'lang': LANG, 'name': title[:120], 'dated': bool(years),
                          'rank': ('official' not in plain, -(video.get('view_count') or 0))}
    return sorted(found.values(), key=lambda item: item['rank'])[:3]


def _pool_map(work, items):
    """In parallel on threads of its own: a hunt already runs in the shared pool."""
    results = [None] * len(items)

    def run(i):
        try:
            results[i] = work(items[i])
        except Exception as exc:
            log.info('Trailer search failed (%s)', type(exc).__name__)

    threads = [threading.Thread(target=run, args=(i,), daemon=True) for i in range(len(items))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(15)
    return results


def hunt(film, local_names):
    """Future of the alternate trailers found on YouTube, kept a day."""
    ident, now = (tv_library.norm(film.get('title')), film.get('year')), time.monotonic()

    def run():
        found = _hunt(film, local_names)
        with _lock:
            _hunts[ident] = {'found': found, 'exp': now + (_HUNT_TTL if found else _NEG_TTL)}
            _prune(_hunts, _MAX_NEG, now)
        if found:
            lookup(found[0]['key'])
        return found

    with _lock:
        known = _hunts.get(ident)
    if known and known['exp'] > now:
        future = Future()
        future.set_result(known['found'])
        return future
    return _pool.submit(run)


def _ident(keys, film, spoken):
    film = film if isinstance(film, dict) else {}
    return hashlib.sha1(json.dumps([spoken, sorted(keys), str(film.get('title') or ''), film.get('year')]).encode()).hexdigest()[:20]


def _choice(ident):
    with _lock:
        known = _choices.get(ident)
    return known if known and time.time() - known['at'] < (_CHOICE_TTL if known['key'] else _NOTHING_TTL) else None


def _remember(ident, found):
    with _lock:
        _choices.pop(ident, None)
        if found is not None:
            _choices[ident] = dict(found, at=time.time())
        while len(_choices) > 800:
            del _choices[next(iter(_choices))]
        draft = ROOT / 'choices.new'
        try:
            ROOT.mkdir(parents=True, exist_ok=True)
            draft.write_text(json.dumps(_choices))
            os.replace(draft, ROOT / 'choices.json')
        except OSError as exc:
            log.warning('Trailer choices not saved (%s)', type(exc).__name__)


def _answer(found):
    with _lock:
        job = _jobs.get(found['key'])
    return {**{k: found[k] for k in ('key', 'voice', 'name', 'duration')}, 'here': bool(job and job.state == 'complete'),
            'stream_url': f"/api/tv/stream/trailer/{found['key']}.mp4",
            'live_url': f"/api/tv/stream/trailer/{found['key']}.live.mp4"}


def resolve_trailer(candidates, film=None, spoken=LANG, until='ready'):
    """The first version that plays here, in the voice the household listens to.
    until: 'found' only looks it up, 'started' also begins the download, 'ready' waits for the file."""
    if not core.settings.trailers or not find_ytdlp():
        return None, 'yt-dlp unavailable'
    ranked = _ranked(candidates)
    ident = _ident(ranked, film, spoken)
    known = _choice(ident)
    if known and known['key']:
        if until == 'found' or (fetch(known['key']) if until == 'started' else ready(known['key'])):
            return _answer(known), None
        _remember(ident, None)      # It was taken down since.
    found, reason = _resolve(ranked, film, spoken, until)
    _remember(ident, found or {'key': ''})
    return (_answer(found), None) if found else (None, reason)


def _ranked(candidates):
    ranked = OrderedDict()
    for item in (candidates or []):
        if isinstance(item, str):
            item = {'key': item}
        key = clean_key(item.get('key')) if isinstance(item, dict) else ''
        if key and key not in ranked:
            ranked[key] = {'key': key, 'lang': str(item.get('lang') or item.get('iso_639_1') or '').lower()[:8],
                           'name': str(item.get('name') or '')[:120], 'type': str(item.get('type') or 'Trailer')}
    return OrderedDict(list(ranked.items())[:6])


def _resolve(ranked, film, spoken, until):
    items = list(ranked.values())
    order = (0, 1, 2)
    extract = lambda item: item['type'] not in ('Trailer', 'Teaser')     # Clips and interviews come last.
    items.sort(key=lambda item: (extract(item), order.index(_voice(item, spoken)), item['type'] != 'Trailer'))
    wanted = [item for item in items if item['type'] == 'Trailer' and _voice(item, spoken) == order[0]]
    others = [item for item in items if item not in wanted]
    search = isinstance(film, dict) and film.get('title')
    names = [item['name'] for item in items if item['lang'] == spoken]
    hurry = until == 'ready'

    def beyond():
        """Past the listed trailers: search for another, and check the next best version meanwhile."""
        if others and not _known(others[:1]):
            lookup(others[0]['key'])
        return hunt(film, names) if search else None

    # Somebody is waiting: do that while the first one is being checked.
    ahead = beyond() if hurry and not _known(wanted) else None
    last = 'No trailer available'
    for stage in (lambda: wanted, lambda: (ahead or beyond()).result(timeout=20) if search else (), lambda: others):
        try:
            stage = list(stage())
        except Exception as exc:
            log.info('Trailer search failed (%s)', type(exc).__name__)
            continue
        for i, item in enumerate(stage):
            future = lookup(item['key'])
            if hurry and i + 1 < len(stage) and not future.done():
                lookup(stage[i + 1]['key'])
            try:
                entry, reason = future.result(timeout=35)
            except Exception as exc:
                entry, reason = None, type(exc).__name__
            if entry and item.get('dated') is False and entry.get('year') and abs(entry['year'] - film['year']) > 1:
                entry, reason = None, 'Another movie with the same name'
            if entry and until == 'started':
                fetch(item['key'])
            elif entry and hurry and not ready(item['key']):
                entry, reason = None, 'Trailer unavailable'
            if entry:
                return {'key': item['key'], 'voice': item['lang'].upper(), 'name': item['name'],
                        'duration': entry.get('duration')}, None
            last = reason or last
    return None, last


def _known(items):
    now = time.monotonic()
    with _lock:
        return any(_pos_cache.get(item['key'], {}).get('exp', 0) > now for item in items)


# ------------------------------------------------------------------ the file
class Fetch:
    """One trailer on its way to the disk, shared by everyone who asks for it."""

    def __init__(self, key, entry):
        self.key, self.entry, self.path, self.live = key, entry, ROOT / f'{key}.mp4', ROOT / f'{key}.live'
        self.state, self.error, self.size = 'running', None, 0
        self.done = threading.Event()

    @classmethod
    def kept(cls, path):
        job = cls(path.stem, None)
        job.state, job.size = 'complete', path.stat().st_size
        job.done.set()
        return job

    def _pump(self, track, fd):
        """Copy one track into FFmpeg in bounded ranges. A failure moves on to the next host and resumes."""
        position, total, misses, turn = 0, None, 0, 0
        hosts = track['hosts']
        try:
            with os.fdopen(fd, 'wb') as sink, requests.Session() as http:
                while total is None or position < total:
                    url = track['url'].replace(hosts[0], hosts[turn % len(hosts)], 1)
                    try:
                        with http.get(url, stream=True, timeout=(1.5, 6), headers={
                                'User-Agent': track['ua'], 'Range': f'bytes={position}-{position + RANGE - 1}'}) as r:
                            if r.status_code != 206:
                                raise requests.RequestException(f'HTTP {r.status_code}')
                            total = int(r.headers['Content-Range'].rpartition('/')[2])
                            if total > MAX_BYTES:
                                raise OverflowError('too large')
                            for data in r.iter_content(128 << 10):
                                sink.write(data)
                                position += len(data)
                                misses = 0
                    except (requests.RequestException, KeyError, ValueError) as exc:
                        misses += 1
                        turn += 1
                        if misses > len(hosts) + 2 or (position == 0 and 'HTTP 4' in str(exc)):
                            raise
                        if misses >= len(hosts):
                            time.sleep(.3)
        except BrokenPipeError:
            pass    # FFmpeg stopped first, its own status says why.
        except Exception as exc:
            self.error = self.error or f'{type(exc).__name__}: {str(exc)[:80]}'

    def _remux(self, draft):
        command = [tv_stream_media.FFMPEG, '-y', '-hide_banner', '-loglevel', 'error', '-nostdin']
        readers, pumps = [], []
        for track in self.entry['tracks']:
            if track['ranged']:
                reader, writer = os.pipe()
                readers.append(reader)
                pumps.append(threading.Thread(target=self._pump, args=(track, writer), daemon=True))
                # The tracks announce their format up front: no need to buffer seconds to guess it.
                command += ['-probesize', '1M', '-analyzeduration', '0', '-i', f'pipe:{reader}']
            else:
                command += (['-user_agent', track['ua']] if track['ua'] else []) + ['-i', track['url']]
        copy = [*(['-map', '0:v:0', '-map', '1:a:0'] if len(self.entry['tracks']) > 1 else []), '-c', 'copy', '-f', 'mp4']
        command += [*copy, '-movflags', '+faststart', str(draft),
                    # The same again in one-second pieces, readable from its first bytes on.
                    *copy, '-movflags', 'empty_moov+default_base_moof', '-frag_duration', '1000000', '-flush_packets', '1', str(self.live)]
        try:
            proc = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, pass_fds=readers)
        finally:
            for reader in readers:
                os.close(reader)
            for pump in pumps:      # Even without FFmpeg: a pump owns its end of the pipe and closes it.
                pump.start()
        try:
            code = proc.wait(timeout=90)
        except subprocess.TimeoutExpired:
            code = 'too slow'
            proc.kill()
            proc.wait()
        for pump in pumps:
            pump.join(timeout=10)
        # A track that stopped half way still leaves a clean, shorter file: the pumps know better.
        if self.error or code:
            raise RuntimeError(self.error or f'ffmpeg {code}')

    def run(self):
        draft = self.path.with_suffix('.new')
        state = 'failed'
        try:
            with _slots:
                ROOT.mkdir(parents=True, exist_ok=True)
                self._remux(draft)
                self.size = draft.stat().st_size
                os.replace(draft, self.path)
            state = 'complete'
        except Exception as exc:
            log.warning('Trailer fetch failed (%s)', type(exc).__name__)
            with _lock:
                _pos_cache.pop(self.key, None)      # An expired URL must not be offered again.
        finally:
            self.state = state
            draft.unlink(missing_ok=True)
            self.live.unlink(missing_ok=True)       # Whoever reads it keeps it to the end.
            _evict()                                # A failed one is forgotten before anybody is told.
            self.done.set()


def _room():
    try:
        return KEEP_BYTES if shutil.disk_usage(ROOT).free > TIGHT else MAX_BYTES
    except OSError:
        return MAX_BYTES


def _evict():
    room, total = _room(), 0
    with _lock:
        for key, job in reversed(list(_jobs.items())):
            if job.state == 'running':
                continue
            total += job.size
            if job.state == 'failed' or total > room:
                del _jobs[key]
                job.path.unlink(missing_ok=True)


def _used(key):
    """The last one used is the last one to leave, also after a restart."""
    with _lock:
        job = _jobs.get(key)
        if job:
            _jobs.move_to_end(key)
    if job and job.state == 'complete':
        try:
            os.utime(job.path)
        except FileNotFoundError:
            with _lock:
                _jobs.pop(key, None)
            return None
        except OSError:
            pass
    return job


def fetch(key):
    """The shared download of a trailer, started if needed. None when it cannot be played."""
    job = _used(key)
    if job:
        return job
    entry, _ = lookup(key).result(timeout=35)
    if not entry:
        return None
    with _lock:
        job = _jobs.get(key)
        if job:
            return job
        job = _jobs[key] = Fetch(key, entry)
    threading.Thread(target=job.run, name=f'trailer-{key}', daemon=True).start()
    return job


def ready(key):
    """The finished file, or None. A URL that YouTube refuses is asked for once more."""
    key, end = clean_key(key), time.monotonic() + WAIT
    for _ in range(2):
        job = fetch(key) if key else None
        if not job or not job.done.wait(max(0, end - time.monotonic())):
            return None
        if job.state == 'complete':
            return job.path
    return None


def flow(key):
    """(job, open file) of a trailer still on its way, once its first pictures are there. No file: it has
    arrived. No job: it cannot be played."""
    key, end = clean_key(key), time.monotonic() + WAIT
    for _ in range(2):
        job = fetch(key) if key else None
        while job and job.state == 'running' and time.monotonic() < end:
            try:
                live = job.live.open('rb')
            except FileNotFoundError:
                live = None
            if live and os.fstat(live.fileno()).st_size > 32 << 10:
                return job, live
            if live:
                live.close()
            job.done.wait(.03)
        if not job or job.state == 'complete':
            return job, None
    return None, None


def announce(head, seconds):
    """Write the whole length into the opening of a trailer that is still arriving. Without it a television takes
    what has come so far for all of it, and stops there."""
    at = moov = 0
    while at + 8 <= len(head):
        size = int.from_bytes(head[at:at + 4], 'big')
        if head[at + 4:at + 8] == b'moov':
            moov = at
            break
        if size < 8:
            break
        at += size
    end = moov + int.from_bytes(head[moov:moov + 4], 'big')
    if not seconds or not moov or end > len(head):
        return head
    scale = mvex = 0
    at = moov + 8
    while at + 8 <= end:
        size, kind = int.from_bytes(head[at:at + 4], 'big'), head[at + 4:at + 8]
        if size < 8:
            return head
        if kind == b'mvhd':
            at_scale = at + (28 if head[at + 8] else 20)
            scale = int.from_bytes(head[at_scale:at_scale + 4], 'big')
        elif kind == b'mvex':
            mvex = at
        at += size
    if not scale or not mvex or head[mvex + 12:mvex + 16] == b'mehd':
        return head
    box = b'\0\0\0\x14mehd\1\0\0\0' + int(seconds * scale).to_bytes(8, 'big')
    grown = lambda a: (int.from_bytes(head[a:a + 4], 'big') + len(box)).to_bytes(4, 'big')
    return (head[:moov] + grown(moov) + head[moov + 4:mvex] + grown(mvex) + head[mvex + 4:mvex + 8]
            + box + head[mvex + 8:])


def load():
    """Reuse complete trailers after a restart."""
    ROOT.mkdir(parents=True, exist_ok=True)
    for path in (*ROOT.glob('*.new'), *ROOT.glob('*.live')):
        path.unlink(missing_ok=True)
    for path in sorted(ROOT.glob('*.mp4'), key=lambda p: p.stat().st_mtime):
        if clean_key(path.stem):
            _jobs[path.stem] = Fetch.kept(path)
    try:
        _choices.update(json.loads((ROOT / 'choices.json').read_text()))
    except (OSError, ValueError):
        pass
    _evict()


def stock(items, spoken=LANG, busy=lambda: False, limit=8, pause=12.0):
    """Fetch ahead what the shelves show, the first title first. A few at a time, never while a film is
    being watched, and within a share of the room that leaves some for the other titles."""
    shelf = [(item['keys'], item['film'], _ident(_ranked(item['keys']), item['film'], spoken)) for item in items]
    for _, _, ident in reversed(shelf):
        known = _choice(ident)
        if known and known['key']:
            _used(known['key'])
    share, total, fetched = _room() * .8, 0, 0
    for keys, film, ident in shelf:
        known = _choice(ident)
        if not known or known['key']:
            with _lock:
                job = _jobs.get(known['key']) if known else None
            if not job:
                if fetched >= limit or total > share or busy():
                    break
                fetched += 1
                found, _ = resolve_trailer(keys, film=film, spoken=spoken)
                with _lock:
                    job = _jobs.get(found['key']) if found else None
                time.sleep(pause)
            total += job.size if job else 0
    return fetched
