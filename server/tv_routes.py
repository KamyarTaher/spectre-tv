"""Local catalog and shared household preferences."""

import hashlib
import secrets
import subprocess
import threading

from flask import Blueprint, Response, abort, current_app, request

from . import tv_spotlights
from .tv_stream_media import NoFrame, preview
from .streamer import MAX_SESSIONS, json_body, position


def routes(settings, library):
    bp = Blueprint("tv", __name__, url_prefix="/api/tv")
    db = library.db
    frames = threading.BoundedSemaphore(2)

    def config():
        return dict(prefs=db.prefs(), tmdb=bool(settings.tmdb_key),
                    vaapi=bool(settings.vaapi), max_streams=MAX_SESSIONS)

    def home():
        cards = library.cards()
        recent = sorted(cards, key=lambda c: -c["updated"])
        saved = sorted((c for c in cards if c["in_watchlist"]), key=lambda c: -c["saved"])
        rows = [
            dict(id="continue", title="Continue Watching",
                 items=[c for c in recent if c["updated"] and not c["ended"]]),
            dict(id="recent", title="Recently Added", items=sorted(cards, key=lambda c: -c["added"])[:16]),
            dict(id="movies", title="Movies", items=[c for c in cards if c["media_type"] == "movie"]),
            dict(id="series", title="Series", items=[c for c in cards if c["media_type"] == "tv"]),
            dict(id="watchlist", title="My List", items=saved),
        ]
        spotlight, clock = tv_spotlights.select(default=settings.web / "spotlights" / "registry.json")
        hero = None
        if spotlight:
            hero = next((c for c in recent if c["media_type"] == spotlight["media_type"]
                         and c["tmdb_id"] == spotlight["tmdb_id"]), None)
            if not hero:
                spotlight = None
        if not hero and cards:
            hero = (rows[0]["items"] or rows[1]["items"])[0]
        return dict(rows=rows, hero=hero, spotlight=spotlight, clock=clock, count=len(cards))

    @bp.get("/bootstrap")
    def bootstrap():
        return dict(ok=True, config=config(), **home())

    @bp.get("/home")
    def browse():
        return dict(ok=True, **home())

    @bp.get("/search")
    def search():
        query = request.args.get("q", "").strip()
        if len(query) > 200:
            abort(400)
        return dict(ok=True, results=library.search(query))

    @bp.get("/detail/<key>")
    def detail(key):
        item = library.cards(key)[0]
        if "specs" not in item:
            current_app.extensions["streams"].preprobe(item["play_id"])
        return dict(ok=True, item=item)

    @bp.get("/frame/<key>")
    def frame(key):
        path = library.resolve(key)
        stat = path.stat()
        identity = stat.st_ino, stat.st_mtime_ns, stat.st_size
        # Kept on disk: without a TMDB key these are the pictures of the whole library.
        # A changed file gets a new one, and an empty one says that it has no picture.
        kept = settings.state / "frames" / (hashlib.sha256(repr((str(path), identity)).encode()).hexdigest()[:32] + ".jpg")
        try:
            jpeg = kept.read_bytes()
        except FileNotFoundError:
            if not frames.acquire(timeout=2.0):
                abort(503)
            try:
                jpeg = preview(settings.ffmpeg, path, identity)
            except NoFrame:
                jpeg = b""
            except subprocess.TimeoutExpired:
                abort(504)
            finally:
                frames.release()
            kept.parent.mkdir(exist_ok=True)
            partial = kept.with_suffix("." + secrets.token_hex(4))
            partial.write_bytes(jpeg)
            partial.replace(kept)
        if not jpeg:
            abort(404)
        return Response(jpeg, mimetype="image/jpeg")

    @bp.post("/scan")
    def scan():
        json_body()
        files = library.scan()
        library.changed.set()
        return dict(ok=True, files=files)

    @bp.route("/config", methods=["GET", "POST"])
    def configure():
        if request.method == "POST":
            data = json_body()
            if set(data) != {"spotlight_sound"} or type(data["spotlight_sound"]) is not bool:
                abort(400)
            db.prefs(data)
        return dict(ok=True, **config())

    @bp.route("/watchlist", methods=["GET", "POST"])
    def watchlist():
        if request.method == "POST":
            data = json_body()
            if not isinstance(data.get("id"), str) or type(data.get("enabled")) is not bool:
                abort(400)
            db.watch(library.snapshot.group(data["id"]), data["enabled"])
        items = [item for item in library.cards() if item["in_watchlist"]]
        return dict(ok=True, items=sorted(items, key=lambda item: -item["saved"]))

    @bp.route("/progress", methods=["GET", "POST"])
    def progress():
        if request.method == "POST":
            data = json_body()
            key = data.get("id")
            ended = data.get("ended", False)
            if not isinstance(key, str) or type(ended) is not bool:
                abort(400)
            if key not in library.snapshot.entries:
                abort(404)
            pos, duration = position(data.get("position")), position(data.get("duration"))
            if not 0 < duration or pos > duration:
                abort(400)
            db.save(key, pos, duration, ended)
            return dict(ok=True)
        _, states = db.state()
        return dict(ok=True, items=[v for k, v in states.items() if k in library.snapshot.entries])

    return bp
