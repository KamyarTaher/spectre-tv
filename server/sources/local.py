"""Recursive, read-only movie and series folders."""

from datetime import date
import os
from pathlib import Path
import re
import stat
import zlib

from .. import tv_cuts
from .base import Entry, Source, file_identity

VIDEO = {".mkv", ".mp4", ".avi", ".m4v", ".webm", ".ts", ".mov", ".m2ts"}
EPISODE = re.compile(r"(?i)(?<![a-z0-9])(?:s(\d{1,2})[ ._-]*e(\d{1,3})|(\d{1,2})x(\d{1,3}))(?!\d)")
EPISODE_ONLY = re.compile(r"(?i)(?<![a-z0-9])(?:ep?|episode)[ ._-]*(\d{1,4})(?!\d|[pi]\b)")
SEASON = re.compile(r"(?i)(?<![a-z0-9])(?:s|season)[ ._-]*(\d{1,2})(?!\d)")
YEAR = re.compile(r"(?<!\d)((?:19|20)\d\d)(?!\d|x\d)")
# The usual names of what comes with a film: "Film (2012)-trailer.mkv", "Film (2012)/Extras/".
EXTRA = re.compile(r"(?i)-(?:trailer|featurette|behindthescenes|deleted|interview|scene|short)$")
EXTRA_FOLDERS = {"extras", "featurettes", "trailers", "interviews", "behind the scenes", "deleted scenes"}
TMDB = re.compile(r"(?i)\{tmdb-(\d{1,10})\}")


def movie_name(stem):
    years = [m for m in YEAR.finditer(stem)
             if stem[:m.start()].strip(" ._(-[") and int(m[1]) <= date.today().year + 1]
    bracketed = [m for m in years if stem[m.start() - 1] in "(["]
    year = (bracketed or years or [None])[-1]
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


def extra_of(relative):
    """(film, title, section) when this file comes with a film: a trailer, a making-of, a disc of extras. Else None."""
    folders = relative.parts[:-1]
    at = next((i for i, name in enumerate(folders) if i and name.casefold() in EXTRA_FOLDERS), None)
    suffix = EXTRA.search(relative.stem)
    disc = folders[0] if folders else relative.stem
    if at is None and not suffix and tv_cuts.tagged(disc) != tv_cuts.BONUS:
        return None
    title = relative.stem[:suffix.start()] if suffix else relative.stem
    if at is not None:
        film, section = folders[at - 1], folders[at:]
        section = section[1:] if section[0].casefold() == "extras" else section
    elif suffix:
        film, section = folders[-1] if folders else title, ()
        if movie_name(TMDB.sub("", title)) == movie_name(TMDB.sub("", film)) or title == film:
            title = suffix[0][1:].replace("behindthescenes", "behind the scenes").replace("deleted", "deleted scene").capitalize()
    else:
        film, section = re.sub(r"(?i)[ ._-]*\bbonus\b", "", disc), folders[1:]
        if folders and movie_name(TMDB.sub("", title)) == movie_name(TMDB.sub("", film)) and movie_name(film)[1]:
            return None     # The film itself, kept together with its extras.
        title = "Extras" if len(relative.parts) == 1 else title
    title = title if " " in title else re.sub(r"[._]+", " ", title)
    return film, title.strip(), " · ".join(section)


def describe_extra(relative, modified, identity=None):
    film, title, section = extra_of(relative)
    tag = TMDB.search(relative.as_posix())
    name, year = movie_name(TMDB.sub("", film))
    # Numbered by what it is called, so that a better copy keeps its position.
    number = zlib.crc32(f"{section}/{title}".casefold().encode()) & 0x7FFFFFFF or 1
    if name:
        return Entry("bonus/" + relative.as_posix(), name, "bonus", year, 0, number, int(tag[1]) if tag else None,
                     modified, identity)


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
        root = self.roots.get("movie" if kind == "bonus" else kind)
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
                # A series may itself be called Extras: only skip that folder inside a title.
                inside = Path(parent) != root
                dirs[:] = sorted(name for name in dirs if not name.startswith(".")
                                 and not (kind == "tv" and inside and name.casefold() in EXTRA_FOLDERS))
                for name in sorted(files):
                    if (name.startswith(".") or Path(name).suffix.lower() not in VIDEO
                            or (kind == "tv" and EXTRA.search(Path(name).stem))
                            or re.search(r"(?i)(?:^|[ ._-])sample[ ._-]", name)):
                        continue
                    path = Path(parent) / name
                    try:
                        meta = path.lstat()
                        if not stat.S_ISREG(meta.st_mode) or not meta.st_size:
                            continue
                        relative = path.relative_to(root)
                        relative.as_posix().encode("utf-8")
                        extra = kind == "movie" and extra_of(relative)
                        entry = (describe_extra(relative, meta.st_mtime, file_identity(meta)) if extra
                                 else describe(kind, relative, meta.st_mtime, file_identity(meta)))
                        if entry:
                            yield entry
                    except (OSError, UnicodeError):
                        continue
