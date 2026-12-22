"""Exercise both listeners of python -m server.app with small, generated films."""

from contextlib import closing
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.parse import urljoin

import requests


def port():
    with closing(socket.socket()) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


class Startup(unittest.TestCase):
    def test_unexpected_media_exit_stops_the_app(self):
        with tempfile.TemporaryDirectory() as root:
            env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith("SPECTRE_") and k not in ("TMDB_API_KEY", "MOVIES_DIR", "SERIES_DIR")
            }
            env.update(
                SPECTRE_MEDIA_DIR=root,
                SPECTRE_STATE_DIR=str(Path(root) / "state"),
                SPECTRE_PORT="0",
                SPECTRE_STREAM_PORT="0",
                SPECTRE_TRAILERS="0",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "from server import app, streamer\n"
                    "streamer.DaemonHTTPServer.serve_forever = lambda self: None\n"
                    "app.main()",
                ],
                env=env,
                text=True,
                capture_output=True,
                timeout=15,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Media service stopped unexpectedly", result.stderr)


class PlayerHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name)
        movies = root / "Movies"
        movies.mkdir()
        clip = movies / "Orbit (2024).mp4"
        cls.clip = clip
        ff = [os.getenv("FFMPEG", "ffmpeg"), "-nostdin", "-loglevel", "error"]
        subprocess.run(
            [
                *ff,
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=160x90:rate=10:duration=5",
                "-f",
                "lavfi",
                "-i",
                "sine=duration=5",
                "-c:v",
                "libx264",
                "-g",
                "20",
                "-threads",
                "1",
                "-c:a",
                "aac",
                "-movflags",
                "+faststart",
                str(clip),
            ],
            check=True,
            timeout=20,
        )
        text = "1\n00:00:00,100 --> 00:00:00,900\nFirst\n\n2\n00:00:02,100 --> 00:00:03,900\nLast café\n"
        clip.with_suffix(".srt").write_text(text, encoding="cp1252")
        clip.with_suffix(".en.srt").write_text(text, encoding="utf-16")
        clip.with_suffix(".en.forced.srt").write_text(text, encoding="utf-8")
        clip.with_suffix(".hi.sdh.vtt").write_text(
            "WEBVTT\n\n00:01.000 --> 00:03.000\nLast café\n", encoding="utf-8"
        )
        clip.with_suffix(".de.srt").symlink_to(clip.with_suffix(".srt"))
        for extension in ("ass", "ssa"):
            subprocess.run(
                [
                    *ff,
                    "-i",
                    str(clip.with_suffix(".en.forced.srt")),
                    "-c:s",
                    "ass",
                    "-f",
                    "ass",
                    str(clip.with_suffix(".it." + extension)),
                ],
                check=True,
                timeout=10,
            )
        series = root / "Series" / "Lakes"
        series.mkdir(parents=True)
        episode = series / "S01E01.mkv"
        subprocess.run(
            [
                *ff,
                "-stream_loop",
                "4",
                "-i",
                str(clip),
                "-i",
                str(clip.with_suffix(".en.forced.srt")),
                "-c",
                "copy",
                "-metadata:s:s:0",
                "language=ita",
                str(episode),
            ],
            check=True,
            timeout=20,
        )
        os.link(episode, series / "S01E02.mkv")
        p = port()
        cls.url = f"http://127.0.0.1:{p}"
        cls.http = requests.Session()
        cls.http.trust_env = False
        cls.addClassCleanup(cls.http.close)
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("SPECTRE_") and k not in ("TMDB_API_KEY", "MOVIES_DIR", "SERIES_DIR")
        }
        env.update(
            SPECTRE_MEDIA_DIR=str(root),
            SPECTRE_STATE_DIR=str(root / "state"),
            SPECTRE_PORT=str(p),
            SPECTRE_STREAM_PORT="0",
            SPECTRE_SCAN_INTERVAL="0",
            SPECTRE_SPOTLIGHTS_ENABLED="0",
            SPECTRE_INTRODB="0",
            SPECTRE_TRAILERS="0",
        )
        proc = subprocess.Popen([sys.executable, "-m", "server.app"], env=env, stderr=subprocess.DEVNULL)

        def stop():
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise

        cls.addClassCleanup(stop)
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline and proc.poll() is None:
            try:
                response = cls.http.get(cls.url + "/api/tv/home", timeout=1)
                response.raise_for_status()
                cards = response.json()["rows"][0]["items"]
                cls.cards = {card["media_type"]: card for card in cards}
                return
            except requests.ConnectionError:
                time.sleep(0.05)
        raise RuntimeError("TV did not start")

    def api(self, route, data=None):
        response = self.http.request(
            "GET" if data is None else "POST", self.url + "/api/tv/" + route, json=data, timeout=15
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["ok"])
        return response.json()

    def play(self, kind, lane, hold=False):
        body = dict(
            media_type=kind,
            tmdb_id=self.cards[kind]["id"],
            lane=lane,
            client="test",
            season=1,
            episode=1,
            start=0,
        )
        response = self.api("stream/open", dict(body, hold=hold))
        sid = response["sid"]
        self.addCleanup(self.api, "stream/stop", {"sid": sid})
        if hold:
            self.assertFalse(self.api("stream/health")["active"])
            response = self.api("stream/open", body)
            self.assertEqual(response["sid"], sid)
        for _ in range(10):
            if response["phase"] in ("ready", "error"):
                break
            response = self.api("stream/status?sid=" + sid)
        self.assertEqual(response["phase"], "ready", response)
        self.assertEqual(response["play"]["mode"], lane)
        return sid, response["play"]

    def test_direct_ranges_hold_stop_and_frames(self):
        sid, play = self.play("movie", "A", hold=True)
        url = self.url + play["url"]
        with self.http.head(url, timeout=5) as head:
            self.assertEqual(int(head.headers["Content-Length"]), self.clip.stat().st_size)
        for requested, bounds in [("10-31", slice(10, 32)), ("-29", slice(-29, None))]:
            with self.http.get(url, headers={"Range": "bytes=" + requested}, timeout=6) as response:
                self.assertEqual(response.status_code, 206)
                self.assertEqual(response.content, self.clip.read_bytes()[bounds])
        self.assertEqual(
            self.http.get(url, headers={"Range": "bytes=999999999-"}, timeout=5).status_code, 416
        )
        with self.http.get(self.url + self.cards["movie"]["backdrop"], timeout=12) as response:
            self.assertEqual(response.headers["Content-Type"], "image/jpeg")
            self.assertTrue(response.content.startswith(b"\xff\xd8"))
        self.api("stream/beat", dict(sid=sid, pos=2))
        self.assertFalse(self.api("stream/aim", dict(sid=sid, pos=3))["ahead"])
        stop = self.http.post(
            self.url + "/api/tv/stream/stop",
            data=json.dumps({"sid": sid, "pos": 2}),
            headers={"Content-Type": "text/plain;charset=UTF-8", "Origin": self.url},
            timeout=6,
        )
        self.assertEqual(stop.status_code, 200)
        self.assertEqual(self.http.get(url, timeout=5).status_code, 410)

    def segment(self, play):
        playlist = self.http.get(self.url + play["url"], timeout=10)
        self.assertIn("#EXT-X-ENDLIST", playlist.text)
        cut = next(s for s in playlist.text.splitlines() if s.endswith(".ts"))
        data = self.http.get(urljoin(playlist.url, cut), timeout=15).content
        self.assertTrue(len(data) > 188 and data[0] == data[188] == 71)
        subprocess.run(
            [
                os.getenv("FFMPEG", "ffmpeg"),
                "-v",
                "error",
                "-threads",
                "1",
                "-i",
                "pipe:0",
                "-frames:v",
                "1",
                "-f",
                "null",
                "-",
            ],
            input=data,
            check=True,
            timeout=15,
        )

    def captions(self, play):
        for track in play["subs"]:
            url = f"{self.url}{play['sub_url']}{track['i']}.vtt"
            for _ in range(60):
                data = self.http.get(url, timeout=5)
                self.assertEqual(data.status_code, 200)
                if "Last" in data.text:
                    break
                time.sleep(0.05)
            self.assertIn("Last café", data.text, track)
            self.assertIn("WEBVTT", data.text)

    def test_subtitle_files_and_remembered_preferences(self):
        self.api("config", {"prefs": {"subtitle_language": "en"}})
        self.addCleanup(self.api, "config", {"prefs": {"subtitle_language": ""}})
        sid, play = self.play("movie", "A")
        self.assertEqual(len(play["subs"]), 6)
        chosen = next(t for t in play["subs"] if t["i"] == play["sub_sel"])
        self.assertEqual((chosen["language"], chosen["forced"]), ("en", False))
        self.assertEqual(sum(t["sdh"] for t in play["subs"]), 1)
        self.captions(play)
        self.api("stream/preferences", {"sid": sid, "subtitle_size": "large"})
        self.assertEqual(self.api("config")["config"]["prefs"]["subtitle_size"], "large")

    def test_remux_transcode_seek_embedded_subtitles_and_thumbnails(self):
        sid, play = self.play("tv", "B")
        self.assertEqual(play["next"]["episode"], 2)
        self.assertEqual(play["subs"][0]["language"], "it")
        self.segment(play)
        self.captions(play)
        changed = self.api("stream/select", dict(sid=sid, pos=7, lane="C", gen=1))
        self.assertEqual(changed["play"]["mode"], "C")
        self.segment(changed["play"])
        self.assertEqual(self.http.get(self.url + play["url"], timeout=5).status_code, 410)
        for _ in range(10):
            thumbs = self.api("stream/status?sid=" + sid)["play"]["thumbs"]
            if thumbs:
                break
            time.sleep(0.5)
        self.assertIsNotNone(thumbs)
        sheet = self.http.get(self.url + thumbs["url"] + "001.jpg", timeout=5)
        self.assertEqual(sheet.headers["Content-Type"], "image/jpeg")
        self.assertTrue(sheet.content.startswith(b"\xff\xd8"))
        self.api(f"sessions/{sid}/stop", {})

    def test_another_film_under_the_same_name_is_not_served(self):
        _, play = self.play("movie", "A")
        other = self.clip.with_suffix(".new")
        other.write_bytes(self.clip.read_bytes())
        os.replace(other, self.clip)
        self.api("scan", {})
        self.assertEqual(self.http.get(self.url + play["url"], timeout=5).status_code, 404)
        _, play = self.play("movie", "A")
        self.assertEqual(self.http.head(self.url + play["url"], timeout=5).status_code, 200)

    def test_state_is_private(self):
        state = self.clip.parents[1] / "state"
        self.assertEqual(state.stat().st_mode & 0o777, 0o700)
        self.assertEqual((state / "tv.sqlite3").stat().st_mode & 0o777, 0o600)

    def test_unavailable_titles_and_disabled_trailers(self):
        for route, body in [
            ("open", {"media_type": "movie", "tmdb_id": 123}),
            ("trailer/resolve", {"keys": ["demo0000001"]}),
        ]:
            r = self.http.post(self.url + "/api/tv/stream/" + route, json=body, timeout=5)
            self.assertEqual(r.status_code, 404)
            self.assertFalse(r.json()["ok"])

    def test_growing_reader_hands_over_to_file_on_seek(self):
        import threading
        from unittest.mock import Mock, patch

        import lt_stub
        from server import core, streamer, tv_library
        from server.config import Settings
        from server.sources import Entry
        from server.sources.base import file_identity

        if lt_stub.stream is None:
            self.skipTest("Optional spectre-lt reader unavailable")

        # All bytes have arrived. Keep the source in growing mode until it
        # confirms that the same film can now be opened by path.
        class Pending(lt_stub.Engine):
            complete = False

            def meta(self):
                return dict(
                    super().meta(),
                    complete=self.complete,
                    dl={"progress": 0.8, "speed": 900000, "eta": 1},
                )

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        settings = Settings(root / "movies", root / "series", root / "state")
        engine = Pending(self.clip, self.clip.stat().st_size, 8192)
        engine.verify()
        source = Mock()
        reader = lt_stub.reader(self, engine)
        source.resolve.return_value = reader
        entry = Entry(
            "example",
            "Growing",
            tmdb_id=123,
            identity=file_identity(self.clip.stat()),
            progress=0.8,
            speed=900000,
        )
        source.scan.return_value = [entry]
        for field, value in (
            ("STATE", settings.state),
            ("settings", settings),
            ("source", None),
            ("extras", [("fixture", source)]),
        ):
            self.enterContext(patch.object(core, field, value))
        self.enterContext(patch.object(tv_library, "_entries", {}))
        self.enterContext(patch.object(streamer.tv_thumbs, "schedule"))
        tv_library.scan(lookup=False)
        server = streamer.DaemonHTTPServer(("127.0.0.1", 0), streamer.Handler)
        self.addCleanup(server.server_close)
        server.manager = manager = streamer.Manager(root, raw_port=server.server_port)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.addCleanup(manager.stop_all)
        result = manager.open(dict(media_type="movie", tmdb_id=123, client="growing", lane="B"))
        for _ in range(16):
            if result["phase"] in ("ready", "error"):
                break
            result = manager.status_poll(dict(sid=result["sid"]))
        self.assertEqual(result["phase"], "ready", result)
        self.assertTrue(result["play"]["progressive"])
        self.assertEqual(result["dl"], dict(progress=0.8, speed=900000, eta=1))
        self.assertIn("set_playback_hints", engine.asked)
        self.assertEqual(result["play"]["mode"], "B")
        engine.complete = reader.complete = True
        source.resolve.return_value = self.clip
        source.scan.return_value = [Entry("example", "Growing", tmdb_id=123, identity=entry.identity)]
        tv_library.scan(lookup=False, only_transfers=True)
        self.assertFalse(tv_library.downloads())
        changed = manager.request("select", dict(sid=result["sid"], lane="A", pos=1, gen=1))
        self.assertEqual(changed["source"], "disk")
        self.assertEqual(changed["play"]["mode"], "A")
        self.assertFalse(changed["play"]["progressive"])
