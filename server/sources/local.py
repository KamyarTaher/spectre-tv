"""Recursive, read-only movie and series folders."""

import os
from pathlib import Path
import re
import stat

from .base import Entry, Source, file_identity

VIDEO = {".mkv", ".mp4", ".avi", ".m4v", ".webm", ".ts", ".mov", ".m2ts"}
EPISODE = re.compile(r"(?i)(?<![a-z0-9])(?:s(\d{1,2})[ ._-]*e(\d{1,3})|(\d{1,2})x(\d{1,3}))(?!\d)")
EPISODE_ONLY = re.compile(r"(?i)(?<![a-z0-9])(?:ep?|episode|épisode)[ ._-]*(\d{1,4})(?!\d|[pi]\b)")
SEASON = re.compile(r"(?i)(?<![a-z0-9])(?:s|season|saison)[ ._-]*(\d{1,2})(?!\d)")
YEAR = re.compile(r"(?<!\d)((?:19|20)\d\d)(?!\d)")
TMDB = re.compile(r"(?i)\{tmdb-(\d{1,10})\}")


def movie_name(stem):
    years = [m for m in YEAR.finditer(stem) if stem[:m.start()].strip(" ._(-[")]
    year = years[-1] if years else None
    title = stem[:year.start()] if year else re.split(r"(?i)\b(?:[127]\d{2,3}p|4k)\b", stem)[0]
    return re.sub(r"[._]+", " ", title).strip(" -(["), int(year[1]) if year else None


def episode_info(path):
    match = EPISODE.search(path.stem)
    if match:
        return path.stem[:match.start()], int(match[1] or match[3]), int(match[2] or match[4])
    season = SEASON.search(path.parent.as_posix())
    episode = EPISODE_ONLY.search(path.stem) or re.match(r"^(\d{1,3})(?=[ ._-]|$)", path.stem)
    if season and episode:
        return path.stem[:episode.start()], int(season[1]), int(episode[1])
    return None


def describe(kind, relative, modified, identity=None):
    name = relative.stem
    season = episode = 0
    if kind == "tv":
        info = episode_info(relative)
        if not info or not info[2]:
            return None
        name, season, episode = info
        folders = [p for p in relative.parent.parts if not SEASON.fullmatch(p)]
        if folders:
            name = folders[-1]
    tag = TMDB.search(relative.as_posix())
    title, year = movie_name(TMDB.sub("", name))
    if title:
        return Entry(kind + "/" + relative.as_posix(), title, kind, year, season, episode,
                     int(tag[1]) if tag else None, modified, identity)


class LocalFolderSource(Source):
    def __init__(self, movies: Path, series: Path):
        self.roots = {"movie": Path(movies).resolve(), "tv": Path(series).resolve()}

    def resolve(self, entry):
        kind, _, relative = entry.key.partition("/")
        root = self.roots.get(kind)
        if not root or kind != entry.media_type or not relative:
            raise FileNotFoundError
        path = root / relative
        try:
            if (path.suffix.lower() not in VIDEO or not path.is_relative_to(root)
                    or path.resolve(strict=True) != path):
                raise FileNotFoundError
            info = path.stat()
            if not stat.S_ISREG(info.st_mode) or not info.st_size:
                raise FileNotFoundError
        except (OSError, RuntimeError):
            raise FileNotFoundError from None
        return path

    def scan(self):
        for kind, root in self.roots.items():
            for parent, dirs, files in os.walk(root, followlinks=False):
                dirs[:] = sorted(name for name in dirs if not name.startswith("."))
                for name in sorted(files):
                    if (name.startswith(".") or Path(name).suffix.lower() not in VIDEO
                            or re.search(r"(?i)(?:^|[ ._-])sample[ ._-]", name)):
                        continue
                    path = Path(parent) / name
                    try:
                        meta = path.lstat()
                        if not stat.S_ISREG(meta.st_mode) or not meta.st_size:
                            continue
                        relative = path.relative_to(root)
                        relative.as_posix().encode("utf-8")
                        entry = describe(kind, relative, meta.st_mtime, file_identity(meta))
                        if entry:
                            yield entry
                    except (OSError, UnicodeError):
                        continue
