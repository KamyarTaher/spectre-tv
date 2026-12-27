"""Read configuration once, when the application is created."""

from dataclasses import dataclass, field
import os
import re
from pathlib import Path


WEB_ROOT = Path(__file__).resolve().parents[1] / "web" / "tv"


LANGUAGE = os.getenv("SPECTRE_LANGUAGE") or "en-US"
if not re.fullmatch("[a-z]{2,3}-[A-Z]{2}", LANGUAGE):
    raise ValueError("Use a language and region such as en-US for SPECTRE_LANGUAGE")
LANG, REGION = LANGUAGE.split("-")


@dataclass(frozen=True)
class Settings:
    movies: Path
    series: Path
    state: Path
    host: str = "127.0.0.1"
    port: int = 8092
    stream_host: str = "127.0.0.1"
    stream_port: int = 8093
    tmdb_key: str = field(default="", repr=False)
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"
    vaapi: str = ""
    scan_interval: int = 300
    web: Path = WEB_ROOT
    local: bool = True
    tmdb: bool = True
    introdb: bool = True
    fillers: bool = True
    trailers: bool = True

    @classmethod
    def from_env(cls):
        def path(key, default):
            return Path(os.getenv(key) or default).expanduser().resolve()

        media = path("SPECTRE_MEDIA_DIR", "media")
        return cls(
            local=os.getenv("SPECTRE_LOCAL", "1") != "0",
            tmdb=os.getenv("SPECTRE_TMDB", "1") != "0",
            introdb=os.getenv("SPECTRE_INTRODB", "1") != "0",
            fillers=os.getenv("SPECTRE_FILLERS", "1") != "0",
            trailers=os.getenv("SPECTRE_TRAILERS", "1") != "0",
            movies=path("MOVIES_DIR", media / "Movies"),
            series=path("SERIES_DIR", media / "Series"),
            state=path("SPECTRE_STATE_DIR", "state"),
            host=os.getenv("SPECTRE_HOST") or "127.0.0.1",
            port=int(os.getenv("SPECTRE_PORT", "8092")),
            stream_port=int(os.getenv("SPECTRE_STREAM_PORT", "8093")),
            tmdb_key=os.getenv("TMDB_API_KEY", "").strip(),
            web=path("SPECTRE_WEB_DIR", WEB_ROOT),
            ffmpeg=os.getenv("FFMPEG", "ffmpeg"),
            ffprobe=os.getenv("FFPROBE", "ffprobe"),
            vaapi=os.getenv("SPECTRE_VAAPI_DEVICE", ""),
            scan_interval=max(0, int(os.getenv("SPECTRE_SCAN_INTERVAL", "300"))),
        )
