"""Two independent playback sessions. Each owns at most one FFmpeg process."""

from contextlib import suppress
import math
import os
from pathlib import Path
import re
import secrets
import signal
import subprocess
import tempfile
import threading
import time

from flask import Blueprint, Response, abort, request, send_file

from . import tv_stream_media as media

MAX_SESSIONS = 2
IDLE_SECONDS = 120
SEGMENT = re.compile(r"s(\d{5})\.(ts|m4s)")


def position(value):
    if type(value) not in (int, float) or not 0 <= value <= 86400 or not math.isfinite(value):
        raise ValueError("Invalid position")
    return value


def json_body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400)
    return data


class Session:
    def __init__(self, settings, library, key):
        self.settings = settings
        self.library = library
        self.key = key
        self.sid = secrets.token_hex(16)
        self.lock = threading.RLock()
        self.touched = time.monotonic()
        self.variant = 0
        self.closed = False
        self.proc = self.temp = None
        self.path = library.resolve(key)
        self.info = media.probe(self.path, settings.ffprobe, library.db)

    def select(self, body):
        with self.lock:
            if self.closed or self.path != self.library.resolve(self.key):
                raise FileNotFoundError
            start = min(position(body.get("position", 0)), max(0, self.info.duration - .1))
            output = media.plan(self.path, self.info, start, body.get("format", "auto"),
                                body.get("audio"), body.get("hevc") is True)
            self.variant += 1
            self.output = output
            direct = output.container == "file"
            if direct:
                self.clear()
            else:
                self.spawn(output.first)
            root = f"/api/tv/stream/m/{self.sid}/{self.variant}/"
            play = dict(sid=self.sid, variant=self.variant, mode=output.mode, container=output.container,
                        url=root + ("file" if direct else "index.m3u8"), duration=self.info.duration,
                        start=start, t0=output.times[0], segments=self.info.markers,
                        audio=self.info.audio, audio_sel=output.audio["i"] if output.audio else None)
            if following := self.library.snapshot.next_episode(self.key):
                play["next_episode"] = following
            return play

    def spawn(self, index):
        self.clear()
        self.temp = tempfile.TemporaryDirectory(prefix="stream-", dir=self.settings.state)
        self.folder = Path(self.temp.name)
        args = media.command(self.settings, self.path, self.folder, self.info, self.output, index)
        self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, start_new_session=True)
        self.first = self.requested = index
        self.paused = False

    def clear(self):
        media.terminate(self.proc)
        self.proc = None
        if self.temp:
            self.temp.cleanup()
            self.temp = None

    def close(self):
        with self.lock:
            self.closed = True
            self.clear()

    def maintain(self):
        """Throttle read-ahead even if a client pauses. Only prune our own closed fragments."""
        with self.lock:
            if self.closed or not self.proc:
                return
            indices = [int(m[1]) for name in os.listdir(self.folder) if (m := SEGMENT.fullmatch(name))]
            latest = max(indices, default=self.first - 1)
            # The fMP4 muxer advances its own media sequence before removing old fragments.
            if self.output.container == "ts":
                for index in indices:
                    if index < min(self.requested - 12, latest):
                        (self.folder / f"s{index:05}.ts").unlink(missing_ok=True)
            if self.proc.poll() is not None:
                return
            ahead = latest - self.requested
            with suppress(ProcessLookupError):
                if ahead >= 10 and not self.paused:
                    os.killpg(self.proc.pid, signal.SIGSTOP)
                    self.paused = True
                elif ahead <= 5 and self.paused:
                    os.killpg(self.proc.pid, signal.SIGCONT)
                    self.paused = False

    def check(self, variant):
        if self.closed or variant != self.variant:
            raise FileNotFoundError

    def manifest(self, variant):
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            with self.lock:
                self.check(variant)
                if self.output.container == "ts":
                    return media.playlist(self.output.times, self.info.duration)
                if self.output.container != "fmp4":
                    raise FileNotFoundError
                path = self.folder / "index.m3u8"
                if path.is_file():
                    # FFmpeg publishes atomically. Use its actual variable GOP durations.
                    body = path.read_text(encoding="utf-8")
                    if "#EXT-X-MEDIA-SEQUENCE:0\n" not in body:
                        return body
                    offset = max(0, self.output.position - self.output.times[0])
                    return body.replace("#EXTM3U\n",
                                        f"#EXTM3U\n#EXT-X-START:TIME-OFFSET={offset:.6f},PRECISE=YES\n", 1)
                if self.proc.poll() is not None and not path.is_file():
                    raise ValueError("No playlist")
            time.sleep(.03)
        raise TimeoutError

    def asset(self, variant, name):
        """Open under the lock so a concurrent seek cannot invalidate the response."""
        with self.lock:
            self.check(variant)
            if self.output.container == "file":
                if name != "file" or self.path != self.library.resolve(self.key):
                    raise FileNotFoundError
                return send_file(self.path, mimetype="video/mp4", download_name="video.mp4", conditional=True)
            path = self.folder / name
            match = SEGMENT.fullmatch(name)
            if self.output.container == "fmp4":
                if name == "init.mp4":
                    return send_file(path, mimetype="video/mp4")
                if not match or match[2] != "m4s" or not path.is_file():
                    raise FileNotFoundError
                self.requested = max(self.requested, int(match[1]))
                self.maintain()
                return send_file(path, mimetype="video/iso.segment")

            if not match or match[2] != "ts" or int(match[1]) >= len(self.output.times):
                raise FileNotFoundError
            index = int(match[1])
            # Restart at the requested keyframe instead of encoding the intervening minutes.
            indices = [int(m[1]) for file in os.listdir(self.folder) if (m := SEGMENT.fullmatch(file))]
            latest = max(indices, default=self.first - 1)
            if index < self.first or index > latest + 3 or (index <= latest and not path.exists()):
                if self.library.resolve(self.key) != self.path:
                    raise FileNotFoundError
                self.spawn(index)
                path = self.folder / name
            self.requested = index
            self.maintain()
            following = self.folder / f"s{index+1:05}.ts"
            proc = self.proc
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            with self.lock:
                self.check(variant)
                if self.proc is not proc:
                    raise FileNotFoundError
                rc = proc.poll()
                if (rc == 0 or following.exists()) and path.is_file():
                    return send_file(path, mimetype="video/mp2t")
                if rc is not None:
                    raise ValueError("Unable to encode this segment")
            time.sleep(.02)
        raise TimeoutError


class Manager:
    def __init__(self, settings, library):
        self.settings, self.library = settings, library
        self.sessions = {}
        self.pending = 0
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.warming = None

    def preprobe(self, key):
        """Keep one speculative probe, with no queue as the user moves between titles."""
        def warm():
            try:
                media.probe(self.library.resolve(key), self.settings.ffprobe, self.library.db)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass  # Playback will retry and report an error if the file is still unavailable.
            finally:
                with self.lock:
                    self.warming = None

        with self.lock:
            if self.stopped.is_set() or self.warming is not None:
                return
            worker = threading.Thread(target=warm, daemon=True)
            self.warming = key, worker
            try:
                worker.start()
            except RuntimeError:
                self.warming = None

    def open(self, body):
        key = body.get("id")
        if not isinstance(key, str):
            abort(400)
        with self.lock:
            if self.stopped.is_set() or len(self.sessions) + self.pending >= MAX_SESSIONS:
                abort(429)
            self.pending += 1
            worker = self.warming[1] if self.warming and self.warming[0] == key else None
        session = None
        try:
            # Probe without holding the manager lock. An existing stream must stay responsive.
            if worker:
                worker.join()
            session = Session(self.settings, self.library, key)
            play = session.select(body)
            with self.lock:
                if self.stopped.is_set():
                    abort(503)
                self.sessions[session.sid] = session
            return play
        except BaseException:
            if session:
                session.close()
            raise
        finally:
            with self.lock:
                self.pending -= 1

    def current(self, sid):
        with self.lock:
            session = self.sessions.get(sid)
            if not session:
                raise FileNotFoundError
            session.touched = time.monotonic()
            return session

    def stop(self, sid):
        with self.lock:
            session = self.sessions.pop(sid, None)
        if session:
            session.close()

    def supervise(self):
        while not self.stopped.wait(.25):
            self.maintain()

    def maintain(self):
        with self.lock:
            active = list(self.sessions.values())
            expired = [s for s in active if time.monotonic() - s.touched >= IDLE_SECONDS]
            for session in expired:
                del self.sessions[session.sid]
        for session in expired:
            session.close()
        for session in active:
            with suppress(OSError):
                session.maintain()

    def close(self):
        self.stopped.set()
        with self.lock:
            sessions = list(self.sessions.values())
            self.sessions.clear()
            warming = self.warming
        for session in sessions:
            session.close()
        if warming:
            warming[1].join()


def routes(manager):
    bp = Blueprint("stream", __name__, url_prefix="/api/tv/stream")

    @bp.post("/open")
    def start():
        return dict(ok=True, play=manager.open(json_body()))

    @bp.post("/<sid>/select")
    def select(sid):
        return dict(ok=True, play=manager.current(sid).select(json_body()))

    @bp.post("/<sid>/beat")
    def beat(sid):
        manager.current(sid)
        return dict(ok=True)

    @bp.post("/<sid>/stop")
    def stop(sid):
        manager.stop(sid)
        return dict(ok=True)

    @bp.get("/m/<sid>/<int:variant>/<name>")
    def media_file(sid, variant, name):
        session = manager.current(sid)
        if name == "index.m3u8":
            return Response(session.manifest(variant), mimetype="application/vnd.apple.mpegurl")
        return session.asset(variant, name)

    return bp
