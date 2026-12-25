"""Run the TV and media listeners together with python -m server.app."""

from http.client import HTTPConnection, HTTPException as HTTPConnectionError
import ipaddress
import logging
import os
import re
import shutil
import signal
import subprocess
import threading

from flask import Flask, Response, abort, redirect, request, send_from_directory
from werkzeug.exceptions import HTTPException

from . import core, streamer, tv_library, tv_routes, tv_stream_media, tv_thumbs, tv_trailer
from urllib.parse import urlsplit
from .config import Settings
MAX_BODY_SIZE = 16384
TORRENT_BODY_SIZE = 6 * 1024**2    # A torrent file has 4 MiB at most, and a third more in Base64.
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
TV_CSP = ("default-src 'self'; img-src 'self' https://image.tmdb.org data:; "
          "style-src 'self' 'unsafe-inline'; media-src 'self' blob:; worker-src 'self' blob:; "
          "frame-src https://www.youtube.com; frame-ancestors 'none'; object-src 'none'; base-uri 'none'")
WORKER_CSP = "default-src 'none'; script-src 'self'; connect-src 'self'"


def install_handlers(app, listener_host):
    app.config["MAX_CONTENT_LENGTH"] = MAX_BODY_SIZE
    names = {name.strip().lower() for name in os.getenv("SPECTRE_ALLOWED_HOSTS", "").split(",") if name.strip()}
    allowed = LOOPBACK_HOSTS | names
    # A page on the internet can point its own name at this server, never a bare address.
    addresses = listener_host.lower() not in LOOPBACK_HOSTS

    def is_address(name):
        try:
            return bool(ipaddress.ip_address(name))
        except ValueError:
            return False

    @app.before_request
    def check_host():
        # Match the whole authority so only a numeric port can follow a trusted host.
        host = request.headers.get("Host", "").lower()
        match = re.fullmatch(r"(\[[0-9a-f:.]+\]|[a-z0-9_.-]+|::1)(?::[0-9]{1,5})?", host)
        name = match and match[1].strip("[]")
        if not name or not (name in allowed or addresses and is_address(name)):
            abort(403)

    @app.before_request
    def same_origin():
        if request.method == "POST":
            origin = request.headers.get("Origin")
            if request.headers.get("Sec-Fetch-Site") == "cross-site" or (
                origin and urlsplit(origin).netloc.lower() != request.host.lower()
            ):
                abort(403)
            if request.path == "/api/tv/torrents":
                request.max_content_length = TORRENT_BODY_SIZE
            # sendBeacon sends the final playback position as a plain string.
            beacon = request.path == streamer.PREFIX + "stop" and request.mimetype == "text/plain"
            if request.content_length and not isinstance(request.get_json(force=beacon, silent=True), dict):
                abort(400)

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"     # With none at all WebKit names no Origin either.
        if request.path.startswith("/tv/") and response.mimetype == "text/html":
            response.headers["Content-Security-Policy"] = TV_CSP
        elif request.path.lower() == "/tv/spotlights/worker.js":
            response.headers["Content-Security-Policy"] = WORKER_CSP
        if request.path.startswith("/api/tv/frame/") and response.status_code == 200:
            response.headers["Cache-Control"] = "private, max-age=300"
        elif request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(HTTPException)
    def http_error(error):
        return dict(ok=False, error=error.name), error.code

    @app.errorhandler(FileNotFoundError)
    def missing(_):
        return dict(ok=False, error="Title or session unavailable"), 404

    @app.errorhandler(TimeoutError)
    @app.errorhandler(subprocess.TimeoutExpired)
    def timeout(_):
        return dict(ok=False, error="Media processing timed out"), 504

    @app.errorhandler(ValueError)
    def invalid(_):
        return dict(ok=False, error="Invalid input or unsupported media"), 400

    @app.errorhandler(OSError)
    def unavailable(_):
        return dict(ok=False, error="Media service unavailable"), 503

    @app.get("/api/health")
    def health():
        available = all(task.is_alive() for task in app.extensions.get('services', ()))
        return dict(ok=available), 200 if available else 503


def create_app(settings=None, source=None):
    settings = settings or Settings.from_env()
    core.configure(settings, source)
    tv_stream_media.FFMPEG = settings.ffmpeg
    tv_stream_media.FFPROBE = settings.ffprobe
    tv_stream_media.GPU = settings.vaapi
    tv_trailer.ROOT = settings.state / 'trailers'
    tv_thumbs.ROOT = settings.state / 'thumbs'
    tv_library.scan(lookup=False)
    app = Flask(__name__, static_folder=None)
    app.json.ensure_ascii = False
    install_handlers(app, settings.host)
    app.register_blueprint(tv_routes.tv_bp)

    @app.get("/")
    def root():
        return redirect("/tv/")

    @app.get("/tv/ping")
    def ping():
        return "ok", {"Content-Type": "text/plain", "Cache-Control": "no-store"}

    @app.get("/tv/thumbs/<identity>/<name>")
    def thumbnails(identity, name):
        if not re.fullmatch(r"[a-f0-9-]{1,96}", identity) or not re.fullmatch(r"[0-9]{3}\.jpg", name):
            abort(404)
        return send_from_directory(tv_thumbs.ROOT / identity, name)

    @app.route("/api/tv/stream/<path:action>", methods=["GET", "POST"])
    def stream(action):
        # Keep the low-level socket handler for FFmpeg range requests, trickle
        # responses and live trailers. Only the TV routes cross this boundary.
        if not re.fullmatch(r"[A-Za-z0-9_./-]+", action) or ".." in action:
            abort(404)
        port = app.extensions["streams"].raw_port
        conn = HTTPConnection("127.0.0.1", port, timeout=120)
        headers = {"Connection": "close"}
        if "Range" in request.headers:
            headers["Range"] = request.headers["Range"]
        body = request.get_data() if request.method == "POST" else None
        url = streamer.PREFIX + action + "?" + request.query_string.decode("ascii")
        try:
            conn.request(request.method, url, body=body, headers=headers)
            upstream = conn.getresponse()
        except (OSError, HTTPConnectionError):
            conn.close()
            abort(503)
        forwarded = {k: v for k, v in upstream.getheaders()
                     if k.lower() in ("content-type", "content-length", "content-range", "accept-ranges")}

        def parts():
            while chunk := upstream.read1(128 * 1024):
                yield chunk

        response = Response(parts(), status=upstream.status, headers=forwarded)
        response.call_on_close(upstream.close)
        response.call_on_close(conn.close)
        return response

    @app.get("/tv/")
    @app.get("/tv/<path:filename>")
    def tv(filename="index.html"):
        return send_from_directory(settings.web, filename)

    return app


def main(source=None):
    from waitress import create_server, wasyncore

    logging.basicConfig(level=logging.INFO)
    os.umask(0o077)    # What the household watches is nobody else's business on a shared computer.
    settings = Settings.from_env()
    for executable in (settings.ffmpeg, settings.ffprobe):
        if not shutil.which(executable):
            raise SystemExit(f"Missing executable: {executable}")
    app = create_app(settings, source=source)
    media = streamer.DaemonHTTPServer(("127.0.0.1", settings.stream_port), streamer.Handler)
    root = settings.state / "streams"
    root.mkdir(exist_ok=True)
    manager = media.manager = streamer.Manager(root, raw_port=media.server_port, protect=core.pace)
    app.extensions["streams"] = manager
    stopped = manager.shutdown
    if settings.trailers:
        tv_trailer.load()
    core.set_setting("stream_active", None)
    if (settings.state / "library.sqlite3").exists():
        logging.getLogger(__name__).warning(
            "library.sqlite3 comes from an earlier version. It is kept, but its history and watchlist are not carried over.")
    sockets = {}
    servers = [
        create_server(app, host=settings.host, port=settings.port, threads=12,
                      max_request_body_size=TORRENT_BODY_SIZE, map=sockets),    # Flask holds the others to less.
    ]
    for server in servers:
        server.print_listen("Serving on http://{}:{}")

    def shutdown(*_):
        stopped.set()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    tasks = [
        threading.Thread(target=media.serve_forever, name="stream-http", daemon=True),
        threading.Thread(target=manager.supervise, name="stream-supervisor", daemon=True),
        threading.Thread(target=tv_library.refresh, args=(stopped,), daemon=True),
    ]
    if any(extra.live for _, extra in core.extras):
        tasks.append(threading.Thread(target=tv_library.refresh_transfers, args=(stopped,), daemon=True))
    app.extensions["services"] = tasks
    try:
        for task in tasks:
            task.start()
        while not stopped.is_set():
            if not all(server in sockets.values() for server in servers) or not all(task.is_alive() for task in tasks):
                raise RuntimeError("Media service stopped unexpectedly")
            wasyncore.loop(timeout=.5, map=sockets, count=1)
    finally:
        stopped.set()
        tv_library.changed.set()
        tv_thumbs.stop()
        for _, extra in core.extras:
            extra.close()
        manager.stop_all()
        if tasks[0].is_alive():
            media.shutdown()
        media.server_close()
        for server in servers:
            server.task_dispatcher.shutdown()
        wasyncore.close_all(sockets)


if __name__ == "__main__":
    main()
