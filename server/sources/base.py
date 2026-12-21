"""Source contract. The browser never supplies a path or an adapter key."""

from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


def file_identity(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


@dataclass(frozen=True)
class Entry:
    """A stable source key identifies one playable movie or episode.

    Use the same series title and year for every episode of a show.
    Optional numeric TMDB IDs bypass title matching, even without an API key.
    """

    key: str
    title: str
    media_type: Literal["movie", "tv"] = "movie"
    year: int | None = None
    season: int = 0
    episode: int = 0
    tmdb_id: int | None = None
    modified: float = 0
    identity: tuple[int, int, int, int] | None = None


class Source(ABC):
    """Implement both methods. Scans can overlap playback, so avoid mutable cursors."""

    @abstractmethod
    def scan(self) -> Iterable[Entry]:
        """Enumerate the current snapshot. Each key must be unique and stable."""

    @abstractmethod
    def resolve(self, entry: Entry) -> Path:
        """Return a trusted, absolute local path, or raise FileNotFoundError.

        Recheck availability and containment here. Keep the file stable while it plays.
        """
