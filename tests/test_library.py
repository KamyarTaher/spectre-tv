from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from server.app import create_app
from server.config import Settings
from server.sources import Entry, Source, LocalFolderSource
from server import tv_catalog, tv_segments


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

    def test_local_chapters(self):
        rows = [dict(tags={"title": "Opening"}, start_time=3, end_time=15),
                dict(tags={"title": "Credits"}, start_time=90, end_time=115)]
        markers = tv_segments.chapters(rows, 100)
        self.assertEqual((markers["intro"]["start"], markers["outro"]["end"]), (3, 100))
        self.assertIsNone(tv_segments.window(float("nan"), 8, 100))
