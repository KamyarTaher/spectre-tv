"""One session manager for direct, remuxed and transcoded playback."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from bisect import bisect_right
import contextlib
import errno
import json
import logging
import math
import os
from pathlib import Path
import re
import secrets
import select
import socket
import threading
import time
from urllib.parse import parse_qs, urlsplit

from dataclasses import dataclass

from . import core, tv_cuts, tv_db, tv_fillers, tv_library, tv_segments, tv_thumbs, tv_trailer
from .config import LANG
from .sources.base import file_identity
from .tv_stream_media import (
    CONCURRENT_TRANSCODE_RATE,
    GRID,
    Media,
    cached_mkv_cues,
    cue_byte_from_cues,
    cue_byte_offset,
    cue_cache_key,
    cue_snap_forward,
    mkv_cues_offset,
    probe_cache_key,
    track_signature,
)

PREFIX = '/api/tv/stream/'
# MPEG-TS stuffing (PID 0x1FFF): every demuxer skips it. Sent while a cut is not written yet, so a
# stalled download looks like a slow one to the player instead of a dead server.
NULL_TS = (b'\x47\x1f\xff\x10' + b'\xff' * 184) * 7
TYPES = {'.mkv': 'video/x-matroska', '.mp4': 'video/mp4', '.m4v': 'video/mp4',
         '.ts': 'video/mp2t', '.webm': 'video/webm', '.avi': 'video/x-msvideo'}
log = logging.getLogger('spectre.streamer')


def position(value):
    if type(value) not in (int, float) or not 0 <= value <= 86400:
        raise ValueError('Invalid position')
    return value


class Problem(Exception):
    def __init__(self, status, message, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


@dataclass
class Video:
    path: Path | None = None
    lt_owned: bool = False
    infohash: str = ''
    file: dict | None = None
    identity: tuple = ()    # of the file at path when the session took it
    cut: str | None = None  # of a film

    def replaced(self):
        """FFmpeg keeps a deleted film open. Another film under the same name is not what was asked for."""
        try:
            return bool(self.path and self.identity) and file_identity(self.path.stat()) != self.identity
        except OSError:
            return False


def resolve(body):
    key = tv_library.target(body)
    cut = body.get('cut') if key[0] == 'movie' else None
    if cut and not tv_cuts.valid(cut):
        raise ValueError('Invalid cut')
    if not cut and (left := tv_library.going_on(key)) and tv_library.playable(key, left):
        cut = left      # Even while that cut still arrives and another one is complete.
    if path := tv_library.lookup(key, cut):
        return Video(path, identity=file_identity(path.stat()), cut=tv_library.source_cut(key, path))
    if not tv_library.playable(key, cut):
        raise Problem(404, 'Not in your library')
    return Video(lt_owned=True, cut=tv_library.source_cut(key, cut=cut))


def startup_buffer(rate, bps, remaining, piece_bytes=0):
    """Prefer a small head start on fast links. Require a multi-piece prefix only when
    the download rate is not far ahead of playback."""
    ratio = rate / max(1, bps)
    seconds = 2 if ratio >= 1.5 else 5 if ratio >= 1.15 else 10 if ratio >= .9 else 18
    if piece_bytes and bps > 0:
        # The muxer must already have closed a cut. On very fast links (ratio >= 5x),
        # size the floor by download time of 1.5 pieces so large 16 MiB pieces start immediately.
        if ratio >= 5.0 and rate > 0:
            piece_floor = min(4, max(2, 1.5 * piece_bytes / rate))
        elif ratio >= 3.0:
            piece_floor = min(4, 1.0 * piece_bytes / bps)
        else:
            piece_floor = min(30, 2.5 * piece_bytes / bps)
        seconds = max(seconds, piece_floor)
    return min(remaining, seconds)


def cache_bytes(root):
    total = 0
    stack = [os.fspath(root)]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except FileNotFoundError:
                        # The HLS muxer atomically publishes and retires files as we walk.
                        continue
        except (FileNotFoundError, NotADirectoryError):
            continue
    return total


def interval(header, size):
    if not header:
        return 0, size
    match = re.fullmatch(r'bytes=([0-9]{0,20})-([0-9]{0,20})', header.strip())
    if match and (match[1] or match[2]):
        start = int(match[1]) if match[1] else max(0, size-int(match[2]))
        end = min(size, int(match[2])+1) if match[1] and match[2] else size
        if 0 <= start < end:
            return start, end
    raise Problem(416, 'Invalid range')


MAX_SESSIONS = 2
RUNWAY_LOW_SECONDS = 20
RUNWAY_HIGH_SECONDS = 60
ATTACH_YIELD_SECONDS = 4.5
AIM_SECONDS = 2.5         # A place pointed at: fetched ahead of the picture for that long at most.
AIM_LEAD_SECONDS = 12     # Never at the expense of the picture on screen.
NO_DOWNLOAD = 'The download stopped responding. Please try again.'


def reason(exc):
    """Problem texts are ours, without a key or a URL. Anything else is logged by its type."""
    return f'{exc.status} {exc}' if isinstance(exc, Problem) else type(exc).__name__


def _noop():
    return None


class Session:
    def __init__(self, root, key, source, body):
        self.sid, self.secret = secrets.token_hex(16), secrets.token_hex(16)
        self.client, self.key, self.source = body.get('client'), key, source
        self.device = body.get('device') or ''
        self.paused = False
        self.pieces = None
        now = time.monotonic()
        self.created = self.beat = self.t_created = now
        self.search_s = getattr(source, '_search_s', 0.0)
        self.t_probed = None
        self.t_ready = None
        self.t_seek = None
        self._hls_started = now
        self._hls_served = set()
        self._attach_yield_until = 0.0
        self._aim_until, self._aim_piece = 0.0, None
        self._runway_fast = True
        self._lead_tier = -1 if getattr(source, 'lt_owned', False) else 0
        self._tail_warmed = False
        self._tail_extra_pieces = ()
        self._tail_pending = False
        self._seek_cues = None
        self._cues_cached = False
        self._cues_warming = False
        self._cues_last_ready_len = -1
        self._seek_stalled_logged = False
        self._seek_progress_at = now
        self._seek_progress_val = -1.0
        self.requested_lane = body.get('lane')
        # Opened ahead by a title page, not watched: it saves no position, counts for nobody and leaves first.
        self.held = body.get('hold') is True
        self.last_publish = 0
        self.publish_lock = threading.Lock()
        self.select_lock = threading.RLock()
        self.select_gen = 0
        self.client_gen = 0
        self.applied_gen = 0
        self.closing = False
        self.last_saved = None
        self.pos = None
        self.ended = False
        self.phase, self.error = 'probing', None
        self.prefetched = False
        self.next_check = 0
        self.thumbs, self.thumbs_check = None, 0
        self.remote_segments = {}
        self.credits_length = 0
        self.fillers, self.filler_scenes, self.next_story = {}, None, None
        self.imdb_id = body.get('imdb_id')
        self.title = body.get('title', '')
        self.original_title = body.get('original_title', '')
        self.year = body.get('year')
        self.probed = threading.Event()
        self.chosen = None      # Tracks chosen before the analysis was confirmed.
        self.protect = _noop
        self.on_publish = None
        self.next = tv_library.next_episode(key)
        saved = tv_library.progress(key)
        self.cut = getattr(source, 'cut', None)
        self.start = position(body.get('start', tv_library.same_moment(saved, key, self.cut)))
        self.prefs = tv_db.get_prefs()
        self.directory = root / self.sid
        caps = body.get('caps') or {}
        self.media = Media(self.directory, self.sid, caps.get('webos') is True)
        self.media.set_caps(caps)
        self.media.audio_pref = self.prefs['audio_language']
        self.media.subtitle_pref = self.prefs['subtitle_language']
        mbps = caps.get('mbps')
        if type(mbps) in (int, float) and .5 <= mbps <= 10000:
            # Keep a quarter of the measured link for retransmissions and bit rate peaks.
            self.media.budget = mbps * 1e6 / 8 * .75
        if key[0] == 'tv':
            self.media.preferences = tv_db.series_prefs(key[1])
        self.directory.mkdir(mode=0o700)

    def note_hls_served(self, version, name, size, arrived, sending):
        if not size or name not in ('index.m3u8', 'init.mp4', 's00000.ts', 's00001.ts', 's00000.m4s', 's00001.m4s'):
            return
        done = time.monotonic()
        with self.media.lock:
            if version != self.media.variant or name in self._hls_served:
                return
            self._hls_served.add(name)
            arrival_ms = round((arrived - self._hls_started) * 1000)
            resume = self._attach_yield_until and name in ('s00000.ts', 's00000.m4s')
            if resume:
                self._attach_yield_until = 0.0
        # Publish before retuning and keep SQLite and manager locks outside media.lock.
        if resume:
            self.publish()
            self.protect()
        log.info('HLS first served v=%d name=%s arrival_ms=%d wait_ms=%d send_ms=%d bytes=%d',
                 version, name, arrival_ms, round((sending-arrived)*1000), round((done-sending)*1000), size)

    def seek_stats(self):
        dl = self.pieces.dl if self.pieces else {}
        return 'peers=%s payload_rate=%s disk_queue=%s early=%s' % (
            dl.get('peers'), dl.get('speed'), dl.get('disk_queue'), self._reads_blocks())

    def _reads_blocks(self):
        """This picture came in block by block, before the hash of its pieces."""
        return getattr(self.pieces, 'early', False) is True

    def _retry_verified(self, generation, variant, play):
        """The muxer died on unverified bytes, perhaps on a wrong header or index. Start it again on
        verified ones, once, instead of showing an error."""
        m = self.media
        if not self._reads_blocks() and not m.guessed:
            return False
        with self.select_lock:
            if generation != self.select_gen or variant != m.variant or self.closing:
                return True  # Something newer already replaced it.
            if m.provisional:
                return m.refused < 2    # The confirmed analysis says what to start. A jump need not wait for it.
            self.pieces.distrust()
            self.select_gen += 1
            m.select(play['start'], m.soundtrack(play.get('audio_sel', 0)), play.get('mode'))
            return True

    def _cue_cache_key(self):
        p = self.pieces
        if p is None:
            return None
        key = cue_cache_key(p)
        if key:
            return key
        source = getattr(self, 'source', None)
        fobj = getattr(source, 'file', None)
        fidx = fobj.get('index', 0) if isinstance(fobj, dict) else getattr(p, 'file_index', 0)
        return probe_cache_key(getattr(source, 'infohash', ''), fidx, getattr(p, 'size', 0))

    def _cues_extra_pieces(self):
        """Inspect verified MKV SeekHead to discover exact Cues pieces (e.g. last_piece - 1)."""
        p = self.pieces
        if not (p and self._is_mkv() and getattr(p, 'size', 0) > 0 and getattr(p, 'width', 0) > 0
                and hasattr(p, 'read_verified')):
            return None
        try:
            prefix = int(getattr(p, 'prefix', 0) or 0)
            if prefix < 64:
                return None
            head = p.read_verified(0, min(65536, prefix, p.size))
            loc = mkv_cues_offset(head, p.size)
            if loc is None:
                return None
            p0 = p.piece(loc)
            p1 = min(p.last, p.piece(min(p.size - 1, loc + 262144)))
            return sorted(set(range(p0, p1 + 1)))
        except Exception:
            return None

    def _is_mkv(self):
        p = self.pieces
        fp = getattr(p, 'file_path', None) if p is not None else None
        if fp and str(fp).lower().endswith('.mkv'):
            return True
        fname = (getattr(self.source, 'file', None) or {}).get('name') or ''
        if str(fname).lower().endswith('.mkv'):
            return True
        return getattr(self.media, 'suffix', '') == '.mkv'

    def _exact_cue_byte(self, stamp):
        p = self.pieces
        if p is None or stamp is None or stamp < 0:
            return None
        cache_key = self._cue_cache_key()
        if cache_key:
            cached = cached_mkv_cues(cache_key)
            if cached:
                return cue_byte_from_cues(cached, stamp)
        if not self._is_mkv():
            return None
        sz = getattr(p, 'size', 0)
        width = getattr(p, 'width', 0)
        cond = getattr(p, 'changed', None)
        ready = getattr(p, 'ready', None)
        if not (isinstance(sz, int) and sz > 0 and isinstance(width, int) and width > 0
                and cond is not None and isinstance(ready, set)):
            return None
        with cond:
            has_tail = p.last in ready and p.first in ready
            ready_snap = set(ready) if has_tail else None
        if not has_tail:
            return None
        fp = getattr(p, 'file_path', None)
        fp_str = str(fp) if fp else ''
        if fp_str in ('', '.'):
            fp = None
        use_read_fn = callable(getattr(p, 'read_verified', None))
        read_fn = p.read_verified if use_read_fn else None
        if read_fn is None and fp is None:
            return None

        def _span_ready(a, n, _p=p, _ready=ready_snap):
            p0 = _p.piece(a)
            p1 = _p.piece(a + n - 1)
            return all(idx in _ready for idx in range(p0, p1 + 1))

        return cue_byte_offset(
            fp, sz, stamp,
            can_read=_span_ready, read_fn=read_fn, cache_key=cache_key,
        )

    def _scrub_cue(self, start, hint_byte):
        """Skip a cold GOP only when a nearby keyframe saves a piece download."""
        p = self.pieces
        if p.width < 1024**2:
            return None
        snapped = cue_snap_forward(self._seek_cues, start, max_snap_s=4.5)
        if not snapped or not start < snapped[0] < self.media.duration:
            return None
        prev_piece = p.piece(hint_byte)
        skipped = p.piece(snapped[1]) - prev_piece
        if skipped <= 0:
            return None
        with p.changed:
            if prev_piece in p.ready:
                return None
        remaining = p.width - (hint_byte + p.offset) % p.width
        if skipped >= 2 or remaining < max(4 * 1024**2, 6 * p.size / self.media.duration):
            return snapped
        prev = bisect_right(self._seek_cues, start, key=lambda c: c[0]) - 1
        if prev >= 0 and start - self._seek_cues[prev][0] >= 3 and snapped[0] - start <= 2.5:
            return snapped
        return None

    def _warm_cue_cache(self):
        try:
            if not self.closing and self._exact_cue_byte(0) is not None:
                self._cues_cached = True
                self._seek_cues = cached_mkv_cues(self._cue_cache_key())
                if not self.media.provisional:
                    self.media.playback_hints(self._seek_cues)
        except Exception:
            pass
        finally:
            self._cues_warming = False

    def aim(self, pos, exact=False):
        """The viewer points at a place not downloaded yet: fetch it while they make up their mind."""
        p = self.pieces
        if (self.phase != 'ready' or not p or p.complete or getattr(p, 'random_seek', False) is not True
                or not self.select_lock.acquire(blocking=False)):
            return False
        try:
            if (self._verified_lead_seconds() or 0) < AIM_LEAD_SECONDS:
                return False
            start = min(max(0.0, pos), self.media.duration)
            early = self.media.preroll(start)
            byte = self._exact_cue_byte(max(0.0, start - early))
            if byte is None:
                if self._is_mkv():
                    return False  # Its index has not come in yet.
                byte = min(p.size - 1, int(p.size * start / self.media.duration))
            elif not early and not exact:     # Same landing as the jump itself, see _select_variant.
                self._seek_cues = self._seek_cues or cached_mkv_cues(self._cue_cache_key())
                byte = (self._scrub_cue(start, byte) or (start, byte))[1]
            piece = p.piece(byte)
            with p.changed:
                if piece in p.ready:
                    return False
            started = not self._aim_until
            self._aim_piece, self._aim_until = piece, time.monotonic() + AIM_SECONDS
            p.aim(byte)
        finally:
            self.select_lock.release()
        if started:
            self.publish()
            self.protect()
        return True

    def _aim_over(self):
        p = self.pieces
        if time.monotonic() < self._aim_until and p and not p.complete:
            with p.changed:
                if self._aim_piece not in p.ready:
                    return False
        return True

    def _seek_lead_seconds(self, p, play, duration, *, handed=False):
        """Film behind the place jumped to: verified, or with handed=True also what the muxer already got."""
        if (not p or p.complete or not duration or getattr(p, 'size', 0) <= 0
                or getattr(p, 'random_seek', False) is not True):
            return 0.0
        # Neither an average bitrate nor FFmpeg's last header/tail read proves
        # anything about the next cut in a variable-bitrate MKV.
        cues = self._seek_cues
        if not cues:
            return 0.0
        start = play['start']
        i = max(0, bisect_right(cues, start, key=lambda c: c[0]) - 1)
        offset = cues[i][1]
        span = p.verified_lead_bytes(offset)
        if handed and self._reads_blocks():
            span = max(span, p.handed_bytes(offset))
        if not isinstance(span, (int, float)) or span <= 0:
            return 0.0
        end = offset + span
        if end >= p.size:
            return max(0, duration - start)
        j = bisect_right(cues, end - 1, key=lambda c: c[1]) - 1
        return max(0.0, cues[j][0] - start)

    def _lt_tail_pending(self):
        p = self.pieces
        if not (p and not p.complete and getattr(p, 'random_seek', False) is True
                and isinstance(getattr(p, 'ready', None), set)):
            return False
        with p.changed:
            if p.last not in p.ready or any(i not in p.ready for i in self._tail_extra_pieces):
                return True
            return (hasattr(p, 'span') and p.last > p.first and p.last - 1 not in p.ready
                    and p.size - p.span(p.last)[0] < 1024**2)

    def _warm_tail_if_ready(self):
        p = self.pieces
        if not (p and not p.complete and not self._tail_warmed and getattr(p, 'random_seek', False) is True):
            return
        lead = self._verified_lead_seconds() or 0
        if lead < 20 and not (isinstance(p.ready, set) and len(p.ready) >= 2):
            return
        self._tail_warmed = True
        self._tail_extra_pieces = self._cues_extra_pieces() or ()
        if self._lt_tail_pending():
            extra = {'extra_pieces': self._tail_extra_pieces} if self._tail_extra_pieces else {}
            p.need_tail(urgent=False, **extra)

    def _seek_stalled(self, p, primed, seek_lead=0.0):
        now = time.monotonic()
        cur_prog = max(float(primed or 0.0), float(seek_lead or 0.0))
        if cur_prog > max(0.0, self._seek_progress_val) + 0.05:
            self._seek_progress_val = cur_prog
            self._seek_progress_at = now
        elif self._seek_progress_val < 0:
            self._seek_progress_val = cur_prog
        return (not p or not p.complete) and ((now - self._seek_progress_at) > 20)

    def prepare(self, lane, raw_port):
        with self.publish_lock:
            if self.closing:
                raise InterruptedError()
        pieces = None
        opened = self.source.path or tv_library.open_video(self.key, self.cut)
        if isinstance(opened, Path):
            self.source.path, self.source.identity = opened, file_identity(opened.stat())
            url = str(opened)
            suffix = opened.suffix.lower()
        else:
            pieces = opened
            self.source.infohash = getattr(pieces, 'h', '')
            self.source.file = dict(index=getattr(pieces, 'file_index', 0),
                                    name=str(getattr(pieces, 'file_path', '')))
            with self.publish_lock:
                if self.closing:
                    pieces.close()
                    raise InterruptedError()
                self.pieces = pieces
            url = f'http://127.0.0.1:{raw_port}/raw/{self.sid}?k={self.secret}'
            suffix = Path(self.source.file['name']).suffix.lower()
            self.phase = 'buffering'
        self.publish()
        self.protect()

        def probe():
            try:
                resume_hinted = False
                if getattr(self.pieces, 'random_seek', False) is True and self.start >= 1:
                    p = self.pieces
                    hint_stamp = max(0.0, self.start - self.media.preroll(self.start))
                    hint_byte = self._exact_cue_byte(hint_stamp)
                    extra_tps = self._cues_extra_pieces()
                    cond = getattr(p, 'changed', None)
                    ready = getattr(p, 'ready', None)
                    if cond is not None and isinstance(ready, set):
                        with cond:
                            tail_ready = p.last in ready and all(tp in ready for tp in (extra_tps or ()))
                    else:
                        tail_ready = False
                    if hint_byte is not None:
                        p.seek_hint(hint_byte)
                        resume_hinted = True
                        if not tail_ready:
                            p.need_tail(urgent=True, **({'extra_pieces': extra_tps} if extra_tps else {}))
                    else:
                        p.need_tail(urgent=True, **({'extra_pieces': extra_tps} if extra_tps else {}))
                self.media.probe(url, suffix, self.pieces, self.start, lane)
                self.t_probed = time.monotonic()
                if self.start >= 1 and self.pieces:
                    self._seek_cues = cached_mkv_cues(self._cue_cache_key())
                if (not resume_hinted and getattr(self.pieces, 'random_seek', False) is True
                        and self.start >= 1 and not self.pieces.complete
                        and not self.media.closed.is_set() and self.media.duration > 0):
                    p = self.pieces
                    last_hint = getattr(p, '_last_hint_piece', -1)
                    if not (isinstance(last_hint, int) and last_hint >= 0):
                        hint_stamp = max(0.0, self.start - self.media.preroll(self.start))
                        hint_byte = self._exact_cue_byte(hint_stamp)
                        if hint_byte is not None:
                            p.seek_hint(hint_byte)
                        else:
                            cond = getattr(p, 'changed', None)
                            ready = getattr(p, 'ready', None)
                            if cond is not None and isinstance(ready, set):
                                with cond:
                                    tail_ready = p.last in ready
                            else:
                                tail_ready = False
                            if (not self._is_mkv() or tail_ready) and getattr(p, 'size', 0) > 0:
                                linear = int(min(p.size - 1, max(0, p.size * (hint_stamp / self.media.duration))))
                                p.seek_hint(linear)
                if not self.pieces and not self.media.closed.is_set():
                    self.media.prespawn(self.start)
                    if not self.held and not core.picture_busy():
                        tv_thumbs.schedule(self.source.path)
                if self.pieces and not self.media.closed.is_set():
                    # The bitrate is known: size the download limit to stay ahead of playback.
                    if self.start < 1:
                        self._warm_tail_if_ready()
                    self.publish()
                    self.protect()
            except Exception as exc:
                if not self.media.closed.is_set():
                    log.warning('Probe failed: %s', type(exc).__name__)
                    self.error = 'Could not play this video.'
            finally:
                self.probed.set()
        threading.Thread(target=probe, daemon=True).start()
        if core.settings.introdb and (self.key[0] == 'tv' or not self.held):
            threading.Thread(target=self.load_segments, daemon=True).start()
        if self.key[0] == 'tv' and not self.held:
            threading.Thread(target=self.load_fillers, daemon=True).start()
        if self.key[0] == 'tv' and not self.next:
            def warm_next():
                try:
                    self.next = tv_library.next_episode(self.key, fetch=True)
                except Exception:
                    pass  # Metadata outages must never interrupt the current episode.
            threading.Thread(target=warm_next, daemon=True).start()

    def load_segments(self):
        try:
            media_type, tmdb_id = self.key[:2]
            if media_type == 'bonus':
                return      # The known moments are those of the film.
            imdb = self.imdb_id
            if not imdb and self.key[1] < tv_library.LOCAL_ID and tv_db.get_secret('tmdb_api_key'):
                from .tv_catalog import tmdb_get
                imdb = tmdb_get(f'/{media_type}/{tmdb_id}/external_ids', ttl=30 * 86400).get('imdb_id')
            if media_type == 'movie':
                self.remote_segments = tv_segments.introdb(imdb)
                return
            self.remote_segments = tv_segments.introdb(imdb, *self.key[2:])
            if not self.remote_segments.get('no_outro'):
                self.credits_length = tv_segments.credits_length(imdb, self.key[1], self.key[2])
        except Exception:
            pass  # The probe and chapter markers remain independently usable.

    def load_fillers(self):
        def following(key):
            if self.closing:
                return None
            try:
                return tv_library.next_episode(key, fetch=True)
            except Exception:
                return None     # The season after the last one does not exist.

        try:
            from .tv_catalog import is_anime
            if not is_anime(self.key[1]):
                return
            tv_fillers.warm(self.key[1], wait=30)
            known = self.fillers = tv_fillers.cached(self.key[1]) or {}
            if tv_fillers.kind(known, *self.key[2:]) == 'full':
                self.next_story = tv_fillers.next_story(self.key, known, following=following)
            number = (known.get('numbers') or {}).get('%d:%d' % self.key[2:])
            if number and not self.closing:
                self.filler_scenes = tv_fillers.scenes(self.key[1], *self.key[2:], number)
        except Exception as exc:
            log.info('No filler marks key=%s: %s', self.key, reason(exc))

    def remember(self, body):
        if 'subtitle_size' in body:
            self.prefs = tv_db.set_prefs({'subtitle_size': body['subtitle_size']})
        if self.key[0] != 'tv' or 'audio' not in body:
            return

        def find(tracks, index, off=False):
            if type(index) is int:
                if index == -1 and (off or not tracks):
                    return None
                for track in tracks:
                    if track['i'] == index:
                        return track
            raise ValueError('Unknown track')

        provisional = self.media.provisional        # Read before the tracks, which are replaced before it changes.
        audio = find(self.media.audio, body['audio'])
        sub = find(self.media.subs, body['sub'], True)
        self.chosen = {'audio': body['audio'], 'sub': body['sub']} if provisional else None
        if self.chosen:
            return  # save() comes back to it.
        tv_db.remember_series(self.key[1], track_signature(audio), track_signature(sub))

    def _verified_lead_seconds(self):
        p = self.pieces
        if not p or p.complete:
            return None
        duration = self.media.duration
        size = getattr(p, 'size', 0)
        prefix = getattr(p, 'prefix', 0)
        if not duration or not isinstance(size, (int, float)) or size <= 0 or not isinstance(prefix, (int, float)):
            return None
        cur = self.pos if self.pos is not None else self.start
        if self._seek_cues and cur >= 1 and getattr(p, 'random_seek', False) is True:
            return self._seek_lead_seconds(p, {'start': cur}, duration)
        if getattr(p, 'random_seek', False) is True and cur > (duration * prefix / size):
            approx_byte = int(min(size - 1, max(0, cur / duration * size)))
            raw_actual = getattr(p, 'last_read_byte', 0) or 0
            use_actual = (isinstance(raw_actual, (int, float)) and raw_actual > 0
                          and not (approx_byte >= prefix and raw_actual < prefix))
            target_byte = int(raw_actual) if use_actual else approx_byte
            lead_bytes = p.verified_lead_bytes(target_byte)
            return max(0.0, duration * lead_bytes / size)
        return max(0.0, (duration * prefix / size) - cur)

    def _lead_tier_now(self):
        lead = self._verified_lead_seconds()
        if lead is None:
            return -1 if getattr(self.source, 'lt_owned', False) else 0
        # Hysteresis around 20 s (LT opening step-down), 60 s, and 180 s prevents oscillating
        # publishes/retunes at tier boundaries.
        cur = self._lead_tier
        if getattr(self.source, 'lt_owned', False):
            if cur >= 2:
                if lead >= 140:
                    return 2
                if lead >= 40:
                    return 1
                return 0 if lead >= 12 else -1
            if cur == 1:
                if lead >= 180:
                    return 2
                if lead >= 40:
                    return 1
                return 0 if lead >= 12 else -1
            if cur == 0:
                if lead >= 180:
                    return 2
                if lead >= 60:
                    return 1
                return 0 if lead >= 12 else -1
            if lead >= 180:
                return 2
            if lead >= 60:
                return 1
            return 0 if lead >= RUNWAY_LOW_SECONDS else -1
        if cur >= 2:
            if lead >= 140:
                return 2
            return 1 if lead >= 40 else 0
        if cur == 1:
            if lead >= 180:
                return 2
            return 1 if lead >= 40 else 0
        if lead >= 180:
            return 2
        if lead >= 60:
            return 1
        return 0

    def _needs_fast_fill(self):
        growing = bool(self.pieces and not self.pieces.complete)
        if not growing:
            return False
        if self.phase != 'ready':
            return True
        lead = self._verified_lead_seconds()
        if lead is None:
            return True
        # Hysteresis: initial opening fill builds to RUNWAY_HIGH_SECONDS (60s), then steps down
        # and stays at steady-state unless lead drops below RUNWAY_LOW_SECONDS (20s).
        threshold = RUNWAY_HIGH_SECONDS if self._runway_fast else RUNWAY_LOW_SECONDS
        return lead < threshold

    def _runway_stepped_down(self):
        tier = self._lead_tier_now()
        tier_changed = tier != self._lead_tier and self.phase == 'ready'
        pending = self._lt_tail_pending()
        if pending != self._tail_pending:
            self._tail_pending = pending
            tier_changed = self.phase == 'ready'
        # The supervisor also runs when the player never requests segment zero.
        if self._attach_yield_until:
            with self.media.lock:
                if self._attach_yield_until and time.monotonic() >= self._attach_yield_until:
                    self._attach_yield_until = 0.0
                    tier_changed = True
        if self._aim_until and self._aim_over():
            self._aim_until = 0.0
            tier_changed = True
        if tier_changed:
            self._lead_tier = tier
        if self._needs_fast_fill():
            self._runway_fast = True
            return tier_changed
        if self._runway_fast:
            self._runway_fast = False
            return True
        return tier_changed

    def active_info(self):
        growing = bool(self.pieces and not self.pieces.complete)
        prefetching_lt = bool(
            getattr(self.source, 'lt_owned', False) and self.prefetched
            and self.next and not self.next.get('ready')
        )
        lt_owned = bool((growing or prefetching_lt) and getattr(self.source, 'lt_owned', False))
        bps = int(self.pieces.size / self.media.duration) if growing and self.media.duration else 0
        buffering = self._needs_fast_fill()
        lead = self._verified_lead_seconds() if growing else None
        opening = bool(growing and (
            self.phase != 'ready' or self._aim_until
            or (isinstance(lead, (int, float)) and lead < RUNWAY_LOW_SECONDS)
        ))
        return dict(
            sid=self.sid, hash=self.source.infohash, key=self.key,
            path=str(self.source.path) if self.source.path else '',
            need_bandwidth=bool(growing or prefetching_lt), buffering=buffering,
            bps=bps, ts=time.time(),
            lt_owned=lt_owned,
            lt_active=lt_owned, lt_buffering=bool(lt_owned and buffering),
            lt_opening=bool(lt_owned and opening),
            lt_attach_yield=bool(lt_owned and self.phase == 'ready' and time.monotonic() < self._attach_yield_until),
            lt_tail_pending=bool(lt_owned and self._lt_tail_pending()),
            lt_lead_s=round(lead, 1) if (lt_owned and isinstance(lead, (int, float))) else None,
            lt_bps=bps if lt_owned else 0,
        )

    def publish(self):
        # Stop must win even if a probe finished just before it and was descheduled.
        with self.publish_lock:
            if self.closing:
                return
            if self.on_publish:
                self.on_publish()
                return
            info = self.active_info()
            self._runway_fast = info['buffering']
            core.set_setting('stream_active', info)
            self.last_publish = time.monotonic()

    def _store(self, duration, *state, **more):
        if self.cut:
            more['cut'] = self.cut
        tv_library.save(self.key, self.pos, duration, *state, **more)

    def save(self, body):
        if self.held:
            return
        if self.media.play and 'pos' in body:
            try:
                pos = position(body['pos'])
                if pos > self.media.duration + 2:
                    raise ValueError('Position exceeds duration')
            except ValueError:
                # A TV clock that is not a film position (NaN, live epoch) must never
                # fail a heartbeat or a stop. Keep the last good position.
                pass
            else:
                self.pos = min(pos, self.media.duration)
                # The end of a playlist made from an analysis that turned out wrong is not the end of the film.
                self.ended = (body.get('ended') is True and not self.media.provisional
                              and self.media.play.get('duration', self.media.duration) == self.media.duration)
        if self.media.provisional:
            # Runtime, chapters and tracks were read before their hash: a beat after the confirmation stores them.
            # The position is the viewer's. Keep it with a runtime known elsewhere, except near the end.
            runtime = tv_library.known_runtime(self.key) if self.pos is not None else 0
            if runtime and self.pos < .9 * runtime - 150 and (self.pos, runtime) != self.last_saved:
                self._store(runtime)
                self.last_saved = self.pos, runtime
            return
        if self.chosen:
            with contextlib.suppress(ValueError):   # A track that verified bytes do not know.
                self.remember(self.chosen)
            self.chosen = None
        if self.pos is not None:
            segments = tv_segments.merge(self.media.segments, self.remote_segments, self.media.duration,
                                         self.filler_scenes, episode=self.key[0] == 'tv')
            merged_outro = segments.get('outro')
            pending = not self.ended and any(self.pos < scene['end'] for scene in segments.get('post_credit_scenes', ()))
            ended = self.ended or bool(self.key[0] == 'tv' and merged_outro and self.pos >= merged_outro['start'])
            if (self.pos, self.media.duration, ended, pending) != self.last_saved:
                if pending:
                    self._store(self.media.duration, pending_scene=True)
                else:
                    self._store(self.media.duration, ended)
                self.last_saved = self.pos, self.media.duration, ended, pending

    def snapshot(self, generation=None):
        if generation is None:
            generation = self.select_gen
        p, m = self.pieces, self.media
        dl = {k: p.dl.get(k, 0) for k in ('progress', 'speed', 'eta')} if p else None
        data = dict(sid=self.sid, source='disk' if self.source.path else 'growing',
                    phase=self.phase, pct=0, dl=dl)
        if generation != self.select_gen or self.client_gen != self.applied_gen:
            return dict(data, phase='buffering')
        if (p and p.error) or self.error:
            return dict(data, phase='error', error=NO_DOWNLOAD if p and p.error else self.error)
        with m.lock:
            variant = m.variant
            play = dict(m.play) if m.play else None
            duration = m.duration
            progressive = m.progressive
        if not self.probed.is_set() or not play:
            if p:
                data['pct'] = min(50, int(50 * p.prefix / (2 * 1024**2)))
                if time.monotonic() - p.advanced > 30:
                    data['phase'] = 'stalled'
            return data
        primed = 0
        if (progressive or m.fmp4) and self.phase != 'ready':
            try:
                primed = m.buffered()
            except OSError:
                if generation != self.select_gen or variant != m.variant:
                    return dict(data, phase='buffering')
                if self._retry_verified(generation, variant, play):
                    stalled = p and time.monotonic() - p.advanced > 30
                    return dict(data, phase='stalled' if stalled else 'buffering')
                if m.fmp4 and play and play.get('mode') == 'B':
                    with self.select_lock:
                        if generation == self.select_gen and variant == m.variant and not self.closing:
                            log.warning('fMP4 Lane B failed on key=%s; falling back to Lane C', self.key)
                            self.select_gen += 1
                            m.select(play['start'], play.get('audio_sel', 0), 'C')
                            return dict(data, phase='buffering')
                return dict(data, phase='error', error='Could not prepare video.')
            with m.lock:
                play = dict(m.play) if m.play else None
            if not play:
                return data
        # Measuring a cut may run ffprobe. Never hold up a seek on that I/O,
        # and never commit a measurement taken before a new selection.
        with self.select_lock:
            if (generation != self.select_gen or variant != m.variant or self.closing
                    or self.client_gen != self.applied_gen):
                return dict(data, phase='buffering')
            return self._finish_snapshot(data, play, duration, progressive, primed)

    def _finish_snapshot(self, data, play, duration, progressive, primed):
        p, m = self.pieces, self.media
        extent = duration
        self._maybe_cache_cues()
        if (progressive or m.fmp4) and self.phase != 'ready':
            # Even a video that finishes downloading during analysis must wait for the muxer.
            if not primed or (primed <= play['start'] - play['t0'] and not (p and p.complete) and not m.fmp4_ended):
                if play['start'] >= 1:
                    seek_lead = self._seek_lead_seconds(p, play, duration, handed=True)
                    stalled = self._seek_stalled(p, primed, seek_lead)
                    if stalled and not self._seek_stalled_logged:
                        self._seek_stalled_logged = True
                        with m.lock:
                            latest_seg, _ = m._produced()
                            scanned, settled, var = m.scanned, m.settled, m.variant
                        log.warning('Seek stalled key=%s lane=%s v=%d pos=%.1fs primed=%.1fs lead=%.1fs latest=%d scanned=%d settled=%s',
                                    self.key, play.get('mode', ''), var, play['start'], float(primed or 0),
                                    float(seek_lead or 0), latest_seg, scanned, settled)
                else:
                    stalled = p and not p.complete and time.monotonic() - p.advanced > 30
                return dict(data, pct=65, phase='stalled' if stalled else 'buffering')
        if p and not p.complete:
            # Estimate only the scrub bar. The muxer, not a bitrate estimate,
            # proves that the opening cuts are playable without a tail index.
            extent = duration * p.prefix / p.size
            seek_lead = max(0.0, extent - play['start'])
            if primed:
                extent = max(extent, play['t0'] + primed)
            if getattr(p, 'random_seek', False) is True and play['start'] >= 1:
                seek_lead = self._seek_lead_seconds(p, play, duration, handed=True)
                lead = max(0.0, primed - (play['start'] - play['t0']), seek_lead)
                extent = min(duration, max(extent, play['start'] + lead))
            else:
                lead = max(0, extent - play['start'])
            bps = p.size / duration
            obs = getattr(p, 'observed_rate', 0)
            speed = max(p.dl.get('speed', 0), obs if isinstance(obs, (int, float)) else 0)
            remaining = max(0, duration - play['start'])
            # Blocks arrive one by one: no reserve is needed for the time a whole piece takes.
            piece_w = p.width if isinstance(getattr(p, 'width', 0), (int, float)) and not self._reads_blocks() else 0
            if progressive and getattr(p, 'random_seek', False) is True and play['start'] >= 1:
                # AVPlayer requests the second cut immediately. A fast swarm alone
                # cannot supply it without bytes at the seek destination, verified or in the muxer already.
                need = min(remaining, max(4, primed - (play['start'] - play['t0']) + 2))
                if m.fmp4:
                    target = max(0, bisect_right(m.times, play['start']) - 1)
                    two_cuts = len(m.times) - target >= 2
                else:
                    two_cuts = primed - m.copy_offset >= 2 * GRID
                finished = m.fmp4_ended if m.fmp4 else primed >= duration - play['t0'] - .05
                waiting = not (two_cuts or finished or seek_lead >= need)
            else:
                need = startup_buffer(speed, bps, remaining, piece_w)
                waiting = lead + 0.15 < need
            data.update(lead_s=lead, pct=min(99, round(lead*100/max(1, need))),
                        eta=round(max(0, need-lead)*bps/speed) if speed else None)
            if self.phase != 'ready' and waiting:
                if progressive and play['start'] >= 1:
                    stalled = self._seek_stalled(p, primed, seek_lead)
                else:
                    stalled = time.monotonic() - p.advanced > 30
                return dict(data, extent_t=extent, phase='stalled' if stalled else 'buffering')
        was_ready = self.phase == 'ready'
        if p and not was_ready:
            p.playing.set()
        self.phase = 'ready'
        if not was_ready:
            now_ready = time.monotonic()
            if p and not p.complete and getattr(self.source, 'lt_owned', False):
                with m.lock:
                    self._attach_yield_until = now_ready + ATTACH_YIELD_SECONDS
            if self.t_ready is None:
                self.t_ready = now_ready
                self.t_seek = None
                probe_s = max(0.0, (self.t_probed - self.t_created) if self.t_probed is not None else 0.0)
                ready_s = max(0.0, self.t_ready - self.t_created)
                skew_s = getattr(m, 'av_skew', 0.0) or 0.0
                skew_note = f' skew={skew_s:.2f}s' if skew_s >= 1.0 else ''
                # probe_cached=True: the stream metadata came from SQLite and no ffprobe ran.
                log.info('Stream ready key=%s lane=%s source=%s search=%.2fs probe=%.2fs ready=%.2fs probe_cached=%s%s',
                         self.key, play.get('mode', ''), data['source'], self.search_s, probe_s, ready_s,
                         getattr(m, 'probe_cached', False) is True, skew_note)
            elif self.t_seek is not None:
                if p and not p.complete:
                    cur_lead = self._verified_lead_seconds()
                    obs_r = getattr(p, 'observed_rate', 0)
                    rate_r = max(p.dl.get('speed', 0), obs_r if isinstance(obs_r, (int, float)) else 0)
                    lead_s = cur_lead if isinstance(cur_lead, (int, float)) else 0.0
                    log.info('Seek ready key=%s lane=%s wait=%.2fs primed=%.1fs lead=%.1fs rate=%.2fMB/s %s',
                             self.key, play.get('mode', ''), max(0.0, now_ready - self.t_seek),
                             float(primed or 0), lead_s, rate_r / (1024 * 1024), self.seek_stats())
                else:
                    log.info('Seek ready key=%s lane=%s wait=%.2fs %s',
                             self.key, play.get('mode', ''), max(0.0, now_ready - self.t_seek), self.seek_stats())
                self.t_seek = None
        self._warm_tail_if_ready()
        if p and not was_ready:
            self._lead_tier = self._lead_tier_now()
            self._tail_pending = self._lt_tail_pending()
            self.publish()
            self.protect()
        elif self._runway_stepped_down():
            self.publish()
            self.protect()
        segments = tv_segments.merge(m.segments, self.remote_segments, duration, self.filler_scenes,
                                     episode=self.key[0] == 'tv')
        if self.credits_length and duration and 'outro' not in segments:
            segments['outro'] = dict(start=duration - self.credits_length, end=duration, confidence=0, guess=True)
        win = m.local_window()
        fillers = tv_fillers.fitting(self.filler_scenes, duration)
        if fillers:
            segments['fillers'] = fillers
        following = self.next if self.prefs['prefetch'] else None
        if following and self.fillers:
            following = dict(following, filler=tv_fillers.kind(self.fillers, following['season'], following['episode']))
        play_out = dict(play, cut=self.cut, next=following, segments=segments, subtitle_size=self.prefs['subtitle_size'],
                        filler=tv_fillers.kind(self.fillers, *self.key[2:]), next_story=self.next_story)
        if win is not None:
            play_out['local_window'] = win
        play_out['thumbs'] = self._thumbs()
        res = dict(data, phase='ready', pct=100, extent_t=extent, play=play_out, segments=segments)
        if win is not None:
            res['local_window'] = win
        return res

    def _thumbs(self):
        """The timeline's preview pictures. A download gets them a few minutes after its last byte."""
        if not self.thumbs and time.monotonic() >= self.thumbs_check:
            self.thumbs_check = time.monotonic() + 2
            whole = self.source.path or (self.pieces and self.pieces.complete and tv_library.lookup(self.key, self.cut))
            self.thumbs = tv_thumbs.info(whole) if whole else None
            if whole and not self.thumbs and not self.held and not core.picture_busy():
                tv_thumbs.schedule(whole)
        return self.thumbs

    def _maybe_cache_cues(self):
        p = self.pieces
        if (not p or self._cues_cached or self._cues_warming or self._seek_cues
                or getattr(p, 'random_seek', False) is not True or not self._is_mkv()
                or not isinstance(getattr(p, 'ready', None), set)):
            return
        with p.changed:
            if p.first not in p.ready or p.last not in p.ready or len(p.ready) == self._cues_last_ready_len:
                return
            self._cues_last_ready_len = len(p.ready)
        self._cues_warming = True
        threading.Thread(target=self._warm_cue_cache, daemon=True).start()

    def prefetch(self, body):
        # Delay work for the following episode until the picture has enough verified data.
        p, duration = self.pieces, self.media.duration
        if (self.held or self.closing or self.prefetched or not self.next or not self.prefs.get('prefetch')
                or self.pos is None or not duration or self.pos < duration * .50 or self.ended):
            return
        if p and not p.complete and (duration * p.prefix / p.size - self.pos) < 300:
            return
        self.prefetched = True
        key = ('tv', self.key[1], self.next['season'], self.next['episode'])
        if not core.picture_busy() and (path := tv_library.lookup(key)):
            tv_thumbs.schedule(path)

    def close(self, body=None, *, publish_clear=True):
        with self.publish_lock:
            if self.closing:
                return
            self.closing = True
        try:
            log.info('Stream end key=%s lane=%s phase=%s pos=%d/%d age=%ds', self.key,
                     (self.media.play or {}).get('mode', ''), self.phase, self.pos or 0,
                     self.media.duration or 0, time.monotonic() - self.created)
            self.save(body or {})
        finally:
            try:
                if self.pieces:
                    self.pieces.close()
            finally:
                try:
                    self.media.close()
                finally:
                    if publish_clear:
                        core.set_setting('stream_active', None)


class Manager:
    def __init__(self, root, raw_port=8093, protect=None, max_sessions=MAX_SESSIONS):
        self.root = root
        self.raw_port = raw_port
        self.protect = protect or (lambda: None)
        self.max_sessions = max(1, int(max_sessions))
        self.lock, self.opens = threading.RLock(), threading.Lock()
        self._publish_lock = threading.Lock()
        self._pub_seq = 0
        self._pub_written = 0
        self.sessions = {}
        self.shutdown = threading.Event()
        self.cancelled = {}
        self.evicted = {}
        self.opening = 0          # Requests still looking for their title.
        self.asked = {}           # Per device, what it asked for last.
        self.next_cache_check = 0

    @property
    def active(self):
        return next(reversed(self.sessions.values()), None) if self.sessions else None

    @active.setter
    def active(self, session):
        with self.lock:
            self.sessions.clear()
            if session is not None:
                if session.protect is _noop:
                    session.protect = self.protect
                session.on_publish = self.publish_active
                self.sessions[session.sid] = session
                self._sync_transcode_caps()

    @staticmethod
    def _is_lane_c(session):
        if session.closing:
            return False
        play = session.media.play
        if play:
            return play.get('mode') == 'C'
        return session.requested_lane == 'C'

    def _sync_transcode_caps(self):
        with self.lock:
            live = [s for s in self.sessions.values() if not s.closing]
            lane_c = [s for s in live if self._is_lane_c(s)]
            for s in live:
                other_c = any(o is not s for o in lane_c)
                s.media.max_transcode_rate = CONCURRENT_TRANSCODE_RATE if other_c else 0

    def publish_active(self):
        with self.lock:
            self._sync_transcode_caps()
            self._pub_seq += 1
            seq = self._pub_seq
            live = [s for s in self.sessions.values() if not s.closing and not s.held]
            if not live:
                state = None
            else:
                any_streaming = any(s.phase == 'ready' and not s.paused for s in live)
                entries = []
                for s in live:
                    info = s.active_info()
                    # A second session must not interrupt the picture already playing.
                    if any_streaming and (s.phase != 'ready' or len(live) > 1):
                        if info.get('lt_opening'):
                            info['lt_concurrent_opening'] = True
                        info['buffering'] = False
                        info['lt_buffering'] = False
                        info['lt_opening'] = False
                    elif any_streaming and info.get('lt_opening'):
                        info['lt_concurrent_opening'] = True
                        info['lt_opening'] = False
                    s._runway_fast = info['buffering']
                    entries.append(info)
                newest = entries[-1]
                growing = next((e for e in reversed(entries) if e['need_bandwidth']), None)
                primary_hash = (growing or newest)['hash']
                hashes = list(dict.fromkeys(e['hash'] for e in entries if e['hash']))
                keys = [list(e['key']) for e in entries if e['key']]
                paths_list = list(dict.fromkeys(e['path'] for e in entries if e['path']))
                lt_leads = [e['lt_lead_s'] for e in entries if isinstance(e.get('lt_lead_s'), (int, float))]
                state = dict(
                    sid=newest['sid'], sids=[e['sid'] for e in entries],
                    hash=primary_hash, hashes=hashes,
                    key=newest['key'], keys=keys,
                    path=newest['path'], paths=paths_list,
                    need_bandwidth=any(e['need_bandwidth'] for e in entries),
                    buffering=any(e['buffering'] for e in entries),
                    bps=sum(e['bps'] for e in entries),
                    lt_active=any(e.get('lt_active') for e in entries),
                    lt_buffering=any(e.get('lt_buffering') for e in entries),
                    lt_opening=any(e.get('lt_opening') for e in entries),
                    lt_attach_yield=any(e.get('lt_attach_yield') for e in entries),
                    lt_tail_pending=any(e.get('lt_tail_pending') for e in entries),
                    lt_concurrent_opening=any(e.get('lt_concurrent_opening') for e in entries),
                    lt_lead_s=min(lt_leads) if lt_leads else None,
                    lt_bps=sum(e.get('lt_bps', 0) for e in entries),
                    count=len(entries), ts=time.time(),
                )
                now = time.monotonic()
                for s in live:
                    s.last_publish = now
        # Never hold Manager.lock across SQLite commits (blocks concurrent .ts GETs).
        with self._publish_lock:
            if seq >= self._pub_written:
                core.set_setting('stream_active', state)
                self._pub_written = seq

    def _pick_victim(self):
        live = list(self.sessions.values())
        if not live:
            return None
        now = time.monotonic()
        held = next((s for s in live if s.held), None)
        if held:
            return held
        stale = [s for s in live if now - s.beat > 60]
        if stale:
            return min(stale, key=lambda s: s.beat)
        paused = [s for s in live if s.paused]
        if paused:
            return min(paused, key=lambda s: s.created)
        return min(live, key=lambda s: s.created)

    def _pop_session_locked(self, session, *, evicted=False):
        if session is None or self.sessions.get(session.sid) is not session:
            return None
        del self.sessions[session.sid]
        if evicted:
            self.evicted[session.sid] = time.monotonic()
            if len(self.evicted) > 512:
                del self.evicted[next(iter(self.evicted))]
        self._sync_transcode_caps()
        return session

    def _finish_stops(self, items):
        """Publish updated state and close popped sessions strictly outside Manager.lock
        to prevent AB-BA deadlocks with Session.publish_lock."""
        if not items:
            return
        try:
            self.publish_active()
        except Exception:  # A full disk must not leave an FFmpeg behind.
            log.exception('Could not publish the end of a stream')
        try:
            for session, body in items:
                try:
                    session.close(body, publish_clear=False)
                except Exception:  # The other sessions left the table too: nobody else can close them.
                    log.exception('Stream close failed key=%s', session.key)
        finally:
            self.protect()

    def stop(self, session, body=None, *, evicted=False):
        with self.lock:
            popped = self._pop_session_locked(session, evicted=evicted)
        if popped is not None:
            self._finish_stops([(popped, body)])

    def stop_all(self):
        with self.lock:
            popped = list(self.sessions.values())
            self.sessions.clear()
            self._sync_transcode_caps()
        if popped:
            self._finish_stops([(s, None) for s in popped])

    def open(self, body, disconnected=None):
        key = tv_library.target(body)
        client = body.get('client')
        if client is not None and (not isinstance(client, str) or len(client) > 100):
            raise ValueError('Invalid client')
        device = body.get('device')
        if device is not None and (not isinstance(device, str) or len(device) > 100):
            raise ValueError('Invalid device')
        device = device or ''
        if body.get('lane') not in (None, 'A', 'B', 'C') or not isinstance(body.get('caps', {}), dict):
            raise ValueError('Invalid playback mode')
        if 'start' in body:
            position(body['start'])
        hold = body.get('hold') is True
        if hold and not tv_library.lookup(key, body.get('cut') if key[0] == 'movie' else None):
            raise Problem(409, 'No local file to prepare')       # Only what is on the disk: holding never downloads.

        def wanted():
            """Not left meanwhile, and nothing else asked for since on this device."""
            with self.lock:
                return not (self.shutdown.is_set() or client in self.cancelled or self.asked.get(device) != (client, key))

        def already_open():
            with self.lock:
                if self.sessions and body.get('only_if_idle') is True:
                    raise Problem(409, 'Playback in progress')
                same = next((s for s in self.sessions.values() if client and (client, key) == (s.client, s.key)
                             and not s.source.replaced()), None)
                if same is not None:
                    same.beat = time.monotonic()
                elif hold and sum(s.device != device for s in self.sessions.values()) >= self.max_sessions:
                    raise Problem(409, 'Playback in progress')      # Never at the expense of a screen that plays.
                if not wanted():
                    raise InterruptedError()
            return same

        with self.lock:
            self.opening += 1
            self.asked.pop(device, None)
            self.asked[device] = client, key
            if len(self.asked) > 64:
                del self.asked[next(iter(self.asked))]
        try:
            same = already_open()
            if same is not None:
                return self._opened(same, hold)
            began = time.monotonic()
            with core.lock('media-opening', shared=True):
                source = resolve(body)
                source._search_s = time.monotonic() - began
                with self.opens:
                    same = already_open()
                    s = same or self._switch(source, key, client, device, body, disconnected)
        finally:
            with self.lock:
                self.opening -= 1
        if same is not None:
            return self._opened(same, hold)
        # All waiting happens outside both locks, so Back and /raw stay responsive.
        deadline = 0
        if source.path:
            s.probed.wait(2)
        elif s.pieces.prefix or (source.file or {}).get('progress', 0):
            deadline = time.monotonic() + .6
            s.probed.wait(.6)
        return self._opening_snapshot(s, deadline)

    def _opened(self, session, hold):
        if session.held and not hold:
            session.held = False        # OK was pressed: from here on it is a viewing like any other.
            if session.key[0] == 'tv':
                threading.Thread(target=session.load_fillers, daemon=True).start()
            elif core.settings.introdb:
                threading.Thread(target=session.load_segments, daemon=True).start()
            self.publish_active()
            self.protect()
        return session.snapshot()

    def _switch(self, source, key, client, device, body, disconnected):
        """Close what this device was playing and start the new session. Caller holds the opens lock."""
        to_close = []
        aborted = False
        with self.lock:
            if self.shutdown.is_set() or client in self.cancelled or (disconnected and disconnected()):
                aborted = True
            else:
                prev_body = body.get('close_prev') if isinstance(body.get('close_prev'), dict) else None
                prev_sid = prev_body.get('sid') if prev_body else None
                if prev_sid and prev_sid in self.sessions:
                    popped = self._pop_session_locked(self.sessions[prev_sid])
                    if popped:
                        to_close.append((popped, prev_body))
                else:
                    # Replace any existing session owned by this exact device/tab without evicting other devices.
                    for s_old in [s for s in self.sessions.values() if s.device == device]:
                        popped = self._pop_session_locked(s_old)
                        if popped:
                            to_close.append((popped, None))
                while len(self.sessions) >= self.max_sessions:
                    victim = self._pick_victim()
                    if not victim:
                        break
                    popped = self._pop_session_locked(victim, evicted=True)
                    if popped:
                        to_close.append((popped, None))
        if aborted:
            raise InterruptedError()
        self._finish_stops(to_close)
        # Starting a reader must not hold up other sessions.
        try:
            extra_close = []
            with self.lock:
                if self.shutdown.is_set() or client in self.cancelled or (disconnected and disconnected()):
                    raise InterruptedError()
                while len(self.sessions) >= self.max_sessions:
                    victim = self._pick_victim()
                    if not victim:
                        break
                    popped = self._pop_session_locked(victim, evicted=True)
                    if popped:
                        extra_close.append((popped, None))
            self._finish_stops(extra_close)
            s = Session(self.root, key, source, body)
            s.protect = self.protect
            s.on_publish = self.publish_active
            with self.lock:
                if self.shutdown.is_set() or client in self.cancelled or (disconnected and disconnected()):
                    s.close(None, publish_clear=False)
                    raise InterruptedError()
                self.sessions[s.sid] = s
                self._sync_transcode_caps()
            s.prepare(body.get('lane'), self.raw_port)
        except Exception:
            cleanup = []
            with self.lock:
                for live in list(self.sessions.values()):
                    if live.source is source and live.client == client:
                        popped = self._pop_session_locked(live)
                        if popped:
                            cleanup.append((popped, None))
            self._finish_stops(cleanup)
            raise
        return s

    def _opening_snapshot(self, s, deadline, variant=None):
        # Probe completion means FFmpeg was launched, not that it has closed
        # its first cut. Spend only the remaining budget on that cut. A short
        # download lead still uses ordinary client status polling.
        while True:
            with self.lock:
                if self.sessions.get(s.sid) is not s:
                    if s.sid in self.evicted:
                        raise Problem(410, 'Playback continued on another device.', code='taken')
                    raise InterruptedError()
                if variant not in (None, s.media.variant):
                    # A newer jump, or a muxer that had to be started again. Status polling shows either.
                    return dict(sid=s.sid, phase='buffering', pct=0, gen=s.client_gen)
            # Snapshot outside Manager.lock to avoid Manager.lock -> publish_lock inversion.
            data = s.snapshot()
            with self.lock:
                if self.sessions.get(s.sid) is not s:
                    if s.sid in self.evicted:
                        raise Problem(410, 'Playback continued on another device.', code='taken')
                    raise InterruptedError()
                if variant not in (None, s.media.variant):
                    # A newer jump, or a muxer that had to be started again. Status polling shows either.
                    return dict(sid=s.sid, phase='buffering', pct=0, gen=s.client_gen)
            remaining = deadline - time.monotonic()
            if (remaining <= 0 or data['phase'] != 'buffering' or 'lead_s' in data
                    or not s.probed.is_set() or not s.media.play):
                return data
            s.media.closed.wait(min(.02, remaining))

    def current(self, sid, touch=True):
        with self.lock:
            s = self.sessions.get(sid)
            if not s:
                if sid in self.evicted:
                    raise Problem(410, 'Playback continued on another device.', code='taken')
                raise InterruptedError()
            if touch:
                s.beat = time.monotonic()
            return s

    def _handle_beat(self, body):
        s = self.current(body.get('sid'))
        generation = s.select_gen
        if s.client_gen != s.applied_gen:
            return dict(sid=s.sid, phase='buffering', pct=0)
        with s.select_lock:
            with s.media.lock:
                if (generation != s.select_gen or s.client_gen != s.applied_gen
                        or body.get('variant') not in (None, s.media.variant)):
                    return dict(sid=s.sid, phase='buffering', pct=0)
                s.paused = body.get('paused') is True
                play = s.media.play
                if 'pos' in body and play:
                    try:
                        p = position(body['pos'])
                        if p <= s.media.duration + 2:
                            t0 = float(play.get('t0') or 0)
                            s.media.playback_seg = (max(0, bisect_right(s.media.times, p) - 1)
                                                    if s.media.fmp4 or s.media.copy_offset
                                                    else s.media.skip + max(0, int((p - t0) // GRID)))
                    except (ValueError, TypeError):
                        pass
            s.save(body)
            s.prefetch(body)
        return s.snapshot(generation)

    def _handle_health(self):
        with self.lock:
            pids = []
            live = [s for s in self.sessions.values() if not s.held]
            for s in live:
                for p in (s.media.probe_proc, s.media.video_proc, s.media.sub_proc):
                    if p and p.poll() is None:
                        pids.append(p.pid)
            now = time.monotonic()
            sessions = [
                {
                    'sid': s.sid,
                    'title': s.title,
                    'key': list(s.key),
                    'device': s.device,
                    'paused': s.paused,
                    'phase': s.phase,
                    'lane': (s.media.play or {}).get('mode', ''),
                    'age_s': round(now - s.created),
                }
                for s in live
            ]
            active = bool(live) or self.opening > 0
            count = len(live)
        return dict(active=active, count=count, max_sessions=self.max_sessions,
                    pids=pids, cache_bytes=cache_bytes(self.root), sessions=sessions)

    def _handle_stop(self, body):
        to_close = []
        with self.lock:
            client = body.get('client')
            sid = body.get('sid')
            if not sid and isinstance(client, str) and 0 < len(client) <= 100:
                self.cancelled[client] = time.monotonic()
                if len(self.cancelled) > 512:
                    del self.cancelled[next(iter(self.cancelled))]
                for s in list(self.sessions.values()):
                    if s.client == client:
                        popped = self._pop_session_locked(s)
                        if popped:
                            to_close.append((popped, None))
            elif sid and sid in self.sessions:
                popped = self._pop_session_locked(self.sessions[sid])
                if popped:
                    to_close.append((popped, body))
        self._finish_stops(to_close)
        return {}

    def _promote_completed_local(self, s):
        """Switch to a complete, revalidated file on the next seek."""
        p = s.pieces
        if not (p and p.complete):
            return False
        local_path = tv_library.lookup(s.key, s.cut)      # Never another cut in the middle of the film.
        if not local_path or local_path.stat().st_size != p.size:
            tv_library.changed.set()
            return False
        with s.media.lock:
            s.source.path, s.source.identity = local_path, file_identity(local_path.stat())
            s.media.url = str(local_path)
            s.media.progressive = False
            s.media.seekable = True
        return True

    def _handle_select(self, body):
        s = self.current(body.get('sid'))
        lane = body.get('lane', 'B')
        if lane not in ('A', 'B', 'C'):
            raise ValueError('Invalid playback mode')
        start = position(body['pos']) if 'pos' in body else s.pos or 0
        gen = body.get('gen')
        if gen is not None:
            if type(gen) is not int or gen < 1:
                raise ValueError('Invalid selection')
            # Record the newest target even while an older RPC waits on LT.
            # A retried POST with the same gen can resume via status polling.
            with s.media.lock:
                if gen <= s.client_gen:
                    return dict(sid=s.sid, phase='buffering', pct=0, gen=s.client_gen)
                if not s.media.play:
                    raise Problem(409, 'Preparing video')
                s.client_gen = gen
        try:
            return self._select_variant(s, body, gen, lane, start)
        except Exception:
            # A rejected POST must not leave all later status reads stuck in
            # the pending generation. Leave any newer selection untouched.
            with s.media.lock:
                if gen is not None and s.client_gen == gen:
                    s.client_gen = s.applied_gen
            raise

    def _select_variant(self, s, body, gen, lane, start):
        with s.select_lock:
            if gen is not None and gen != s.client_gen:
                return dict(sid=s.sid, phase='buffering', pct=0, gen=s.client_gen)
            s.select_gen += 1
            if body.get('recover') is True and callable(getattr(s.pieces, 'distrust', None)):
                s.pieces.distrust()
            with s.media.lock:
                if isinstance(body.get('caps'), dict):
                    s.media.set_caps(body['caps'])
                play = s.media.play
                if not play:
                    raise Problem(409, 'Preparing video')
                default_audio_sel = play['audio_sel']
                is_prog = s.media.progressive
            if (lane == 'B' and s.media.budget and s.media.size and s.media.duration
                    and (s.media.size / s.media.duration) > s.media.budget * 0.85):
                log.info('Auto-downgrading Lane B -> C for %s (bitrate=%.2fMB/s > 85%% of link=%.2fMB/s)',
                         s.key, (s.media.size / s.media.duration) / (1024 * 1024),
                         s.media.budget / (1024 * 1024))
                lane = 'C'
            audio = body.get('audio', default_audio_sel)
            if s.media.guessed and type(audio) is int:
                audio = s.media.soundtrack(audio)   # The player still shows the tracks of the first analysis.
            if is_prog and self._promote_completed_local(s):
                is_prog = False
            now_seek = time.monotonic()
            if is_prog and s.pieces and not s.pieces.complete:
                # Immediately cancel old /raw/ readers BEFORE issuing seek_hint so an in-flight
                # frontier wait_piece from the previous FFmpeg cannot race or clobber the cursor.
                with s.media.lock:
                    s.media.variant += 1
                    s._attach_yield_until = s._aim_until = 0.0
                    s.media._wake_pieces()
                s.phase = 'buffering'
                s.t_seek = now_seek
                s._seek_progress_at = now_seek
                s._seek_progress_val = -1.0
                s._seek_stalled_logged = False
                if getattr(s.source, 'lt_owned', False):
                    s._lead_tier = -1
                s.pieces.playing.clear()
                s.publish()
                s.protect()
                if getattr(s.pieces, 'random_seek', False) is True:
                    p = s.pieces
                    p.begin_selection()
                    changed = getattr(p, 'changed', None)
                    hint_p = None
                    tail_ready = False
                    pre_s = s.media.preroll(start)
                    if start >= 1:
                        # Parsing verified Cues here also fills the cache on the first seek.
                        hint_stamp = max(0.0, start - pre_s)
                        hint_byte = s._exact_cue_byte(hint_stamp)
                        s._seek_cues = cached_mkv_cues(s._cue_cache_key()) if s._is_mkv() else None
                        if (lane in ('B', 'C') and 'pos' in body and pre_s == 0 and hint_byte is not None
                                and not any(body.get(k) for k in ('recover', 'skip_intro', 'resume', 'audio_change'))):
                            snapped = s._scrub_cue(start, hint_byte)
                            if snapped:
                                start, hint_byte = snapped
                        extra_tps = s._cues_extra_pieces()
                        ready = getattr(p, 'ready', None)
                        if changed is not None and isinstance(ready, set):
                            with changed:
                                tail_ready = p.last in ready and all(tp in ready for tp in (extra_tps or ()))
                        if hint_byte is not None:
                            p.seek_hint(hint_byte)
                            hint_p = p.piece(hint_byte) if getattr(p, 'width', 0) > 0 else None
                            if not tail_ready:
                                p.need_tail(urgent=True, **({'extra_pieces': extra_tps} if extra_tps else {}))
                        else:
                            p.need_tail(urgent=True, **({'extra_pieces': extra_tps} if extra_tps else {}))
                            if ((not s._is_mkv() or tail_ready)
                                    and getattr(p, 'size', 0) > 0 and s.media.duration > 0):
                                linear = int(min(p.size - 1, max(0, p.size * (hint_stamp / s.media.duration))))
                                p.seek_hint(linear)
                                hint_p = p.piece(linear) if getattr(p, 'width', 0) > 0 else None
                    else:
                        p.seek_hint(0)
                        hint_p = p.first
                    prefix_p = p.piece(p.prefix) if getattr(p, 'width', 0) > 0 and getattr(p, 'size', 0) > 0 else None
                    ready_pcs = len(p.ready) if isinstance(getattr(p, 'ready', None), set) else -1
                    log.info('Seek start key=%s lane=%s pos=%.1fs pre=%.1fs hint_p=%s tail_ready=%s prefix_p=%s ready_pcs=%d %s',
                             s.key, lane, start, pre_s, hint_p, tail_ready, prefix_p, ready_pcs, s.seek_stats())
            if gen is not None and gen != s.client_gen:
                return dict(sid=s.sid, phase='buffering', pct=0, gen=s.client_gen)
            s.requested_lane = lane
            self._sync_transcode_caps()
            s.media.select(start, audio, s.requested_lane)
            # Keep the variant clock after snapshot() clears t_seek at ready.
            with s.media.lock:
                if gen is not None and gen != s.client_gen:
                    return dict(sid=s.sid, phase='buffering', pct=0, gen=s.client_gen)
                s._hls_started = now_seek
                s._hls_served.clear()
                if gen is not None:
                    s.applied_gen = gen
            self._sync_transcode_caps()
            s.start = start
            s.save(dict(body, pos=start))
            if not s.media.progressive:
                s.media.prespawn(start)
                if not s.media.fmp4:
                    return s.snapshot()
                s.phase = 'buffering'
                s.t_seek = now_seek
            if s.media.progressive and not (is_prog and s.pieces and not s.pieces.complete):
                s.phase = 'buffering'
                s.t_seek = now_seek
                s._seek_progress_at = now_seek
                s._seek_progress_val = -1.0
                s.pieces.playing.clear()
            variant = s.media.variant
        return self._opening_snapshot(s, time.monotonic() + .35, variant)

    def status_poll(self, params, *, wait_s=0.5, disconnected=None):
        """Return session status, short-polling up to wait_s while buffering so clients get
        `ready` immediately on segment close instead of waiting another poll cycle."""
        sid = params.get('sid')
        with self.lock:
            existing = self.sessions.get(sid)
            s = self.current(sid, touch=bool(existing and existing.phase != 'ready'))
        snap = s.snapshot()
        if snap.get('phase') != 'buffering' or wait_s <= 0:
            return snap
        deadline = time.monotonic() + wait_s
        while snap.get('phase') == 'buffering':
            rem = deadline - time.monotonic()
            if rem <= 0 or (disconnected and disconnected()) or self.shutdown.is_set():
                break
            if s.media.closed.wait(min(0.05, rem)):
                break
            with self.lock:
                if self.sessions.get(sid) is not s:
                    if sid in self.evicted:
                        raise Problem(410, 'Playback continued on another device.', code='taken')
                    raise InterruptedError()
            snap = s.snapshot()
        return snap

    def request(self, action, body):
        if action == 'open':
            return self.open(body)
        if action == 'beat':
            return self._handle_beat(body)
        if action == 'health':
            return self._handle_health()
        if action == 'stop':
            return self._handle_stop(body)
        if action == 'select':
            return self._handle_select(body)
        if action == 'aim':
            return dict(ahead=self.current(body.get('sid')).aim(position(body['pos']), body.get('exact') is True))
        sid = body.get('sid')
        with self.lock:
            existing = self.sessions.get(sid)
            s = self.current(sid, touch=action != 'status' or (existing and existing.phase != 'ready'))
        if action == 'preferences':
            if not s.media.play:
                raise Problem(409, 'Preparing video')
            s.remember(body)
            return {}
        if action == 'status':
            return s.snapshot()
        raise Problem(404, 'Unknown action')

    def maintain(self):
        with self.lock:
            now = time.monotonic()
            self.cancelled = {c: t for c, t in self.cancelled.items() if now-t < 180}
            self.evicted = {sid: t for sid, t in self.evicted.items() if now-t < 180}
            if not self.sessions:
                return
            check_cache = now >= self.next_cache_check
            if check_cache:
                self.next_cache_check = now + 1
            concurrent = len(self.sessions) > 1
            live = list(self.sessions.values())
        # Run media pacing, filesystem cache checks, and SQLite publishes outside Manager.lock
        # so concurrent .ts segment GETs never wait on scandir() or SQLite writes.
        need_publish = False
        stepped_down = []
        to_stop = []
        for s in live:
            if s.closing:
                continue
            if now - s.beat > 60:
                to_stop.append(s)
                continue
            if s._runway_stepped_down():
                need_publish = True
                stepped_down.append(s)
            if now - s.last_publish > 10 and not s.held:
                need_publish = True
            s.media.maintain()
            limit = 512 * 1024**2 if (s.media.progressive or concurrent) else 1024**3
            if s.media.video_proc and check_cache and cache_bytes(s.directory) >= limit:
                to_stop.append(s)
        for s in to_stop:
            self.stop(s)
        if need_publish:
            with self.lock:
                has_live = bool(self.sessions)
            if has_live:
                self.publish_active()
        if stepped_down:
            seen = set()
            for s in stepped_down:
                fn = s.protect
                if fn not in seen:
                    seen.add(fn)
                    fn()

    def supervise(self):
        while not self.shutdown.wait(.15):
            try:
                self.maintain()
            except Exception:
                log.exception('Stream supervisor')


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    disable_nagle_algorithm = True

    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def handle(self):
        # Back closes Range requests and HTTP/1.1 keep-alive sockets mid-read.
        try:
            super().handle()
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, TimeoutError):
            self.close_connection = True

    def log_message(self, *_):
        pass  # Session identifiers and request parameters stay out of logs.

    def headers_for(self, code, mime, length, **headers):
        self.send_response(code)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(length))
        self.send_header('Cache-Control', 'no-store')
        if self.close_connection and not any(k.lower() == 'connection' for k in headers):
            # Echo Connection: close whenever closing the socket (e.g. FFmpeg Lavf/62+
            # requests Connection: close and assumes keep-alive unless the response confirms
            # close, failing subsequent Range seeks with EOF on MKVs with EOF Tags/Cues).
            self.send_header('Connection', 'close')
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.started = True

    def send(self, data, mime='application/json', status=200, **headers):
        if isinstance(data, dict):
            data = json.dumps(data, allow_nan=False).encode()
        try:
            self.headers_for(status, mime, len(data), **headers)
            if self.command != 'HEAD' and data:
                self.wfile.write(data)
                return len(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True

    def disconnected(self):
        if select.select([self.connection], [], [], 0)[0]:
            return not self.connection.recv(1, socket.MSG_PEEK)
        return False

    def send_media(self, size, mime, source=None, pieces=None, cancelled=None, track_cursor=True, verified=True):
        header = self.headers.get('Range')
        try:
            a, b = interval(header, size)
        except Problem:
            return self.send(b'', mime, 416, **{'Content-Range': f'bytes */{size}'})
        headers = {'Accept-Ranges': 'bytes'}
        if header:
            headers['Content-Range'] = f'bytes {a}-{b-1}/{size}'
        self.headers_for(206 if header else 200, mime, b-a, **headers)
        if self.command == 'HEAD':
            return
        if pieces:
            def disconnected():
                return (cancelled and cancelled()) or self.disconnected()
            # Unwind the outstanding dup even on a failed socket write.
            early = {} if verified else {'verified': False}
            with contextlib.closing(pieces.chunks(a, b, disconnected, track_cursor=track_cursor, **early)) as chunks:
                for src, start, stop in chunks:
                    if isinstance(src, (bytes, bytearray, memoryview)):
                        self.connection.sendall(src)
                        continue
                    with os.fdopen(src, 'rb', buffering=0, closefd=False) as f:
                        if self.connection.sendfile(f, start, stop-start) != stop-start:
                            raise InterruptedError()
        elif self.connection.sendfile(source, a, b-a) != b-a:
            raise InterruptedError()
        return b - a

    def send_segment(self, m, version, i):
        t0 = time.monotonic()
        try:
            f = m.segment(version, i, wait=3)
        except TimeoutError:
            if m.fmp4:
                raise
            log.warning('HLS trickle seg=%d v=%d wait=%.2fs', i, version, time.monotonic() - t0)
            return self.trickle(m, version, i)
        wait_s = time.monotonic() - t0
        if wait_s >= 0.5 and i is not None:
            log.warning('Slow HLS segment wait seg=%d v=%d wait=%.2fs', i, version, wait_s)
        if f is None:
            self.send(NULL_TS, TYPES['.ts'])
            return
        with f:
            size = os.fstat(f.fileno()).st_size
            t1 = self._hls_send_at = time.monotonic()
            res = self.send_media(size, TYPES['.mp4' if m.fmp4 else '.ts'], source=f)
            send_s = time.monotonic() - t1
            if send_s >= 1.0 and i is not None:
                log.warning('Slow HLS segment send seg=%d v=%d size=%d send=%.2fs', i, version, size, send_s)
                if size >= 512 * 1024 and send_s >= 1.5 and m.play and m.play.get('mode') == 'B':
                    measured_bps = int(size / send_s)
                    if measured_bps > 0:
                        with m.lock:
                            m.budget = min(m.budget, measured_bps) if m.budget else measured_bps
            return res

    def trickle(self, m, version, i):
        """The cut is not written yet. Commit to the response and keep the connection alive."""
        self.send_response(200)
        self.send_header('Content-Type', TYPES['.ts'])
        self.send_header('Transfer-Encoding', 'chunked')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.started = True
        if self.command == 'HEAD':
            return
        def chunk(data):
            self.wfile.write(b'%x\r\n' % len(data) + data + b'\r\n')
        # A local file is cut within seconds. A growing one waits for its download.
        deadline = time.monotonic() + (900 if m.progressive else 25)
        size = 0
        try:
            f = None
            while f is None:
                chunk(NULL_TS)
                if time.monotonic() > deadline:
                    raise TimeoutError()
                try:
                    f = m.segment(version, i, wait=3)
                    if f is None:
                        break
                except TimeoutError:
                    pass
            if f:
                with f:
                    self._hls_send_at = time.monotonic()
                    while True:
                        data = f.read(256 * 1024)
                        if not data:
                            break
                        chunk(data)
                        size += len(data)
            self.wfile.write(b'0\r\n\r\n')
            return size
        except Exception:
            # Headers are sent: only a broken connection can tell the player this cut failed.
            self.close_connection = True

    def send_flow(self, key):
        """A trailer on its way from YouTube, sent as it grows."""
        job, live = tv_trailer.flow(key)
        if not job:
            raise Problem(502, 'Trailer unavailable')
        if not live:
            return self.send_trailer(key)
        with live:
            self.send_response(200)
            for name, value in (('Content-Type', 'video/mp4'), ('Transfer-Encoding', 'chunked'), ('Cache-Control', 'no-store')):
                self.send_header(name, value)
            self.end_headers()
            self.started = opening = True
            while self.command != 'HEAD':
                over = job.done.is_set()        # Asked before reading: what came in between is not missed.
                data = live.read(256 << 10)
                if opening and data:
                    data, opening = tv_trailer.announce(data, (job.entry or {}).get('duration')), False
                if data:
                    self.wfile.write(b'%x\r\n%s\r\n' % (len(data), data))
                elif over:
                    break
                else:
                    time.sleep(.03)
            if self.command != 'HEAD':
                if job.state != 'complete':
                    raise InterruptedError()    # No closing chunk: the television knows that it was cut.
                self.wfile.write(b'0\r\n\r\n')

    def send_trailer(self, key):
        path = tv_trailer.ready(key)
        if not path:
            raise Problem(502, 'Trailer unavailable')
        with path.open('rb') as source:
            return self.send_media(os.fstat(source.fileno()).st_size, 'video/mp4', source=source)

    def dispatch(self):
        arrived = self._hls_send_at = time.monotonic()
        manager = self.server.manager
        url = urlsplit(self.path)
        params = {k: v[0] for k, v in parse_qs(url.query, max_num_fields=16).items()}
        if not re.fullmatch(r'(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?',
                            self.headers.get('Host', '').lower()):
            raise Problem(403, 'Unknown host')
        if url.path.startswith(PREFIX + 'trailer/') and not core.settings.trailers:
            raise Problem(404, 'Trailers are disabled')
        if self.command == 'POST':
            origin = self.headers.get('Origin')
            if (self.headers.get('Sec-Fetch-Site') == 'cross-site' or
                    (origin and urlsplit(origin).netloc != self.headers.get('Host'))):
                raise Problem(403, 'Origin rejected')
            length = int(self.headers.get('Content-Length', 0))
            if not 0 < length <= 16384 or self.headers.get('Transfer-Encoding'):
                raise Problem(400, 'Invalid request body')
            raw = self.rfile.read(length)
            if len(raw) != length:
                # A cancelled fetch can close mid-body. It never reached the manager.
                self.close_connection = True
                return
            body = json.loads(raw)
            if not isinstance(body, dict) or not url.path.startswith(PREFIX):
                raise ValueError()
            action = url.path[len(PREFIX):]
            if action == 'trailer/resolve':
                candidates = body.get('keys')
                if not isinstance(candidates, list):
                    candidates = [body.get('key')] if body.get('key') else []
                until = body.get('until')
                if until == 'idle':     # Nobody asked for it yet: a film being watched keeps the whole line.
                    if core.picture_busy():
                        return self.send(dict(ok=False, error='Playback in progress'), status=409)
                    until = 'found' if any(not s.held for s in list(manager.sessions.values())) else 'started'
                resolved, err = tv_trailer.resolve_trailer(
                    candidates, film=body.get('film'), spoken=LANG,
                    until=until if until in ('found', 'started') else 'ready')
                if not resolved:
                    return self.send(dict(ok=False, error='Trailer unavailable'), status=404)
                return self.send(dict(ok=True, **resolved))
            if action == 'hold':
                body['hold'] = True
                action = 'open'
            if action not in ('open', 'select', 'aim', 'beat', 'stop', 'preferences'):
                raise Problem(404, 'Unknown action')
            if action == 'open':
                return self.send(dict(ok=True, **manager.open(body, disconnected=self.disconnected)))
            return self.send(dict(ok=True, **manager.request(action, body)))
        if url.path in ('/health', PREFIX+'health'):
            return self.send(dict(ok=True, **manager.request('health', params)))
        if url.path == PREFIX+'status':
            return self.send(dict(ok=True, **manager.status_poll(params, disconnected=self.disconnected)))
        tmatch = re.fullmatch(PREFIX + r'trailer/([A-Za-z0-9_-]{6,20})(\.live)?\.mp4', url.path)
        if tmatch:
            return self.send_flow(tmatch[1]) if tmatch[2] else self.send_trailer(tmatch[1])
        if url.path.startswith('/raw/'):
            s = manager.current(url.path[5:], touch=False)
            if not s.pieces or not secrets.compare_digest(s.secret, params.get('k', '')):
                raise Problem(403, 'Access denied')
            m, version = s.media, s.media.variant
            if 'v' in params and params['v'] != str(version):
                raise InterruptedError()
            # Pausing playback SIGSTOPs FFmpeg for minutes; never let the 30s HTTP handler timeout kill /raw/.
            # Close after EOF so idle keep-alive sockets cannot block a thread with timeout=None.
            self.connection.settimeout(None)
            self.close_connection = True
            # Only the muxer of the picture names its variant without asking for subtitles, which are paged from
            # a file: verified bytes for them, beside the cursor of the picture. The analysis that is stored
            # reads the same way. The one that asks for blocks only serves the picture.
            subtitles = params.get('sub') == '1'
            picture = ('v' in params or params.get('probe') == '1') and not subtitles
            try:
                return self.send_media(s.pieces.size, 'application/octet-stream', pieces=s.pieces,
                                       cancelled=lambda: version != m.variant or m.closed.is_set(),
                                       track_cursor=not subtitles,
                                       verified=not (picture and getattr(s.pieces, 'blocks_allowed', bool)()))
            finally:
                try:
                    self.connection.settimeout(30)
                except OSError:
                    pass
        match = re.fullmatch(PREFIX + r'm/([a-f0-9]{32})/v(\d+)/(.*)', url.path)
        if not match:
            raise Problem(404, 'Unknown stream')
        sid, version, name = match[1], int(match[2]), match[3]
        s = manager.current(sid)
        m = s.media
        if s.source.replaced():
            raise Problem(404, 'File replaced')
        with m.lock:
            m.check(version)
            if not m.play:
                raise InterruptedError()
            mode = m.play['mode']
            fmp4 = m.fmp4
            manifest = m.manifest().encode() if name == 'index.m3u8' and mode != 'A' else None
        if manifest is not None:
            sending = time.monotonic()
            size = self.send(manifest, 'application/vnd.apple.mpegurl')
            return s.note_hls_served(version, name, size, arrived, sending)
        if name == 'file' + m.suffix and mode == 'A':
            mime = TYPES[m.suffix]
            path = tv_library.lookup(s.key, s.cut)
            if not path or path != s.source.path:
                raise Problem(404, 'File unavailable')
            with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as source:
                return self.send_media(os.fstat(source.fileno()).st_size, mime, source=source)
        segment = re.fullmatch(r's(\d{5})\.m4s' if fmp4 else r's(\d{5})\.ts', name)
        if segment or (fmp4 and name == 'init.mp4'):
            size = self.send_segment(m, version, int(segment[1]) if segment else None)
            return s.note_hls_served(version, name, size, arrived, self._hls_send_at)
        if name == 'keys.json' and mode == 'A':
            return self.send(json.dumps(m.keys(version)).encode(), 'application/json')
        sub = re.fullmatch(r'sub/(-?\d+)\.vtt', name)
        if sub:
            after = float(params.get('after', -1))
            if not math.isfinite(after):
                raise ValueError('Invalid subtitle position')
            data = m.subtitles(version, int(sub[1]), after, position(float(params.get('pos', 0))))
            return self.send(data, 'text/vtt; charset=utf-8')
        raise Problem(404, 'Unknown track')

    def handle_request(self):
        self.started = False
        try:
            self.dispatch()
            return
        except Problem as exc:
            code, data = exc.status, dict(error=str(exc), **exc.extra)
            if self.command == 'POST':
                log.info('Refused %s: %d %s', self.path.split('?', 1)[0].removeprefix(PREFIX), code, exc)
        except InterruptedError:
            code, data = 410, dict(error='Session ended')
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
            return
        except TimeoutError:
            code, data = 503, dict(error='The stream timed out.')
        except (ValueError, TypeError, KeyError) as exc:
            # Keep the operation for diagnosis without logging the URL, SID, or body.
            op = self.path.split('?', 1)[0].removeprefix(PREFIX)
            if op not in ('open', 'select', 'aim', 'beat', 'stop', 'preferences', 'status'):
                op = 'subtitle' if '/sub/' in op else 'media'
            log.warning('Invalid stream request (%s, %s)', op, type(exc).__name__)
            code, data = 400, dict(error='Invalid playback request')
        except Exception as exc:
            if isinstance(exc, OSError) and exc.errno in (errno.ENOTCONN, errno.ESHUTDOWN):
                self.close_connection = True
                return
            log.warning('Stream unavailable (%s)', reason(exc))
            code, data = 503, dict(error='Stream unavailable. Please try again.')
        self.close_connection = True
        if not self.started:
            self.send(dict(ok=False, **data), status=code, Connection='close')

    do_GET = do_HEAD = do_POST = handle_request


class DaemonHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
