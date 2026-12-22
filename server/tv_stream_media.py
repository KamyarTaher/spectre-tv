"""Bounded probe, Matroska random access and FFmpeg output planning."""

from bisect import bisect_right
from contextlib import suppress
from dataclasses import dataclass
from functools import lru_cache
import io
import json
import math
import os
from pathlib import Path
import re
import selectors
import signal
import sqlite3
import subprocess
import time

from .sources.base import file_identity
from .tv_segments import chapters, window

PROBE_VERSION = 1
MAX_PROBE_BYTES = 4 * 1024**2
MAX_EBML_ELEMENTS = 250_000
PROBE_ENTRIES = (
    'format=duration:stream=codec_type,codec_name,codec_tag_string,channels,pix_fmt,profile,width,height,'
    'color_transfer,bit_rate,extradata_size'
    ':stream_tags=language,title,BPS,BPS-eng:stream_disposition'
    ':stream_side_data=side_data_type,dv_profile,dv_bl_signal_compatibility_id,bl_present_flag,el_present_flag'
    ':chapter=start_time,end_time:chapter_tags=title')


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
                raise TimeoutError('Probe timed out')
            chunk = os.read(pipe.fileno(), 65536)
            if not chunk:
                break
            if len(output) + len(chunk) > MAX_PROBE_BYTES:
                raise ValueError('Oversized metadata')
            output.extend(chunk)
    if proc.wait(timeout=max(0, deadline - time.monotonic())):
        raise ValueError('Could not inspect file')
    return output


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
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        except ProcessLookupError:
            pass
    proc.wait()


def mkv_cues(read, size):
    """Return (time in seconds, file offset) from SeekHead → Cues. Bound untrusted metadata."""
    remaining = MAX_EBML_ELEMENTS

    def vint(data, keep):
        first = data.read(1)[0]
        n = 9 - first.bit_length()
        if n > 8:
            raise ValueError('EBML')
        more = data.read(n - 1)
        if len(more) != n - 1:
            raise ValueError('EBML')
        return int.from_bytes(bytes([first if keep else first & (255 >> n)]) + more, 'big')

    def _elements(r, start, end):
        """Walk EBML children by declared size, skipping clusters without touching their payload."""
        # Share one budget across all levels, including buffered tracks and cue tables.
        nonlocal remaining
        while start < end:
            if not remaining:
                raise ValueError('EBML element limit')
            remaining -= 1
            header = io.BytesIO(r(start, min(16, end - start)))
            tag = vint(header, True)
            length = vint(header, False)
            start += header.tell()
            yield tag, start, min(end, start + length)
            start += length

    def uint(r, a, b):
        if b - a > 8:
            raise ValueError('EBML integer')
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


@dataclass(frozen=True)
class Probe:
    duration: float
    video: dict
    audio: list
    cues: tuple
    markers: dict

    @property
    def default_audio(self):
        return next((a for a in self.audio if a["default"]), self.audio[0] if self.audio else None)

    def specs(self):
        width, height = self.video.get("width", 0), self.video.get("height", 0)
        resolution = f"{height}p" if height else ""
        for w, h, label in ((7680, 4320, "8K"), (3840, 2160, "4K"), (2560, 1440, "1440p"),
                            (1920, 1080, "1080p"), (1280, 720, "720p")):
            if width >= w or height >= h:
                resolution = label
                break
        codec = self.video.get("codec_name") or ""
        channels = (self.default_audio or {}).get("channels", 0)
        return dict(resolution=resolution, video={"hevc": "HEVC", "h264": "H.264"}.get(codec, codec.upper()),
                    audio={6: "5.1", 8: "7.1"}.get(channels, f"{channels}.0" if channels else ""),
                    duration=int(self.duration))


def probe_key(identity):
    return ":".join(map(str, (PROBE_VERSION, *identity)))


def _decode_probe(value, size):
    """Treat persisted metadata as untrusted, including offsets and FFmpeg stream indices."""
    data = json.loads(value)
    if not isinstance(data["cues"], list) or len(data["cues"]) > 100_000:
        raise ValueError("Invalid Cues")
    data["cues"] = tuple((stamp, offset) for stamp, offset in data["cues"])
    info = Probe(**data)
    video = info.video
    if (type(info.duration) not in (float, int) or not 0 < info.duration <= 86400
            or not isinstance(video, dict) or not isinstance(video.get("codec_name"), str)
            or not all(type(video.get(k, 0)) is int and 0 <= video.get(k, 0) <= 2**31 - 1
                       for k in ("width", "height", "extradata_size"))
            or not isinstance(video.get("side_data_list", []), list)
            or not all(isinstance(d, dict) and isinstance(d.get("side_data_type", ""), str)
                       for d in video.get("side_data_list", []))
            or not isinstance(info.audio, list) or not isinstance(info.markers, dict)):
        raise ValueError("Invalid probe")
    for index, track in enumerate(info.audio):
        if (not isinstance(track, dict) or set(track) != {"i", "label", "codec", "channels", "default"}
                or type(track["i"]) is not int or track["i"] != index or not isinstance(track["label"], str)
                or (track["codec"] is not None and not isinstance(track["codec"], str))
                or type(track["channels"]) is not int or track["channels"] < 0
                or type(track["default"]) is not bool):
            raise ValueError("Invalid audio")
    last, previous = -1, 0
    for stamp, offset in info.cues:
        if (type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0 or stamp <= last
                or type(offset) is not int or not previous <= offset < size):
            raise ValueError("Invalid Cues")
        last, previous = stamp, offset
    for kind, marker in info.markers.items():
        if kind not in ("intro", "recap", "outro") or window(**marker, duration=info.duration) != marker:
            raise ValueError("Invalid chapter")
    return info


def probe(path: Path, ffprobe="ffprobe", db=None):
    identity = file_identity(path.stat())
    if db is None:
        return _memory_probe(path, ffprobe, identity)
    key = probe_key(identity)
    with suppress(sqlite3.Error, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        row = db.cached_probe(key)
        if row is not None:
            info = _decode_probe(row["value"], identity[2])
            if info.specs() == json.loads(row["specs"]):
                return info
    info = _inspect(path, ffprobe, identity)
    with suppress(sqlite3.Error, ValueError, OSError):
        if file_identity(path.stat()) == identity:
            db.cache_probe(key, json.dumps(vars(info), allow_nan=False, separators=(",", ":")), info.specs())
    return info


@lru_cache(maxsize=64)
def _memory_probe(path, ffprobe, identity):
    """Standalone calls have no SQLite store. Persisted probes always honor the database TTL."""
    return _inspect(path, ffprobe, identity)


def _inspect(path, ffprobe, identity):
    args = [ffprobe, "-v", "error", "-protocol_whitelist", "file", "-show_entries",
            PROBE_ENTRIES, "-of", "json", f"file:{path}"]
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        data = json.loads(read_probe(proc, 12))
    finally:
        terminate(proc)
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    duration = float(data.get("format", {}).get("duration") or 0)
    if not video or not 0 < duration <= 86400:
        raise ValueError("No video or invalid duration")
    audio = []
    for stream in streams:
        if stream.get("codec_type") == "audio":
            tags = stream.get("tags", {})
            language = tags.get("language", "und")
            audio.append(dict(i=len(audio), label=tags.get("title") or language.upper(),
                              codec=stream.get("codec_name"), channels=stream.get("channels", 0),
                              default=bool(stream.get("disposition", {}).get("default"))))
    cues = []
    if path.suffix.lower() == ".mkv":
        with path.open("rb") as handle:
            cues = mkv_cues(lambda a, n: os.pread(handle.fileno(), n, a), identity[2])
    return Probe(duration, video, audio, tuple(cues), chapters(data.get("chapters"), duration))


@dataclass(frozen=True)
class Plan:
    mode: str
    container: str
    times: list[float]
    audio: dict | None
    position: float

    @property
    def first(self):
        return max(0, bisect_right(self.times, self.position) - 1)


def plan(path, info, position, prefer="auto", audio_index=None, hevc=False):
    if prefer not in ("auto", "hls", "fmp4", "transcode"):
        raise ValueError("Unknown output format")
    audio = info.default_audio
    if audio_index is not None:
        if type(audio_index) is not int or not 0 <= audio_index < len(info.audio):
            raise ValueError("Invalid audio track")
        audio = info.audio[audio_index]
    video = info.video
    h264 = video.get("codec_name") == "h264" and video.get("pix_fmt") in ("yuv420p", "yuvj420p")
    can_hevc = hevc and apple_hevc(video)
    if (prefer == "auto" and h264 and path.suffix.lower() in (".mp4", ".m4v")
            and (not audio or (audio["codec"] == "aac" and len(info.audio) == 1))):
        return Plan("direct", "file", [0], audio, position)

    times = grid(info.cues, info.duration)
    indexed = times and times[0] < 1 and info.duration - times[-1] < 30
    if prefer != "transcode" and (h264 or can_hevc) and indexed:
        if prefer == "fmp4" or can_hevc:
            # Start on the preceding keyframe. The client seeks the remainder inside the fragment.
            i = bisect_right(info.cues, position, key=lambda c: c[0]) - 1
            return Plan("remux", "fmp4", [info.cues[i][0] if i >= 0 else 0], audio, position)
        # Keep the cut-list argument below Linux's per-argument size limit.
        if len(times) <= 12000:
            return Plan("remux", "ts", times, audio, position)

    # Avoid a final audio-only sliver if the last video frame lands just before a cut.
    cuts = list(range(0, max(1, math.ceil(info.duration - .25)), 4))
    return Plan("transcode", "ts", cuts, audio, position)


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


def command(settings, path, folder, info, output, start):
    """Input seek skips the prefix. TS keeps a single presentation clock across restarts."""
    stamp = output.times[start]
    copy = output.mode == "remux"
    args = [settings.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
            "-threads", "2", "-protocol_whitelist", "file"]
    if not copy and settings.vaapi:
        args += ["-vaapi_device", settings.vaapi]
    seek = stamp
    if stamp and copy:
        # With reordered frames, seeking exactly to the PTS can land one GOP early.
        idx = bisect_right(info.cues, stamp, key=lambda c: c[0])
        end = info.cues[idx][0] if idx < len(info.cues) else info.duration
        seek += min(.25, max(0, (end - stamp) / 2))
    if stamp:
        args += ["-ss", f"{seek:.6f}"]
        if copy:
            args += ["-noaccurate_seek"]
    # Let the first cut finish immediately, then bound read-ahead even on fast local storage.
    args += ["-readrate", "8", "-readrate_initial_burst", "8", "-i", f"file:{path}", "-map", "0:V:0"]
    if output.audio:
        args += ["-map", f"0:a:{output.audio['i']}"]
        if output.audio["codec"] == "aac" and copy:
            args += ["-c:a", "copy"]
        else:
            args += ["-c:a", "aac", "-ac", "2", "-b:a", "192k"]
    args += ["-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1", "-max_muxing_queue_size", "2048"]
    if copy:
        # Keep readrate relative to the seek point. Undo the exact input seek, including
        # the GOP nudge, on output so restarts share a presentation timeline.
        args += ["-c:v", "copy", "-output_ts_offset", f"{seek:.6f}"]
    else:
        width = int(info.video.get("width") or 1920)
        height = int(info.video.get("height") or 1080)
        ratio = min(1, 1920 / width, 1080 / height)
        w, h = max(2, int(width * ratio / 2) * 2), max(2, int(height * ratio / 2) * 2)
        sized = resize(settings, info.video, w, h)
        if settings.vaapi:
            args += ["-vf", f"{sized},format=nv12,hwupload" if sized else f"format=nv12,hwupload,scale_vaapi=w={w}:h={h}:format=nv12",
                     "-c:v", "h264_vaapi", "-b:v", "8M", "-maxrate", "10M", "-bufsize", "16M"]
        else:
            args += ["-vf", f"{sized},format=yuv420p", "-c:v", "libx264",
                     "-threads", "4", "-preset", "veryfast", "-crf", "21", "-sc_threshold", "0"]
        args += ["-bf", "0", "-force_key_frames", "expr:gte(t,n_forced*4)", "-output_ts_offset", str(stamp)]

    if output.container == "fmp4":
        if info.video["codec_name"] == "hevc":
            args += ["-tag:v", "hvc1"]
        return args + ["-f", "hls", "-hls_time", "2", "-hls_segment_type", "fmp4",
                       "-hls_fmp4_init_filename", "init.mp4", "-hls_flags", "independent_segments+temp_file+delete_segments",
                       "-hls_list_size", "30", "-hls_delete_threshold", "4", "-hls_segment_filename", str(folder / "s%05d.m4s"),
                       str(folder / "index.m3u8")]

    # The segment muxer's cut list is relative to its first reference packet.
    if copy:
        cuts = ",".join(f"{t-stamp:.3f}" for t in output.times[start+1:]) or "86400"
        timing = ["-segment_times", cuts]
    else:
        timing = ["-segment_time", "4"]
    return args + ["-avoid_negative_ts", "disabled", "-f", "segment", "-segment_format", "mpegts",
                   "-segment_format_options", "avoid_negative_ts=disabled", "-segment_start_number", str(start),
                   *timing, "-segment_time_delta", "0.002", str(folder / "s%05d.ts")]


class NoFrame(FileNotFoundError):
    """FFmpeg found no picture to show in this file."""


@lru_cache(maxsize=64)
def preview(ffmpeg, path, identity):
    """A single small frame for offline cards. A changed file gets a new cache key."""
    result = subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-threads", "1", "-protocol_whitelist", "file",
         "-ss", "2", "-i", f"file:{path}", "-map", "0:V:0", "-frames:v", "1",
         "-vf", "scale=960:540:force_original_aspect_ratio=decrease", "-threads", "1",
         "-q:v", "5", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=8)
    if result.returncode or not result.stdout:
        raise NoFrame
    return result.stdout
