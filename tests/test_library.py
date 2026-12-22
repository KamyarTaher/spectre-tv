from dataclasses import replace
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from server.app import create_app
from server.config import Settings
from server.sources import Entry, Source, LocalFolderSource
from server import tv_catalog, tv_segments, tv_stream_media as media
from server.tv_db import PROBE_TTL


def fixture_probe():
    audio = [dict(i=0, codec="aac", label="Stereo", channels=2, default=False),
             dict(i=1, codec="ac3", label="Surround", channels=6, default=True)]
    video = dict(codec_name="hevc", width=3840, height=1600)
    return media.Probe(85.5, video, audio, ((0, 0), (6, 4)), {"intro": tv_segments.window(2, 12, 85.5)})


class LibraryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.cfg = Settings(self.root / "Movies", self.root / "Series", self.root / "data")
        self.source = LocalFolderSource(self.cfg.movies, self.cfg.series)

    def file(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"synthetic scanner entry")
        return path

    def app(self, cfg=None, source=None):
        app = create_app(cfg or self.cfg, source)
        app.testing = True
        self.addCleanup(app.extensions["streams"].close)
        return app

    def test_loopback_and_overrides(self):
        with patch.dict(os.environ, {}, clear=True):
            cfg = Settings.from_env()
            self.assertEqual((cfg.host, cfg.port), ("127.0.0.1", 8092))
            self.assertEqual((cfg.stream_host, cfg.stream_port), ("127.0.0.1", 8093))
            os.environ.update(SPECTRE_MEDIA_DIR=str(self.root), SERIES_DIR=str(self.root / "TV"),
                              SPECTRE_STATE_DIR=str(self.root), SPECTRE_PORT="8100",
                              SPECTRE_STREAM_PORT="8101", TMDB_API_KEY="example")
            cfg = Settings.from_env()
            self.assertEqual((cfg.movies, cfg.series), (self.root / "Movies", self.root / "TV"))
            self.assertEqual((cfg.state, cfg.port, cfg.stream_port), (self.root, 8100, 8101))
            self.assertNotIn("example", repr(cfg))

    def test_filenames_and_order(self):
        self.file("Movies/Folder/Synthetic.Clip.(2012).1080p.MKV")
        self.file("Movies/ignored.txt")
        self.file("Movies/sample.mp4")
        self.file("Movies/.private/clip.mov")
        self.file("Movies/Empty.mp4").write_bytes(b"")
        self.file("Series/Fixture Series/Season 2/E03.mkv")
        self.file("Series/Fixture Series/Season 2/02.Test.mp4")
        self.file("Series/Fixture Series.S02E01.mkv")
        self.file("Series/Fixture Series 2x04.webm")
        self.file("Series/Other/Trailer.mp4")
        entries = list(self.source.scan())
        self.assertEqual(len(entries), 5)
        movie = next(e for e in entries if e.media_type == "movie")
        self.assertEqual((movie.title, movie.year), ("Synthetic Clip", 2012))
        self.assertEqual(self.source.resolve(movie).suffix, ".MKV")
        cards = self.app().extensions["library"].cards()
        self.assertEqual([(c["title"], c["count"]) for c in cards], [("Fixture Series", 4), ("Synthetic Clip", 1)])
        self.assertEqual(cards[0]["episode"], 1)

    def test_a_number_in_a_title_is_not_its_year_and_extras_are_not_films(self):
        for name in ("Movies/Blade Runner 2049.mkv", "Movies/Film (2012) 1920x1080.mkv", "Movies/Film (2012)-trailer.mkv",
                     "Movies/1984 (1956) 2001 edition.mkv", "Movies/Other (2010)/Other (2010).mkv",
                     "Movies/Other (2010)/Extras/Making of.mkv", "Series/Extras/Season 1/Extras S01E01.mkv"):
            self.file(name)
        self.assertEqual({(e.title, e.year, e.media_type) for e in self.source.scan()}, {
            ("Blade Runner 2049", None, "movie"), ("Film", 2012, "movie"), ("1984", 1956, "movie"),
            ("Other", 2010, "movie"), ("Extras", None, "tv")})

    def test_a_typing_error_still_finds_a_title(self):
        self.file("Movies/Synthetic Fixture (2012).mkv")
        self.file("Movies/Another (2013).mkv")
        client = self.app().test_client()
        client.post("/api/tv/scan", json={})
        found = lambda query: [c["title"] for c in client.get("/api/tv/search", query_string={"q": query}).get_json()["results"]]
        self.assertEqual(found("fixtrue"), ["Synthetic Fixture"])
        self.assertEqual(found("synthetic 2012"), ["Synthetic Fixture"])
        self.assertEqual((found("zzzz"), found("fix")), ([], ["Synthetic Fixture"]))

    def test_symlinks_and_disappearing_files(self):
        movie = self.file("Movies/Fixture Series.mkv")
        other = self.file("offsite/example.mkv")
        (movie.parent / "copy.mkv").symlink_to(other)
        (movie.parent / "other").symlink_to(other.parent, target_is_directory=True)
        (entry,) = list(self.source.scan())
        movie.unlink()
        movie.symlink_to(other)
        with self.assertRaises(FileNotFoundError):
            self.source.resolve(entry)
        with self.assertRaises(FileNotFoundError):
            self.source.resolve(Entry("movie/../offsite/example.mkv", "Another"))
        self.assertEqual(list(self.source.scan()), [])

    def test_source_adapter_and_public_ids(self):
        path = self.file("another/hidden.mkv")

        class Alternative(Source):
            def scan(self):
                yield Entry("private-key", "Fixture Series", tmdb_id=91)

            def resolve(self, entry):
                return path

        with self.assertRaises(TypeError):
            Source()
        library = self.app(source=Alternative()).extensions["library"]
        (item,) = library.cards()
        self.assertEqual(item["tmdb_id"], 91)
        self.assertEqual(library.resolve(item["play_id"]), path)
        self.assertNotIn("private-key", json.dumps(item))
        with self.assertRaises(FileNotFoundError):
            library.resolve(str(path))

    def test_adapter_must_return_an_absolute_path(self):
        self.file("Movies/Fixture.mkv")
        library = self.app(source=self.source).extensions["library"]
        key = library.cards()[0]["play_id"]
        for path in (Path("Fixture.mkv"), "Fixture.mkv", None):
            with self.subTest(path=path), patch.object(self.source, "resolve", return_value=path):
                with self.assertRaises(FileNotFoundError):
                    library.resolve(key)

    def test_cache_cannot_override_catalog_or_household_fields(self):
        self.file("Movies/Fixture.mkv")
        library = self.app().extensions["library"]
        original = library.cards()[0]
        allowed = dict(tmdb_id=42, overview="Description", backdrop="/art.jpg", poster="/poster.jpg")
        library.db.cache(original["id"], dict(allowed, id="other", play_id="other", title="Changed",
                                              in_watchlist=True, position=10, episodes=[]), 300)
        reloaded = self.app(replace(self.cfg, tmdb_key="fixture")).extensions["library"]
        self.assertEqual(reloaded.cards(), [{**original, **allowed}])

    @patch("server.tv_routes.preview")
    def test_frame_capacity_timeout_and_release(self, preview):
        self.file("Movies/Fixture.mkv")
        with patch("server.tv_routes.threading.BoundedSemaphore") as semaphore:
            client = self.app().test_client()
        url = "/api/tv/frame/" + client.get("/api/tv/home").json["hero"]["play_id"]
        slots = semaphore.return_value
        slots.acquire.return_value = False
        busy = client.get(url)
        self.assertEqual(busy.status_code, 503)
        self.assertEqual(busy.headers["Cache-Control"], "no-store")
        slots.acquire.assert_called_once_with(timeout=2.0)
        slots.release.assert_not_called()
        preview.assert_not_called()
        slots.acquire.return_value = True
        preview.side_effect = [subprocess.TimeoutExpired("ffmpeg", 8), b"frame"]
        self.assertEqual(client.get(url).status_code, 504)
        self.assertEqual(client.get(url).data, b"frame")
        self.assertEqual(slots.release.call_count, 2)

    @patch("server.tv_routes.preview")
    def test_a_frame_is_made_once_even_across_restarts(self, preview):
        path = self.file("Movies/Fixture.mkv")
        preview.side_effect = [b"frame", media.NoFrame(), b"other"]

        def ask():
            client = self.app().test_client()
            response = client.get("/api/tv/frame/" + client.get("/api/tv/home").json["hero"]["play_id"])
            return response.status_code, response.data[:5]

        self.assertEqual([ask(), ask()], [(200, b"frame")] * 2)
        self.assertEqual(preview.call_count, 1)
        # Another file under the same name, without a picture: asked once, remembered too.
        path.write_bytes(b"another file")
        self.assertEqual([ask()[0], ask()[0]], [404, 404])
        self.assertEqual(preview.call_count, 2)
        path.write_bytes(b"and yet another one")
        self.assertEqual(ask(), (200, b"other"))

    def test_empty_and_rescan(self):
        client = self.app().test_client()
        self.assertEqual(client.get("/api/health").json, {"ok": True})
        self.assertEqual(client.get("/tv/ping").data, b"ok")
        with client.get("/tv/") as response:
            self.assertIn(b'Spectre TV', response.data)
        self.assertIsNone(client.get("/api/tv/home").json["hero"])
        movie = self.file("Movies/Fixture Series.mp4")
        self.assertEqual(client.post("/api/tv/scan", json={}).json["files"], 1)
        self.assertEqual(client.get("/api/tv/home").json["count"], 1)
        movie.unlink()
        self.assertEqual(client.post("/api/tv/scan", json={}).json["files"], 0)

    @patch("server.tv_catalog.requests.get")
    def test_local_bootstrap_search_and_config(self, fetch):
        self.file("Movies/Clip éclairé (2001).mkv")
        client = self.app().test_client()
        page = client.get("/api/tv/bootstrap").json
        self.assertTrue(page["ok"])
        self.assertEqual(page["count"], 1)
        self.assertNotIn(str(self.root), json.dumps(page))
        self.assertFalse(page["config"]["tmdb"])
        self.assertEqual(client.get("/api/tv/search?q=eclaire").json["results"][0]["title"], "Clip éclairé")
        self.assertEqual(client.get("/api/tv/search?q=unknown").json["results"], [])
        self.assertFalse(client.get("/api/tv/config").json["prefs"]["spotlight_sound"])
        self.assertTrue(client.post("/api/tv/config", json={"spotlight_sound": True}).json["prefs"]["spotlight_sound"])
        self.assertEqual(client.post("/api/tv/config", json={"unknown": True}).status_code, 400)
        self.assertEqual(client.post("/api/tv/watchlist", data="").status_code, 400)
        self.assertEqual(client.post("/api/tv/watchlist", json=[]).status_code, 400)
        fetch.assert_not_called()

    @patch("server.tv_catalog.requests.get")
    def test_optional_metadata_cached_without_key_disclosure(self, fetch):
        self.file("Movies/Fixture Series {tmdb-91}.mkv")
        fetch.return_value.json.return_value = {"id": 91, "overview": "A journey.", "backdrop_path": "/art.jpg"}
        cfg = replace(self.cfg, tmdb_key="sample-user-key")
        for _ in range(2):
            app = self.app(cfg)
            tv_catalog.enrich(app.extensions["library"], cfg.tmdb_key, threading.Event())
            page = app.test_client().get("/api/tv/bootstrap").json
            self.assertEqual(page["hero"]["overview"], "A journey.")
            self.assertTrue(page["hero"]["backdrop"].endswith("/art.jpg"))
            self.assertNotIn(cfg.tmdb_key, json.dumps(page))
        # Removing the key also removes all remote artwork references from responses.
        offline = self.app().test_client().get("/api/tv/bootstrap")
        self.assertNotIn("image.tmdb.org", offline.get_data(as_text=True))
        fetch.assert_called_once()
        self.assertTrue(fetch.call_args.args[0].endswith("/movie/91"))

    def test_persistent_list_progress_and_next_episode(self):
        for n in (1, 2):
            self.file(f"Series/Fixture Series/Fixture Series S01E0{n}.mkv")
        client = self.app().test_client()
        item = client.get("/api/tv/bootstrap").json["hero"]
        group, key = item["id"], item["play_id"]
        self.assertNotEqual(key, group)
        client.post("/api/tv/watchlist", json={"id": key, "enabled": True})
        payload = dict(id=key, position=45, duration=150)
        self.assertEqual(client.post("/api/tv/progress", json=payload).status_code, 200)
        client = self.app().test_client()
        self.assertEqual(client.get("/api/tv/progress").json["items"][0]["position"], 45)
        card = client.get("/api/tv/watchlist").json["items"][0]
        self.assertEqual((card["id"], card["position"]), (group, 45))
        client.post("/api/tv/progress", json={**payload, "ended": True})
        detail = client.get("/api/tv/detail/" + group).json["item"]
        self.assertEqual((detail["episode"], detail["position"]), (2, 0))
        self.assertTrue(detail["episodes"][0]["progress"]["ended"])
        client.post("/api/tv/progress", json={**payload, "position": 0})
        self.assertEqual(client.get("/api/tv/progress").json["items"], [])
        result = client.post("/api/tv/watchlist", json={"id": group, "enabled": False})
        self.assertEqual(result.json["items"], [])

    def test_invalid_progress(self):
        self.file("Movies/Fixture Series.mkv")
        client = self.app().test_client()
        key = client.get("/api/tv/home").json["hero"]["id"]
        for pos in (-1, 101, True, None, "bad", float("nan"), float("inf"), 10**350):
            with self.subTest(pos=pos):
                response = client.post("/api/tv/progress", json=dict(id=key, position=pos, duration=100))
                self.assertEqual(response.status_code, 400)
        self.assertEqual(client.post("/api/tv/progress", json={"id": "missing"}).status_code, 404)
        self.assertFalse(client.get("/api/tv/progress").json["items"])

    def test_cached_specs_and_probe_invalidation(self):
        path = self.file("Movies/Fixture.mkv")
        app = self.app()
        library = app.extensions["library"]
        info = fixture_probe()
        expected = dict(resolution="4K", video="HEVC", audio="5.1", duration=85)
        with patch.object(media, "_inspect", return_value=info) as inspect:
            self.assertNotIn("specs", library.cards()[0])
            inspect.assert_not_called()
            self.assertEqual(media.probe(path, db=library.db), info)
            restored = self.app()
            client = restored.test_client()
            with patch.object(restored.extensions["library"].source, "resolve", side_effect=AssertionError):
                item = client.get("/api/tv/home").json["hero"]
                self.assertEqual(item["specs"], expected)
                self.assertEqual(client.get("/api/tv/search?q=fixture").json["results"][0]["specs"], expected)
            with patch.object(restored.extensions["streams"], "preprobe") as warm:
                self.assertEqual(client.get("/api/tv/detail/" + item["id"]).json["item"]["specs"], expected)
                warm.assert_not_called()
            self.assertEqual(media.probe(path, db=restored.extensions["library"].db), info)
            inspect.assert_called_once()

            with patch.object(media, "PROBE_VERSION", media.PROBE_VERSION + 1):
                self.assertNotIn("specs", library.cards()[0])
                media.probe(path, db=library.db)
            self.assertEqual(inspect.call_count, 2)
            before = path.stat()
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
            library.scan()
            self.assertNotIn("specs", library.cards()[0])
            media.probe(path, db=library.db)
            self.assertEqual(inspect.call_count, 3)
            with library.db.connect() as db:
                db.execute("UPDATE probes SET updated=updated-?", (PROBE_TTL,))
            self.assertNotIn("specs", library.cards()[0])
            media.probe(path, db=library.db)
            self.assertEqual(inspect.call_count, 4)

    def test_corrupt_or_unavailable_probe_cache_retries_live(self):
        path = self.file("Movies/Fixture.mkv")
        db = self.app().extensions["library"].db
        info = fixture_probe()
        with patch.object(media, "_inspect", return_value=info) as inspect:
            media.probe(path, db=db)
            for broken in ("{", "null", "{}", json.dumps(dict(vars(info), cues=[[6, 4], [0, 0]])),
                           json.dumps(dict(vars(info), duration=float("nan"))),
                           json.dumps(dict(vars(info), audio=[{"i": -1}]))):
                with self.subTest(value=broken), db.connect() as connection:
                    connection.execute("UPDATE probes SET value=?", (broken,))
                inspect.reset_mock()
                self.assertEqual(media.probe(path, db=db), info)
                self.assertEqual(media.probe(path, db=db), info)
                inspect.assert_called_once()
            with db.connect() as connection:
                connection.execute("UPDATE probes SET specs='{'")
            self.assertFalse(db.probe_specs())
            self.assertEqual(media.probe(path, db=db), info)
            self.assertTrue(db.probe_specs())
            with (patch.object(db, "cached_probe", side_effect=sqlite3.OperationalError),
                  patch.object(db, "cache_probe", side_effect=sqlite3.OperationalError)):
                self.assertEqual(media.probe(path, db=db), info)

    def test_detail_warms_one_title_without_blocking_or_queueing(self):
        first = self.file("Movies/First.mp4")
        self.file("Movies/Second.mp4")
        app = self.app()
        client = app.test_client()
        entered, release = threading.Event(), threading.Event()
        info = media.Probe(75, dict(codec_name="h264", pix_fmt="yuv420p", width=1920, height=1080),
                           [dict(i=0, codec="aac", label="Stereo", channels=2, default=True)], (), {})

        def inspect(*_):
            entered.set()
            release.wait(5)
            return info

        with patch.object(media, "_inspect", side_effect=inspect) as live:
            a, b = client.get("/api/tv/search").json["results"]
            live.assert_not_called()
            try:
                detail = client.get("/api/tv/detail/" + a["id"]).json["item"]
                self.assertNotIn("specs", detail)
                self.assertTrue(entered.wait(3))
                self.assertTrue(app.extensions["streams"].warming[1].daemon)
                for card in (a, b):
                    self.assertEqual(client.get("/api/tv/detail/" + card["id"]).status_code, 200)
                self.assertEqual(live.call_args.args[0], first)
            finally:
                release.set()
            play = client.post("/api/tv/stream/open", json={"id": a["id"]}).json["play"]
            self.assertEqual(play["mode"], "direct")
            self.assertNotIn("next_episode", play)
            cards = client.get("/api/tv/search").json["results"]
            self.assertEqual(cards[0]["specs"], dict(resolution="1080p", video="H.264", audio="2.0", duration=75))
            self.assertNotIn("specs", cards[1])
            live.assert_called_once()

    def test_next_episode_uses_the_selected_id_across_seasons(self):
        paths = [self.file(f"Series/Fixture Series/S{s:02}E{e:02}.mp4") for s, e in ((2, 1), (1, 3), (1, 1))]
        app = self.app()
        client = app.test_client()
        info = media.Probe(75, dict(codec_name="h264", pix_fmt="yuv420p", height=720), [], (), {})
        with patch.object(media, "_inspect", return_value=info):
            for path in paths:
                media.probe(path, db=app.extensions["library"].db)
        item = client.get("/api/tv/home").json["hero"]
        group = client.get("/api/tv/detail/" + item["id"]).json["item"]
        first, current, last = (e["id"] for e in group["episodes"])
        self.assertEqual(group["play_id"], first)
        self.assertEqual(group["next_episode"]["id"], current)
        self.assertEqual(group["specs"]["resolution"], "720p")
        following = dict(id=last, title="Fixture Series", season=2, episode=1)
        detail = client.get("/api/tv/detail/" + current).json["item"]
        self.assertEqual((detail["play_id"], detail["next_episode"]), (current, following))
        play = client.post("/api/tv/stream/open", json={"id": current}).json["play"]
        self.assertEqual(play["next_episode"], following)
        self.assertNotIn("next_episode", client.get("/api/tv/detail/" + last).json["item"])
        self.assertNotIn("next_episode", client.post("/api/tv/stream/open", json={"id": last}).json["play"])

    def test_local_chapters(self):
        rows = [dict(tags={"title": "Opening"}, start_time=3, end_time=15),
                dict(tags={"title": "Credits"}, start_time=90, end_time=115)]
        markers = tv_segments.chapters(rows, 100)
        self.assertEqual((markers["intro"]["start"], markers["outro"]["end"]), (3, 100))
        self.assertIsNone(tv_segments.window(float("nan"), 8, 100))
