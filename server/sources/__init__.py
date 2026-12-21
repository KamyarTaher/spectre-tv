"""A source enumerates playable entries and resolves them on demand."""

from .base import Entry, Source
from .local import LocalFolderSource

__all__ = ["Entry", "Source", "LocalFolderSource"]
