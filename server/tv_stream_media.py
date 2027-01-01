"""Direct play, growing-file HLS on a fixed grid, keyframe-aligned remux and video transcoding. Each session owns its children."""
from bisect import bisect_right
import hashlib
import io
import json
import logging
import math
import os
import re
import selectors
import shutil
import signal
import stat
import statistics
import subprocess
import sys
import threading
import time

from functools import lru_cache
import glob
from pathlib import Path
from typing import NamedTuple
from iso639 import Lang
from iso639.exceptions import InvalidLanguageValue

from . import core, tv_segments

FFMPEG = core.settings.ffmpeg
FFPROBE = core.settings.ffprobe
GPU = core.settings.vaapi
TEXT = {'ass', 'ssa', 'subrip', 'srt', 'webvtt', 'mov_text', 'text'}
PICTURES = {'hdmv_pgs_subtitle', 'dvd_subtitle', 'dvb_subtitle'}    # drawn by the page, see tv_pictures.py
SUBTITLE_FILES = {".ass", ".srt", ".ssa", ".vtt"}
MAX_SUBTITLE_BYTES = 8 * 1024**2



class Screen(NamedTuple):
    """What a television's own player shows without conversion."""
    video: dict             # codec: widest picture. hevc10 and vp9_10 are those with ten bits.
    audio: frozenset
    dolby: frozenset        # Dolby Vision profiles 5 and 7, which an ordinary HEVC decoder cannot show from the file


TS_AUDIO = {'ac3', 'eac3', 'aac'}       # sound that goes into an MPEG-TS cut as it is
LG = Screen(dict.fromkeys(('h264', 'hevc', 'hevc10', 'av1'), 8192), frozenset(TS_AUDIO), frozenset({7}))


def screen_of(caps):
    """The player of an Android TV, from what its app found on the device. None for anything else."""
    told = caps.get('android')
    if not isinstance(told, dict) or not isinstance(told.get('video'), dict) or not isinstance(told.get('audio'), list):
        return None
    dolby = told.get('dolby')
    return Screen({k: v for k, v in told['video'].items() if type(v) is int and v > 0},
                  frozenset(a for a in told['audio'] if isinstance(a, str)),
                  frozenset(p for p in dolby if type(p) is int) if isinstance(dolby, list) else frozenset())


QUICK = ['-analyzeduration', '350000', '-probesize', '1048576', '-fpsprobesize', '2']
# A growing video may lack its keyframe index (the MKV cues are at its tail), so its playlist is a
# fixed grid cut by time. The LG player needs a complete VOD playlist: a growing EVENT one is
# "live" to it, so the film starts three segments before the newest one and has no duration.
GRID = 2
LOCAL_C_GRID = 2
KEY_REACH = 8       # seconds a direct film may start before the place asked for, to start on an indexed picture
log = logging.getLogger('spectre.stream.media')
# Output seek with -c:v copy lands on the first keyframe at or after the target timestamp.
# Never subtract preroll, or Skip Intro / Recap can jump back inside the intro window.
PREROLL = 0
MAX_PROBE_BYTES = 4 * 1024**2
MAX_CUE_BYTES = 1024**2     # one picture, a screen full of signs included
CUE_TIMES = re.compile(rb'(?:(\d+):)?(\d\d):(\d\d)\.(\d\d\d) --> (?:(\d+):)?(\d\d):(\d\d)\.(\d\d\d)')
SUB_AHEAD = 180             # seconds past its start that a reader has surely read at once
SKEW_MIN = 1.0
SKEW_PREROLL = 12.0
SKEW_PREROLL_MAX = 30.0
MAX_SKEW_SCAN_BYTES = 1024 * 1024
# Linux allows 128 KiB per argument. A day-long list of millisecond
# timestamps can exceed this, so retain the fixed TS grid on very long files.
MAX_EXPLICIT_TS_CUTS = 12_000
# Bump when PROBE_ENTRIES gains a field a lane decision reads: version 3 added extradata_size
# (empty hvcC), after video bit rate and Dolby Vision compatibility. Version 5 added the start
# time, which places picture subtitles in a transport stream. Older entries are probed again.
PROBE_VERSION = 5
PROBE_ENTRIES = (
    'format=duration,start_time:stream=codec_type,codec_name,codec_tag_string,channels,pix_fmt,profile,width,height,'
    'color_transfer,bit_rate,extradata_size,avg_frame_rate'
    ':stream_tags=language,title,BPS,BPS-eng:stream_disposition'
    ':stream_side_data=side_data_type,dv_profile,dv_bl_signal_compatibility_id,bl_present_flag,el_present_flag'
    ':chapter=start_time,end_time:chapter_tags=title')
PROBE_TTL = 7 * 86400
CONFIRM_SECONDS = 0.5   # between two attempts to confirm an analysis made on blocks, longer each time


def read_probe(proc, timeout):
    """An input can advertise arbitrarily large tags and chapter lists.
    Bound both pipe output and elapsed time. The caller owns process-group cleanup."""
    deadline = time.monotonic() + timeout
    output = bytearray()
    with proc.stdout as pipe, selectors.DefaultSelector() as events:
        events.register(pipe, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not events.select(remaining):
                raise TimeoutError('Video analysis timed out')
            chunk = os.read(pipe.fileno(), 65536)
            if not chunk:
                break
            if len(output) + len(chunk) > MAX_PROBE_BYTES:
                raise ValueError('Video metadata too large')
            output.extend(chunk)
    if proc.wait(timeout=max(0, deadline - time.monotonic())):
        raise ValueError('Cannot analyze video')
    return output


def subtitle_page(stream, after, *, pos=0, complete=False):
    """Return a bounded page of complete cues and the first unacknowledged offset.
    Cues that were over at pos are left out: the page is for what comes, and a picture takes much of it."""
    result = bytearray(b'WEBVTT\n\n')
    offset = stream.tell()
    count = 0
    unread = False
    last_start = None
    group_offset = len(result)
    while len(result) < 4 * MAX_CUE_BYTES:      # Only a damaged file has more than that at one moment.
        pos_before = stream.tell()
        cue = bytearray()
        while True:
            line = stream.readline(MAX_CUE_BYTES + 1)
            if not line:
                # FFmpeg writes the separating blank line only when the next cue arrives.
                if not cue:
                    return bytes(result), offset
                if not cue.endswith(b'\n'):
                    cue.extend(b'\n')
                break
            if line in (b'\r\n', b'\n'):
                break
            if len(cue) + len(line) > MAX_CUE_BYTES:
                raise ValueError('Subtitle too large')
            cue.extend(line.replace(b'\r\n', b'\n'))
        match = CUE_TIMES.match(cue)
        ts = None
        if match:
            h, m, s, ms, h2, m2, s2, ms2 = (int(x or 0) for x in match.groups())
            ts, end = h*3600 + m*60 + s + ms/1000, h2*3600 + m2*60 + s2 + ms2/1000
        if not line and not complete:
            # The client acknowledges a whole start time. If another line of
            # the same dialogue is still being written, retry both together.
            if ts is None or ts == last_start:
                del result[group_offset:]
            return bytes(result), offset
        if ts is not None and ts > after:
            unread = True       # One that is left out as well: a jump back wants it.
            if end <= pos - 4:  # As in the page, which can show a line three seconds late.
                continue
            if ts != last_start:
                # Never between two of the same start: the client asks for what comes after that moment.
                if count >= 150 or len(result) >= 256 * 1024:
                    stream.seek(pos_before)
                    break
                group_offset = len(result)
                last_start = ts
            count += 1
            result.extend(cue)
            result.extend(b'\n')
        if not unread:
            offset = stream.tell()
    return bytes(result), offset


def terminate(proc, *, fast_kill=False):
    if proc is None:
        return
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGCONT)
            if fast_kill:
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=0.6)
        except subprocess.TimeoutExpired:
            pass
        except (ProcessLookupError, PermissionError):       # macOS refuses when only a dead one is left.
            pass
        # Also what the process has started: tv_pictures.py ends at once, its FFmpeg may still wait for the film.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    proc.wait()


def _elements(read, start, end):
    """Walk EBML children by declared size, skipping clusters without touching their payload."""
    def vint(data, keep):
        first = data.read(1)[0]
        n = 9 - first.bit_length()
        if n > 8:
            raise ValueError('EBML')
        more = data.read(n - 1)
        if len(more) != n - 1:
            raise ValueError('EBML')
        return int.from_bytes(bytes([first if keep else first & (255 >> n)]) + more, 'big')
    while start < end:
        header = io.BytesIO(read(start, min(16, end-start)))
        tag = vint(header, True)
        length = vint(header, False)
        start += header.tell()
        yield tag, start, min(end, start + length)
        start += length


def mkv_cues(read, size):
    """Return (time in seconds, file offset) from SeekHead → Cues. Bound untrusted metadata."""
    def uint(r, a, b):
        if b - a > 8:
            raise ValueError('EBML entier')
        return int.from_bytes(r(a, b - a), 'big')

    def walk_seek_head(r, start, end, base):
        cues_loc = None
        sec_heads = []
        for entry, x, y in _elements(r, start, end):
            if entry == 0x4DBB:
                fields = {k: uint(r, u, v) for k, u, v in _elements(r, x, y) if k in (0x53AB, 0x53AC)}
                if 0x53AC not in fields:
                    continue
                target = fields.get(0x53AB)
                if target == 0x1C53BB6B:
                    cues_loc = base + fields[0x53AC]
                elif target == 0x114D9B74:
                    sec_heads.append(base + fields[0x53AC])
        return cues_loc, sec_heads

    try:
        base = next(a for tag, a, b in _elements(read, 0, size) if tag == 0x18538067)
        scale, location, inline_cues = 1000000, None, None
        video_track = None
        secondary_heads = []
        seen_payloads = set()
        for tag, a, b in _elements(read, base, size):
            if tag == 0x1F43B675 or a > base + 2**20:
                break
            if tag == 0x1549A966:
                for field, x, y in _elements(read, a, b):
                    if field == 0x2AD7B1:
                        scale = uint(read, x, y)
            elif tag == 0x1654AE6B and video_track is None and b - a <= 256 * 1024:
                tr_raw = read(a, b - a)
                tr_read = lambda i, n, _b=tr_raw: _b[i:i + n]
                for te, x, y in _elements(tr_read, 0, len(tr_raw)):
                    if te != 0xAE:
                        continue
                    tnum = ttype = None
                    for tf, u, v in _elements(tr_read, x, y):
                        if tf == 0xD7 and v - u <= 8:
                            tnum = int.from_bytes(tr_raw[u:v], 'big')
                        elif tf == 0x83 and v - u <= 8:
                            ttype = int.from_bytes(tr_raw[u:v], 'big')
                    if tnum is not None and ttype == 1:
                        video_track = tnum
                        break
            elif tag == 0x114D9B74:
                seen_payloads.add(a)
                if b - a <= 64 * 1024:
                    sh_raw = read(a, b - a)
                    cues_loc, sec_heads = walk_seek_head(lambda i, n, _b=sh_raw: _b[i:i + n], 0, len(sh_raw), base)
                    if cues_loc is not None:
                        location = cues_loc
                    secondary_heads.extend(sec_heads)
            elif tag == 0x1C53BB6B:
                inline_cues = (a, b)
                location = None
                break
        if inline_cues is None and location is None and secondary_heads:
            visited_offsets = set()
            followed = 0
            for sh_pos in secondary_heads:
                if followed >= 2:
                    break
                if sh_pos in visited_offsets or not (base <= sh_pos < size):
                    continue
                visited_offsets.add(sh_pos)
                followed += 1
                try:
                    stag, sa, sb = next(_elements(read, sh_pos, size))
                    if stag != 0x114D9B74 or sa in seen_payloads or sb - sa > 64 * 1024:
                        continue
                    seen_payloads.add(sa)
                    sh_raw = read(sa, sb - sa)
                    cues_loc, _ = walk_seek_head(lambda i, n, _b=sh_raw: _b[i:i + n], 0, len(sh_raw), base)
                    if cues_loc is not None:
                        location = cues_loc
                        break
                except (IndexError, ValueError, KeyError, StopIteration):
                    continue
        if inline_cues is not None:
            tag, a, b = 0x1C53BB6B, inline_cues[0], inline_cues[1]
        elif location is not None and base <= location < size:
            tag, a, b = next(_elements(read, location, size))
        else:
            return []
        if tag != 0x1C53BB6B or b - a > 16 * 1024**2:
            return []
        raw = read(a, b - a)
        buf_read = lambda i, n: raw[i:i + n]
        target_track = video_track if video_track is not None else 1
        cues_t1 = []
        fallback_track = None
        cues_fb = []
        for tag, a, b in _elements(buf_read, 0, len(raw)):
            if tag != 0xBB:
                continue
            stamp = None
            off_t1 = None
            off_fb = None
            for k, x, y in _elements(buf_read, a, b):
                if k == 0xB3:
                    stamp = uint(buf_read, x, y) * scale / 1e9
                elif k == 0xB7:
                    fields = {f: uint(buf_read, u, v) for f, u, v in _elements(buf_read, x, y) if f in (0xF7, 0xF1)}
                    if 0xF1 not in fields:
                        continue
                    tr = fields.get(0xF7)
                    pos = base + fields[0xF1]
                    if tr == target_track:
                        off_t1 = pos
                    else:
                        if fallback_track is None:
                            fallback_track = tr
                        if tr == fallback_track and off_fb is None:
                            off_fb = pos
            if stamp is not None:
                if off_t1 is not None and off_t1 < size:
                    if not cues_t1 or (stamp > cues_t1[-1][0] and off_t1 >= cues_t1[-1][1]):
                        cues_t1.append((stamp, off_t1))
                        if len(cues_t1) > 100_000:
                            return []  # Even a small EBML table can expand into millions of objects.
                if not cues_t1 and off_fb is not None and off_fb < size:
                    if not cues_fb or (stamp > cues_fb[-1][0] and off_fb >= cues_fb[-1][1]):
                        cues_fb.append((stamp, off_fb))
                        if len(cues_fb) > 100_000:
                            return []
        return cues_t1 or cues_fb
    except (IndexError, ValueError, KeyError, StopIteration):
        return []


def mkv_cues_offset(head, size):
    """Inspect a verified MKV head buffer for SeekHead -> Cues byte offset, or None."""
    if not head or len(head) < 16 or not size:
        return None
    read = lambda a, n: head[a:a + n]
    try:
        base = next(a for tag, a, _ in _elements(read, 0, len(head)) if tag == 0x18538067)
        for tag, a, b in _elements(read, base, len(head)):
            if tag == 0x1F43B675:
                break
            if tag == 0x1C53BB6B:
                return a
            if tag == 0x114D9B74 and b <= len(head) and b - a <= 64 * 1024:
                for entry, x, y in _elements(read, a, b):
                    if entry != 0x4DBB:
                        continue
                    fields = {k: int.from_bytes(head[u:v], 'big')
                              for k, u, v in _elements(read, x, y)
                              if k in (0x53AB, 0x53AC) and v - u <= 8}
                    if fields.get(0x53AB) == 0x1C53BB6B and 0x53AC in fields:
                        loc = base + fields[0x53AC]
                        if base <= loc < size:
                            return loc
    except (IndexError, ValueError, KeyError, StopIteration):
        pass
    return None


def mkv_head_skew(head, max_video=48):
    """Measure audio-ahead interleave skew (seconds) from the first <=1 MiB of an MKV.
    Returns 0.0 for normally interleaved files and positive seconds for audio-ahead muxes."""
    if not head or len(head) < 32:
        return 0.0
    read = lambda a, n: head[a:a + n]
    try:
        base = next(a for tag, a, _ in _elements(read, 0, len(head)) if tag == 0x18538067)
        kinds, scale = {}, 1000000
        for tag, a, b in _elements(read, base, len(head)):
            if tag == 0x1F43B675:
                break
            if tag == 0x1549A966:
                for f, x, y in _elements(read, a, b):
                    if f == 0x2AD7B1 and y - x <= 8:
                        scale = int.from_bytes(read(x, y - x), 'big')
            elif tag == 0x1654AE6B:
                for e, x, y in _elements(read, a, b):
                    if e != 0xAE:
                        continue
                    num = kind = None
                    for f, u, v in _elements(read, x, y):
                        if f == 0xD7 and v - u <= 8:
                            num = int.from_bytes(read(u, v - u), 'big')
                        elif f == 0x83 and v - u <= 8:
                            kind = int.from_bytes(read(u, v - u), 'big')
                    if num is not None:
                        kinds[num] = kind
    except (IndexError, ValueError, StopIteration):
        return 0.0
    if 1 not in kinds.values() or 2 not in kinds.values():
        return 0.0
    leads, audio_ts, video_ts, cluster = [], None, None, 0

    def _block(x, y):
        nonlocal audio_ts, video_ts
        hdr = read(x, min(4, y - x))
        if len(hdr) < 4 or not (hdr[0] & 0x80):
            return
        kind = kinds.get(hdr[0] & 0x7F)
        ts = (cluster + int.from_bytes(hdr[1:3], 'big', signed=True)) * scale / 1e9
        if kind == 2:
            audio_ts = ts if audio_ts is None else max(audio_ts, ts)
        elif kind == 1:
            video_ts = ts if video_ts is None else max(video_ts, ts)
            if audio_ts is not None:
                leads.append(audio_ts - video_ts)

    try:
        for tag, a, b in _elements(read, base, len(head)):
            if tag != 0x1F43B675:
                continue
            for k, x, y in _elements(read, a, b):
                if k == 0xE7 and y - x <= 8:
                    cluster = int.from_bytes(read(x, y - x), 'big')
                elif k == 0xA3:
                    _block(x, y)
                elif k == 0xA0:
                    for g, u, v in _elements(read, x, y):
                        if g == 0xA1:
                            _block(u, v)
                if len(leads) >= max_video:
                    raise StopIteration
    except (IndexError, ValueError, StopIteration):
        pass
    if leads:
        return round(max(0.0, float(statistics.median(leads))), 3)
    return round(max(0.0, audio_ts or 0.0), 3) if video_ts is None and audio_ts else 0.0


def probe_cache_key(infohash, file_index, size):
    """Stable identity for a growing file across playback sessions."""
    if not isinstance(infohash, str) or not re.fullmatch(r'[a-f0-9]{40}(?:[a-f0-9]{24})?', infohash):
        return None
    if not isinstance(size, int) or size <= 0:
        return None
    return f'probe:t:{infohash}:{file_index}:{size}'


def film_minutes(info):
    """How long the film of an analysis is, 0 when that is not sure: not one sped up to 25 images a second."""
    try:
        video = next(s for s in info['streams'] if s.get('codec_type') == 'video')
        images, seconds = map(int, video['avg_frame_rate'].split('/'))
        rate = images / seconds
        return 0 if rate < 23 or 24.9 < rate < 25.1 or 49.8 < rate < 50.2 else round(float(info['format']['duration']) / 60)
    except (ArithmeticError, AttributeError, KeyError, StopIteration, TypeError, ValueError):
        return 0


def cue_cache_key(pieces_or_url, size=None):
    """Stable cache key for MKV cue tables, matching Media._probe_cache_key."""
    if pieces_or_url is None:
        return None
    if isinstance(pieces_or_url, (str, os.PathLike)):
        try:
            st = os.stat(pieces_or_url)
            return f'probe:f:{hashlib.sha256(str(pieces_or_url).encode()).hexdigest()[:24]}:{st.st_size}:{st.st_mtime_ns}'
        except OSError:
            if isinstance(size, int) and size > 0:
                return f'probe:f:{hashlib.sha256(str(pieces_or_url).encode()).hexdigest()[:24]}:{size}'
            return None
    src = getattr(pieces_or_url, 'source', None)
    fobj = getattr(src, 'file', None)
    fidx = fobj.get('index', 0) if isinstance(fobj, dict) else getattr(pieces_or_url, 'file_index', 0)
    sz = size if size is not None else getattr(pieces_or_url, 'size', 0)
    return probe_cache_key(getattr(pieces_or_url, 'h', ''), fidx, sz)


def cached_probe(cache_key):
    """Return (entry, parsed) for a cached probe that can be played from as is. An entry of another
    PROBE_VERSION, or one inspect() rejects, is a miss: the caller probes the file again."""
    if not cache_key:
        return None
    try:
        from . import tv_db
        entry = tv_db.cache_get('tmdb_cache', cache_key)
        if (not isinstance(entry, dict) or entry.get('probe_version') != PROBE_VERSION
                or not isinstance(entry.get('info'), dict)):
            return None
        return entry, inspect(entry['info'])
    except Exception:
        return None


def save_probe(cache_key, info, *, seekable=False, av_skew=None, ttl=PROBE_TTL):
    """Cache only an analysis of verified bytes."""
    if not cache_key or not isinstance(info, dict):
        return False
    entry = {'info': info, 'seekable': bool(seekable), 'probe_version': PROBE_VERSION}
    if av_skew is not None:
        entry['av_skew'] = av_skew
    try:
        from . import tv_db
        tv_db.cache_set('tmdb_cache', cache_key, entry, ttl)
        return True
    except Exception:
        return False


def cached_mkv_cues(cache_key):
    if not cache_key:
        return None
    try:
        from . import tv_db
        raw = tv_db.cache_get('tmdb_cache', f'cues:{cache_key}')
    except Exception:
        return None
    if not isinstance(raw, list) or not raw:
        return None
    return raw


def save_mkv_cues(cache_key, cues):
    if not cache_key or not cues:
        return
    try:
        from . import tv_db
        compact = [[round(float(t), 3), int(off)] for t, off in cues]
        tv_db.cache_set('tmdb_cache', f'cues:{cache_key}', compact, 7 * 86400)
    except Exception:
        pass


def cue_byte_from_cues(cues, stamp):
    if not cues or stamp is None or stamp < 0:
        return None
    idx = max(0, bisect_right([c[0] for c in cues], float(stamp)) - 1)
    return int(cues[idx][1])


def cue_snap_forward(cues, stamp, *, max_snap_s=12.0):
    """Snap Lane B to the next keyframe within max_snap_s to avoid audio-only cuts.
    Treat up to 150 ms of timestamp overshoot as the same keyframe."""
    if not cues or stamp is None or stamp < 0:
        return None
    times = [float(c[0]) for c in cues]
    want = float(stamp)
    idx = bisect_right(times, want)
    if idx and times[idx - 1] >= want - 0.15:
        idx -= 1
    if idx < len(cues) and times[idx] - want <= max_snap_s:
        return float(cues[idx][0]), int(cues[idx][1])
    return None


def cue_byte_offset(path, size, stamp, *, can_read=None, read_fn=None, cache_key=None):
    """Return exact MKV cluster byte offset at or before stamp from cache or verified
    SeekHead + Cues, or None if unavailable/unverified. Never waits for a missing piece."""
    if stamp is None or stamp < 0:
        return None
    if cache_key:
        cached = cached_mkv_cues(cache_key)
        if cached:
            return cue_byte_from_cues(cached, stamp)
    if not size or size <= 0:
        return None
    if path is not None and not str(path).lower().endswith('.mkv'):
        return None
    if read_fn is not None:
        def _read_custom(a, n):
            if a < 0 or n < 0 or a + n > size:
                raise ValueError('EBML bounds')
            if n == 0:
                return b''
            if can_read is not None and not can_read(a, n):
                raise ValueError('unverified span')
            data = read_fn(a, n)
            if len(data) != n:
                raise ValueError('short read')
            return data

        try:
            cues = mkv_cues(_read_custom, size)
        except (OSError, ValueError, TypeError):
            return None
    else:
        if not path:
            return None
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            return None
        try:
            st_size = os.fstat(fd).st_size

            def _read(a, n):
                if a < 0 or n < 0 or a + n > size or a + n > st_size:
                    raise ValueError('EBML bounds')
                if n == 0:
                    return b''
                if can_read is not None and not can_read(a, n):
                    raise ValueError('unverified span')
                data = os.pread(fd, n, a)
                if len(data) != n:
                    raise ValueError('short read')
                return data

            cues = mkv_cues(_read, size)
        except (OSError, ValueError, TypeError):
            return None
        finally:
            os.close(fd)
    if not cues:
        return None
    if cache_key:
        save_mkv_cues(cache_key, cues)
    return cue_byte_from_cues(cues, stamp)


def grid(cues, duration):
    result = []
    for t, _ in cues:
        if t < duration and (not result or t >= result[-1] + 6 - .00001):
            result.append(t)
    return result


def playlist(times, duration, first=0, independent=True):
    """times[first:] are the listed cuts. A file keeps its number when earlier cuts are left out."""
    times = times[first:]
    ends = times[1:] + [duration]
    lengths = [end-start for start, end in zip(times, ends)]
    lines = ['#EXTM3U', '#EXT-X-VERSION:3', '#EXT-X-PLAYLIST-TYPE:VOD']
    if independent:
        lines.append('#EXT-X-INDEPENDENT-SEGMENTS')
    lines += ['#EXT-X-TARGETDURATION:%d' % math.ceil(max(lengths)), '#EXT-X-MEDIA-SEQUENCE:0']
    for i, length in enumerate(lengths, first):
        lines.extend(['#EXTINF:%.6f,' % length, f's{i:05}.ts'])
    return '\n'.join(lines + ['#EXT-X-ENDLIST', ''])


def fixed_grid(start, duration):
    """Cuts every GRID seconds from start. A last sliver under a second joins the cut before it."""
    count = max(1, math.ceil((duration - start - 1) / GRID))
    return [start + i * GRID for i in range(count)]


def _ts_keyframe(path):
    """Fast path for our closed MPEG-TS cuts. FFmpeg marks a random access
    video PES at the first keyframe. Audio packets can carry the same flag."""
    packet = 188
    limit = packet * 1536
    try:
        with path.open('rb') as stream:
            data = stream.read(limit + 1)
    except OSError:
        return None
    if not data or (len(data) <= limit and len(data) % packet):
        return None
    audio = False
    for pos in range(0, min(limit, len(data)), packet):
        if data[pos] != 0x47 or data[pos+1] & 0x80:
            return None
        if not data[pos+1] & 0x40 or not data[pos+3] & 0x10:
            continue  # Not a payload start.
        adaptation = bool(data[pos+3] & 0x20)
        start = pos + 4 + (1 + data[pos+4] if adaptation else 0)
        if start + 4 > pos + packet or data[start:start+3] != b'\x00\x00\x01':
            continue
        stream_id = data[start+3]
        if 0xe0 <= stream_id <= 0xef:
            if adaptation and data[pos+4] and data[pos+5] & 0x40:
                return True
            return None  # Ambiguous video: let ffprobe inspect the packets.
        if stream_id == 0xbd or 0xc0 <= stream_id <= 0xdf:
            audio = True
    return False if audio and len(data) <= limit else None


def _parse_pes_pts(data, start, limit):
    """Decode a 33-bit MPEG-2 PES PTS (90 kHz ticks) from a payload-start packet, or None."""
    if start + 14 > limit:
        return None
    if (data[start + 6] & 0xC0) != 0x80:
        return None
    pts_dts = (data[start + 7] >> 6) & 0x03
    if not (pts_dts & 0x02) or data[start + 8] < 5:
        return None
    b0, b1, b2, b3, b4 = data[start + 9:start + 14]
    if not ((b0 & 1) and (b2 & 1) and (b4 & 1)):
        return None
    return (
        ((b0 & 0x0E) << 29)
        | (b1 << 22)
        | ((b2 & 0xFE) << 14)
        | (b3 << 7)
        | (b4 >> 1)
    )


def _ts_av_lead_gap(path):
    """Return seconds between first audio PTS and first video keyframe PTS in an MPEG-TS cut.

    Fast-scans up to 512 KiB of 188-byte TS packets, falling back to ffprobe only when valid
    MPEG-TS contains audio PTS but no random-access-flagged video keyframe PTS in that window.
    """
    packet = 188
    limit = packet * 2788  # ~512 KiB
    try:
        with open(path, 'rb') as stream:
            data = stream.read(limit)
    except OSError:
        return 0.0
    n = (len(data) // packet) * packet
    if n < packet or data[0] != 0x47:
        return 0.0
    audio_pts = None
    video_kf_pts = None
    for pos in range(0, n, packet):
        if data[pos] != 0x47 or data[pos + 1] & 0x80:
            return 0.0
        if not (data[pos + 1] & 0x40) or not (data[pos + 3] & 0x10):
            continue
        adaptation = bool(data[pos + 3] & 0x20)
        adapt_len = data[pos + 4] if adaptation else 0
        start = pos + 4 + (1 + adapt_len if adaptation else 0)
        end = pos + packet
        if start + 4 > end or data[start:start + 3] != b'\x00\x00\x01':
            continue
        stream_id = data[start + 3]
        if 0xE0 <= stream_id <= 0xEF:
            if adaptation and adapt_len > 0 and (data[pos + 5] & 0x40):
                pts = _parse_pes_pts(data, start, end)
                if pts is not None and video_kf_pts is None:
                    video_kf_pts = pts
        elif stream_id == 0xBD or 0xC0 <= stream_id <= 0xDF:
            if audio_pts is None:
                pts = _parse_pes_pts(data, start, end)
                if pts is not None:
                    audio_pts = pts
        if audio_pts is not None and video_kf_pts is not None:
            break
    if audio_pts is None:
        return 0.0
    if video_kf_pts is not None:
        diff = (video_kf_pts - audio_pts) & ((1 << 33) - 1)
        if diff >= (1 << 32):
            return 0.0
        return diff / 90000.0
    try:
        out = subprocess.run(
            [FFPROBE, '-v', 'error', '-f', 'mpegts', '-analyzeduration', '1',
             '-probesize', '65536', '-show_entries', 'packet=codec_type,pts_time,flags',
             '-of', 'compact=p=0', str(path)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=1.5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 0.0
    a_t = v_t = None
    for line in out.stdout.splitlines():
        fields = {}
        for item in line.split(b'|'):
            k, sep, v = item.partition(b'=')
            if sep:
                fields[k] = v
        kind = fields.get(b'codec_type')
        raw_pts = fields.get(b'pts_time')
        if not kind or not raw_pts:
            continue
        try:
            pts_val = float(raw_pts)
        except ValueError:
            continue
        if kind == b'audio' and a_t is None:
            a_t = pts_val
        elif kind == b'video' and (fields.get(b'flags') or b'').startswith(b'K') and v_t is None:
            v_t = pts_val
        if a_t is not None and v_t is not None:
            break
    if a_t is not None and v_t is not None and v_t > a_t:
        return v_t - a_t
    return 0.0


MAX_TRANSCODE_RATE = 10_000_000
CONCURRENT_TRANSCODE_RATE = 6_000_000


def transcode_rate(budget, max_rate=0, *, video=None):
    """Video bit rate (bit/s) of the VAAPI lane. budget is what the screen's link carries, in bytes/s."""
    cap = min(MAX_TRANSCODE_RATE, max(1_500_000, int(max_rate))) if max_rate else MAX_TRANSCODE_RATE
    if video and 0 < int(video.get('width') or 0) <= 1920 and 0 < int(video.get('height') or 0) <= 1080:
        tags = video.get('tags') or {}
        for value in (video.get('bit_rate'), tags.get('BPS'), tags.get('BPS-eng')):
            try:
                source_bps = int(value)
            except (TypeError, ValueError):
                continue
            if source_bps > 0:
                cap = min(cap, max(3_000_000, source_bps * 5 // 2))
                break
    if not budget:
        return cap
    return int(max(1_500_000, min(cap, budget * 8 - 900_000)))


@lru_cache(maxsize=512)
def language(code):
    """Normalize ISO 639 aliases while keeping unrecognized tags selectable."""
    code = code.lower().split('-')[0]
    if not code or code in ('und', 'mul'):
        return '', 'Unknown language'
    try:
        lang = Lang(code)
        return lang.pt1 or lang.pt3 or code, lang.name
    except InvalidLanguageValue:
        return code, code.upper()


def subtitle_files(path):
    """Files named after the film: "Film.srt", "Film.en.srt", "Film.en.forced.srt"."""
    found = []
    for file in sorted(path.parent.glob(glob.escape(path.stem) + ".*")):
        try:
            meta = file.lstat()
        except OSError:
            continue
        if (file.suffix.lower() not in SUBTITLE_FILES or not stat.S_ISREG(meta.st_mode)
                or not 0 < meta.st_size <= MAX_SUBTITLE_BYTES):
            continue
        track = dict(id=f"f{len(found)}", language="und", title="", forced=False, sdh=False)
        names = []
        for word in file.name[len(path.stem):-len(file.suffix)].split("."):
            name = word.lower()
            if name == "forced":
                track["forced"] = True
            # "hi" is Hindi on its own and "hearing impaired" after a language.
            elif name in ("sdh", "cc") or (name == "hi" and track["language"] != "und"):
                track["sdh"] = True
            elif track["language"] == "und" and re.fullmatch(r"[a-z]{2,3}(-[a-z0-9]{2,4})?", name):
                track["language"] = name
            elif name and name != "default":
                names.append(word)
        found.append((file, {**track, "title": " ".join(names)}))
    return found


def subtitle_text(path):
    """Many older files are not UTF-8, and FFmpeg refuses those."""
    with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise FileNotFoundError
        raw = handle.read(MAX_SUBTITLE_BYTES)
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", "replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


def picture_command(codec, index, begin, output, source):
    return [sys.executable, '-I', str(Path(__file__).with_name('tv_pictures.py')), codec, str(index), str(begin), str(output),
            *source]


def subtitle_command(settings, path, index, start, output, film=True, picture='', begin=0.0):
    """Reads a film at sixty times its speed, which leaves a slow disk time for the picture."""
    seek = ["-ss", f"{start:.3f}"] if start else []
    rate = ["-readrate", "60", "-readrate_initial_burst", "240"] if film else []
    source = [settings.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-threads", "1",
              "-protocol_whitelist", "file", *seek, *rate, "-i", f"file:{path}"]
    if picture:
        return picture_command(picture, index, begin, output, source)
    return [*source, "-map", f"0:s:{index}", "-c:s", "webvtt", "-output_ts_offset", f"{start:.3f}",
            "-flush_packets", "1", "-fs", str(MAX_SUBTITLE_BYTES), "-f", "webvtt", str(output)]


def track(s, i):
    tags, disposition = s.get('tags', {}), s.get('disposition', {})
    title = tags.get('title') or ''
    name = title.replace('_', ' ')
    lang = (tags.get('language') or '').lower().replace('_', '-')
    code = lang.split('-')[0]
    audio = s.get('codec_type') == 'audio'
    code, label = language(code)
    original = bool(disposition.get('original') or re.search(r'\boriginal\b', name, re.I))
    ad = bool(disposition.get('visual_impaired') or re.search(
        r'\b(?:ad|audio[ .-]?description|descriptive|described)\b', name, re.I))
    forced = bool(disposition.get('forced') or re.search(r'\bforced\b', name, re.I))
    sdh = bool(disposition.get('hearing_impaired') or re.search(
        r'\b(?:sdh|cc|hearing.impaired)\b', name, re.I))
    if audio:
        channels = {1: 'Mono', 2: 'Stereo', 6: '5.1', 8: '7.1'}.get(s.get('channels'))
        parts = [label, original and 'Original', channels, ad and 'Audio description']
    else:
        parts = [label, forced and 'Forced', sdh and 'SDH']
    if title and title.casefold() not in {p.casefold() for p in parts if p}:
        parts.append(title)
    return dict(i=i, language=code, label=' · '.join(p for p in parts if p), title=title,
                original=original, ad=ad, forced=forced, sdh=sdh, codec=s['codec_name'], picture=s['codec_name'] in PICTURES,
                default=bool(disposition.get('default')), channels=s.get('channels', 0))


def native_audio(screen):
    return LG.audio if screen is True else screen.audio if screen else {'aac'}


def audio_rank(a, screen, audio_pref=''):
    code = language(audio_pref)[0]
    return (bool(code and a['language'] == code), not a['ad'], a['original'], a['default'],
            a['codec'] in native_audio(screen), -a['i'])


def default_audio(audio, screen, audio_pref=''):
    return max(audio, key=lambda a: audio_rank(a, screen, audio_pref))['i'] if audio else -1


def default_sub(subs, audio, subtitle_pref=''):
    code = language(subtitle_pref)[0]
    if not code:
        return -1
    eligible = [s for s in subs if s['language'] == code]
    if not eligible:
        return -1
    return min(eligible, key=lambda s: (s['forced'], s['picture'], s['sdh'], not s['default'], s['i']))['i']


def track_signature(track):
    if track is None:
        return {'off': True}
    return {k: track.get(k) for k in ('i', 'language', 'title', 'ad', 'forced', 'sdh', 'codec', 'picture', 'channels')}


def remembered(tracks, saved, fallback):
    if not saved:
        return fallback
    if saved.get('off'):
        return -1
    # Language and accessibility roles survive reordered/missing streams. Prefer
    # the same edition, name, channels and codec before the old numeric index.
    candidates = [t for t in tracks if all(t.get(k) == saved.get(k)
                  for k in ('language', 'ad', 'forced', 'sdh'))]
    if not candidates:
        return fallback
    return max(candidates, key=lambda t: tuple(t.get(k) == saved.get(k)
               for k in ('picture', 'title', 'channels', 'codec', 'i')))['i']


def inspect(info):
    streams = info.get('streams') or []
    video = next((s for s in streams if s.get('codec_type') == 'video' and not s.get('disposition', {}).get('attached_pic')), None)
    if not video or not video.get('codec_name'):
        raise ValueError('No video stream')
    audio = [track(s, i) for i, s in enumerate(s for s in streams if s.get('codec_type') == 'audio')
             if s.get('codec_name')]
    native = next((a['i'] for a in audio if a['default']), 0)
    subs = [track(s, i) for i, s in enumerate(s for s in streams if s.get('codec_type') == 'subtitle')
            if s.get('codec_name') in TEXT | PICTURES]
    for a in audio:
        a['sub_sel'] = default_sub(subs, a)
        a['native_default'] = a['i'] == native
    duration = float((info.get('format') or {}).get('duration') or 0)
    if not 0 < duration <= 86400:
        raise ValueError('Unknown duration')
    return video, audio, subs, duration


def apple_hevc(video):
    if (video.get('codec_name') != 'hevc' or video.get('profile') not in ('Main', 'Main 10')
            or video.get('pix_fmt') not in (None, 'yuv420p', 'yuv420p10le')):
        return False
    # Apple HLS fMP4 requires hvc1 with out-of-band VPS/SPS/PPS in hvcC (> 23-byte header).
    extra = video.get('extradata_size')
    if extra is not None and int(extra) <= 23:
        return False
    # Only a single-layer DV 8.1 stream has a known HDR10-compatible base.
    dv = [d for d in video.get('side_data_list', []) if 'dv_profile' in d
          or re.search('DOVI|Dolby Vision', d.get('side_data_type', ''), re.I)]
    if not dv:
        return video.get('codec_tag_string') not in ('dvh1', 'dvhe')
    return all(d.get('dv_profile') == 8 and d.get('dv_bl_signal_compatibility_id') == 1
               and d.get('bl_present_flag', 1) == 1 and not d.get('el_present_flag', 0) for d in dv)


def choose_lane(video, audio, suffix, screen, requested=None, cues=True, growing=False, fits=True, *, hevc_fmp4=False):
    screen = LG if screen is True else screen
    codec = video['codec_name']
    if not fits:
        # The original outweighs the link to this screen: only a smaller encode can play.
        return 'C'
    if not screen and hevc_fmp4 is True and requested != 'C' and apple_hevc(video):
        return 'B'
    dolby = {d.get('dv_profile') for d in video.get('side_data_list', [])} & {5, 7}
    compatible = codec != 'h264' or video.get('pix_fmt') in ('yuv420p', 'yuvj420p')
    if screen:
        name = {('hevc', 'Main 10'): 'hevc10', ('vp9', 'Profile 2'): 'vp9_10'}.get((codec, video.get('profile')), codec)
        compatible = (compatible and (codec != 'hevc' or video.get('profile') in ('Main', 'Main 10'))
                      and int(video.get('width') or 0) <= screen.video.get(name, -1))
    else:
        compatible = compatible and codec == 'h264'
    direct = suffix in (('.mp4', '.m4v', '.mkv') if screen else ('.mp4', '.m4v'))
    if not growing and compatible and direct and requested in (None, 'A') and dolby <= (screen or LG).dolby and (
            not audio or audio['codec'] in native_audio(screen)):
        return 'A'
    if requested != 'C' and compatible and 5 not in dolby and (growing or cues) and codec in ('hevc', 'h264'):
        return 'B'
    return 'C'


def _needs_tail(pieces, suffix, *, verified=True):
    """Inspect only the first 64 KiB once piece 0 arrives. Detect tail-Tracks MKVs
    (e.g. Lavf) and non-faststart MP4s upfront without burning a failed probe pass."""
    if not pieces or suffix not in ('.mkv', '.mp4', '.m4v') or not hasattr(pieces, 'read'):
        return False
    try:
        length = min(pieces.size, 65536)
        # In a pack the first piece can be shared, leaving only a few KiB
        # for this episode. Never block the sniff on the following piece.
        if isinstance(getattr(pieces, 'first', None), int):
            length = min(length, pieces.span(pieces.first)[1])
        head = pieces.read(0, length, **({} if verified else {'verified': False}))
    except InterruptedError:
        raise
    except Exception:
        return False
    return _head_needs_tail(head, suffix)


def _head_needs_tail(head, suffix):
    """True when the first bytes of a file show its stream metadata sits at the end."""
    if suffix not in ('.mkv', '.mp4', '.m4v') or not isinstance(head, (bytes, bytearray)) or len(head) < 8:
        return False
    if suffix in ('.mp4', '.m4v'):
        pos = 0
        while pos + 8 <= len(head):
            size = int.from_bytes(head[pos:pos+4], 'big')
            box = head[pos+4:pos+8]
            header = 16 if size == 1 else 8
            if pos + header > len(head):
                return False
            if size == 1:
                size = int.from_bytes(head[pos+8:pos+16], 'big')
            if size < header or box == b'moov':
                return False
            if box == b'mdat' and size > header:
                return True
            pos += size
        return False
    def read(a, n):
        return head[a:a+n]

    tail_tracks = False
    try:
        base = next(a for tag, a, _ in _elements(read, 0, len(head)) if tag == 0x18538067)
        for tag, a, b in _elements(read, base, len(head)):
            if tag == 0x1654AE6B:
                return False
            if tag == 0x114D9B74:
                for entry, x, y in _elements(read, a, b):
                    if entry == 0x4DBB:
                        fields = {}
                        for k, u, v in _elements(read, x, y):
                            if k in (0x53AB, 0x53AC) and v - u <= 8:
                                fields[k] = int.from_bytes(head[u:v], 'big')
                        if fields.get(0x53AB) == 0x1654AE6B and 0x53AC in fields:
                            tail_tracks = base + fields[0x53AC] >= 1024**2
            elif tag == 0x1F43B675:
                tail_tracks = True
    except (IndexError, ValueError, KeyError, StopIteration):
        pass  # A truncated following element does not invalidate an earlier Seek entry.
    return tail_tracks


def _input(url, seekable=False):
    if url.startswith('http://'):
        seek = [] if seekable else ['-seekable', '0']
        return ['-rw_timeout', '900000000', '-protocol_whitelist', 'http,tcp', *seek, *QUICK]
    if url.startswith('pipe:'):
        # A stream that cannot seek, like /raw with -seekable 0: the demuxer takes the same path.
        return ['-protocol_whitelist', 'pipe', *QUICK]
    if str(url).lower().endswith('.mkv'):
        return ['-protocol_whitelist', 'file', *QUICK]
    return ['-protocol_whitelist', 'file']


def probe_command(url, seekable=False):
    """The one ffprobe call whose JSON is cached under PROBE_VERSION."""
    return [FFPROBE, '-v', 'error', *_input(url, seekable=seekable), '-show_chapters', '-show_entries',
            PROBE_ENTRIES, '-of', 'json', url]


@lru_cache(maxsize=4)
def hdr_method(ffmpeg):
    """How this FFmpeg turns HDR into ordinary colours: zscale with tone mapping, its own scaler from
    version 8, or not at all."""
    def options(name):
        return subprocess.run([ffmpeg, "-hide_banner", "-h", f"filter={name}"], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=10).stdout
    if "npl" in options("zscale") and "desat" in options("tonemap"):
        return "zscale"
    return "scale" if "out_transfer" in options("scale") else ""


def resize(settings, video, w, h):
    """Without the conversion an HDR film comes out grey: its brightness curve and wider colours are read as ordinary ones."""
    curve = video.get("color_transfer")
    method = hdr_method(settings.ffmpeg) if curve in ("smpte2084", "arib-std-b67") else ""
    if method == "zscale":
        return (f"zscale=w={w}:h={h}:tin={curve}:pin=bt2020:min=bt2020nc:rin=tv:t=linear:npl=100,format=gbrpf32le,"
                "zscale=p=bt709,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv")
    if method == "scale":
        # Resized first: converting every pixel of a 4K picture is four times the work.
        return (f"scale={w}:{h},scale=in_transfer={curve}:in_primaries=bt2020:in_color_matrix=bt2020nc:"
                "out_transfer=bt709:out_primaries=bt709:out_color_matrix=bt709:out_range=tv:intent=relative_colorimetric")
    return "" if settings.vaapi else f"scale={w}:{h}"



def command(url, folder, lane, times, start, audio, screen, video, progressive=False, budget=0, seekable=False,
            max_rate=0, random_seek=False, preroll=0.0, container='ts', eac3=False, cue_aligned=False):
    fmp4 = container == 'fmp4'
    stamp = times[start]
    use_input_seek = bool(stamp and (not progressive or random_seek))
    pre = min(float(stamp), max(0.0, float(preroll or 0.0))) if use_input_seek else 0.0
    local_pre = bool(pre and not progressive)
    args = [FFMPEG, '-hide_banner', '-nostdin', '-loglevel', 'error', '-threads', '2',
            *_input(url, seekable=seekable or use_input_seek)]
    hw = video['codec_name'] in ('h264', 'hevc', 'av1', 'vp9', 'mpeg2video') and not (
        video['codec_name'] == 'h264' and video.get('pix_fmt') not in ('yuv420p', 'yuvj420p'))
    if lane == 'C' and GPU:
        if hw:
            args += ['-hwaccel', 'vaapi', '-hwaccel_device', GPU, '-hwaccel_output_format', 'vaapi']
        else:
            args += ['-vaapi_device', GPU]
    # With B-frames FFmpeg seeks three frames early even with -noaccurate_seek.
    # Land inside the requested GOP, otherwise a restart replays the previous GOP.
    if use_input_seek:
        nudge = .25 if not pre and (cue_aligned or (lane == 'B' and not progressive and not fmp4)) else 0.0
        in_seek = max(0.0, stamp - pre + nudge)
        if in_seek > 0.001 or not pre:
            args += ['-ss', f'{in_seek:.6f}']
        if lane == 'B':
            args += ['-noaccurate_seek']
        if nudge and progressive and not fmp4:
            args += ['-itsoffset', f'{nudge:.6f}']
        if pre and progressive and not fmp4:
            # Shift input timestamps instead of an output -ss: copied tracks are cut on PTS
            # (-copypriorss 0), preserving a keyframe sitting right on the target timestamp.
            args += ['-itsoffset', f'{-pre:.6f}']
    burst = 16 + pre + (stamp if (progressive and not use_input_seek) else 0)
    args += ['-readrate', '8', '-readrate_initial_burst', f'{burst:g}', '-i', url]
    if not fmp4 and ((progressive and use_input_seek) or local_pre):
        # Discard pre-stamp frames from the prior keyframe so the HLS playlist clock
        # stays aligned with the video (same timing contract as output-seek) on both Lane B and Lane C.
        args += ['-copypriorss', '0']
    out_ts = []
    if progressive and stamp and not use_input_seek:
        # Output seek discards the verified prefix without a demuxer seek to the
        # MKV tail. A copied track starts at the first following keyframe.
        cut = max(0, stamp - 12) if fmp4 else stamp
        args += ['-ss', str(cut)]
        if fmp4:
            # Output seeks subtract the cut time. Restore the source clock so
            # the first fragment can be measured like a seekable input.
            out_ts = ['-output_ts_offset', f'{cut:.6f}']
    if local_pre or (fmp4 and pre):
        # Local VOD uses -copyts (incompatible with -itsoffset): trim output at the absolute
        # cut point with a 0.2s DTS guard on copied video, then restore the absolute PTS clock.
        cut = max(0.0, stamp - (.2 if lane == 'B' else 0.0))
        args += ['-ss', f'{cut:.6f}']
        out_ts = ['-output_ts_offset', f'{cut:.6f}']
    # Match inspect(): uppercase V excludes embedded cover art.
    args += ['-map', '0:V:0']
    if audio:
        args += ['-map', '0:a:%d' % audio['i']]
        if ((audio['codec'] in native_audio(screen) & TS_AUDIO and not (stamp and lane == 'C'))
                or (fmp4 and eac3 and audio['codec'] == 'eac3')):
            args += ['-c:a', 'copy']
        elif 'eac3' in native_audio(screen) and int(audio.get('channels') or 2) > 2:
            if progressive and use_input_seek:
                args += ['-af', 'aresample=async=1:first_pts=0']
            args += ['-c:a', 'eac3', '-ac', '6', '-b:a', '384k']
        else:
            if progressive and use_input_seek and not fmp4:
                args += ['-af', 'aresample=async=1:first_pts=0']
            args += ['-c:a', 'aac', '-ac', '2', '-b:a', '192k']
    args += ['-sn', '-dn', '-map_metadata', '-1', '-map_chapters', '-1']
    if lane == 'B':
        args += ['-c:v', 'copy', '-strict', '-2']
    else:
        width = int(video.get('width') or 0) or 1920
        height = int(video.get('height') or 0) or 1080
        ratio = min(1, 1920 / width, 1080 / height)
        w, h = max(2, int(width * ratio / 2)*2), max(2, int(height * ratio / 2)*2)
        if GPU:
            filters = [] if hw else ['format=nv12', 'hwupload']
            if hw and video.get('color_transfer') in ('smpte2084', 'arib-std-b67'):
                filters.append('tonemap_vaapi=format=nv12:t=bt709:m=bt709:p=bt709')
            filters.append(f'scale_vaapi=w={w}:h={h}:format=nv12')
            args += ['-vf', ','.join(filters), '-c:v', 'h264_vaapi']
        else:
            args += ['-vf', resize(core.settings, video, w, h), '-c:v', 'libx264', '-preset', 'veryfast',
                     '-threads', '2', '-pix_fmt', 'yuv420p']
        rate = transcode_rate(budget, max_rate=max_rate, video=video)
        args += ['-profile:v', 'high', '-b:v', str(rate),
                 '-maxrate', str(rate * 115 // 100), '-bufsize', str(rate * 2), '-g', '600', '-bf', '0',
                 # Unlike the TS packet PTS, force_key_frames t restarts at zero on -ss.
                 '-force_key_frames', f'expr:gte(t,n_forced*{GRID})' if progressive else f'expr:gte(t,n_forced*{LOCAL_C_GRID})']
    if pre:
        # Skewed MKVs can deliver audio 10s+ ahead of video; raise muxer interleave cap from 10s default.
        args += ['-max_interleave_delta', '30000000']
    if fmp4:
        # Keep source PTS so a copy seek that reads the preceding GOP can be
        # positioned precisely. The muxer's atomic EVENT playlist owns EXTINF.
        return args + ['-tag:v', 'hvc1', '-copyts', '-start_at_zero', *out_ts,
                       '-max_muxing_queue_size', '2048', '-f', 'hls', '-hls_time', str(GRID),
                       '-hls_segment_type', 'fmp4', '-hls_fmp4_init_filename', 'init.mp4',
                       '-hls_flags', 'independent_segments+temp_file', '-hls_playlist_type', 'event',
                       '-hls_segment_filename', str(folder / 's%05d.m4s'), str(folder / 'index.m3u8')]
    if progressive:
        # Cut on the grid of the VOD playlist. A copied track has its keyframes where the
        # encoder put them, so its cuts may fall inside a GOP: fine for continuous playback.
        cut = ['-break_non_keyframes', '1'] if lane == 'B' else []
        if lane == 'B' and stamp and audio:
            # Before the first copied IDR there are only audio packets. Using the
            # video clock packs that whole delay into cut zero. Split on the
            # audio clock so buffered() can omit those leading audio-only cuts.
            cut += ['-reference_stream', 'a:0']
        timing = ['-segment_time', str(GRID)]
        if lane == 'B' and cue_aligned and (len(times) == 1 or times[1] - stamp > GRID + .001):
            # Keep the preceding IDR and the requested frame in cut zero.
            # Later cuts stay on the ordinary two-second grid.
            timing = ['-segment_times', ','.join(f'{t-stamp:.3f}' for t in times[1:]) or '86400']
        return args + ['-max_muxing_queue_size', '2048', '-muxdelay', '0', '-muxpreload', '0',
                       '-f', 'segment', '-segment_format', 'mpegts', *timing,
                       '-segment_time_delta', '0.05', *cut,
                       str(folder / 's%05d.ts')]
    # segment_times is relative to the first reference packet even with -copyts.
    cuts = ','.join(f'{t-stamp:.6f}' for t in times[start+1:]) or '86400'
    return args + ['-copyts', '-avoid_negative_ts', 'disabled', *out_ts, '-max_muxing_queue_size', '2048',
                   '-f', 'segment', '-segment_format', 'mpegts', '-segment_format_options', 'avoid_negative_ts=disabled',
                   '-segment_start_number', str(start),
                   '-segment_times', cuts, '-segment_time_delta', '0.002', str(folder / 's%05d.ts')]


class Media:
    """Slow I/O (probe, waiting for the next segment) never owns the lifecycle lock."""
    def __init__(self, directory, sid, screen, *, max_transcode_rate=0, audio_pref=''):
        self.directory, self.sid, self.screen = directory, sid, screen
        self.lock = threading.RLock()
        self.closed = threading.Event()
        self.video_proc = self.sub_proc = self.probe_proc = None
        self.variant = 0
        self.duration = 0
        self.begin = 0.0     # what the clock of the file shows at the start of the film: zero, except in a .ts
        self.audio, self.subs = [], []
        self.audio_count = 0
        self.times = []
        self.cues = []
        self.cues_read = False
        self._manifest = None
        self.hevc_fmp4 = self.eac3 = self.fmp4 = False
        self.fmp4_ended = False
        self._fmp4_end = 0.0
        self._fmp4_stamp = None
        self.copy_offset = 0.0
        self.play = None
        self.folder = None
        self.paused = False
        self.last_segment = 0
        self.run_start = self.requested = 0
        self.playback_seg = -1
        self.sub_id = -1
        self.sub_start = 0
        self.sub_offset = 0
        self.sub_after = -1
        self.sub_began = 0.0
        self.sub_complete = False
        self.generation = 0
        self.progressive = False
        self.seekable = False
        self.random_seek = False
        self.preferences = {}
        self.audio_pref = audio_pref
        self.subtitle_pref = ''
        self.sidecars = {}
        self.segments = {}
        self.size = 0        # bytes of the source file, for its average bit rate
        self.budget = 0      # bytes/s the screen's link carries, 0 when unknown
        self.max_transcode_rate = max_transcode_rate
        self.skip = 0        # first listed cut of a growing variant
        self.settled = True  # False until the first cut holding video is known
        self.scanned = 0
        self.av_skew = 0.0
        # The analysis read blocks before their hash. It serves the picture, and nothing of it is stored.
        self.provisional = False
        self.guessed = False    # The current muxer was started from such an analysis.
        self.refused = 0        # How often the same analysis failed on verified bytes.
        self.cache_key = None
        self.probe_cached = False
        self._pieces_changed = None
        self._pieces_ref = None
        self._reapers = []
        self._reap_lock = threading.Lock()

    def _local_cut_s(self):
        return LOCAL_C_GRID if (not self.progressive and self.play and self.play.get('mode') == 'C') else 6

    def set_caps(self, caps):
        self.screen = screen_of(caps) or self.screen
        self.hevc_fmp4 = not self.screen and caps.get('webos') is not True and caps.get('hevc_fmp4') is True
        self.eac3 = self.hevc_fmp4 and caps.get('eac3') is True

    def preroll(self, stamp):
        """Return pre-roll seek margin (s) for audio-ahead skewed MKVs, else 0.0."""
        if not stamp or stamp < 1 or (self.av_skew or 0.0) < SKEW_MIN:
            return 0.0
        return min(float(stamp), SKEW_PREROLL_MAX, max(SKEW_PREROLL, float(self.av_skew) + 2.0))

    def _detect_av_skew(self, url, suffix, pieces):
        """The interleave skew in seconds, or None when the bytes that tell it could not be read."""
        if suffix != '.mkv':
            return 0.0
        try:
            head = None
            if pieces is not None:
                length = min(int(getattr(pieces, 'size', 0) or 0), MAX_SKEW_SCAN_BYTES)
                if length > 0 and hasattr(pieces, 'read_verified'):
                    # Limit scan to already-verified prefix so skew detection never blocks.
                    prefix = int(getattr(pieces, 'prefix', 0) or 0)
                    if prefix > 0:
                        length = min(length, prefix)
                    head = pieces.read_verified(0, length)
                elif length > 0 and hasattr(pieces, 'read') and isinstance(getattr(pieces, 'first', None), int):
                    head = pieces.read(0, min(length, pieces.span(pieces.first)[1]))
            elif url and not str(url).startswith('http://') and os.path.isfile(url):
                with open(url, 'rb') as f:
                    head = f.read(MAX_SKEW_SCAN_BYTES)
            return mkv_head_skew(head) if head else 0.0
        except Exception:
            return None

    def _wake_pieces(self):
        cond = self._pieces_changed
        if cond is not None:
            try:
                with cond:
                    cond.notify_all()
            except Exception:
                pass

    def _effective_max_transcode_rate(self):
        return int(getattr(self, 'max_transcode_rate', 0) or 0)

    def spawn(self, args, **kwargs):
        if self.closed.is_set():
            raise InterruptedError()
        kwargs.setdefault('stdout', subprocess.DEVNULL)
        return subprocess.Popen(args, start_new_session=True, stdin=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, **kwargs)

    def _probe_once(self, url, suffix, pieces, seekable):
        with self.lock:
            proc = self.probe_proc = self.spawn(probe_command(url, seekable=seekable), stdout=subprocess.PIPE)
        try:
            output = read_probe(proc, timeout=120 if pieces else 18)
        finally:
            with self.lock:
                terminate(proc)
                self.probe_proc = None
        info = json.loads(output)
        return info, inspect(info)

    def _probe_cache_key(self, url, pieces):
        return cue_cache_key(pieces if pieces is not None else url)

    def _cut_short(self, pieces):
        """The end of a session or of its download ends the reads too, and ffprobe answers from half a header."""
        error = getattr(pieces, 'error', '')
        return self.closed.is_set() or pieces is not None and (
            pieces.done.is_set() is True or isinstance(error, str) and bool(error))

    def _analyse(self, url, suffix, pieces, *, verified=True):
        tail = _needs_tail(pieces, suffix, verified=verified)
        if not tail:
            try:
                return self._probe_once(url, suffix, pieces, seekable=False)
            except (ValueError, TimeoutError):
                # Tail-Tracks MKVs (e.g. Lavf) and non-faststart MP4s store stream metadata
                # at EOF. Ask the engine for the tail once and retry seekably over /raw.
                if not pieces or getattr(pieces, 'error', '') or self.closed.is_set():
                    raise
        try:
            if hasattr(pieces, 'need_tail'):
                pieces.need_tail()
            result = self._probe_once(url, suffix, pieces, seekable=True)
        finally:
            if hasattr(pieces, 'release_tail'):
                pieces.release_tail()
        self.seekable = True
        return result

    def _analyse_blocks(self, url, suffix, pieces):
        """The same before the hash of the first piece, for the picture only: _confirm() makes the one that
        counts. None when only verified bytes can tell."""
        try:
            result = self._analyse(url + '&probe=1', suffix, pieces, verified=False)
            if not pieces.early:
                return result       # All of it was verified already.
            self.provisional = True
            try:
                # What ffprobe got is there: this waits for nothing.
                self.av_skew = 0.0 if suffix != '.mkv' else mkv_head_skew(
                    pieces.read(0, min(MAX_SKEW_SCAN_BYTES, pieces.handed[1]), track_cursor=False, verified=False))
            except (OSError, ValueError):
                pass
            return result
        except ValueError:
            if not pieces.early or pieces.error or self.closed.is_set():
                raise
            self.seekable = False
            return None
        finally:
            pieces.handed = 0, 0    # ffprobe had those bytes, the muxer has not.

    def _confirm(self, url, suffix, pieces, cache_key):
        """Analyse again on verified bytes, beside the picture, and store that. Until then nothing of the first
        analysis may be stored. A muxer already running keeps what it was started with."""
        seekable = self.seekable
        while not self._cut_short(pieces):
            with pieces.changed:
                if not pieces.changed.wait_for(lambda: pieces.first in pieces.ready, CONFIRM_SECONDS):
                    continue        # The engine keeps the first piece wanted.
            # A jump cuts such a reader short, and ffprobe may then make do with half a header.
            mark = pieces.jumps(), self.variant
            info, wait, refused = None, CONFIRM_SECONDS, False
            try:
                info, parsed = self._probe_once(url + '&sub=1', suffix, pieces, seekable=seekable)
                skew = self._detect_av_skew(url, suffix, pieces)
            except ValueError:
                refused = True
            except Exception as exc:    # No answer, which says nothing about the file.
                log.debug('Analysis not confirmed yet for %s: %s', cache_key, type(exc).__name__)
            with self.lock:
                if self._cut_short(pieces) or mark != (pieces.jumps(), self.variant):
                    continue
                if info:
                    self._adopt(info, parsed)
                    self.seekable |= seekable
                    self.av_skew = self.av_skew if skew is None else skew
                    self.provisional = False
            if info:
                self.playback_hints()
                save_probe(cache_key, info, seekable=seekable, av_skew=skew)
                return
            if refused:
                self.refused += 1
                seekable = not seekable     # The first analysis may have been wrong about that as well.
                wait = min(30, CONFIRM_SECONDS * 2 ** self.refused)
            self.closed.wait(wait)

    def playback_hints(self, cues=None):
        setter = getattr(self._pieces_ref, 'set_playback_hints', None)
        if setter and self.duration and not self.provisional:
            try:
                setter(duration=self.duration, seek_cues=cues or cached_mkv_cues(self.cache_key) or [])
            except (OSError, ValueError, RuntimeError):
                log.debug('Playback hints unavailable')

    def _adopt(self, info, parsed):
        """Take over an analysis. Returns the soundtrack to start with."""
        video, audio, subs, duration = parsed
        pref = self.audio_pref
        if not self.progressive:
            index = sum(s.get('codec_type') == 'subtitle' for s in info.get('streams', []))
            for file, data in subtitle_files(Path(self.url)):
                self.sidecars[index] = file
                subs.append(track(dict(codec_name=file.suffix[1:].lower(), codec_type='subtitle',
                                       tags=data, disposition={'forced': data['forced'], 'hearing_impaired': data['sdh']}), index))
                index += 1
        audio.sort(key=lambda a: audio_rank(a, self.screen, pref), reverse=True)
        for track_info in audio:
            track_info['sub_sel'] = default_sub(subs, track_info, self.subtitle_pref)
        choice = remembered(audio, self.preferences.get('audio'), default_audio(audio, self.screen, pref))
        if choice == -1 and audio:
            choice = default_audio(audio, self.screen, pref)
        for track_info in audio:
            if track_info['i'] == choice:
                track_info['sub_sel'] = remembered(subs, self.preferences.get('subtitle'), track_info['sub_sel'])
        with self.lock:
            self.video, self.audio, self.subs, self.duration = video, audio, subs, duration
            # Every one in the file: a player that numbers them itself also counts those the page does not list.
            self.audio_count = sum(s.get('codec_type') == 'audio' for s in info.get('streams') or [])
            self.segments = tv_segments.chapters(info.get('chapters'), duration)
            self.begin = float((info.get('format') or {}).get('start_time') or 0)
        return choice

    def probe(self, url, suffix, pieces, pos, requested=None):
        self.url, self.suffix = url, suffix
        self.progressive = pieces is not None
        self._pieces_ref = pieces
        self._pieces_changed = getattr(pieces, 'changed', None) if pieces is not None else None
        self.seekable = self.provisional = False
        self.random_seek = pieces is not None and getattr(pieces, 'random_seek', False) is True
        self.size = pieces.size if pieces else os.path.getsize(url)
        cache_key = self._probe_cache_key(url, pieces)
        self.cache_key = cache_key
        # A hit starts the muxer without ffprobe. A miss, a corrupt entry or another
        # PROBE_VERSION is probed here as before.
        hit = cached_probe(cache_key) if cache_key and '_probe_once' not in self.__dict__ else None
        self.probe_cached = hit is not None
        renew = False
        if hit:
            entry, parsed = hit
            info = entry['info']
            self.seekable = bool(entry.get('seekable'))
            skew = entry.get('av_skew')
            if isinstance(skew, (int, float)) and not isinstance(skew, bool):
                self.av_skew = max(0.0, float(skew))
            else:
                skew = self._detect_av_skew(url, suffix, pieces)
                self.av_skew = skew or 0.0
                renew = True
            if pieces is not None and self.seekable and hasattr(pieces, 'need_tail'):
                pieces.need_tail()
        else:
            # Resuming needs the index, found from the first piece once it is verified: nothing to gain there.
            blocks = pos < 1 and '?' in str(url) and getattr(pieces, 'blocks_allowed', bool)() is True
            result = self._analyse_blocks(url, suffix, pieces) if blocks else None
            info, parsed = result or self._analyse(url, suffix, pieces)
            if not self.provisional:
                skew = self._detect_av_skew(url, suffix, pieces)
                self.av_skew = skew or 0.0
                if self._cut_short(pieces):
                    raise InterruptedError()
                save_probe(cache_key, info, seekable=self.seekable, av_skew=skew)
        play = self.select(pos, self._adopt(info, parsed), requested)
        self.playback_hints()
        if self.provisional:
            threading.Thread(target=self._confirm, args=(url, suffix, pieces, cache_key), name='probe-confirm',
                             daemon=True).start()
        if renew:
            save_probe(cache_key, info, seekable=self.seekable, av_skew=skew)
        return play

    def soundtrack(self, index):
        """The track asked for, or the best one when only an analysis on blocks knew it."""
        if any(a['i'] == index for a in self.audio):
            return index
        return self.audio[0]['i'] if self.audio else -1

    def select(self, pos, choice, requested):
        with self.lock:
            if self.closed.is_set() or not self.duration:
                raise InterruptedError()
            audio = next((a for a in self.audio if a['i'] == choice), None)
            if type(choice) is not int or (audio is None and (self.audio or choice != -1)):
                raise ValueError('Unknown track')
            fits = not self.budget or self.size / self.duration <= self.budget
            # Transcoding needs no MKV tail read. If the player later asks for a remux, load the cues once at
            # that point. The TV needs them to resume a direct film too: see key_before.
            need_cues = (not self.progressive and self.suffix == '.mkv' and not self.cues_read and fits
                         and choose_lane(self.video, audio, self.suffix, self.screen, requested,
                                         hevc_fmp4=self.hevc_fmp4) in ('AB' if self.screen and pos >= 1 else 'B'))
            variant = self.variant
        if need_cues:
            cues = self._read_cues()
        max_rate = self._effective_max_transcode_rate()
        with self.lock:
            self.check(variant)
            if need_cues:
                self.cues, self.cues_read = cues, True
            times = grid(self.cues, self.duration)
            lane = choose_lane(self.video, audio, self.suffix, self.screen, requested,
                               len(times) > 1 and times[0] < 2 and self.duration - times[-1] < 30,
                               self.progressive, fits, hevc_fmp4=self.hevc_fmp4)
            if lane == 'A' and audio and not audio['native_default'] and not self.screen:
                lane = 'B' if times else 'C'
            # Bump variant BEFORE teardown so any blocked /raw/ HTTP reader sees the version
            # mismatch and disconnects immediately instead of holding FFmpeg until SIGKILL.
            self.variant += 1
            self.guessed = self.provisional
            self._wake_pieces()
            self._clear_video(async_reap=True)
            self._clear_sub()
            self._manifest = None
            self.fmp4 = lane == 'B' and self.hevc_fmp4 and self.video['codec_name'] == 'hevc'
            self.fmp4_ended = False
            self._fmp4_stamp = None
            self._fmp4_end = 0.0
            self.selected = audio
            pos = max(0, min(pos, self.duration))
            self.skip, self.settled, self.scanned = 0, True, 0
            self.playback_seg = -1
            if lane == 'A' and self.screen:
                pos = self.key_before(pos)
            cue_aligned = False
            self.copy_offset = 0.0
            if self.fmp4:
                cues = self.cues or cached_mkv_cues(self.cache_key) or []
                idx = bisect_right(cues, pos, key=lambda c: c[0]) - 1
                # Start the muxer on the preceding random access point. The
                # player seeks inside this fragment for resume/recovery/skip.
                stamp = cues[idx][0] if idx >= 0 else pos
                cue_aligned = idx >= 0 and (idx + 1 == len(cues) or cues[idx + 1][0] - stamp > .25)
                self.times = [stamp]
                self.settled = False
            elif self.progressive:
                stamp = 0 if pos < 1 else min(max(0, pos - PREROLL), max(0, self.duration - GRID)) if lane == 'B' else min(pos, max(0, self.duration - GRID))
                self.times = fixed_grid(stamp, self.duration)
                if self.random_seek and stamp and self.suffix == '.mkv':
                    cues = cached_mkv_cues(self.cache_key) or []
                    idx = bisect_right(cues, stamp, key=lambda c: c[0]) - 1
                    if idx >= 0:
                        cue = cues[idx][0]
                        # A TS copy seek mid-GOP otherwise drops every video
                        # packet up to the next keyframe. Keep the exact target
                        # as a player offset into the first, longer cut.
                        can_nudge = idx + 1 == len(cues) or cues[idx + 1][0] - cue > .25
                        if (lane == 'B' and can_nudge and not self.preroll(stamp)
                                and len(self.times) <= MAX_EXPLICIT_TS_CUTS and .001 < stamp - cue <= 30):
                            self.copy_offset = stamp - cue
                            self.times[0] = stamp = cue
                        cue_aligned = can_nudge and abs(cue - stamp) < .001
                self.settled = lane != 'B' or stamp == 0
                if self.settled and not self.copy_offset:
                    pos = stamp
            else:
                self.times = times if lane == 'B' else [0]
                if lane == 'C':
                    self.times = fixed_grid(0, self.duration)
            self.folder = self.directory / f'v{self.variant}'
            self.folder.mkdir()
            root = f'/api/tv/stream/m/{self.sid}/v{self.variant}/'
            sub = audio['sub_sel'] if audio else default_sub(self.subs, None, self.subtitle_pref)
            self.play = dict(mode=lane, variant=self.variant, url=root + ('file' + self.suffix if lane == 'A' else 'index.m3u8'),
                             container='fmp4' if self.fmp4 else ('file' if lane == 'A' else 'ts'),
                             t0=self.times[0], duration=self.duration, start=pos, progressive=self.progressive,
                             random_seek=bool(self.progressive and self.random_seek),
                             audio=self.audio, audio_count=self.audio_count, audio_sel=choice,
                             native_audio=lane == 'A' and bool(self.screen),
                             subs=self.subs, sub_sel=sub, sub_url=root + 'sub/', segments=self.segments)
            if self.copy_offset:
                self.play['precise_start'] = True
            if self.progressive or self.fmp4:
                self.requested = -1
                self.run_start = 0
                self.last_segment = time.monotonic()
                try:
                    self.video_proc = self.spawn(command(self._variant_url(), self.folder, lane, self.times, 0,
                                                         audio, self.screen, self.video, progressive=self.progressive,
                                                         budget=self.budget, seekable=self.seekable,
                                                         max_rate=max_rate, random_seek=self.random_seek,
                                                         container=self.play['container'], eac3=self.eac3,
                                                         cue_aligned=cue_aligned,
                                                         preroll=self.preroll(stamp)))
                except Exception:
                    self.play = None
                    self._clear_video()
                    raise
            return self.play

    def _read_cues(self):
        with open(self.url, 'rb') as f:
            return mkv_cues(lambda a, n: os.pread(f.fileno(), n, a), os.fstat(f.fileno()).st_size)

    def keys(self, variant):
        """Times of the indexed pictures of a local film: where a jump shows its first image soonest."""
        with self.lock:
            self.check(variant)
            known = self.cues_read or self.progressive or self.suffix != '.mkv'
        cues = None if known else self._read_cues()
        with self.lock:
            self.check(variant)
            if cues is not None:
                self.cues, self.cues_read = cues, True
            return [round(t, 3) for t, _ in self.cues or ()]

    def key_before(self, pos):
        """The indexed picture a direct film can start on, at most a few seconds before pos. Elsewhere the TV
        first decodes its way from that same picture: one to three seconds more before anything moves."""
        cues = self.cues or ()
        i = bisect_right(cues, pos, key=lambda c: c[0]) - 1
        return cues[i][0] if i >= 0 and pos - cues[i][0] <= KEY_REACH else pos

    def _variant_url(self):
        if self.url.startswith('http://127.0.0.1:') and '/raw/' in self.url:
            return self.url + ('&' if '?' in self.url else '?') + f'v={self.variant}'
        return self.url

    def prespawn(self, pos=0):
        """Pre-spawn local Lane B/C FFmpeg right after probe so s00000.ts closes while TV parses index.m3u8."""
        max_rate = self._effective_max_transcode_rate()
        with self.lock:
            if (self.closed.is_set() or self.progressive or self.video_proc or not self.play
                    or self.play.get('mode') not in ('B', 'C') or not self.times
                    or not shutil.which(FFMPEG) or not os.path.isfile(self.url)):
                return
            target_i = max(0, min(len(self.times) - 1, bisect_right(self.times, pos) - 1))
            self.run_start = target_i
            self.requested = target_i
            self.last_segment = time.monotonic()
            try:
                self.video_proc = self.spawn(command(self.url, self.folder, self.play['mode'], self.times, target_i,
                                                     self.selected, self.screen, self.video, budget=self.budget,
                                                     max_rate=max_rate, preroll=self.preroll(self.times[target_i])))
            except Exception:
                self.video_proc = None

    def manifest(self):
        if self.fmp4:
            self._refresh_fmp4()
            if not self._manifest:
                raise TimeoutError()
            return self._manifest
        if self._manifest is None:
            manifest = playlist(self.times, self.duration, self.skip,
                                not self.progressive or self.play['mode'] == 'C')
            if self.settled:
                self._manifest = manifest
            return manifest
        return self._manifest

    def _refresh_fmp4(self):
        """Read only atomically published fragments. Keep the muxer's variable GOP durations."""
        path = self.folder / 'index.m3u8'
        try:
            stat = path.stat()
            stamp = stat.st_ino, stat.st_mtime_ns, stat.st_size
            if self._fmp4_stamp == stamp:
                return
            body = path.read_text(encoding='utf-8')
        except FileNotFoundError:
            return
        cuts = re.findall(r'^#EXTINF:([\d.]+),.*\ns(\d{5})\.m4s$', body, re.M)
        if not cuts or not (self.folder / 'init.mp4').is_file():
            return
        t = self.play['t0']
        times = []
        for i, (length, number) in enumerate(cuts):
            if int(number) != i or not 0 < float(length) <= 86400:
                raise OSError('Invalid fMP4 segment')
            times.append(t)
            t += float(length)
        self.times = times
        self._fmp4_end = t
        self.fmp4_ended = '#EXT-X-ENDLIST' in body
        start = max(0, self.play['start'] - self.play['t0'])
        # An EVENT without a preferred start may open near the live edge on Apple.
        self._manifest = body.replace('#EXTM3U\n', f'#EXTM3U\n#EXT-X-START:TIME-OFFSET={start:.6f},PRECISE=YES\n', 1)
        self._fmp4_stamp = stamp

    def _buffered_fmp4(self):
        with self.lock:
            variant, folder = self.variant, self.folder
            rc = self.video_proc.poll()
            self._refresh_fmp4()
            if rc not in (None, 0) or (rc == 0 and not self._manifest):
                raise OSError('Could not prepare video')
            if not self._manifest:
                return 0
            if self.settled or not self.play['start']:
                self.settled = True
                return self._fmp4_end - self.play['t0']
        # Input -ss may land a GOP early. Inspect the first copied sync sample,
        # outside the media lock, instead of guessing t0 from the requested time.
        try:
            pts = subprocess.check_output([
                FFPROBE, '-v', 'error', '-protocol_whitelist', 'concat,file',
                '-select_streams', 'v:0', '-read_intervals', '%+#1',
                '-show_entries', 'packet=pts_time,flags', '-of', 'csv=p=0',
                f'concat:{folder / "init.mp4"}|{folder / "s00000.m4s"}',
            ], timeout=3, stderr=subprocess.DEVNULL).decode().split(',')
            first = float(pts[0])
            if not math.isfinite(first) or len(pts) < 2 or 'K' not in pts[1]:
                raise ValueError()
        except (ValueError, subprocess.SubprocessError) as exc:
            raise OSError('Invalid fMP4 timestamp') from exc
        with self.lock:
            self.check(variant)
            self.play['t0'] = max(0, first)
            self._fmp4_stamp = None
            self._refresh_fmp4()
            self.settled = True
            return self._fmp4_end - self.play['t0']

    def _has_video(self, path):
        keyframe = _ts_keyframe(path)
        if keyframe is not None:
            return keyframe
        try:
            out = subprocess.run([FFPROBE, '-v', 'error', '-f', 'mpegts', '-analyzeduration', '1',
                                  '-probesize', '524288', '-select_streams', 'v:0', '-show_entries', 'packet=flags',
                                  '-read_intervals', '%+#24', '-of', 'csv=p=0', str(path)],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=2)
        except subprocess.TimeoutExpired:
            return None
        return any(line.startswith(b'K') for line in out.stdout.splitlines())

    def buffered(self):
        """Seconds of closed, addressable cuts from the start of a growing variant."""
        if self.fmp4:
            return self._buffered_fmp4()
        def closed_seconds(closed):
            count = max(0, min(closed, len(self.times)) - self.skip)
            return count * GRID + (self.copy_offset if count and self.skip == 0 else 0)

        deadline = time.monotonic() + .05
        for _ in range(8):
            with self.lock:
                rc = self.video_proc.poll()
                latest, _ = self._produced()
                if rc not in (None, 0) or (rc == 0 and latest < 0):
                    raise OSError('Could not prepare video')
                # The muxer is still writing its newest file.
                closed = min(len(self.times), latest + 1 if rc == 0 else latest)
                if self.settled:
                    return closed_seconds(closed)
                if self.scanned >= closed:
                    if rc is None:
                        return 0
                    # Seek landed after the final IDR keyframe: settle on the last cut so
                    # the episode finishes cleanly instead of killing playback with a fatal error.
                    self.skip, self.settled = max(0, closed - 1), True
                    self.play.update(t0=self.times[self.skip], start=self.times[self.skip])
                    return closed_seconds(closed)
                variant, idx, path = self.variant, self.scanned, self.folder / f's{self.scanned:05}.ts'
            # Inspect the segment outside self.lock so fallback ffprobe never stalls
            # playback control requests or Back.
            found = self._has_video(path)
            if found is None:
                return 0
            lead_gap = 0.0
            if found:
                with self.lock:
                    need_gap = (
                        self.variant == variant and not self.closed.is_set()
                        and not self.settled and self.play is not None
                        and self.play.get('mode') == 'B' and bool(self.times and self.times[0] > 0)
                    )
                if need_gap:
                    lead_gap = _ts_av_lead_gap(path)
            with self.lock:
                if self.variant != variant or self.closed.is_set():
                    raise InterruptedError()
                if self.settled:
                    return closed_seconds(closed)
                if idx != self.scanned:
                    continue
                if found:
                    self.skip, self.settled = self.scanned, True
                    t0 = self.times[self.skip]
                    start_t = round(t0 + min(GRID - 0.1, lead_gap), 3) if lead_gap > 0.35 else t0
                    if self.copy_offset and not self.skip:
                        start_t = self.play['start']
                    self.play.update(t0=t0, start=start_t)
                    return closed_seconds(closed)
                self.scanned += 1
                if time.monotonic() >= deadline and self.scanned < closed:
                    return 0
        with self.lock:
            if not self.settled:
                return 0
            latest, _ = self._produced()
            rc = self.video_proc.poll()
            closed = min(len(self.times), latest + 1 if rc == 0 else latest)
            return closed_seconds(closed)

    def local_window(self):
        """Return [win_start, win_end] seconds relative to t0 for contiguous closed progressive cuts on disk."""
        with self.lock:
            if not self.progressive or not self.settled or not self.play or not self.times or not self.folder:
                return None
            latest, indices = self._produced()
            if not indices:
                return None
            finished = self.video_proc is not None and self.video_proc.poll() == 0
            closed = {i for i in indices if self.skip <= i < len(self.times) and (self.fmp4 or finished or i < latest)}
            if not closed:
                return None
            anchor = self.playback_seg if self.playback_seg >= self.skip else self.requested
            if anchor not in closed:
                if anchor >= self.skip:
                    anchor = min(closed, key=lambda i: (abs(i - anchor), -i))
                else:
                    anchor = self.skip if self.skip in closed else min(closed)
            lo = hi = anchor
            while (lo - 1) in closed:
                lo -= 1
            while (hi + 1) in closed:
                hi += 1
            t0 = self.times[self.skip]
            lo_t = max(0.0, self.times[lo] - t0)
            hi_end = self.times[hi + 1] if (hi + 1) < len(self.times) else (self._fmp4_end if self.fmp4 else self.duration)
            hi_t = max(lo_t, hi_end - t0)
            return [round(lo_t, 2), round(hi_t, 2)]

    def _clear_video(self, *, async_reap=False, rename_folder=False):
        self.generation += 1
        old_proc = self.video_proc
        old_folder = self.folder
        self.video_proc = None
        self.paused = False
        if not async_reap:
            terminate(old_proc)
            if old_folder and old_folder.is_dir():
                shutil.rmtree(old_folder)
            return
        reap_folder = None
        if old_folder and old_folder.is_dir():
            if rename_folder:
                reap_folder = self.directory / f'.reap_v{self.variant}_g{self.generation}'
                try:
                    old_folder.rename(reap_folder)
                except OSError:
                    terminate(old_proc, fast_kill=True)
                    shutil.rmtree(old_folder, ignore_errors=True)
                    old_proc = None
                    reap_folder = None
            else:
                reap_folder = old_folder
        if old_proc is None and reap_folder is None:
            return
        def _reap():
            try:
                if old_proc is not None:
                    terminate(old_proc, fast_kill=True)
            finally:
                if reap_folder is not None:
                    shutil.rmtree(reap_folder, ignore_errors=True)
        t = threading.Thread(target=_reap, name=f'reap-{self.sid[:8]}-{self.generation}', daemon=True)
        with self._reap_lock:
            self._reapers = [r for r in self._reapers if r.is_alive()]
            self._reapers.append(t)
        t.start()

    def _join_reapers(self, timeout=2.0):
        with self._reap_lock:
            reapers = list(self._reapers)
            self._reapers.clear()
        deadline = time.monotonic() + timeout
        for r in reapers:
            rem = max(0.0, deadline - time.monotonic())
            r.join(timeout=rem)

    def _clear_sub(self):
        terminate(self.sub_proc)
        self.sub_proc = None
        self.sub_id = -1
        self.sub_start = 0
        self.sub_offset = 0
        self.sub_after = -1
        self.sub_complete = False
        (self.directory / 'sub.vtt').unlink(missing_ok=True)

    def subtitles(self, variant, idx, after, pos):
        old_sub = None
        with self.lock:
            self.check(variant)
            if idx != -1 and not any(s['i'] == idx for s in self.subs):
                raise ValueError('Unknown subtitle track')
            path = self.directory / 'sub.vtt'
            # FFmpeg paces itself on the lines it reads, and they are far apart: after its first burst it may be hardly
            # faster than the film. A viewer who jumped past it would wait for minutes. A film that still arrives has a
            # shorter burst (48 s), and only one that can be read from anywhere has a better place to start.
            ahead = SUB_AHEAD if not self.progressive else 40 if self.random_seek else math.inf
            jumped = (self.sub_proc is not None and self.sub_proc.poll() is None
                      and pos > self.sub_start + ahead + time.monotonic() - self.sub_began)
            # The picture may start a little before the place it was asked for: not a jump back.
            slack = 2 if self.progressive and self.random_seek else 0
            need_restart = idx != self.sub_id or pos < self.sub_start - slack or jumped
            if need_restart:
                old_sub = self.sub_proc
                self.sub_proc = None
                self.sub_id = -1
                self.sub_start = 0
                self.sub_offset = 0
                self.sub_after = -1
                if idx < 0:
                    path.unlink(missing_ok=True)
        if old_sub is not None:
            terminate(old_sub)
        if idx < 0:
            return b'WEBVTT\n\n'
        with self.lock:
            self.check(variant)
            path = self.directory / 'sub.vtt'
            if idx != self.sub_id or pos < self.sub_start - slack:
                if self.sub_proc is not None:
                    # Another concurrent subtitle call raced in while we terminated old_sub.
                    self._clear_sub()
                path.unlink(missing_ok=True)
                if self.progressive and not self.random_seek:
                    self.sub_start = 0
                elif self.progressive and self.random_seek:
                    # Not before the picture: a piece that only the subtitles want comes after all of its own.
                    self.sub_start = pos
                else:
                    self.sub_start = max(0, pos - 60)
                picture = next((s['codec'] for s in self.subs if s['i'] == idx and s.get('picture')), '')
                if self.progressive:
                    seek = ['-ss', str(self.sub_start)] if self.sub_start else []
                    sub_url = self._variant_url() + '&sub=1'
                    source = [FFMPEG, '-nostdin', '-loglevel', 'error',
                              *_input(sub_url, seekable=self.seekable or bool(self.random_seek and self.sub_start)),
                              '-readrate', '8', '-readrate_initial_burst', '48', *seek, '-copyts', '-i', sub_url]
                    args = picture_command(picture, idx, self.begin, path, source) if picture else [
                        *source, '-map', f'0:s:{idx}', '-c:s', 'webvtt', '-flush_packets', '1',
                        '-fs', str(MAX_SUBTITLE_BYTES), str(path)]
                else:
                    source, index = self.url, idx
                    if idx in self.sidecars:
                        sidecar = self.sidecars[idx]
                        if sidecar.resolve(strict=True) != sidecar:
                            raise FileNotFoundError
                        source = self.directory / ('source' + sidecar.suffix.lower())
                        source.write_text(subtitle_text(sidecar), encoding='utf-8')
                        index, self.sub_start = 0, 0
                    args = subtitle_command(core.settings, source, index, self.sub_start, path,
                                            film=idx not in self.sidecars, picture=picture, begin=self.begin)
                self.sub_complete = False
                self.sub_proc = self.spawn(args)
                self.sub_id, self.sub_began = idx, time.monotonic()
            if not path.exists():
                return b'WEBVTT\n\n'
            with path.open('rb') as stream:
                if after >= self.sub_after:
                    stream.seek(self.sub_offset)
                complete = self.sub_complete or (self.sub_proc is not None and self.sub_proc.poll() == 0)
                page, self.sub_offset = subtitle_page(stream, after, pos=pos, complete=complete)
                self.sub_after = after
                return page

    def check(self, variant):
        if self.closed.is_set() or variant != self.variant:
            raise InterruptedError()

    def _produced(self):
        suffix = '.m4s' if self.fmp4 else '.ts'
        try:
            with os.scandir(self.folder) as entries:
                indices = [int(e.name[1:6]) for e in entries
                           if e.name.startswith('s') and e.name[6:] == suffix and e.name[1:6].isdigit()]
        except FileNotFoundError:
            # A dormant local muxer has released its folder. segment() restarts it.
            indices = []
        return max(indices, default=self.run_start-1), indices

    def maintain(self, produced=None):
        with self.lock:
            if self.sub_proc and self.sub_proc.poll() is not None:
                # The player may request its last page after the supervisor reaps FFmpeg.
                self.sub_complete = self.sub_proc.returncode == 0
                self.sub_proc = None
            p = self.video_proc
            if not p:
                return
            rolling = self.progressive or self.fmp4
            suffix = '.m4s' if self.fmp4 else '.ts'
            if not rolling and time.monotonic() - self.last_segment > 120:
                self._clear_video()
                return
            if self.fmp4:
                self._refresh_fmp4()
            latest, indices = produced if produced is not None else self._produced()
            local_seg_s = self._local_cut_s()
            keep_back = 16 if rolling else max(3, 18 // local_seg_s)
            anchor = self.requested
            if rolling and self.playback_seg >= 0:
                anchor = min(self.requested, self.playback_seg)
            remaining = []
            for idx in indices:
                if (not rolling or anchor >= keep_back) and idx < anchor - keep_back and idx < latest:
                    (self.folder / f's{idx:05}{suffix}').unlink(missing_ok=True)
                else:
                    remaining.append(idx)
            if rolling and len(remaining) > 6:
                # Cap retained segments by bytes (~256 MiB) so high-bitrate UHD remuxes
                # never hit the 512 MiB progressive cache cap while still keeping up to 60 s back on 1080p.
                back_budget = 256 * 1024**2
                sized = []
                total_bytes = 0
                for idx in sorted(remaining):
                    try:
                        sz = (self.folder / f's{idx:05}{suffix}').stat().st_size
                    except FileNotFoundError:
                        continue
                    sized.append((idx, sz))
                    total_bytes += sz
                min_keep = max(0, anchor - 3)
                for idx, sz in sized:
                    if total_bytes <= back_budget or idx >= min_keep or idx >= latest:
                        break
                    (self.folder / f's{idx:05}{suffix}').unlink(missing_ok=True)
                    total_bytes -= sz
            if p.poll() is not None:
                return
            try:
                high, low = max(10, 60 // local_seg_s), max(5, 30 // local_seg_s)
                if self.progressive:
                    # Before the first request, prime about 24 s. Once playing, stay 48 s
                    # ahead and wake at 42 s (3-segment / 6 s bursts) so disk I/O stays smooth.
                    ahead, wake = (24, 16) if self.requested < self.skip else (48, 42)
                    high, low = ahead // GRID, wake // GRID
                base = max(self.requested, self.skip - 1, self.scanned - 1) if self.progressive else self.requested
                ahead = latest - base
                if self.fmp4 and self.times:
                    high, low = (24, 16) if self.requested < 0 else (48, 42)
                    ahead = self._fmp4_end - self.times[max(0, min(self.requested, len(self.times) - 1))]
                if ahead >= high and not self.paused:
                    os.killpg(p.pid, signal.SIGSTOP)
                    self.paused = True
                elif ahead <= low and self.paused:
                    os.killpg(p.pid, signal.SIGCONT)
                    self.paused = False
            except ProcessLookupError:
                pass

    def segment(self, variant, i, wait=25):
        """Open cut i once it is closed. TimeoutError after wait seconds: call again to keep waiting.
        None for a listed cut the finished muxer never wrote (the film ended inside the cut before)."""
        started = time.monotonic()
        deadline = started + wait
        max_rate = self._effective_max_transcode_rate()
        restarted = False
        t_spawned = 0.0
        with self.lock:
            self.check(variant)
            if self.fmp4:
                if i is not None and not 0 <= i < len(self.times):
                    raise ValueError('Invalid segment')
                path = self.folder / ('init.mp4' if i is None else f's{i:05}.m4s')
                if i is not None:
                    self.requested = max(i, self.requested)
                self.last_segment = time.monotonic()
                self.maintain()
                try:
                    return path.open('rb')
                except FileNotFoundError as exc:
                    raise InterruptedError() from exc
            if self.play['mode'] == 'A' or not self.skip <= i < len(self.times):
                raise ValueError('Invalid segment')
            path = self.folder / f's{i:05}.ts'
            following = self.folder / f's{i+1:05}.ts'
            produced = self._produced()
            latest = produced[0]
            if self.progressive:
                # The source cannot seek: a cut behind the pruned window is gone, and the
                # player asks for a new variant instead (select).
                if i < latest and not path.exists():
                    raise InterruptedError()
                self.requested = max(i, self.requested)
                self.last_segment = time.monotonic()
            else:
                self.requested, self.last_segment = i, time.monotonic()
                restart_ahead = max(3, 18 // self._local_cut_s())
                restarted = False
                if not self.video_proc or not (self.run_start <= i <= latest + restart_ahead) or (i <= latest and not path.exists()):
                    t_clear = time.monotonic()
                    self._clear_video(async_reap=True, rename_folder=True)
                    self.folder.mkdir(exist_ok=True)
                    self.run_start = i
                    self.video_proc = self.spawn(command(self.url, self.folder, self.play['mode'], self.times, i,
                        self.selected, self.screen, self.video, budget=self.budget, max_rate=max_rate,
                        preroll=self.preroll(self.times[i])))
                    restarted = True
                    t_spawned = time.monotonic() - t_clear
                    produced = None
            generation = self.generation
            self.maintain(produced)
        while True:
            with self.lock:
                self.check(variant)
                if generation != self.generation:
                    raise InterruptedError()
                rc = self.video_proc.poll()
                if (rc == 0 or following.exists()) and path.exists():
                    if not self.progressive and restarted:
                        log.info('Local segment ready sid=%s mode=%s seg=%d spawn=%.3fs first_cut=%.3fs',
                                 self.sid[:8], self.play['mode'], i, t_spawned, time.monotonic() - started)
                    return path.open('rb')
                if rc == 0 and (self.progressive or self._produced()[0] >= self.run_start):
                    return None
                if rc is not None:
                    raise OSError('Could not decode video')
            now = time.monotonic()
            if now >= deadline:
                raise TimeoutError()
            self.closed.wait(min(deadline - now, .02 if now - started < 1 else .05))

    def close(self):
        self.closed.set()
        self._wake_pieces()
        with self.lock:
            try:
                terminate(self.probe_proc)
            finally:
                try:
                    self._clear_video(async_reap=False)
                finally:
                    try:
                        self._clear_sub()
                    finally:
                        self._join_reapers()
                        shutil.rmtree(self.directory, ignore_errors=False)
