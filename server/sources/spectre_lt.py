"""Videos supplied by the household through a local spectre-lt daemon."""

import base64
import contextlib
from dataclasses import dataclass, replace
import importlib.util
import logging
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit

from . import local
from .base import Refused, Source, file_identity

log = logging.getLogger(__name__)
NO_VIDEO = "There is no film or episode in it."
STOPPED = "It has stopped. The messages of the server say more."
TOO_LARGE = "This torrent file is too large. Spectre takes up to 4 MB."
TOO_NEW = "It is made for BitTorrent v2 only, which Spectre cannot play yet."


def create_source():
    """Enable only with a folder of .torrent files or UTF-8 .magnet files."""
    folder = os.getenv("SPECTRE_TORRENTS_DIR")
    if not folder:
        return None
    import spectre_lt

    if not hasattr(spectre_lt.LtPieceFile, "set_playback_hints"):
        log.warning("The optional source needs spectre-lt 0.4.0 or newer.")
        return None
    from .. import core

    config = spectre_lt.Config.from_env()
    return SpectreLTSource(Path(folder).expanduser().resolve(), config, spectre_lt, core.STATE / "torrents")


def _plain(name):
    """Without the unseen marks, some of which turn the reading direction. libtorrent leaves out the same ones on the disk."""
    return re.sub("[\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]", "", name)


def _video(name):
    if not isinstance(name, str) or "\\" in name or "\0" in name:
        return False
    path = Path(name)
    return (not path.is_absolute() and not any(p.startswith(".") for p in name.split("/"))
            and path.suffix.lower() in local.VIDEO and not local.EXTRA.search(path.stem)
            and not any(p.casefold() in local.EXTRA_FOLDERS for p in path.parts[1:-1])
            and not re.search(r"(?i)(?:^|[ ._-])sample[ ._-]", path.name))


def _title(name, modified):
    """The library's entry for one file of a torrent, None for what is no film and no episode."""
    name = _plain(name) if isinstance(name, str) else name
    if not _video(name):
        return None
    relative = Path(name)
    return local.describe("tv" if local.episode_info(relative) else "movie", relative, modified)


def _problem(error):
    """Why the daemon did not take a torrent, for the person who gave it. Empty while it is only waiting."""
    if "Timed out" in error:
        return ""
    if "kill switch" in error:
        return "Its tracker does not accept this program."
    if "BitTorrent v2" in error:
        return TOO_NEW
    return "It could not be opened. The messages of the server say more."


def _size(size, rounded):
    return f"{rounded(size / 1e6)} MB" if size < 1e9 else f"{rounded(size / 1e8) / 10:.1f} GB"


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
    ids: tuple[str, ...]    # Every hash it is known by. The daemon lists a torrent by one of them.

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
    takes_torrents = True

    def __init__(self, folder, config, client, given):
        self.folder = folder
        self.given = given    # What Settings adds. The other folder may be read-only, as in Docker.
        self.downloader = "starting"    # Or "running", or "away".
        self.root = config.data_dir.resolve()
        self.client = client
        self.config = config
        self.rpc = client.RpcClient(config.sock_path)
        self._videos = {}
        self._problems = {}
        self._ids = {}    # The hashes in each file of both folders.
        self._turn = threading.RLock()    # A scan never claims again what is being taken back.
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

    def _ours(self, ids):
        """Whether this server gave the daemon the torrent, before a restart too: for Settings, or a link from the folder. Nothing else is taken out of it."""
        return any((self.given / (h + ".claimed")).exists() for h in ids)

    def _claim(self, path, ids, request):
        mark = self.given / (ids[0] + ".claimed") if (path.parent == self.given or "magnet" in request) and not self._ours(ids) else None
        if mark:
            with contextlib.suppress(OSError):
                self.given.mkdir(mode=0o700, parents=True, exist_ok=True)
                mark.touch(0o600)
        claim = self.rpc.call("claim", intent="play", **request)
        if mark and not claim.get("ok") and _problem(str(claim.get("error"))):
            mark.unlink(missing_ok=True)    # Refused. A link that still waits is in the daemon.
        return claim

    def _entries(self, path, info, infohash, ids):
        files = self.rpc.call("torrent_files", hash=infohash).get("files", ())
        if files:    # Until one of them shows.
            self._problems[path] = STOPPED if any(_title(row.get("name"), 0) for row in files) else NO_VIDEO
            useless = [row["index"] for row in files if row.get("priority")]
            if self._problems[path] == NO_VIDEO and useless and path.parent == self.given and self._ours(ids):
                self.rpc.call("file_prio", hash=infohash, ids=useless, priority=0)    # Nothing more of it is needed.
        for row in files:
            try:
                name, index, size = row["name"], int(row["index"]), int(row["size"])
                entry = _title(name, info.st_mtime)
                if not entry or index < 0 or size <= 0:
                    continue
                target = dict(hash=infohash, file_index=index)
                meta = self.rpc.call("status", compact=True, **target)
                if not meta.get("ok") and meta.get("error") == "absent":
                    # Select the rest of a pack once. Opening it promotes only the chosen episode.
                    meta = self.rpc.call("select_file", intent="prefetch", **target)
                video = _Video(path, file_identity(info), infohash, index, name, size, tuple(ids))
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
                self._problems.pop(path, None)
                yield replace(entry, key=f"lt/{infohash}/{index}", identity=identity,
                              progress=progress, speed=speed), video
            except (FileNotFoundError, KeyError, ValueError, TypeError, OverflowError, RuntimeError):
                continue

    def scan(self):
        with self._turn:
            entries = list(self._scan())
        yield from entries

    def _scan(self):
        """Publish one snapshot. A repeated scan never takes the cursor away from a live reader."""
        folders = [folder for folder in dict.fromkeys((self.folder, self.given)) if folder.is_dir()]
        videos, entries, seen = {}, [], set()
        before, self._problems = self._problems, {}
        try:
            inputs = [path for folder in folders for path in sorted(folder.iterdir())]
        except OSError:
            self._videos = {}
            return
        inputs.sort(key=lambda path: path.suffix.lower() == ".magnet")    # A file knows every hash of its torrent, a link may name one.
        try:
            health = self.rpc.call("health", timeout=1)
            if not health.get("ok"):
                raise OSError
            active = set(health.get("hashes", ()))
            # Only retain identities, never the descriptor contents. The catalog polls every few seconds.
            known = {(v.descriptor, v.identity): v for v in self._videos.values() if v.infohash in active}
            self._ids = {}
            for path in inputs:
                if path.name.startswith(".") or path.suffix.lower() not in (".torrent", ".magnet"):
                    continue
                try:
                    info = path.lstat()
                    video = known.get((path, file_identity(info)))
                    if video:
                        infohash, ids, request = video.infohash, video.ids, {}
                    else:
                        info, ids, request = self._descriptor(path)
                        infohash = next((h for h in ids if h in active), None)
                except (OSError, ValueError, TypeError, KeyError):
                    continue
                self._ids[path] = ids
                if seen.intersection(ids):
                    continue
                if (infohash and "torrent_b64" in request and self._ours(ids)
                        and (answer := self.rpc.call("torrent_files", hash=infohash)).get("ok") and answer.get("files") == []):
                    # A link that nobody has answered holds its place. The file knows what the link still asks for.
                    if before.get(path):
                        self._problems[path] = before[path]    # Refused last time, and the link was given back.
                        continue
                    self.rpc.call("remove_torrent", hashes=[infohash], delete_files=False)
                    infohash = None
                if not infohash:
                    claim = self._claim(path, ids, request)
                    if not claim.get("ok") or claim.get("hash") not in ids:
                        self._problems[path] = _problem(str(claim.get("error")))
                        continue
                    infohash = claim["hash"]
                seen.update(ids)
                for entry, video in self._entries(path, info, infohash, ids):
                    if entry.key not in videos:
                        entries.append(entry)
                        videos[entry.key] = video
        except (OSError, ValueError, TypeError) as exc:
            starting = self._start_daemon()
            if not self._offline and not starting:
                log.warning("Cannot reach the spectre-lt daemon (%s). Install libtorrent, or start the daemon and check SPECTRE_LT_SOCK.",
                            type(exc).__name__)
            self._offline = not starting
            self.downloader = "starting" if starting else "away"
            self._rate = ""
            self._videos = {}
            return
        self._offline = False
        self.downloader = "running"
        self._videos = videos
        yield from entries

    def _here(self, ids):
        return any(not set(ids).isdisjoint(video.ids) for video in self._videos.values())

    def check(self, torrent=b"", magnet=""):
        """What somebody gave in Settings. Nothing is kept or downloaded yet, and no address in it is asked."""
        if magnet:
            if re.match("(?i)https?:", magnet):
                raise Refused("This is the address of a web page. Download the .torrent file there and choose it here.")
            try:
                ids = self.client.magnet_ids(magnet)
                if len(magnet.encode()) > 16384:
                    raise ValueError
            except ValueError:
                raise Refused("This is not a magnet link. One begins with magnet:?xt=") from None
            if all(any(len(long) == 64 and long.startswith(h) for long in ids) for h in ids):
                raise Refused(TOO_NEW)
            found = dict(name=_plain((parse_qs(urlsplit(magnet).query).get("dn") or [""])[0])[:200], titles=None, size=0)
        else:
            if len(torrent) > 4 * 1024**2:
                raise Refused(TOO_LARGE)
            try:
                meta = self.client.inspect(torrent)
            except ValueError:
                raise Refused("This is not a torrent file, or it is damaged.") from None
            if meta["pure_v2"]:
                raise Refused(TOO_NEW)
            ids, files = meta["ids"], meta["files"]
            # The library reads the name of the whole folder too.
            inside = meta["name"] + "/" if b"files" in meta["info"] or len(files) > 1 else ""
            titles = [(entry, f["size"]) for f in files if (entry := _title(inside + f["name"], 0))]
            if not titles:
                raise Refused(NO_VIDEO)
            found = dict(name=_plain(meta["name"]), titles=[entry for entry, _ in titles], size=sum(size for _, size in titles))
        return dict(found, ids=ids, here=self._here(ids))

    def add(self, torrent=b"", magnet=""):
        """Keep it beside what the person drops in the folder. The next scan finds it there."""
        found = self.check(torrent, magnet)
        ids = found["ids"]
        with self._turn:
            if self._here(ids):    # Perhaps only since a moment ago.
                raise Refused("It is already in your library.")
            try:
                free = shutil.disk_usage(self.root).free
            except OSError:
                free = math.inf    # The daemon has not made its folder yet.
            if found["size"] > free:
                raise Refused(f"There is not enough room. It needs {_size(found['size'], math.ceil)} and {_size(free, math.floor)} are free.")
            if magnet:
                for path in self._given_files():
                    if path.suffix == ".torrent" and not {path.stem, *self._ids.get(path, ())}.isdisjoint(ids):
                        return path.stem    # The file knows all that the link asks for.
            for old in ids:
                self.forget(old)
            kept = self.given / (ids[0] + (".torrent" if torrent else ".magnet"))
            partial = None
            try:
                self.given.mkdir(mode=0o700, parents=True, exist_ok=True)
                # The name is ours, never the sender's. A private torrent holds a key: mkstemp keeps it from others.
                fd, partial = tempfile.mkstemp(prefix=".", dir=self.given)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(torrent or magnet.encode())
                os.replace(partial, kept)
                for path in self._given_files():
                    if path != kept and path.stem in ids:
                        path.unlink(missing_ok=True)    # While the daemon is away nothing is forgotten above.
            except OSError:
                if partial:
                    Path(partial).unlink(missing_ok=True)
                raise Refused("The server could not keep it. Its disk may be full.") from None
        return ids[0]

    def _given_files(self):
        return [path for path in self.given.glob("*.*") if path.suffix in (".torrent", ".magnet") and path.name[0] != "."]

    def added(self):
        """What came from Settings, with the keys of its titles, or else its name and what is wrong with it."""
        with self._turn:
            return list(self._added())

    def _added(self):
        keys = {}
        for key, video in self._videos.items():
            for ident in video.ids:
                keys.setdefault(ident, set()).add(key)
        for path in self._given_files():
            row = dict(id=path.stem, keys=keys.get(path.stem, set()), name="", problem=self._problems.get(path, ""))
            if not row["keys"]:
                try:
                    _, _, request = self._descriptor(path)
                    given = dict(magnet=request["magnet"]) if "magnet" in request else dict(
                        torrent=base64.b64decode(request["torrent_b64"]))
                    row["name"] = self.check(**given)["name"]
                except (OSError, ValueError):
                    pass
            yield row

    def forget(self, ident):
        """Take back what has led to no title, out of the daemon too when it came from here. While the daemon is away nobody knows what has, and a film is never deleted."""
        with self._turn:
            files = [path for path in self._given_files() if path.stem == ident]
            if self.downloader != "running" or not files or any(v.descriptor in files for v in self._videos.values()):
                return False
            ids = {ident}.union(*(self._ids.get(path, ()) for path in files))
            # The other folder may hold it too, or another program, or another file under another hash. Then only the link goes.
            alone = all(ids.isdisjoint(self._ids[path]) for path in self._ids if path not in files)
            if alone and not self._here(ids) and self._ours(ids):
                useless = all(self._problems.get(path) == NO_VIDEO for path in files)
                try:
                    self.rpc.call("remove_torrent", hashes=sorted(ids), delete_files=useless)
                except OSError:
                    raise Refused("The downloader of Spectre does not answer. Try again in a moment.") from None
            for path in (*files, *(self.given / (h + ".claimed") for h in ids if alone)):
                path.unlink(missing_ok=True)
            return True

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
