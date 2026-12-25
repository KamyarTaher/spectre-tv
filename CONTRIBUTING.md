# Contributing to Spectre TV

## Scope and non-goals

Contributions should improve playback, accessibility, launchers or catalog features for a local household library. Custom [Source adapters](server/sources/base.py) must expose stable keys and resolve them to absolute local paths or open piece readers. Recheck availability and containment at playback time.

Keep external media discovery services, indexers and unlicensed media out of the repository. Use plain JavaScript modules and CSS. Frontend frameworks, bundlers, `backdrop-filter` and `:has()` are out of scope. Animate only `transform` and `opacity`.

## Setup and checks

Use Python 3.11 or 3.12, Node.js 22 and FFmpeg 6.1 or newer with FFprobe, libx264, AAC and libmp3lame. From the repository root, run

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
npm ci --ignore-scripts
ruff check --select F,E9 server scripts tests
python -m unittest discover -s tests -v
npm test
npm run typecheck
python scripts/spotlight.py validate --published
python3 webos/build_ipk.py
```

Tests that use the public piece reader run when the optional spectre-lt client is installed. The fixtures use a local simulated daemon.

For launcher changes on macOS, run `bash macos/build.sh`. For the Android TV app, run `./gradlew testDebugUnitTest lintDebug assembleDebug` in `androidtv`. It needs Java 21 and the Android SDK. For container changes, follow the [Compose quick start](README.md#docker-compose) and check `http://127.0.0.1:8092/api/health`.

## Pull requests

Describe the problem, the change and how you tested it. Add a regression test for bug fixes. Use synthetic fixtures or Creative Commons (CC) fixtures licensed for redistribution. Document the source, license and required attribution for any CC asset. Keep private paths, credentials, watch history, personal details and generated builds out of patches and screenshots.

Treat Spotlight scenes as trusted executable code. Review the entire module, stylesheet, manifest and assets before running a contributed package locally or publishing it. The validator executes scene code. Check asset provenance, network access, resource limits and cleanup by hand. Keep scenes within the documented [worker API](web/tv/types.d.ts). After review, run `python scripts/spotlight.py build-registry`, inspect the registry diff and repeat validation.

Report security concerns privately using [SECURITY.md](SECURITY.md).
