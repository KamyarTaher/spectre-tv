"""Source contract. The browser never supplies a path or an adapter key."""

from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol


def file_identity(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


@dataclass(frozen=True)
class Entry:
    """A stable source key identifies one playable movie, episode or extra of a movie.

    Use the same series title and year for every episode of a show.
    Optional numeric TMDB IDs bypass title matching, even without an API key.
    """

    key: str
    title: str
    media_type: Literal["movie", "tv", "bonus"] = "movie"  # bonus: title and year are those of its movie.
    year: int | None = None
    season: int = 0
    episode: int = 0
    tmdb_id: int | None = None
    modified: float = 0
    identity: tuple[int, int, int, int] | None = None
    progress: float = 1.0  # Fraction of the file present, from 0 to 1.
    speed: int = 0         # Bytes per second.


class PieceFile(Protocol):
    """An open reader implementing the spectre_lt.stream.LtPieceFile interface.

    Playback owns the reader until close. Browsing uses Entry alone.
    """
    size: int

    def blocks_allowed(self) -> bool: ...
    def handed_bytes(self, start_byte: int) -> int: ...

    def read(self, offset: int, length: int, **kwargs) -> bytes: ...
    def close(self) -> None: ...


class Refused(ValueError):
    """Somebody gave a source something it cannot use. The message is for them."""


class Source(ABC):
    """Implement scan and resolve. Scans can overlap playback, so avoid mutable cursors.

    A module named in SPECTRE_SOURCES provides create_source(), which returns one of these or None.
    """

    live = False  # Whether titles come and grow by themselves. Such a source is scanned every few seconds.
    takes_torrents = False  # Whether Settings can add one. The source then has check, add, added and forget, as in spectre_lt.py.

    @abstractmethod
    def scan(self) -> Iterable[Entry]:
        """Enumerate the current snapshot. Each key must be unique and stable."""

    @abstractmethod
    def resolve(self, entry: Entry) -> Path | PieceFile:
        """Return an absolute path or an open piece reader, or raise FileNotFoundError.

        Recheck availability and containment here. Keep the file stable while it plays.
        """

    def pace(self, playing: dict) -> None:
        """Share the network with playback. Empty when nothing plays. Must return at once and never raise."""

    def close(self) -> None:
        """The server stops."""
