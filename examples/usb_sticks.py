"""An example of a source: the films on every USB stick, for as long as it is plugged in.

    SPECTRE_SOURCES=examples.usb_sticks python -m server.app
"""
import os
from pathlib import Path

from server.sources.base import Source, file_identity
from server.sources.local import VIDEO, describe


class UsbSticks(Source):
    live = True    # A stick comes and goes: look again every few seconds.

    def __init__(self, mounts):
        self.mounts = mounts

    def scan(self):
        for path in sorted(self.mounts.glob("*/*")):
            if path.suffix.lower() in VIDEO and path.is_file() and not path.is_symlink():
                info = path.stat()
                name = path.relative_to(self.mounts)
                # The same rules as for the folders: "Film (2012).mkv" has a title and a year.
                if entry := describe("movie", Path(name.name), info.st_mtime, file_identity(info)):
                    yield type(entry)(**{**vars(entry), "key": name.as_posix()})

    def resolve(self, entry):
        path = (self.mounts / entry.key).resolve(strict=True)
        if not path.is_relative_to(self.mounts):
            raise FileNotFoundError
        return path


def create_source():
    """Spectre TV calls this once. Return None when there is nothing to offer."""
    mounts = Path(os.getenv("USB_MOUNTS", "/media")).resolve()
    return UsbSticks(mounts) if mounts.is_dir() else None
