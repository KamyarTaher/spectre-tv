"""Videos supplied by the household through a local spectre-lt daemon."""

import base64
from dataclasses import dataclass, replace
import importlib.util
import logging
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import threading
import time

from . import local
from .base import Source, file_identity

log = logging.getLogger(__name__)


def create_source():
    """Enable only with a folder of .torrent files or UTF-8 .magnet files."""
    folder = os.getenv("SPECTRE_TORRENTS_DIR")
    if not folder:
        return None
    import spectre_lt

    if not hasattr(spectre_lt.LtPieceFile, "set_playback_hints"):
        log.warning("The optional source needs spectre-lt 0.4.0 or newer.")
        return None
    config = spectre_lt.Config.from_env()
    return SpectreLTSource(Path(folder).expanduser().resolve(), config, spectre_lt)


def _video(name):
    if not isinstance(name, str) or "\\" in name or "\0" in name:
        return False
    path = Path(name)
    return (not path.is_absolute() and not any(p.startswith(".") for p in name.split("/"))
            and path.suffix.lower() in local.VIDEO and not local.EXTRA.search(path.stem)
            and not any(p.casefold() in local.EXTRA_FOLDERS for p in path.parts[1:-1])
            and not re.search(r"(?i)(?:^|[ ._-])sample[ ._-]", path.name))


def _number(info, name):
    """The place of a file in the torrent. libtorrent changes some names, and then only the number finds it."""
    for number, row in enumerate(info.get(b"files", ())):
        if b"/".join(row.get(b"path.utf-8") or row[b"path"]).decode("utf-8", "replace") == name:
            return number
    return 0


@dataclass(frozen=True)
class _Video:
    descriptor: Path
    identity: tuple[int, int, int, int]
    infohash: str
    index: int
    name: str
    size: int

    def checked_path(self, meta, root):
        """A sparse file may already have its final size. Only the daemon can mark it complete."""
        if (not meta.get("ok") or meta.get("removed") or meta.get("error")
                or meta.get("hash") != self.infohash or meta.get("file_index") != self.index
                or meta.get("file_name") != self.name or meta.get("file_size") != self.size):
            raise FileNotFoundError
        save = Path(meta["save_path"]).resolve()
        path = Path(meta["file_path"])
        if not save.is_relative_to(root) or path != save / self.name or path.resolve() != path:
            raise FileNotFoundError
        if meta.get("complete") is True:
            info = path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_size != self.size:
                raise FileNotFoundError
        return path


class SpectreLTSource(Source):
    live = True

    def __init__(self, folder, config, client):
        self.folder = folder
        self.root = config.data_dir.resolve()
        self.client = client
        self.config = config
        self.rpc = client.RpcClient(config.sock_path)
        self._videos = {}
        self._offline = False
        self._rate = ""    # Unknown: an earlier server may have left its own.
        self._pacing = threading.Lock()
        self._daemon = None
        self._started = float("-inf")

    def _start_daemon(self):
        """Run the daemon beside the server. Whoever names a socket runs their own."""
        if os.getenv("SPECTRE_LT_SOCK") or importlib.util.find_spec("libtorrent") is None:
            return False
        if self._daemon is None or self._daemon.poll() is not None:
            if time.monotonic() - self._started < 30:
                return False    # It has just failed, and its own message says why.
            self._started = time.monotonic()
            log.info("Starting the spectre-lt daemon")
            self._daemon = subprocess.Popen([sys.executable, "-m", "spectre_lt.daemon", "--log-level", "WARNING"],
                                            stdin=subprocess.DEVNULL, start_new_session=True)
        return time.monotonic() - self._started < 15

    def close(self):
        if self._daemon and self._daemon.poll() is None:
            self._daemon.terminate()
            try:
                self._daemon.wait(15)    # It saves what it has.
            except subprocess.TimeoutExpired:
                self._daemon.kill()

    def _descriptor(self, path):
        limit = 4 * 1024**2 if path.suffix.lower() == ".torrent" else 16384
        # Do not follow a link or block opening a pipe in the input folder.
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
                raise ValueError
            data = stream.read(limit + 1)
        if len(data) != info.st_size:
            raise ValueError
        if path.suffix.lower() == ".magnet":
            magnet = data.decode("utf-8-sig").strip()
            return info, self.client.magnet_ids(magnet), dict(magnet=magnet, metadata_timeout=1)
        meta = self.client.inspect(data)
        name = next((f["name"] for f in meta["files"] if _video(f["name"])), "")
        return info, meta["ids"], dict(torrent_b64=base64.b64encode(data).decode("ascii"), file_name=name,
                                       file_index=_number(meta["info"], name))

    def _entries(self, path, info, infohash):
        result = self.rpc.call("torrent_files", hash=infohash)
        for row in result.get("files", ()):
            try:
                name, index, size = row["name"], int(row["index"]), int(row["size"])
                if not _video(name) or index < 0 or size <= 0:
                    continue
                relative = Path(name)
                kind = "tv" if local.episode_info(relative) else "movie"
                entry = local.describe(kind, relative, info.st_mtime)
                if not entry:
                    continue
                target = dict(hash=infohash, file_index=index)
                meta = self.rpc.call("status", compact=True, **target)
                if not meta.get("ok") and meta.get("error") == "absent":
                    # Select the rest of a pack once. Opening it promotes only the chosen episode.
                    meta = self.rpc.call("select_file", intent="prefetch", **target)
                video = _Video(path, file_identity(info), infohash, index, name, size)
                media = video.checked_path(meta, self.root)
                progress = float(row["progress"])
                if not math.isfinite(progress):
                    continue
                if meta.get("complete") is True:
                    progress, speed, identity = 1.0, 0, file_identity(media.stat())
                else:
                    progress = max(0.0, min(progress, 0.999))
                    speed = max(0, int(meta.get("dl", {}).get("speed", 0)))
                    identity = (0, 0, size, info.st_mtime_ns)
                yield replace(entry, key=f"lt/{infohash}/{index}", identity=identity,
                              progress=progress, speed=speed), video
            except (FileNotFoundError, KeyError, ValueError, TypeError, OverflowError, RuntimeError):
                continue

    def scan(self):
        """Publish one snapshot. A repeated scan never takes the cursor away from a live reader."""
        if not self.folder.is_dir():
            self._videos = {}
            return
        videos, entries, seen = {}, [], set()
        try:
            inputs = sorted(self.folder.iterdir())
        except OSError:
            self._videos = {}
            return
        try:
            health = self.rpc.call("health", timeout=1)
            if not health.get("ok"):
                raise OSError
            active = set(health.get("hashes", ()))
            # Only retain identities, never the descriptor contents. The catalog polls every few seconds.
            known = {(v.descriptor, v.identity): v.infohash for v in self._videos.values()
                     if v.infohash in active}
            for path in inputs:
                if path.name.startswith(".") or path.suffix.lower() not in (".torrent", ".magnet"):
                    continue
                try:
                    info = path.lstat()
                    infohash = known.get((path, file_identity(info)))
                    if infohash:
                        ids = [infohash]
                    else:
                        info, ids, request = self._descriptor(path)
                        infohash = next((h for h in ids if h in active), None)
                except (OSError, ValueError, TypeError, KeyError):
                    continue
                if seen.intersection(ids):
                    continue
                if not infohash:
                    claim = self.rpc.call("claim", intent="play", **request)
                    if not claim.get("ok") or claim.get("hash") not in ids:
                        continue
                    infohash = claim["hash"]
                seen.update(ids)
                for entry, video in self._entries(path, info, infohash):
                    if entry.key not in videos:
                        entries.append(entry)
                        videos[entry.key] = video
        except (OSError, ValueError, TypeError) as exc:
            starting = self._start_daemon()
            if not self._offline and not starting:
                log.warning("Cannot reach the spectre-lt daemon (%s). Install libtorrent, or start the daemon and check SPECTRE_LT_SOCK.",
                            type(exc).__name__)
            self._offline = not starting
            self._rate = ""
            self._videos = {}
            return
        self._offline = False
        self._videos = videos
        yield from entries

    def resolve(self, entry):
        video = self._videos.get(entry.key)
        if not video:
            raise FileNotFoundError
        try:
            if video.identity != file_identity(video.descriptor.lstat()):
                raise FileNotFoundError
            meta = self.rpc.call("status", hash=video.infohash, file_index=video.index, compact=True)
            path = video.checked_path(meta, self.root)
            if meta.get("complete") is True:
                if entry.progress == 1 and entry.identity != file_identity(path.stat()):
                    raise FileNotFoundError
                return path
            if entry.progress == 1:
                raise FileNotFoundError
            reader = self.client.LtPieceFile(video.infohash, file_index=video.index,
                                            rpc_client=self.rpc, first_cuts_seconds=4)
            try:
                if (not reader.start() or reader.error or reader.file_path != path
                        or reader.size != video.size or reader.file_name != video.name):
                    raise FileNotFoundError
                if reader.complete:
                    reader.close()
                    return video.checked_path(dict(meta, complete=reader.complete), self.root)
                _send_cached_hints(reader)
                return reader
            except Exception:
                reader.close()
                raise
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            raise FileNotFoundError from None


    def pace(self, playing):
        """The whole line for a film that opens, less once it has a reserve, the configured limits afterwards."""
        from spectre_lt.config import PLAY_DL_LIMIT, compute_stream_dl_limit

        if playing.get("lt_active"):
            rate = compute_stream_dl_limit(
                streaming=True, wireless=self.config.is_wireless(), bps=playing.get("lt_bps") or 0,
                opening=playing.get("lt_opening"), buffering=playing.get("lt_buffering"),
                lead_seconds=playing.get("lt_lead_s"), tail_pending=playing.get("lt_tail_pending"),
                concurrent_opening=playing.get("lt_concurrent_opening"), attach_yield=playing.get("lt_attach_yield"))
        else:
            rate = PLAY_DL_LIMIT if playing else None    # Played from the disk: downloads only take a share.

        def send():
            with self._pacing:
                if rate == self._rate:
                    return
                try:
                    upload = self.config.play_upload_limit if rate else None
                    if self.rpc.call("set_throttle", timeout=2, download_bps=rate, upload_bps=upload).get("ok"):
                        self._rate = rate
                except (OSError, ValueError, TypeError, RuntimeError):
                    pass    # The next call tries again.

        if rate != self._rate:
            threading.Thread(target=send, name="growing-pace", daemon=True).start()


def _send_cached_hints(reader):
    """Reuse only the media probe and seek index saved after verified reads."""
    from ..tv_stream_media import cached_mkv_cues, cached_probe, cue_cache_key

    key = cue_cache_key(reader)
    probe = cached_probe(key)
    duration = probe[0]["info"].get("format", {}).get("duration") if probe else None
    cues = cached_mkv_cues(key) if reader.file_name.lower().endswith(".mkv") else None
    if duration or cues:
        reader.set_playback_hints(duration=duration or None, seek_cues=cues)
