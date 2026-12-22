"""Preview pictures: the sheets of a real little film, one set per file, and what leaves with it."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from server import tv_stream_media
from server import tv_thumbs

FFMPEG = tv_stream_media.FFMPEG if os.access(tv_stream_media.FFMPEG, os.X_OK) else shutil.which('ffmpeg')
FFPROBE = tv_stream_media.FFPROBE if os.access(tv_stream_media.FFPROBE, os.X_OK) else shutil.which('ffprobe')


@unittest.skipUnless(FFMPEG and FFPROBE, 'FFmpeg is required')
class Thumbs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        tv_thumbs._known.clear()
        for module, name, value in ((tv_thumbs, 'ROOT', self.root / 'thumbs'), (tv_stream_media, 'FFMPEG', FFMPEG),
                                    (tv_stream_media, 'FFPROBE', FFPROBE)):
            change = mock.patch.object(module, name, value)
            change.start()
            self.addCleanup(change.stop)
        tv_thumbs.ROOT.mkdir()

    def film(self, name='film.mkv', seconds=65, tags=''):
        path = self.root / name
        # Red for the first half minute, blue afterwards.
        subprocess.run([FFMPEG, '-y', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i', f'color=red:s=640x268:r=5:d={seconds}',
                        '-vf', "drawbox=color=blue:t=fill:enable='gte(t,30)'" + tags, '-c:v', 'libx264', '-threads', '1', '-g', '10',
                        '-pix_fmt', 'yuv420p', str(path)], check=True)
        return path

    def colour(self, sheet, column, row=0):
        """The middle pixel of one picture, as (red, green, blue)."""
        out = subprocess.run([FFMPEG, '-hide_banner', '-loglevel', 'error', '-i', str(sheet), '-vf',
                              f'crop=2:2:{column * 320 + 160}:{row * 134 + 66}', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
                             capture_output=True, check=True).stdout
        return tuple(out[:3])

    def test_each_picture_is_the_film_at_its_time(self):
        path = self.film()
        self.assertIsNone(tv_thumbs.info(path))
        self.assertEqual(tv_thumbs.build(path), 7)
        found = tv_thumbs.info(path)
        folder = tv_thumbs.ROOT / found.pop('url').split('/')[-2]
        self.assertEqual(found, dict(count=7, every=10, cols=10, rows=10, width=320, height=134))
        self.assertEqual(sorted(f.name for f in folder.iterdir()), ['001.jpg', 'info.json'])
        for column in range(7):
            red, _, blue = self.colour(folder / '001.jpg', column)
            self.assertEqual(blue > red, column >= 3, f'{column * 10} s')
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)

    def test_a_download_and_its_copy_in_the_library_share_them(self):
        path = self.film()
        tv_thumbs.build(path)
        os.link(path, self.root / 'library.mkv')
        self.assertEqual(tv_thumbs.info(self.root / 'library.mkv'), tv_thumbs.info(path))

    def test_what_cannot_be_read_is_tried_once_and_shows_nothing(self):
        broken, short = self.root / 'broken.mkv', self.film('short.mkv', 5)
        broken.write_bytes(b'not a film')
        with mock.patch.object(tv_thumbs, 'build', wraps=tv_thumbs.build) as build:
            for _ in range(2):
                for path in (broken, short, self.root / 'gone.mkv'):
                    tv_thumbs.schedule(path)
                tv_thumbs._pool.submit(lambda: None).result(10)
        self.assertEqual(build.call_count, 2)
        self.assertEqual([tv_thumbs.info(p) for p in (broken, short)], [None, None])

    def test_stopping_ends_the_work_without_judging_the_film(self):
        path, slow = self.film(), self.root / 'slow'
        slow.write_text('#!/bin/sh\nexec sleep 30\n')
        slow.chmod(0o700)
        pool = ThreadPoolExecutor(1)
        self.addCleanup(tv_thumbs._stopping.clear)
        with mock.patch.object(tv_thumbs, '_pool', pool), mock.patch.object(tv_stream_media, 'FFPROBE', str(slow)):
            work = pool.submit(tv_thumbs.build, path)
            while not tv_thumbs._running:
                time.sleep(.01)
            tv_thumbs.stop()
            with self.assertRaises(InterruptedError):
                work.result(5)
            tv_thumbs.schedule(path)    # Too late, and no error.
        self.assertEqual(list(tv_thumbs.ROOT.iterdir()), [])

    def test_replacing_a_film_invalidates_the_sheets(self):
        path = self.film('new.mkv', 21)
        self.assertEqual(tv_thumbs.build(path), 3)
        path.write_bytes(b'new content')
        self.assertIsNone(tv_thumbs.info(path))

    def test_colours_of_a_bright_film_are_brought_back_to_the_screen(self):
        self.assertNotIn('tonemap', tv_thumbs._filters('bt709'))
        if not tv_stream_media.hdr_method(FFMPEG):
            self.skipTest('HDR conversion filters unavailable')
        path = self.film('hdr.mkv', 21, ',setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc')
        self.assertEqual(tv_thumbs._probe(path)[1], 'smpte2084')
        self.assertEqual(tv_thumbs.build(path), 3)
        with mock.patch.object(tv_thumbs, '_probe', return_value=(21, 'smpte2084', 5)):
            self.assertEqual(tv_thumbs.build(self.film('other.mkv', 21)), 0, 'Dolby Vision without an ordinary picture')


if __name__ == '__main__':
    unittest.main()
