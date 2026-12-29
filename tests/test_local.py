"""Read-only folder, metadata and source adapter contracts."""

from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from werkzeug.test import create_environ
from werkzeug.wrappers import Response

from server import core, tv_catalog, tv_db, tv_library, tv_segments, tv_trailer
from server.app import create_app
from server.config import Settings
from server.sources import Entry, LocalFolderSource, Source


class LibraryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.enterContext(
            patch.dict(
                os.environ,
                SPECTRE_TORRENTS_DIR="",
                SPECTRE_ALLOWED_HOSTS="",
                SPECTRE_SPOTLIGHTS_ENABLED="0",
            )
        )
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
        return app

    def test_loopback_and_overrides(self):
        with patch.dict(os.environ, {}, clear=True):
            cfg = Settings.from_env()
            self.assertEqual((cfg.host, cfg.port), ("127.0.0.1", 8092))
            self.assertEqual((cfg.stream_host, cfg.stream_port), ("127.0.0.1", 8093))
            os.environ.update(
                SPECTRE_MEDIA_DIR=str(self.root),
                SERIES_DIR=str(self.root / "TV"),
                SPECTRE_STATE_DIR=str(self.root),
                SPECTRE_PORT="8100",
                SPECTRE_STREAM_PORT="8101",
                TMDB_API_KEY="example",
            )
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

        self.app()
        index = tv_library.index()
        self.assertEqual(len(index["items"]), 2)
        self.assertEqual(len(next(iter(index["episodes"].values()))), 4)
        show = next(i for i in index["items"] if i["media_type"] == "tv")
        self.assertEqual(show["target"]["episode_number"], 1)

    def test_a_number_in_a_title_is_not_its_year_and_extras_are_not_films(self):
        for name in (
            "Movies/Blade Runner 2049.mkv",
            "Movies/Film (2012) 1920x1080.mkv",
            "Movies/Film (2012)-trailer.mkv",
            "Movies/1984 (1956) 2001 edition.mkv",
            "Movies/Other (2010)/Other (2010).mkv",
            "Movies/Other (2010)/Extras/Making of.mkv",
            "Series/Extras/Season 1/Extras S01E01.mkv",
        ):
            self.file(name)
        self.assertEqual(
            {(e.title, e.year, e.media_type) for e in self.source.scan()},
            {
                ("Blade Runner 2049", None, "movie"),
                ("Film", 2012, "movie"),
                ("1984", 1956, "movie"),
                ("Other", 2010, "movie"),
                ("Extras", None, "tv"),
                ("Film", 2012, "bonus"),
                ("Other", 2010, "bonus"),
            },
        )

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

        client = self.app(source=Alternative()).test_client()
        item = client.get("/api/tv/home").json["hero"][0]
        self.assertEqual(item["id"], 91)
        self.assertEqual(tv_library.lookup(("movie", 91, 0, 0)), path)
        self.assertNotIn("private-key", json.dumps(item))
        with self.assertRaises(FileNotFoundError):
            tv_library.resolve(str(path))

    def test_adapter_must_return_an_absolute_path(self):
        self.file("Movies/Fixture.mkv")
        self.app(source=self.source)
        for path in (Path("Fixture.mkv"), "Fixture.mkv", None):
            with self.subTest(path=path), patch.object(self.source, "resolve", return_value=path):
                with self.assertRaises(FileNotFoundError):
                    tv_library.resolve("library:movie/Fixture.mkv")

    def clients(self, **settings):
        return [self.app(replace(self.cfg, **settings)).test_client()]

    def test_loopback_hosts_and_explicit_proxy_names(self):
        with patch.dict("os.environ", SPECTRE_ALLOWED_HOSTS=" tv.example.test, , Media.LAN "):
            clients = self.clients(host="localhost", stream_host="::1")
        for client in clients:
            for host in (
                "localhost",
                "LOCALHOST:8092",
                "127.0.0.1:8093",
                "[::1]",
                "[::1]:8092",
                "tv.example.test:8443",
                "media.lan",
            ):
                with self.subTest(host=host):
                    response = client.get("/api/health", headers={"Host": host})
                    self.assertEqual(response.status_code, 200)
            for host in (
                "",
                "unlisted.test",
                "localhost.example.test",
                "localhost:invalid",
                "localhost:80.example.test",
                "@localhost",
                "[::1].example.test",
            ):
                with self.subTest(host=host):
                    # Older Werkzeug cookie jars try to parse the invalid authority themselves.
                    environ = create_environ(
                        "/api/health",
                        environ_overrides={"HTTP_HOST": host},
                        headers={"X-Forwarded-Host": "localhost"},
                    )
                    response = Response.from_app(client.application, environ)
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(response.headers["X-Frame-Options"], "DENY")

    def test_named_hosts_also_protect_a_container_listener(self):
        with patch.dict("os.environ", SPECTRE_ALLOWED_HOSTS="localhost,127.0.0.1"):
            clients = self.clients(host="0.0.0.0", stream_host="0.0.0.0")
        for client in clients:
            for host, code in (("localhost:8092", 200), ("127.0.0.1", 200), ("evil.example.test", 403)):
                self.assertEqual(
                    client.get("/api/health", headers={"Host": host}).status_code, code, host
                )

    def test_an_open_listener_takes_addresses_but_no_unknown_name(self):
        with patch.dict("os.environ", SPECTRE_ALLOWED_HOSTS=""):
            for listener, code in (("0.0.0.0", 200), ("::", 200), ("127.0.0.1", 403)):
                client, = self.clients(host=listener)
                for host, expected in (("192.0.2.10:8092", code), ("[2001:db8::1]:8092", code),
                                       ("evil.example.test", 403), ("192.0.2.10.example.test", 403), ("localhost", 200)):
                    with self.subTest(listener=listener, host=host):
                        self.assertEqual(client.get("/api/health", headers={"Host": host}).status_code, expected)

    def test_headers_cover_html_worker_and_api(self):
        (api,) = self.clients()
        tv = (
            "default-src 'self'; img-src 'self' https://image.tmdb.org data:; "
            "style-src 'self' 'unsafe-inline'; media-src 'self' blob:; worker-src 'self' blob:; "
            "frame-src https://www.youtube.com; frame-ancestors 'none'; object-src 'none'; base-uri 'none'"
        )
        worker = "default-src 'none'; script-src 'self'; connect-src 'self'"
        for client, path, policy in [
            (api, "/tv/", tv),
            (api, "/tv/index.html", tv),
            (api, "/tv/spotlights/worker.js?v=1", worker),
            (api, "/tv/tv.js", None),
            (api, "/api/health", None),
            (api, "/tv/ping", None),
        ]:
            with self.subTest(path=path), client.get(path) as response:
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["X-Frame-Options"], "DENY")
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(response.headers.get("Content-Security-Policy"), policy)

    def test_cross_origin_writes_and_invalid_bodies(self):
        client = self.app().test_client()
        for headers in ({"Origin": "https://other.example"}, {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(client.post("/api/tv/scan", json={}, headers=headers).status_code, 403)
        self.assertEqual(client.post("/api/tv/scan", json={}, headers={"Origin": "null"}).status_code, 403)
        # Without a referrer of its own WebKit calls our page "null" too, and the end of a playback is refused.
        with client.get("/tv/") as page:
            self.assertEqual(page.headers["Referrer-Policy"], "same-origin")
        self.assertEqual(client.post("/api/tv/config", json=["invalid"]).status_code, 400)
        self.assertEqual(client.post("/api/tv/config", json={"key": "a" * 17000}).status_code, 413)

    def test_empty_rescan_persistence_and_offline_tabs(self):
        with patch.object(tv_catalog, "tmdb_get", side_effect=AssertionError("offline")) as remote:
            client = self.app().test_client()
            self.assertEqual(client.get("/api/tv/home").json["rows"], [])
            self.file("Movies/River Run (2019).mkv")
            self.file("Series/Shores/S01E01.webm")
            self.file("Series/Shores/S02E01.webm")
            self.assertEqual(client.post("/api/tv/scan", json={}).json["files"], 3)
            data = client.get("/api/tv/bootstrap").json
            self.assertEqual(data["library_count"], 2)
            self.assertEqual(data["config"]["folders"], {"movies": "Movies", "series": "Series"})
            movie = client.get("/api/tv/home?tab=movies").json["hero"][0]
            series = client.get("/api/tv/home?tab=series").json["hero"][0]
            self.assertEqual((movie["title"], series["title"]), ("River Run", "Shores"))
            self.assertTrue(0 < movie["id"] < 2**53)
            self.assertEqual(client.get("/api/tv/search?q=river").json["results"][0]["id"], movie["id"])
            target = dict(media_type="movie", tmdb_id=movie["id"], title=movie["title"])
            self.assertTrue(client.post("/api/tv/watchlist", json=target).json["in_watchlist"])
            self.assertTrue(client.post("/api/tv/react", json=dict(target, reaction="like")).json["ok"])
            tv_library.save(("tv", series["id"], 1, 1), 500, 500, ended=True)
            client = self.app().test_client()
            data = client.get("/api/tv/home?tab=mylist").json
            self.assertEqual(
                [r["id"] for r in data["rows"]],
                ["my-list", "continue-watching", "loved", "spectre-library"],
            )
            self.assertEqual(data["hero"][0]["id"], movie["id"])
            self.assertEqual(data["rows"][1]["items"][0]["season_number"], 2)
            self.assertNotIn(str(self.root), json.dumps(data))
            remote.assert_not_called()

    def test_catalog_match_unmatched_file_and_absent_title(self):
        self.file("Movies/River Run (2019).mkv")
        self.file("Movies/No Match.mkv")
        client = self.app(replace(self.cfg, tmdb_key="test-fixture")).test_client()
        key = client.get("/api/tv/bootstrap").json["config"]["tmdb"]
        self.assertTrue(key)
        raw = dict(
            id=19,
            title="River Run",
            original_title="River Run",
            release_date="2019-03-10",
            poster_path="/cover.jpg",
            backdrop_path="/art.jpg",
            overview="A river.",
            genre_ids=[12],
        )
        other = dict(
            raw,
            id=47,
            title="Elsewhere",
            tagline="Beyond the river",
            credits={"cast": [{"name": "Alex", "character": "Courier"}]},
            recommendations={"results": [raw]},
            videos={
                "results": [dict(key="test0000001", site="YouTube", type="Trailer", iso_639_1="en")]
            },
        )

        def answer(path, params=None, **kwargs):
            if path == "/movie/47":
                return other
            if path == "/movie/19":
                return raw
            return {"results": [raw] if path == "/search/movie" else [], "total_pages": 1}

        with patch.object(tv_catalog, "tmdb_get", side_effect=answer):
            tv_library.scan()
            items = client.get("/api/tv/home").json["rows"]
            cards = next(r["items"] for r in items if r["id"] == "spectre-library")
            local = next(c for c in cards if c["title"] == "No Match")
            movie = next(c for c in cards if c["id"] == 19)
            self.assertTrue(movie["available"] and movie["poster"].endswith("/cover.jpg"))
            self.assertTrue(client.get(f"/api/tv/detail/movie/{local['id']}").json["item"]["available"])
            missing = client.get("/api/tv/detail/movie/47").json["item"]
            self.assertFalse(missing["available"])
            self.assertEqual(missing["play"]["state"], "unavailable")
            self.assertEqual(missing["trailer_key"], "test0000001")
            self.assertEqual(missing["cast"][0]["character"], "Courier")
            self.assertTrue(missing["similar"][0]["available"])
            self.assertTrue(
                client.post("/api/tv/watchlist", json=dict(media_type="movie", tmdb_id=47)).json[
                    "in_watchlist"
                ]
            )
            self.assertFalse(client.get("/api/tv/home?tab=mylist").json["hero"][0]["available"])

    def test_disabled_modules_make_no_network_requests(self):
        self.file("Movies/Test {tmdb-99}.mkv")
        cfg = replace(
            self.cfg, local=False, tmdb=False, tmdb_key="ignored", introdb=False, trailers=False
        )
        with patch.object(tv_catalog.requests.Session, "request", side_effect=AssertionError) as remote:
            client = self.app(cfg).test_client()
            self.assertFalse(client.get("/api/tv/bootstrap").json["library_count"])
            self.assertFalse(tv_db.get_secret("tmdb_api_key"))
            self.assertFalse(tv_segments.introdb("tt1234567", 1, 1))
            self.assertFalse(tv_trailer.resolve_trailer(["test0000001"])[0])
            remote.assert_not_called()

    def test_progress_has_no_reader_until_play(self):
        source = Mock()
        entry = Entry(
            "fixture", "River Run", tmdb_id=91, identity=(0, 0, 1000, 0), progress=0.4, speed=100
        )
        source.scan.return_value = [entry]
        client = self.app(source=source).test_client()
        for path in ("home", "detail/movie/91", "search?q=river"):
            data = client.get("/api/tv/" + path).json
            card = (data.get("hero") or data.get("results") or [data.get("item")])[0]
            self.assertEqual(card["status"], "downloading")
            self.assertTrue(card["available"])
            self.assertEqual(
                (card["download_progress"], card["download_speed"], card["download_eta"]), (40, 100, 6)
            )
        active = client.get("/api/tv/downloads").json["active"]
        self.assertEqual(active[0]["progress"], 40)
        source.resolve.assert_not_called()
        self.assertIs(tv_library.open_video(("movie", 91, 0, 0)), source.resolve.return_value)
        source.resolve.assert_called_once_with(entry)

    def test_missing_adapter_does_not_hide_local_files(self):
        self.file("Movies/Example.mkv")
        with (
            patch.dict(os.environ, SPECTRE_TORRENTS_DIR=str(self.root / "descriptors")),
            patch.dict("sys.modules", {"server.sources.spectre_lt": None}),
            self.assertLogs("server.core", "WARNING"),
        ):
            client = self.app().test_client()
        self.assertEqual(client.get("/api/tv/bootstrap").json["library_count"], 1)
        self.assertEqual(core.extras, [])

    def test_a_named_module_adds_its_films_and_a_broken_one_only_a_warning(self):
        self.file("Movies/Example.mkv")
        self.file("sticks/blue/Harbor (2020).mkv")
        with (
            patch.dict(os.environ, SPECTRE_SOURCES="examples.usb_sticks, no.such.module", USB_MOUNTS=str(self.root / "sticks")),
            self.assertLogs("server.core", "WARNING") as logs,
        ):
            client = self.app().test_client()
        self.assertEqual(len(logs.output), 1)
        self.assertIn("no.such.module", logs.output[0])
        titles = {c["title"] for r in client.get("/api/tv/home").json["rows"] for c in r["items"]}
        self.assertEqual(titles, {"Example", "Harbor"})
        self.assertEqual(client.get("/api/tv/search?q=harbor").json["results"][0]["year"], 2020)
        (self.root / "sticks/blue/Harbor (2020).mkv").unlink()
        tv_library.scan(lookup=False, only_transfers=True)
        self.assertEqual(client.get("/api/tv/search?q=harbor").json["results"], [])

    def test_a_metadata_outage_keeps_local_playback_and_search(self):
        self.file("Movies/Travel {tmdb-9}.mp4")
        client = self.app(replace(self.cfg, tmdb_key="test-key")).test_client()
        with patch.object(tv_catalog, "tmdb_get", side_effect=RuntimeError("offline")):
            self.assertEqual(client.get("/api/tv/home").json["hero"][0]["id"], 9)
            self.assertTrue(client.get("/api/tv/detail/movie/9").json["item"]["available"])
            self.assertTrue(client.get("/api/tv/search?q=travel").json["results"][0]["available"])

    def test_a_stopped_background_service_is_unhealthy(self):
        app = self.app()
        app.extensions["services"] = [Mock(is_alive=lambda: False)]
        result = app.test_client().get("/api/health")
        self.assertEqual(result.status_code, 503)
        self.assertFalse(result.json["ok"])

    def test_reload_only_the_optional_source_during_an_active_transfer(self):
        self.file("Movies/Available.mkv")
        app = self.app()
        source = Mock()
        source.scan.return_value = [
            Entry(
                "show",
                "A show",
                "tv",
                season=1,
                episode=2,
                tmdb_id=9,
                progress=0.25,
                speed=10,
                identity=(1, 2, 100, 4),
            )
        ]
        with (
            patch.object(core, "extras", [("fixture", source)]),
            patch.object(core.source, "scan", side_effect=AssertionError),
        ):
            tv_library.scan(lookup=False, only_transfers=True)
            api = app.test_client()
            self.assertEqual(api.get("/api/tv/bootstrap").json["library_count"], 2)
            show = api.get("/api/tv/detail/tv/9").json["item"]
            self.assertEqual((show["episode_number"], show["status"]), (2, "downloading"))
            episode = api.get("/api/tv/season/9/1").json["season"]["episodes"][0]
            self.assertEqual((episode["download_progress"], episode["download_eta"]), (25, 7))
            self.assertTrue(episode["available"])
            source.resolve.assert_not_called()
