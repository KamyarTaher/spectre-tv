# Spectre TV

Spectre TV plays a local movie and series library in a browser, an LG webOS launcher or a small Swift WebKit app for macOS. It serves one household, with a shared watchlist, shared playback history and a limit of two concurrent streams.

The catalog works offline with filenames and frames from your videos. An optional TMDB key adds artwork and summaries. The repository contains no movies or ready-made Spotlight scenes.

![Spectre TV Home with ambient 3D hero stage and media spec badges](docs/screenshots/home.webp)
![Spectre TV Cinema Player with chapter Skip Intro and keyboard shortcuts](docs/screenshots/player.webp)

*Screenshots show a local demo library featuring an excerpt of [Tears of Steel](https://mango.blender.org/about/) © Blender Foundation ([CC BY 3.0](https://creativecommons.org/licenses/by/3.0/)) alongside generated gradient test clips.*

## Quick start

Organize your files under a common directory. The default is `./media`.

```text
media/
  Movies/
    Synthetic Clip (2012).mkv
  Series/
    Fixture Series/
      Season 01/
        Fixture Series S01E01.mp4
        Fixture Series S01E02.mp4
```

The scanner skips hidden entries, symbolic links, empty files and samples. It recognizes `S01E02`, `1x02` and `Season 01/E02`. Add `{tmdb-123}` to a movie filename or series directory to specify a TMDB ID. Use your title's actual ID.

### Docker Compose

From the repository root, with a recent Docker Compose installation, run

```sh
mkdir -p media/Movies media/Series
docker compose up --build -d --wait
```

Open [Spectre TV](http://127.0.0.1:8092/tv/). To use another library, set `SPECTRE_MEDIA_DIR` to its absolute path before starting Compose. The container runs as UID 10001 and needs read access. Compose mounts media read-only and stores SQLite and temporary stream files in the `state` volume. Use `docker compose down` to stop the service while retaining that volume.

### Python

Use Python 3.11 or newer on macOS or Linux. Install FFmpeg 5.1 or newer and the matching FFprobe with H.264, AAC and libx264 support. Playback uses `-readrate` to limit how fast FFmpeg reads ahead. From the repository root, run

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
mkdir -p media/Movies media/Series
python -m server.app
```

Open [the TV interface](http://127.0.0.1:8092/tv/). Use **Settings → Scan library** after adding files. The scanner also runs at startup and every five minutes by default. Reload Home to see new files or updated art.

## Network and configuration

Spectre TV has no account system. Anyone who can reach it can play the library and change shared history. Keep it on a trusted network. The Python defaults bind both listeners to loopback. Compose publishes only `127.0.0.1:8092:8092`. Inside the container the API listens on the Docker bridge so port forwarding works. The media-only port stays internal.

A TV cannot reach the server through the TV's own loopback address. For a second device, explicitly configure a trusted LAN interface or a private reverse proxy on the server. Forward the entire origin, including `/tv/` and `/api/`. Only the API listener is needed. Never expose the service directly to the internet.

Each Python listener bound to loopback accepts the HTTP `Host` names `127.0.0.1`, `localhost` and `::1`. If a private reverse proxy forwards a LAN hostname, set `SPECTRE_ALLOWED_HOSTS=tv.home.arpa,media.home.arpa` before starting the server. Use exact names without schemes, ports or paths. This setting leaves the bind addresses unchanged. It also turns the check on for a listener bound to another address: Compose sets it to `localhost,127.0.0.1`.

| Environment variable | Python default | Purpose |
| --- | --- | --- |
| `SPECTRE_MEDIA_DIR` | `./media` | Parent of Movies and Series |
| `MOVIES_DIR`, `SERIES_DIR` | `Movies`, `Series` under the media root | Override each directory independently |
| `SPECTRE_STATE_DIR` | `./state` | Writable SQLite and stream workspace |
| `SPECTRE_HOST`, `SPECTRE_PORT` | `127.0.0.1`, `8092` | Web UI, API and same-origin playback |
| `SPECTRE_STREAM_HOST`, `SPECTRE_STREAM_PORT` | `127.0.0.1`, `8093` | Media-only listener sharing the same sessions |
| `SPECTRE_ALLOWED_HOSTS` | unset (`localhost,127.0.0.1` in Compose) | Comma-separated Host names accepted besides the loopback ones |
| `SPECTRE_SCAN_INTERVAL` | `300` | Seconds between scans. Set to `0` for startup and manual scans only |
| `FFMPEG`, `FFPROBE` | `ffmpeg`, `ffprobe` | Executable names or paths |
| `SPECTRE_VAAPI_DEVICE` | unset | Optional Linux render device |
| `TMDB_API_KEY` | unset | Your TMDB v3 API key |
| `SPECTRE_WEB_DIR` | `web/tv` in this repository | Alternate static UI root |
| `SPECTRE_SPOTLIGHTS_REGISTRY` | `spotlights/registry.json` under the UI root | Absolute path to a published registry |
| `SPECTRE_SPOTLIGHTS_ENABLED` | enabled | Set to `0` to disable Spotlights |

Compose passes through `TMDB_API_KEY` and `SPECTRE_SCAN_INTERVAL` and uses `SPECTRE_MEDIA_DIR` as the host mount. Set additional container variables in [docker-compose.yml](docker-compose.yml).

## Playback

Compatible H.264 MP4 files play directly with HTTP byte ranges. Indexed H.264 Matroska files can be remuxed into HLS without re-encoding the video. The server reads Matroska cues, caches probe and cue metadata in SQLite (invalidated automatically when a file changes), pre-probes titles in the background when you open Details, builds a keyframe-aligned playlist and restarts FFmpeg at a distant cut on seek. Compatible HEVC clients can request fragmented MP4. Other files use H.264 transcoding up to 1080p. Seek time depends on the index, keyframe spacing, storage and decoder.

One limit to know before you start: **subtitles are not supported yet**, neither embedded tracks nor `.srt` files beside a film. HDR video that has to be transcoded is converted to ordinary colours when FFmpeg has the `zscale` filter (most Linux packages and the Docker image) or is version 8 or newer. An older build without it still plays the film, but pale.

Software transcoding is the default. For Intel VAAPI on Linux, set `SPECTRE_VAAPI_DEVICE=/dev/dri/renderD128` and grant the service access to that device. In Compose, enable the commented device, render group and environment entries, then set `RENDER_GID=$(stat -c %g /dev/dri/renderD128)` in the environment. The image includes the Intel media driver on amd64. If hardware encoding fails, unset the device and restart.

The TV UI supports pointer input, arrow keys, Enter and Escape or Back. Press `/` to search. Series details group episodes by season tabs with watched markers. During playback, Space toggles play and pause, `←`/`→` seek ten seconds, `F` toggles fullscreen, and Matroska chapters surface **Skip Intro / Recap / Credits** and **Next Episode** prompts automatically. Audio selection appears when more than one track is present.

## Launchers

- **macOS** requires the macOS 13.3 or newer SDK and the Swift command-line tools. Run `bash macos/build.sh`, then open `macos/build/Spectre TV.app`. The Swift shell uses the system WebKit framework. Budget roughly 280 KB for the executable, excluding icons. The tested arm64 build was 238 KB. The default `CODESIGN_ID=-` signs ad hoc. Set `OUT_DIR` to change the output directory.
- On first launch, enter the server address. **Spectre TV → Server → Change Server** updates the saved address in UserDefaults. `SPECTRE_SERVER_URL` overrides the saved value at launch. Use an HTTP or HTTPS origin including the port when needed.
- **LG webOS** uses `python3 webos/build_ipk.py` to create `webos/build/spectre-tv.ipk`. Install that package on a developer-enabled TV. Enter the server origin and choose **Connect**. The launcher remembers a working address. Press a key during the next launch to edit it.

## Source adapters

[Source](server/sources/base.py) has two methods. `scan()` yields one `Entry` per playable file. `resolve(entry)` returns an absolute local `Path` after rechecking availability and access. The web client sees an opaque ID. Only entries in the current snapshot can be resolved. Keep keys stable to retain watch history. Use the same title and year across a show's episodes.

For example, save this as a separate Python entry point beside the `server` directory and pass the path of a file you own.

```python
from pathlib import Path
import sys

from server.app import main
from server.sources import Entry, Source


class SingleMovie(Source):
    def __init__(self, path):
        self.path = path.resolve(strict=True)

    def scan(self):
        if self.path.is_file():
            yield Entry(key=self.path.name, title=self.path.stem)

    def resolve(self, entry):
        if entry.key != self.path.name or not self.path.is_file():
            raise FileNotFoundError
        return self.path


main(source=SingleMovie(Path(sys.argv[1])))
```

See [LocalFolderSource](server/sources/local.py) for folder traversal, containment checks and episode parsing.

## 3D Spotlights & Ambient Hero Stage

Out of the box, the Home hero runs a lightweight procedural 3D `OffscreenCanvas` ambient stage (aurora ribbons and parallax bokeh in a dedicated worker, with a 2D fallback). It pauses automatically when hidden, during playback, or under `prefers-reduced-motion`, can be toggled under **Settings → Playback**, and yields whenever a scheduled Spotlight is active.

The Home and Details views can also load a scheduled scene for a matching local title. A module worker draws on OffscreenCanvas or updates decorative layers. The UI owns timing, audio and input. It falls back to static art when motion is reduced or unsupported.

The [registry](web/tv/spotlights/registry.json) starts empty. To author a scene, install the development dependencies below, then run `python scripts/spotlight.py new --help`. Replace the draft in `scene.js`, style it in `scene.css` and set `enabled` in its manifest. The [scene types](web/tv/types.d.ts) document the worker API. Optional audio can be prepared from your own file with `python scripts/spotlight.py audio SLUG --source PATH`.

Use `python scripts/spotlight.py build-registry` to validate and publish locally. Author only trusted code and assets. Rebuild the Docker image after updating the UI or scenes.

## Verification

Use Node.js 22 or newer and the Python environment above. The Spotlight audio test also needs an FFmpeg build with libmp3lame. All media tests generate synthetic video and audio in temporary directories.

```sh
python -m pip install -r requirements-dev.txt
npm ci --ignore-scripts
python -m unittest discover -s tests
ruff check --select F,E9 server scripts tests
node --test tests/ui.test.mjs
npm run typecheck
python scripts/spotlight.py validate --published
```

See [Contributing](CONTRIBUTING.md) for review requirements and [Security](SECURITY.md) for the threat model and private reporting instructions.

## Credits and license

This product uses the TMDB API but is not endorsed or certified by TMDB. Enabling metadata sends title queries or IDs to [TMDB](https://www.themoviedb.org/) and loads images from its image service. The API key stays on the server. Disable it by removing the key and restarting. If you enable TMDB metadata in a shared or public deployment, follow [TMDB's attribution requirements](https://developer.themoviedb.org/docs/faq) (including displaying an official TMDB logo alongside the disclaimer).

Spectre TV is released under the [MIT License](LICENSE). The bundled unmodified HLS.js light build (`web/tv/vendor/hls.light.min.js`, v1.6.15) retains its upstream [license](web/tv/vendor/hls.LICENSE) and full [third-party licenses and notices](web/tv/vendor/THIRD_PARTY_NOTICES.txt) (complete Apache License 2.0 text, `eventemitter3` MIT license, `url-toolkit`, and `@svta/common-media-library` notices). Building the Docker image installs Debian's packaged `ffmpeg`; review [FFmpeg licensing guidance](https://www.ffmpeg.org/legal.html) before redistributing built container images.
