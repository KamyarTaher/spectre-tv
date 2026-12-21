"""Optional TMDB enrichment for titles already present in the library."""

import logging
import re
import sqlite3
import time

import requests

API = "https://api.themoviedb.org/3"
IMAGE = "https://image.tmdb.org/t/p"
log = logging.getLogger(__name__)


def artwork(value, size):
    if isinstance(value, str) and re.fullmatch(r"/[\w-]+\.(jpg|png|webp)", value):
        return f"{IMAGE}/{size}{value}"


def lookup(entry, key):
    kind = entry.media_type
    params = {"api_key": key, "language": "en-US"}
    if entry.tmdb_id:
        route = f"{kind}/{entry.tmdb_id}"
    else:
        route = f"search/{kind}"
        params["query"] = entry.title
        if entry.year:
            params["year" if kind == "movie" else "first_air_date_year"] = entry.year
    response = requests.get(f"{API}/{route}", params=params, timeout=(3, 6), allow_redirects=False)
    response.raise_for_status()
    data = response.json()
    if not entry.tmdb_id:
        if not data.get("results"):
            return {}
        data = data["results"][0]
    return dict(tmdb_id=int(data["id"]), overview=str(data.get("overview") or "")[:1200],
                backdrop=artwork(data.get("backdrop_path"), "w1280"),
                poster=artwork(data.get("poster_path"), "w342"))


def enrich(library, key, stop):
    """One background worker. Keep stale art on errors and never log a request URL."""
    for group, members in library.snapshot.groups.items():
        if stop.is_set():
            return
        if library.metadata.get(group, ({}, 0))[1] > time.time():
            continue
        try:
            data = lookup(members[0][1], key)
            ttl = 7 * 86400 if data else 86400
            library.db.cache(group, data, ttl)
            library.metadata[group] = data, time.time() + ttl
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error):
            log.warning("TMDB unavailable. Will retry on the next refresh.")
            return
        if stop.wait(0.25):
            return
