"""Generate all media in a disposable directory. FFmpeg and FFprobe are required."""

import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from server.app import create_app, create_stream_app
from server.config import Settings
from server.streamer import IDLE_SECONDS
from server.tv_db import Database
from server import tv_stream_media as media


def run(*args):
    return subprocess.run(args, check=True, timeout=30, capture_output=True).stdout


def frame(path, seconds=0):
    return run("ffmpeg", "-v", "error", "-ss", str(seconds), "-i", path,
               "-map", "0:v:0", "-frames:v", "1", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")


class PlaybackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name).resolve()
        cls.cfg = Settings(cls.root / "Movies", cls.root / "Shows", cls.root / "state")
        cls.cfg.movies.mkdir()
        cls.path = cls.cfg.movies / "Synthetic Clip (2012).mkv"
        cls.mp4 = cls.cfg.movies / "Synthetic Direct.mp4"
        run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=192x108:rate=24:duration=66",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=66",
            "-c:v", "libx264", "-preset", "veryfast", "-g", "48", "-keyint_min", "48",
            "-sc_threshold", "0", "-c:a", "aac", cls.path)
        run("ffmpeg", "-v", "error", "-i", cls.path, "-t", "5", "-c", "copy", "-movflags", "+faststart", cls.mp4)

    def setUp(self):
        app = create_app(self.cfg)
        app.testing = True
        self.manager = app.extensions["streams"]
        self.addCleanup(self.manager.close)
        self.client = app.test_client()
        self.stream = create_stream_app(self.manager).test_client()
        self.key = self.client.get("/api/tv/search?q=clip").json["results"][0]["id"]
        self.mp4_key = self.client.get("/api/tv/search?q=direct").json["results"][0]["id"]

    def open(self, **options):
        body = {"id": self.key, **options}
        response = self.client.post("/api/tv/stream/open", json=body)
        self.assertEqual(response.status_code, 200, response.data)
        return response.json["play"]

    def asset(self, play, name):
        url = play["url"].rsplit("/", 1)[0] + "/" + name
        with self.stream.get(url) as response:
            self.assertEqual(response.status_code, 200)
            return response.data

    def test_probe_and_offline_frame(self):
        info = media.probe(self.path)
        self.assertAlmostEqual(info.duration, 66, delta=.1)
        self.assertEqual(info.video["codec_name"], "h264")
        self.assertEqual(info.audio[0]["codec"], "aac")
        self.assertGreater(len(info.cues), 25)
        self.assertEqual(media.grid(info.cues, info.duration)[:3], [0, 6, 12])
        jpeg = self.client.get("/api/tv/frame/" + self.key)
        self.assertEqual(jpeg.mimetype, "image/jpeg")
        self.assertTrue(jpeg.data.startswith(b"\xff\xd8"))

    def test_persistent_matroska_probe_skips_ffprobe_and_cues(self):
        db = Database(self.root / "persist")
        original = media.probe(self.path, db=db)
        self.assertTrue(original.cues)
        with (patch.object(media, "read_probe", side_effect=AssertionError("unexpected ffprobe")),
              patch.object(media, "mkv_cues", side_effect=AssertionError("unexpected Cues scan"))):
            restored = media.probe(self.path, db=Database(db.path.parent))
        self.assertEqual(original, restored)
        self.assertEqual(media.plan(self.path, restored, 28.5, "fmp4").times, [28])

    def test_probe_preview_and_playback_use_local_inputs(self):
        path = self.root / "-fixture:video.mp4"
        path.write_bytes(self.mp4.read_bytes())
        with patch("subprocess.Popen", wraps=subprocess.Popen) as popen:
            info = media.probe(path)
            media.preview("ffmpeg", path, path.stat().st_ino)
        probe, preview = (call.args[0] for call in popen.call_args_list)
        output = media.plan(path, info, 0, "transcode")
        playback = media.command(self.cfg, path, self.root, info, output, 0)
        for args in (probe, preview, playback):
            with self.subTest(tool=args[0]):
                index = args.index("-i") + 1 if "-i" in args else len(args) - 1
                self.assertEqual(args[index], f"file:{path}")
                option = args.index("-protocol_whitelist")
                self.assertLess(option, index)
                self.assertEqual(args[option + 1], "file")

    def test_ebml_budget_includes_nested_cue_fields(self):
        # Segment, Cues, CuePoint, time, position, track and offset.
        data = bytes.fromhex("18538067 92 1c53bb6b 8d bb8b b38100 b786 f78101 f18100")

        def read(offset, size):
            return data[offset:offset + size]

        with patch.object(media, "MAX_EBML_ELEMENTS", 7):
            self.assertEqual(media.mkv_cues(read, len(data)), [(0, 5)])
        with patch.object(media, "MAX_EBML_ELEMENTS", 6):
            self.assertEqual(media.mkv_cues(read, len(data)), [])

    def test_vod_remux_backwards_and_forward_seek(self):
        play = self.open(position=26)
        self.assertEqual((play["mode"], play["container"]), ("remux", "ts"))
        body = self.asset(play, "index.m3u8")
        self.assertIn(b"#EXT-X-PLAYLIST-TYPE:VOD", body)
        self.assertIn(b"#EXT-X-ENDLIST", body)
        starts = {}
        for i in (4, 9, 0):
            with self.subTest(segment=i):
                cut = self.root / f"cut{i}.ts"
                cut.write_bytes(self.asset(play, f"s{i:05}.ts"))
                actual = frame(cut)
                self.assertEqual(len(actual), 192 * 108 * 3 // 2)
                # Compare decoded pixels to the requested source frame, independent of TS mux delay.
                self.assertTrue(actual == frame(self.path, i * 6), f"wrong first frame for cut {i}")
                timing = run("ffprobe", "-v", "error", "-select_streams", "v:0",
                             "-show_entries", "stream=start_time", "-of", "json", cut)
                starts[i] = float(json.loads(timing)["streams"][0]["start_time"])
        for i in (4, 9):
            self.assertAlmostEqual(starts[i] - starts[0], i * 6, delta=.005)
        self.assertEqual(self.stream.get(play["url"].replace("index.m3u8", "s99999.ts")).status_code, 404)

    def test_fmp4_seek_and_variant_lifetime(self):
        play = self.open(format="fmp4", position=28.5)
        self.assertEqual((play["t0"], play["container"]), (28, "fmp4"))
        body = self.asset(play, "index.m3u8")
        self.assertIn(b'#EXT-X-MAP:URI="init.mp4"', body)
        self.assertIn(b"TIME-OFFSET=0.500000", body)
        fragment = self.root / "fragment.mp4"
        fragment.write_bytes(self.asset(play, "init.mp4") + self.asset(play, "s00000.m4s"))
        parsed = json.loads(run("ffprobe", "-v", "error", "-select_streams", "v:0",
                                "-show_entries", "stream=codec_name,start_time", "-of", "json", fragment))
        self.assertEqual(parsed["streams"][0]["codec_name"], "h264")
        self.assertAlmostEqual(float(parsed["streams"][0]["start_time"]), 28, delta=.1)
        root = "/api/tv/stream/" + play["sid"]
        new = self.client.post(root + "/select", json={"position": 10.5, "format": "fmp4"}).json["play"]
        self.assertEqual(new["t0"], 10)
        self.assertEqual(self.client.get(play["url"]).status_code, 404)
        self.assertIn(b"#EXTINF", self.asset(new, "index.m3u8"))
        self.assertEqual(self.client.post(root + "/stop").status_code, 200)
        self.assertEqual(self.stream.get(new["url"]).status_code, 404)
        self.assertFalse(list(self.cfg.state.glob("stream-*")))

    def test_software_transcode_at_offset(self):
        play = self.open(format="transcode", position=28.5)
        self.assertEqual(play["mode"], "transcode")
        cut = self.root / "encoded.ts"
        cut.write_bytes(self.asset(play, "s00007.ts"))
        self.assertGreater(len(frame(cut)), 1000)
        self.assertIn(b"h264", run("ffprobe", "-v", "error", "-show_entries", "stream=codec_name", cut))

    def test_direct_range_two_streams_and_expiry(self):
        play = self.open(id=self.mp4_key)
        self.assertEqual(play["mode"], "direct")
        with self.stream.get(play["url"], headers={"Range": "bytes=3-22"}) as response:
            self.assertEqual(response.status_code, 206)
            self.assertEqual(response.data, self.mp4.read_bytes()[3:23])
        self.open(id=self.mp4_key)
        self.assertEqual(self.client.post("/api/tv/stream/open", json={"id": self.key}).status_code, 429)
        session = self.manager.current(play["sid"])
        session.touched = time.monotonic() - IDLE_SECONDS - 1
        self.manager.maintain()
        self.assertEqual(self.client.get(play["url"]).status_code, 404)
        self.assertEqual(len(self.manager.sessions), 1)

    def test_no_path_input_or_malformed_position(self):
        for body, code in [({"id": str(self.path)}, 404), ({"id": self.key, "position": -1}, 400),
                           ({"id": self.key, "audio": 43}, 400), ({"id": self.key, "format": []}, 400)]:
            self.assertEqual(self.client.post("/api/tv/stream/open", json=body).status_code, code)
        self.assertFalse(self.manager.sessions)

    def test_two_concurrent_muxers_are_isolated(self):
        first = self.open(position=0)
        second = self.open(position=38)
        self.assertNotEqual(first["sid"], second["sid"])
        self.assertEqual(self.stream.get("/api/tv/home").status_code, 404)
        self.assertEqual(self.stream.get("/api/health").status_code, 200)
        self.assertGreater(len(self.asset(first, "s00000.ts")), 1000)
        self.manager.stop(first["sid"])
        self.assertGreater(len(self.asset(second, "s00006.ts")), 1000)
        self.assertEqual(self.stream.get(first["url"]).status_code, 404)

    def test_hdr_comes_out_in_ordinary_colours(self):
        method = media.hdr_method("ffmpeg")
        if not method:
            self.skipTest("this FFmpeg cannot convert HDR")
        source, hdr = self.root / "colours.mkv", self.root / "hdr.mkv"
        run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "smptebars=size=192x108:rate=24:duration=2", "-pix_fmt", "yuv420p",
            "-color_trc", "bt709", "-color_primaries", "bt709", "-colorspace", "bt709", "-c:v", "libx264", "-crf", "5", source)
        curve = ("zscale=tin=bt709:pin=bt709:min=bt709:t=smpte2084:p=bt2020:m=bt2020nc:npl=100" if method == "zscale" else
                 "scale=in_transfer=bt709:in_primaries=bt709:in_color_matrix=bt709:out_transfer=smpte2084:out_primaries=bt2020:out_color_matrix=bt2020nc")
        run("ffmpeg", "-v", "error", "-i", source, "-vf", curve + ",format=yuv420p10le", "-color_trc", "smpte2084",
            "-color_primaries", "bt2020", "-colorspace", "bt2020nc", "-c:v", "libx264", "-crf", "5", hdr)

        def colour(path):
            chroma = frame(path)[192 * 108:192 * 108 * 3 // 2]
            return sum(abs(c - 128) for c in chroma) / len(chroma)

        def converted(info):
            output = media.plan(hdr, info, 0, "transcode")
            subprocess.run(media.command(self.cfg, hdr, self.root, info, output, 0), check=True, timeout=30)
            return colour(self.root / "s00000.ts")

        info = media.probe(hdr)
        self.assertEqual(info.video["color_transfer"], "smpte2084")
        original, now = colour(source), converted(info)
        info.video["color_transfer"] = "bt709"      # Read as an ordinary film, as it was before.
        grey = converted(info)
        self.assertLess(grey, original / 2)
        # The two methods do not render highlights alike, and neither can be mistaken for the grey one.
        self.assertGreater(now, grey * 1.7)

    def test_hevc_and_vaapi_planning(self):
        video = dict(codec_name="hevc", profile="Main 10", pix_fmt="yuv420p10le", extradata_size=60)
        self.assertTrue(media.apple_hevc(video))
        self.assertFalse(media.apple_hevc({**video, "extradata_size": 23}))
        settings = Settings(self.cfg.movies, self.cfg.series, self.cfg.state, vaapi="/dev/dri/renderD128")
        info = media.probe(self.path)
        output = media.plan(self.path, info, 0, "transcode")
        args = media.command(settings, self.path, self.root, info, output, 0)
        self.assertIn(settings.vaapi, args)
        self.assertIn("h264_vaapi", args)
