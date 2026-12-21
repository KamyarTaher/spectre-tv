"""Run with python -m server.app. The two listeners share a single stream manager."""

import logging
import os
import re
import shutil
import signal
import subprocess
import threading

from flask import Flask, abort, redirect, request, send_from_directory
from werkzeug.exceptions import HTTPException

from . import streamer, tv_routes
from .config import Settings
from .sources import LocalFolderSource
from .tv_db import Database
from .tv_library import Library

MAX_BODY_SIZE = 16384
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
TV_CSP = ("default-src 'self'; img-src 'self' https://image.tmdb.org data:; "
          "style-src 'self' 'unsafe-inline'; media-src 'self' blob:; worker-src 'self' blob:; "
          "frame-ancestors 'none'; object-src 'none'; base-uri 'none'")
WORKER_CSP = "default-src 'none'; script-src 'self'; connect-src 'self'"


def install_handlers(app, listener_host):
    app.config["MAX_CONTENT_LENGTH"] = MAX_BODY_SIZE
    names = {name.strip().lower() for name in os.getenv("SPECTRE_ALLOWED_HOSTS", "").split(",") if name.strip()}
    # Naming the accepted hosts turns the check on for every listener, a container's included.
    if names or listener_host.lower() in LOOPBACK_HOSTS:
        allowed = LOOPBACK_HOSTS | names

        @app.before_request
        def check_host():
            # Match the whole authority so only a numeric port can follow a trusted host.
            host = request.headers.get("Host", "").lower()
            match = re.fullmatch(r"(\[[0-9a-f:.]+\]|[a-z0-9_.-]+|::1)(?::[0-9]{1,5})?", host)
            if not match or match[1].strip("[]") not in allowed:
                abort(403)

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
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
        return dict(ok=True)


def create_app(settings=None, source=None):
    settings = settings or Settings.from_env()
    if source is None:
        source = LocalFolderSource(settings.movies, settings.series)
    library = Library(source, Database(settings.state), metadata=bool(settings.tmdb_key))
    manager = streamer.Manager(settings, library)
    app = Flask(__name__, static_folder=None)
    install_handlers(app, settings.host)
    app.extensions.update(library=library, streams=manager)
    app.register_blueprint(tv_routes.routes(settings, library))
    # Same-origin delivery for TVs and WebKit. The media-only listener uses the same sessions.
    app.register_blueprint(streamer.routes(manager))

    @app.get("/")
    def root():
        return redirect("/tv/")

    @app.get("/tv/ping")
    def ping():
        return "ok", {"Content-Type": "text/plain", "Cache-Control": "no-store"}

    @app.get("/tv/")
    @app.get("/tv/<path:filename>")
    def tv(filename="index.html"):
        return send_from_directory(settings.web, filename)

    return app


def create_stream_app(manager):
    app = Flask("spectre.media", static_folder=None)
    install_handlers(app, manager.settings.stream_host)
    app.register_blueprint(streamer.routes(manager))
    return app


def main(source=None):
    from waitress import create_server, wasyncore

    logging.basicConfig(level=logging.INFO)
    settings = Settings.from_env()
    for executable in (settings.ffmpeg, settings.ffprobe):
        if not shutil.which(executable):
            raise SystemExit(f"Missing executable: {executable}")
    app = create_app(settings, source=source)
    manager = app.extensions["streams"]
    library = app.extensions["library"]
    # One event loop owns both sockets. Stop polling before closing any descriptors.
    sockets = {}
    servers = [
        create_server(app, host=settings.host, port=settings.port, threads=12,
                      max_request_body_size=MAX_BODY_SIZE, map=sockets),
        create_server(create_stream_app(manager), host=settings.stream_host, port=settings.stream_port,
                      threads=6, max_request_body_size=MAX_BODY_SIZE, map=sockets),
    ]
    for server in servers:
        server.print_listen("Serving on http://{}:{}")

    def shutdown(*_):
        manager.stopped.set()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    tasks = [
        threading.Thread(target=library.refresh, args=(settings, manager.stopped), daemon=True),
        threading.Thread(target=manager.supervise, daemon=True),
    ]
    try:
        for task in tasks:
            task.start()
        while not manager.stopped.is_set():
            if not sockets or not all(task.is_alive() for task in tasks):
                raise RuntimeError("Media service stopped unexpectedly")
            wasyncore.loop(timeout=.5, map=sockets, count=1)
    finally:
        manager.close()
        library.changed.set()
        for server in servers:
            server.task_dispatcher.shutdown()
        wasyncore.close_all(sockets)


if __name__ == "__main__":
    main()
