import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from server import tv_spotlights as spots

ROOT = Path(__file__).resolve().parents[1]


class SpotlightTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.packages = self.root / "web/tv/spotlights"
        self.packages.mkdir(parents=True)
        self.registry = self.packages / "registry.json"
        self.registry.write_text('{"version":1,"spotlights":[]}')
        shutil.copytree(ROOT / "scripts", self.root / "scripts")
        (self.root / "server").mkdir()
        shutil.copyfile(ROOT / "server/tv_spotlights.py", self.root / "server/tv_spotlights.py")
        self.env = patch.dict(os.environ, SPECTRE_SPOTLIGHTS_REGISTRY=str(self.registry),
                              SPECTRE_SPOTLIGHTS_ENABLED="1")
        self.env.start()
        self.addCleanup(self.env.stop)

    def cli(self, *args, success=True):
        result = subprocess.run([sys.executable, self.root / "scripts/spotlight.py", *args],
                                text=True, capture_output=True, timeout=20)
        self.assertEqual(result.returncode == 0, success, result.stderr + result.stdout)

    def draft(self):
        self.cli("new", "first-light", "--type", "movie", "--id", "91",
                 "--start", "2026-01-01T00:00:00Z", "--end", "2027-01-01T00:00:00Z")
        return self.packages / "first-light"

    def test_repository_registry_schema(self):
        data = spots.read_json(spots.DEFAULT_REGISTRY, spots.MAX_REGISTRY)
        self.assertEqual(len(spots.validate_registry(data)), len(data["spotlights"]))

    def test_empty_registry(self):
        self.assertEqual(spots.validate_registry(spots.read_json(self.registry)), ())
        self.assertEqual(spots.select(), (None, None))

    def test_invalid_registry(self):
        self.registry.write_text('{"version":1,"version":2,"spotlights":[]}')
        with self.assertRaises(ValueError):
            spots.read_json(self.registry)
        self.assertEqual(spots.select(), (None, None))

    def test_json_requires_a_regular_unlinked_file(self):
        link = self.root / "link.json"
        link.symlink_to(self.registry)
        with self.assertRaises(ValueError):
            spots.read_json(link)
        fifo = self.root / "pipe.json"
        os.mkfifo(fifo)
        with self.assertRaises(ValueError):
            spots.read_json(fifo)
        with self.assertRaises(ValueError):
            spots.read_json(self.registry, limit=5)

    def test_json_closes_the_descriptor_when_the_file_is_replaced(self):
        directory = os.open(self.root, os.O_RDONLY)
        with patch.object(os, "open", return_value=directory), self.assertRaises(ValueError):
            spots.read_json(self.registry)
        with self.assertRaises(OSError):
            os.fstat(directory)

    def test_local_audio_can_be_mastered_and_verified(self):
        folder = self.draft()
        source = self.root / "-fixture:audio.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "sine=frequency=440:sample_rate=48000:duration=17", source],
                       check=True, timeout=10)
        self.cli("audio", folder.name, "--source", str(source), "--duration", "15")
        audio = json.loads((folder / "manifest.json").read_text())["audio"]
        self.assertEqual(audio["loop_samples"], 15 * 48000)
        self.assertTrue((folder / audio["src"]).is_file())
        self.cli("validate", "--published")

    def test_local_scene_lifecycle_and_schedule(self):
        folder = self.draft()
        self.cli("validate", "--published")
        manifest = folder / "manifest.json"
        obj = json.loads(manifest.read_text())
        obj["enabled"] = True
        manifest.write_text(json.dumps(obj))
        self.cli("build-registry", success=False)
        (folder / "scene.js").write_text("""
            export function mount(ctx) {
              const layer = ctx.root.layer('orb');
              ctx.onFrame(t => layer.update({transform: 'rotateY(' + t + 'deg)'}));
              return {pause() {}, resume() {}, dispose};
            }
            export function dispose() {}
        """)
        (folder / "scene.css").write_text(".orb { transition: opacity .2s ease; }")
        self.cli("build-registry")
        self.cli("validate", "--published")
        start, end = spots.instant(obj["starts_at"]), spots.instant(obj["ends_at"])
        self.assertIsNone(spots.select(start - 1)[0])
        self.assertEqual(spots.select(start)[0]["slug"], "first-light")
        self.assertEqual(spots.select(end)[0]["tmdb_id"], 91)
        self.assertEqual(spots.select(end + 1), (None, None))
        os.environ["SPECTRE_SPOTLIGHTS_ENABLED"] = "0"
        self.assertEqual(spots.select(start), (None, None))

    def test_invalid_motion_does_not_publish(self):
        folder = self.draft()
        (folder / "scene.css").write_text(".orb { transition: width .3s; }")
        self.cli("build-registry", success=False)
        self.assertEqual(json.loads(self.registry.read_text())["spotlights"], [])
