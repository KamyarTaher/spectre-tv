from dataclasses import replace
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from werkzeug.test import create_environ
from werkzeug.wrappers import Response

from server.app import create_app, create_stream_app, main
from server.config import Settings


class ListenerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.cfg = Settings(root / "movies", root / "series", root / "state")
        env = patch.dict("os.environ", SPECTRE_ALLOWED_HOSTS="")
        env.start()
        self.addCleanup(env.stop)

    def clients(self, **settings):
        app = create_app(replace(self.cfg, **settings))
        manager = app.extensions["streams"]
        self.addCleanup(manager.close)
        return app.test_client(), create_stream_app(manager).test_client()

    def test_loopback_hosts_and_explicit_proxy_names(self):
        with patch.dict("os.environ", SPECTRE_ALLOWED_HOSTS=" tv.example.test, , Media.LAN "):
            clients = self.clients(host="localhost", stream_host="::1")
        for client in clients:
            for host in ("localhost", "LOCALHOST:8092", "127.0.0.1:8093", "[::1]", "[::1]:8092",
                         "tv.example.test:8443", "media.lan"):
                with self.subTest(host=host):
                    response = client.get("/api/health", headers={"Host": host})
                    self.assertEqual(response.status_code, 200)
            for host in ("", "unlisted.test", "localhost.example.test", "localhost:invalid",
                         "localhost:80.example.test", "@localhost", "[::1].example.test"):
                with self.subTest(host=host):
                    # Older Werkzeug cookie jars try to parse the invalid authority themselves.
                    environ = create_environ("/api/health", environ_overrides={"HTTP_HOST": host},
                                             headers={"X-Forwarded-Host": "localhost"})
                    response = Response.from_app(client.application, environ)
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(response.headers["X-Frame-Options"], "DENY")

    def test_each_listener_uses_its_own_bind_address(self):
        for bind, expected in [({}, [403, 403]), ({"host": "192.0.2.1"}, [200, 403]),
                               ({"stream_host": "192.0.2.1"}, [403, 200])]:
            with self.subTest(bind=bind):
                codes = [c.get("/api/health", headers={"Host": "tv.lan"}).status_code
                         for c in self.clients(**bind)]
                self.assertEqual(codes, expected)

    def test_named_hosts_also_protect_a_container_listener(self):
        with patch.dict("os.environ", SPECTRE_ALLOWED_HOSTS="localhost,127.0.0.1"):
            clients = self.clients(host="0.0.0.0", stream_host="0.0.0.0")
        for client in clients:
            for host, code in (("localhost:8092", 200), ("127.0.0.1", 200), ("evil.example.test", 403)):
                self.assertEqual(client.get("/api/health", headers={"Host": host}).status_code, code, host)

    def test_headers_cover_html_worker_and_api(self):
        api, media = self.clients()
        tv = ("default-src 'self'; img-src 'self' https://image.tmdb.org data:; "
              "style-src 'self' 'unsafe-inline'; media-src 'self' blob:; worker-src 'self' blob:; "
              "frame-ancestors 'none'; object-src 'none'; base-uri 'none'")
        worker = "default-src 'none'; script-src 'self'; connect-src 'self'"
        for client, path, policy in [(api, "/tv/", tv), (api, "/tv/index.html", tv),
                                     (api, "/tv/spotlights/worker.js?v=1", worker),
                                     (api, "/tv/tv.js", None), (api, "/api/health", None),
                                     (media, "/api/health", None)]:
            with self.subTest(path=path), client.get(path) as response:
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["X-Frame-Options"], "DENY")
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(response.headers.get("Content-Security-Policy"), policy)

    def test_request_body_limit_on_both_apps(self):
        for client in self.clients():
            response = client.post("/api/tv/stream/open", json={"id": "x" * 16384})
            self.assertEqual(response.status_code, 413)

    def test_mixed_case_worker_policy(self):
        web = self.cfg.state.parent / "static"
        (web / "Spotlights").mkdir(parents=True)
        (web / "Spotlights" / "Worker.js").write_text("/* fixture */")
        api, _ = self.clients(web=web)
        with api.get("/tv/Spotlights/Worker.js") as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Content-Security-Policy"],
                             "default-src 'none'; script-src 'self'; connect-src 'self'")

    def test_media_timeouts_on_both_listeners(self):
        for client in self.clients():
            for error in (TimeoutError(), subprocess.TimeoutExpired("ffprobe", 12)):
                with self.subTest(error=error), patch("server.streamer.Manager.open", side_effect=error):
                    response = client.post("/api/tv/stream/open", json={"id": "fixture"})
                    self.assertEqual(response.status_code, 504)
                    self.assertEqual(response.json, dict(ok=False, error="Media processing timed out"))

    def test_waitress_limits_both_listeners_before_dispatch(self):
        waitress = Mock()
        app = create_app(self.cfg)
        app.extensions["streams"].stopped.set()
        with (patch.dict("sys.modules", waitress=waitress),
              patch("server.app.Settings.from_env", return_value=self.cfg),
              patch("server.app.create_app", return_value=app),
              patch("server.app.signal.signal"), patch("server.app.logging.basicConfig")):
            main()
        self.assertEqual([(c.kwargs["port"], c.kwargs["max_request_body_size"])
                          for c in waitress.create_server.call_args_list], [(8092, 16384), (8093, 16384)])
