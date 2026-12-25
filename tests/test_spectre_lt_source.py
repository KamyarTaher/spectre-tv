"""Offline source tests. The optional client needs only the standard library."""

import base64
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import re
import socketserver
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from server.sources.spectre_lt import create_source

try:
    import spectre_lt
except ImportError:
    spectre_lt = None
try:
    import libtorrent as lt
except ImportError:
    lt = None


class SourceSettings(unittest.TestCase):
    def test_disabled_without_an_input_folder(self):
        with patch.dict(os.environ, SPECTRE_TORRENTS_DIR=""):
            self.assertIsNone(create_source())

    def test_every_installation_brings_the_same_spectre_lt(self):
        root = Path(__file__).parents[1]
        named = {name: re.findall(r"spectre-lt(?:\.git#|/archive/refs/tags/)v(\d+\.\d+\.\d+)", (root / name).read_text())
                 for name in ("Dockerfile", "docker-compose.downloads.yml", "requirements-downloads.txt")}
        self.assertEqual([len(versions) for versions in named.values()], [1, 1, 1], named)
        self.assertEqual(len(set(map(tuple, named.values()))), 1, named)


class Fixture(unittest.TestCase):
    def setUp(self):
        from server import core

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()
        self.data = self.root / "data"
        self.sock = self.root / "ctl.sock"
        state = patch.object(core, "STATE", self.root / "tv-state")
        state.start()
        self.addCleanup(state.stop)
        env = patch.dict(os.environ, SPECTRE_TORRENTS_DIR=str(self.inputs), SPECTRE_LT_SOCK=str(self.sock),
                         SPECTRE_LT_DATA_DIR=str(self.data), SPECTRE_LT_STATE_DIR=str(self.root / "state"))
        env.start()
        self.addCleanup(env.stop)
        self.source = create_source()


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        request = json.loads(self.rfile.readline())
        self.server.calls.append(request)
        reply = self.server.respond(request)
        self.wfile.write(json.dumps(reply).encode() + b"\n")


@unittest.skipUnless(spectre_lt, "Install spectre-lt to run the optional source tests")
class SocketSource(Fixture):
    def setUp(self):
        super().setUp()
        self.magnet_hash = "c" * 40
        self.magnet = "magnet:?xt=urn:btih:" + self.magnet_hash
        self.payload = b"verified"
        name = b"Sintel (2010).mkv"
        info = (b"d6:lengthi8e4:name" + str(len(name)).encode() + b":" + name +
                b"12:piece lengthi16384e6:pieces20:" + hashlib.sha1(self.payload).digest() + b"e")
        self.infohash = hashlib.sha1(info).hexdigest()
        self.raw = b"d4:info" + info + b"e"
        self.file = self.inputs / "movie.torrent"
        self.file.write_bytes(self.raw)
        self.movie = self.data / self.infohash / name.decode()
        self.movie.parent.mkdir(parents=True)
        self.active = set()
        self.selected = set()
        self.complete = False
        self.rows = {
            self.infohash: [dict(index=0, name=name.decode(), size=8, progress=0.25)],
            self.magnet_hash: [
                dict(index=0, name="Show/readme.txt", size=5, progress=1),
                dict(index=1, name="Show (2020)/Season 02/03.mkv", size=50, progress=0.5),
                dict(index=2, name="Show (2020)/Season 02/Show.S02E04.mp4", size=75, progress=0),
                dict(index=3, name="Show (2020)/Extras/Behind.mkv", size=4, progress=1),
                dict(index=4, name="../outside.mkv", size=8, progress=1),
                dict(index=5, name="Show (2020)/sample.mkv", size=8, progress=1),
            ],
        }
        self.server = socketserver.UnixStreamServer(str(self.sock), Handler)
        self.server.respond = self.respond
        self.server.calls = []
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def respond(self, request):
        cmd = request["cmd"]
        if cmd == "health":
            return dict(ok=True, hashes=sorted(self.active))
        if cmd == "claim":
            h = self.infohash if "torrent_b64" in request else self.magnet_hash
            self.active.add(h)
            self.selected.add((h, 0))
            return dict(ok=True, hash=h)
        if cmd == "set_throttle":
            return dict(ok=True)
        h, index = request["hash"], request.get("file_index", 0)
        if cmd == "torrent_files":
            return dict(ok=True, files=self.rows[h])
        if cmd == "select_file":
            self.selected.add((h, index))
        if cmd in ("status", "attach", "select_file"):
            if (h, index) not in self.selected:
                return dict(ok=False, error="absent")
            row = self.rows[h][index]
            save = self.data / h
            return dict(ok=True, hash=h, file_index=index, file_name=row["name"], file_size=row["size"],
                        file_path=str(save / row["name"]), save_path=str(save), piece_length=16384,
                        first_piece=0, last_piece=0, disk_ranges=[], complete=self.complete, dl={"speed": 17})
        if cmd == "wait_piece":
            a = request["read_offset"]
            data = self.payload[a:a + request["read_size"]]
            return dict(ok=True, ready=True, piece=0, data_offset=a, ram_b64=base64.b64encode(data).decode())
        return dict(ok=True)

    def calls(self, command):
        return [c for c in self.server.calls if c["cmd"] == command]

    def test_file_and_magnet_share_the_folder_parser_and_do_not_attach_on_scan(self):
        (self.inputs / "pack.magnet").write_text(self.magnet + "\n")
        (self.inputs / "copy.torrent").write_bytes(self.raw)
        (self.inputs / "bad.torrent").write_bytes(b"broken")
        (self.inputs / "link.magnet").symlink_to(self.inputs / "pack.magnet")
        entries = list(self.source.scan())
        self.assertEqual([(e.title, e.year, e.media_type, e.season, e.episode) for e in entries],
                         [("Sintel", 2010, "movie", 0, 0), ("Show", 2020, "tv", 2, 3),
                          ("Show", 2020, "tv", 2, 4)])
        self.assertEqual([e.identity[2] for e in entries], [8, 50, 75])
        self.assertEqual([e.progress for e in entries], [0.25, 0.5, 0])
        self.assertEqual(entries[0].speed, 17)
        self.assertEqual(list(self.source.scan()), entries)
        self.assertEqual(len(self.calls("claim")), 2)
        self.assertEqual(base64.b64decode(self.calls("claim")[0]["torrent_b64"]), self.raw)
        self.assertEqual(self.calls("claim")[1]["magnet"], self.magnet)
        self.assertEqual([q["file_index"] for q in self.calls("select_file")], [1, 2])
        self.assertFalse(self.calls("attach"))
        reader = self.source.resolve(entries[-1])
        self.addCleanup(reader.close)
        self.assertEqual((reader.h, reader.file_index, reader.size), (self.magnet_hash, 2, 75))

    def test_a_pack_is_claimed_by_the_number_of_its_first_video_too(self):
        # libtorrent reads this Latin-1 name differently, so the name alone would not find the file.
        names = [[b"readme.txt"], [b"Season 1", b"L'\xe9t\xe9 S01E01.mkv"], [b"Season 1", b"Show S01E02.mkv"]]
        files = b"".join(b"d6:lengthi8e4:pathl" + b"".join(b"%d:%s" % (len(p), p) for p in path) + b"ee" for path in names)
        info = b"d5:filesl" + files + b"e4:name4:Show12:piece lengthi16384e6:pieces40:" + bytes(40) + b"e"
        self.file.write_bytes(b"d4:info" + info + b"e")
        _, ids, request = self.source._descriptor(self.file)
        self.assertEqual(ids, [hashlib.sha1(info).hexdigest()])
        self.assertEqual((request["file_index"], request["file_name"]), (1, "Season 1/L'\ufffdt\ufffd S01E01.mkv"))

    def test_sparse_video_uses_the_open_reader_until_completion(self):
        self.movie.write_bytes(bytes(8))
        self.rows[self.infohash][0]["progress"] = 1.0  # A rounded progress value is not proof.
        entry, = self.source.scan()
        self.assertLess(entry.progress, 1)
        probe = ({"info": {"format": {"duration": "3"}}}, None)
        with patch("server.tv_stream_media.cached_probe", return_value=probe), \
                patch("server.tv_stream_media.cached_mkv_cues", return_value=[[0, 0]]):
            reader = self.source.resolve(entry)
        self.addCleanup(reader.close)
        self.assertIsInstance(reader, spectre_lt.LtPieceFile)
        for name in ("piece", "span", "read", "read_verified", "chunks", "begin_selection",
                     "seek_hint", "aim", "need_tail", "release_tail", "verified_lead_bytes",
                     "jumps", "distrust", "blocks_allowed", "handed_bytes", "set_playback_hints", "close"):
            self.assertTrue(callable(getattr(reader, name)), name)
        for name in ("size", "offset", "width", "first", "last", "ready", "changed", "playing",
                     "done", "dl", "error", "advanced", "prefix", "observed_rate", "last_read_byte",
                     "early", "handed", "complete", "file_path", "file_index", "h", "random_seek"):
            self.assertTrue(hasattr(reader, name), name)
        self.assertEqual(reader.read(0, 8), self.payload)
        self.assertTrue(self.calls("wait_piece")[0].get("verified", True))
        self.assertEqual(self.calls("attach")[0]["first_cuts_seconds"], 4)
        self.assertEqual(self.calls("set_playback_hints")[0]["seek_cues"], [[0, 0]])
        self.assertEqual(self.calls("set_playback_hints")[0]["duration"], "3")
        reader.close()
        self.assertEqual(len(self.calls("detach")), 1)
        self.movie.write_bytes(self.payload)
        self.complete = True
        self.assertEqual(self.source.resolve(entry), self.movie)
        finished, = self.source.scan()
        self.assertEqual((finished.key, finished.progress, finished.speed), (entry.key, 1, 0))
        self.assertEqual(self.source.resolve(finished), self.movie)
        self.assertEqual(len(self.calls("attach")), 1)

    def test_recheck_descriptor_and_completed_path_before_use(self):
        self.complete = True
        self.movie.write_bytes(self.payload)
        entry, = self.source.scan()
        with self.assertRaises(FileNotFoundError):
            self.source.resolve(replace(entry, key="lt/other/0"))
        outside = self.root / "outside"
        self.movie.rename(outside)
        self.movie.symlink_to(outside)
        with self.assertRaises(FileNotFoundError):
            self.source.resolve(entry)
        self.assertFalse(list(self.source.scan()))
        self.movie.unlink()
        outside.rename(self.movie)
        entry, = self.source.scan()
        self.file.unlink()
        with self.assertRaises(FileNotFoundError):
            self.source.resolve(entry)
        self.assertFalse(list(self.source.scan()))

    def test_refresh_skips_unchanged_metainfo_but_rechecks_a_replaced_input(self):
        first, = self.source.scan()
        with patch.object(self.source, "_descriptor", wraps=self.source._descriptor) as parse:
            self.assertEqual(list(self.source.scan()), [first])
            parse.assert_not_called()
            self.file.write_bytes(b"broken")
            self.assertFalse(list(self.source.scan()))
            parse.assert_called_once()

    def test_completion_during_attach_returns_a_file_and_releases_the_reader(self):
        entry, = self.source.scan()
        self.movie.write_bytes(self.payload)

        def respond(request):
            if request["cmd"] == "attach":
                self.complete = True
            return self.respond(request)

        self.server.respond = respond
        self.assertEqual(self.source.resolve(entry), self.movie)
        self.assertEqual(len(self.calls("detach")), 1)

    def test_the_daemon_runs_beside_the_server_unless_a_socket_is_named(self):
        self.sock.unlink()
        module = "server.sources.spectre_lt."
        with patch(module + "importlib.util.find_spec", return_value=True), patch(module + "subprocess.Popen") as run:
            with self.assertLogs("server.sources.spectre_lt", "WARNING"):
                self.assertFalse(list(self.source.scan()))
            run.assert_not_called()
            self.source._offline = False
            del os.environ["SPECTRE_LT_SOCK"]
            with self.assertNoLogs("server.sources.spectre_lt", "WARNING"):
                self.assertFalse(list(self.source.scan()))
                run.return_value.poll.return_value = None
                self.assertFalse(list(self.source.scan()))
            run.assert_called_once()
            self.source.close()
            run.return_value.terminate.assert_called_once()

    def test_playback_gets_the_line_and_gives_it_back(self):
        def rate(playing):
            before = len(self.calls("set_throttle"))
            self.source.pace(playing)
            for thread in threading.enumerate():
                if thread.name == "growing-pace":
                    thread.join(2)
            sent = self.calls("set_throttle")[before:]
            return sent and sent[0]["download_bps"]

        self.assertIsNone(rate({}))    # An earlier server may have stopped in the middle of a film.
        self.assertEqual(rate({}), [])
        self.assertEqual(rate(dict(lt_active=True, lt_opening=True, lt_bps=1000)), 30 * 1024**2)
        self.assertEqual(rate(dict(lt_active=True, lt_opening=True, lt_bps=1000)), [])
        self.assertEqual(rate(dict(lt_active=True, lt_lead_s=60, lt_bps=1000)), 5 * 1024**2)
        self.assertEqual(rate(dict(lt_active=False, path="/film.mkv")), [])    # The same share beside a file.
        self.assertIsNone(rate({}))

    def test_daemon_outage_removes_only_its_entries_and_logs_once(self):
        entry, = self.source.scan()
        self.sock.unlink()
        with self.assertLogs("server.sources.spectre_lt", "WARNING") as messages:
            self.assertFalse(list(self.source.scan()))
            self.assertFalse(list(self.source.scan()))
        self.assertEqual(len(messages.output), 1)
        self.assertIn("SPECTRE_LT_SOCK", messages.output[0])
        with self.assertRaises(FileNotFoundError):
            self.source.resolve(entry)

    def test_library_lists_progress_then_opens_the_same_title_as_a_local_file(self):
        from server import core, tv_library
        from server.sources.local import LocalFolderSource

        movies = self.root / "movies"
        movies.mkdir()
        (movies / "Local.mp4").write_bytes(self.payload)
        with patch.object(core, "source", LocalFolderSource(movies, self.root / "series")), \
                patch.object(core, "extras", [("spectre_lt", self.source)]), patch.object(tv_library, "_entries", {}):
            self.assertEqual(tv_library.scan(lookup=False), 2)
            transfer, = tv_library.downloads()
            self.assertEqual((transfer["progress"], transfer["speed"], transfer["size"]), (25, 17, 8))
            key = "movie", transfer["tmdb_id"], 0, 0
            self.assertTrue(tv_library.playable(key))
            self.assertFalse(self.calls("attach"))
            reader = tv_library.open_video(key)
            self.addCleanup(reader.close)
            self.assertEqual(reader.read(1, 3), self.payload[1:4])
            reader.close()
            self.movie.write_bytes(self.payload)
            self.complete = True
            self.assertEqual(tv_library.scan(lookup=False), 2)
            self.assertFalse(tv_library.downloads())
            self.assertEqual(tv_library.open_video(key), self.movie)
            self.sock.unlink()
            with self.assertLogs("server.sources.spectre_lt", "WARNING"):
                self.assertEqual(tv_library.scan(lookup=False), 1)
            self.assertFalse(tv_library.playable(key))


@unittest.skipUnless(spectre_lt and lt, "Needs spectre-lt and the libtorrent Python bindings")
class LocalSwarm(Fixture):
    def test_generated_video_streams_then_resolves_to_a_file(self):
        from spectre_lt.daemon import LtDaemon

        seed = self.root / "seed"
        seed.mkdir()
        movie = seed / "Test Pattern (2020).mkv"
        subprocess.run([os.getenv("FFMPEG") or "ffmpeg", "-nostdin", "-v", "error",
                        "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24", "-t", "3",
                        "-threads", "1", "-c:v", "mpeg4", "-q:v", "4", str(movie)],
                       check=True, timeout=30)
        payload = movie.read_bytes()
        self.assertTrue(64 * 1024 < len(payload) < 10_000_000)
        files = lt.file_storage()
        lt.add_files(files, str(movie))
        torrent = lt.create_torrent(files, piece_size=32768)
        lt.set_piece_hashes(torrent, str(seed))
        raw = lt.bencode(torrent.generate())
        (self.inputs / "pattern.torrent").write_bytes(raw)

        settings = dict(listen_interfaces="127.0.0.1:0", enable_dht=False, enable_lsd=False,
                        enable_upnp=False, enable_natpmp=False)
        seeder = lt.session(settings)
        params = lt.add_torrent_params()
        params.ti, params.save_path = lt.torrent_info(raw), str(seed)
        params.flags |= lt.torrent_flags.seed_mode
        seeder.add_torrent(params)
        config = spectre_lt.Config(self.root / "state", self.data, self.root / "stream-tmp", self.sock,
                                   port=0, listen_interfaces="127.0.0.1:0", enable_dht=False,
                                   enable_lsd=False, network_mode="ethernet")
        daemon = LtDaemon(config=config)
        daemon.start()
        thread = threading.Thread(target=daemon.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(daemon.stop)
        entry, = self.source.scan()
        self.assertEqual((entry.title, entry.year, entry.progress), ("Test Pattern", 2020, 0))
        reader = self.source.resolve(entry)
        self.addCleanup(reader.close)
        self.assertFalse(reader.complete)
        daemon.engine._lookup_mt(reader.h).handle.connect_peer(("127.0.0.1", seeder.listen_port()))
        deadline = time.monotonic() + 20
        self.assertEqual(reader.read(0, len(payload), cancelled=lambda: time.monotonic() > deadline), payload)
        with reader.changed:
            self.assertTrue(reader.changed.wait_for(lambda: reader.complete, timeout=5))
        reader.close()
        finished, = self.source.scan()
        self.assertEqual((finished.key, finished.progress), (entry.key, 1))
        path = self.source.resolve(finished)
        self.assertTrue(path.is_relative_to(self.data))
        self.assertEqual(path.read_bytes(), payload)
