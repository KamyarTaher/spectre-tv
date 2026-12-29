# Spectre TV

Spectre TV plays films and series you already have. Point it at two folders and open the TV page in a browser. You can browse with a remote, resume an episode, keep a watchlist and change audio or subtitles during playback. Everyone who uses this server shares the same library and history.

![Home](docs/screenshots/home.webp)
![Player with subtitles](docs/screenshots/player.webp)

Spectre includes no films. It works offline with file names and pictures taken from your videos. An optional TMDB key adds artwork, credits, recommendations, search suggestions and upcoming titles. You can save a title you discover there. Play appears only when a source has the film or episode.

## Quick start

Use Linux or macOS, Python 3.11 or newer, and FFmpeg and FFprobe 6.1 or newer. Choose an FFmpeg build with libx264 and AAC. Run these commands from the repository root.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
mkdir -p media/Movies media/Series
python -m server.app
```

Open [Spectre TV](http://127.0.0.1:8092/tv/). Add your videos to the folders and select **Scan** in Settings. If your files are already elsewhere, set `MOVIES_DIR` and `SERIES_DIR` before starting the server. No need to move or copy them.

```sh
MOVIES_DIR="/path/to/films" SERIES_DIR="/path/to/shows" python -m server.app
```

The server reads your videos in place. It keeps its index, watch history, preferences, cached artwork, trailers and temporary video segments under `state/`. Give the server write access to that directory and keep it outside the media folders.

## Naming your files

```text
media/
  Movies/
    Big Buck Bunny (2008).mp4
    Big Buck Bunny (2008).en.srt
    Big Buck Bunny (2008).es.forced.srt
  Series/
    Example Show (2024)/
      Season 01/
        Example Show S01E01.mkv
        Example Show S01E02.mkv
```

The scanner recognizes MP4, M4V, MKV, WebM, MOV, AVI, TS and M2TS. Use `S01E02`, `1x02` or a numbered episode in a season folder. A year helps distinguish remakes. To choose an exact TMDB match, add a tag such as `{tmdb-12345}` to the movie name or show folder. Hidden files, symbolic links, empty files and samples are skipped.

What comes with a film has an Extras button of its own on the film's page, apart from the cuts, and each video keeps its own position. Put it in a folder of the film called `Extras`, `Featurettes`, `Trailers`, `Interviews`, `Behind the Scenes` or `Deleted Scenes`, or end the file name with `-trailer`, `-featurette`, `-behindthescenes`, `-deleted`, `-interview`, `-scene` or `-short`. A folder with `BONUS` after the year works too. Extras never show among your films or in Continue Watching.

Keep several cuts of a film side by side: `Film (2014).mkv` and `Film (2014) Extended.mkv`. Once TMDB has matched the film, or with the same `{tmdb-12345}` tag, its page lets you choose, and Resume goes on in the cut you were watching. Theatrical, Extended, Director's Cut, Unrated, Final Cut, Ultimate Cut, Special Edition and named cuts such as "Rogue Cut" are recognized after the year, also written as `{edition-Final Cut}`.

Keep SRT, WebVTT, ASS or SSA subtitles next to the film or episode. Use the same base name, optionally followed by a language code and `.forced` or `.sdh`. A plain `Film.srt` works too. Spectre reads UTF-8, UTF-16 with a byte order mark and older Windows-1252 files. Text is converted to WebVTT. Subtitles stored inside the film as pictures (Blu-ray, DVD, broadcast) are shown as they are, without touching the video. Advanced ASS styling, and picture subtitles in a file of their own, are unsupported.

## Docker Compose

Create the two media folders above, or set `SPECTRE_MEDIA_DIR` to a directory containing `Movies` and `Series`. Then run

```sh
docker compose up --build
```

Visit [the TV page](http://127.0.0.1:8092/tv/). Compose mounts the library read-only and saves state in a named volume. The container runs as user 10001, who needs to be able to read your videos. Only the TV port is published on the host, on loopback. Use `docker compose down` to stop it.

## On your television

**Android TV and Google TV.** Download [spectre-tv-android.apk](https://github.com/KamyarTaher/spectre-tv/releases/latest/download/spectre-tv-android.apk) on the television, for example with the free Downloader app, and allow the installation when Android asks. At the first start, enter the address of your server, such as `192.168.1.20:8092`. The app plays a film as it is when the television can decode it. Otherwise the server converts the sound or the film.

So far the app has run on Android's television emulators only. HDR, Dolby Vision, 4K and surround sound over HDMI have not been tested on a real television. If you try them, please [say how it went](https://github.com/KamyarTaher/spectre-tv/issues).

**LG webOS.** The [webOS launcher](webos/) opens the same page.

The television has to reach the server. Read [Security](SECURITY.md) before you change `SPECTRE_HOST`. Use the address in numbers, or add the name to `SPECTRE_ALLOWED_HOSTS`.

## Settings

The TV settings control the opening sound, next episode, preferred audio and subtitle languages, and subtitle size. Audio defaults to the original track when tagged, then the file default. Subtitles start off. A track you choose for a series is remembered across its episodes.

You can also enter or clear a TMDB key and see the names of your folders. The key is saved in a file readable by the server user only. An environment key takes precedence. Set folder paths on the server.

| Environment variable | Default | Purpose |
| --- | --- | --- |
| `SPECTRE_MEDIA_DIR` | `media` | Parent of the two media folders |
| `MOVIES_DIR`, `SERIES_DIR` | `Movies`, `Series` under the media directory | Override either folder |
| `SPECTRE_STATE_DIR` | `state` | Writable data and cache directory |
| `SPECTRE_SCAN_INTERVAL` | `300` | Seconds between scans. Set to `0` for startup and manual scans only |
| `SPECTRE_LANGUAGE` | `en-US` | Metadata language and region for dates, ratings and trailers |
| `TMDB_API_KEY` | Empty | TMDB API key or read access token |
| `FFMPEG`, `FFPROBE` | Commands on PATH | Override the media tools |
| `SPECTRE_VAAPI_DEVICE` | Empty | Optional Linux VAAPI render device, such as `/dev/dri/renderD128` |
| `SPECTRE_HOST`, `SPECTRE_PORT` | `127.0.0.1`, `8092` | TV listener |
| `SPECTRE_STREAM_PORT` | `8093` | Internal loopback listener for the player and FFmpeg |
| `SPECTRE_ALLOWED_HOSTS` | Loopback names | Comma-separated additional hostnames, without ports. A listener other than loopback also accepts IP addresses |

## Optional integrations

Each integration can be turned off independently. Restart the server after changing environment variables.

- **Folders** are the default source. Set `SPECTRE_LOCAL=0` to disable them. The [source interface](server/sources/base.py) lets another source supply the same movie and episode information.
- **TMDB** uses title and year for matching and receives search terms and title IDs when configured. Matches run in the background. Set `SPECTRE_TMDB=0` to disable it even with a saved key. This product uses the TMDB API but is not endorsed or certified by TMDB.
- **IntroDB** can fill missing chapter markers using a movie’s IMDb ID or a show’s IMDb ID, season and episode. Set `SPECTRE_INTRODB=0` to disable this lookup.
- **Anime Filler List** and **Anime Skip** mark filler: a label on the episodes of an anime, a button to the next episode of the story, and one to skip a filler scene that viewers have marked. Few episodes have marked scenes. Only the title of the show is sent. Set `SPECTRE_FILLERS=0` to turn both off.
- **Trailers** use yt-dlp and FFmpeg. Install with `python -m pip install -U yt-dlp` in the same environment. The Docker image includes it. Availability depends on YouTube and your region. Set `SPECTRE_TRAILERS=0` to disable trailer lookup and serving.
- **spectre-lt** can play a video while it arrives. It is off unless you set `SPECTRE_TORRENTS_DIR`. See [Watch while it downloads](#watch-while-it-downloads).
- **Your own source** adds videos from anywhere else. See [Write your own module](#write-your-own-module).

### Scenes during and after the credits

File chapters take priority. Anime Skip can also distinguish a return to the story from a preview when the timings match.
During marked credits, press OK to jump to the next scene or let five seconds of playback pass.
Back or **Watch credits** cancels the jump. The player offers each marked scene before the next episode.
For a movie with only an end-of-credits marker, **Watch the rest** plays everything after that point.
For an episode, the player offers identified scenes only and skips marked next-episode previews.
At a final preview, playback advances to the next episode or returns to the title if there is no next episode or autoplay was cancelled.
Leaving before the last scene preserves your resume position. Unmarked previews can still play. Coverage depends on the title and the cut.

## Watch while it downloads

[spectre-lt](https://github.com/KamyarTaher/spectre-lt) downloads a torrent and lets the player read any part of it at once. Two lines add it.

```sh
python -m pip install -r requirements-downloads.txt
SPECTRE_TORRENTS_DIR=torrents python -m server.app
```

With Docker, use the second Compose file as well.

```sh
docker compose -f docker-compose.yml -f docker-compose.downloads.yml up --build
```

The Docker version includes the [native scheduler](https://github.com/KamyarTaher/spectre-lt#native-scheduler-recommended) of spectre-lt, which brings the picture sooner at the start and after a jump. On Debian and Ubuntu you can build it yourself.

Open Settings on a phone or a computer, then paste a magnet link or choose a `.torrent` file. You see which films and episodes it holds before you add it. On a television, Settings names the address to open.

You can also put `.torrent` files, or text files ending in `.magnet`, in the `torrents` folder. To try it, take one of Blender's open films.

```sh
mkdir -p torrents
curl -o torrents/sintel.torrent https://webtorrent.io/torrents/sintel.torrent
```

The title appears within seconds, plays while it arrives and stays in the library afterwards. The daemon shares what it downloads with other people. Spectre TV does not search for torrents.

Spectre TV starts the daemon and stops it with the server. To run your own, set `SPECTRE_LT_SOCK` to its socket and `SPECTRE_LT_DATA_DIR` to its folder. Finished videos are in `~/.local/share/spectre-lt/downloads` unless you choose another place. Without the daemon its titles are missing and your folders keep working. What you add in Settings is kept in `torrents` under the state directory.

## Write your own module

A source tells Spectre TV which videos exist and where each one is. It is one Python file with two methods. [This example](examples/usb_sticks.py) lists the films on USB sticks. Name yours in `SPECTRE_SOURCES`, and several with commas between them.

```sh
SPECTRE_SOURCES=examples.usb_sticks python -m server.app
```

Titles, posters, subtitles, history and the player then work as for any other film. The [contract](server/sources/base.py) is short, and [spectre_lt.py](server/sources/spectre_lt.py) shows a source whose videos are still arriving. A module runs with the rights of the server, so install only what you trust.

## What comes next

Other televisions. Phones, tablets and computers already work in their browser.

## Playback and limits

Spectre serves compatible files directly with byte ranges. Otherwise it remuxes the video into HLS when possible or converts it to H.264. Software encoding is the default. High-resolution video may need a fast CPU. On Linux you can give the server access to a VAAPI device. The Compose file shows the device and group settings.

The player supports two simultaneous viewing sessions. A title page can quietly prepare a local video before you press Play. Seeking previews appear after the server builds the thumbnail sheet. For a growing file, large jumps can take time while the required pieces arrive.

The server has no sign-in. Anyone who can reach it can watch the videos, change the shared settings and history, and add torrents when spectre-lt is on. Keep it on loopback or restrict access to trusted devices through an authenticated proxy. See [Security](SECURITY.md) before connecting a TV on another device. The [webOS](webos/) and [Mac](macos/) launchers and the [Android TV](androidtv/) app open the same TV page.

The first version of this repository kept its history in `library.sqlite3`. This one starts a new history and leaves that file alone.

For tests and development, see [Contributing](CONTRIBUTING.md). The screenshots show [Blender's open films](https://studio.blender.org/films/) © Blender Foundation, [CC BY](https://creativecommons.org/licenses/by/4.0/). One of them, *Agent 327: Operation Barbershop*, is under [CC BY-ND](https://creativecommons.org/licenses/by-nd/2.0/).
