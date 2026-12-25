import base64
import io
import json
import os
from pathlib import Path
import re
import select
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from server import tv_pictures, tv_stream_media as media  # noqa: E402

FFMPEG = os.getenv('FFMPEG', 'ffmpeg')


def segment(kind, at, body):
    return b'PG' + struct.pack('>IIBH', round(at * 90000), 0, kind, len(body)) + body


def line(start, end, x, y, w, h, *, frame=(1920, 1080), forced=False, broken=False):
    """One picture of a Blu-ray (.sup): white, a dark edge of four pixels, a transparent hole. end=None: never taken away."""
    def run(colour, n):
        long = bytes([(0x80 if colour else 0) | 0x40 | n >> 8, n & 255])
        return b'\0' + long + (bytes([colour]) if colour else b'')
    edge, plain = run(2, w) + b'\0\0', run(2, 4) + run(1, w - 8) + run(2, 4) + b'\0\0'
    hole = run(2, 4) + run(1, w // 2 - 4) + run(0, 64) + run(1, w - w // 2 - 68) + run(2, 4) + b'\0\0'
    data = b''.join(edge if y < 4 or y >= h - 4 else hole if h // 3 < y < h // 2 else plain for y in range(h))
    if broken:
        data = data[:6] + b'\0\xc3'
    size, window = struct.pack('>HH', w, h), struct.pack('>BBHHHH', 1, 0, x, y, w, h)
    shown = struct.pack('>HHBHBBBB', *frame, 0x10, 0, 0x80, 0, 0, 1) + struct.pack('>HBBHH', 0, 0, 0x40 * forced, x, y)
    out = (segment(0x16, start, shown) + segment(0x17, start, window)
           + segment(0x14, start, bytes([0, 0, 1, 235, 128, 128, 255, 2, 16, 128, 128, 255]))
           + segment(0x15, start, struct.pack('>HBB', 0, 0, 0xC0) + struct.pack('>I', len(data) + 4)[1:] + size + data)
           + segment(0x80, start, b''))
    if end is not None:
        gone = struct.pack('>HHBHBBBB', *frame, 0x10, 1, 0, 0, 0, 0)
        out += segment(0x16, end, gone) + segment(0x17, end, window) + segment(0x80, end, b'')
    return out


LINES = [(2, 4.5, 560, 900, 800, 100), (6, 8, 460, 60, 1000, 60), (8.2, 10, 560, 900, 800, 100), (12, None, 560, 900, 800, 100)]


def ffmpeg(*args):
    subprocess.run([FFMPEG, '-y', '-nostdin', '-v', 'error', *map(str, args)], check=True, timeout=60)


def film(path, tracks, *options, seconds=14, codecs=('-c:s', 'copy'), before=()):
    """A film with one .sup file per subtitle track."""
    sources = [arg for sup in tracks for arg in (*before, '-i', sup)]
    ffmpeg('-f', 'lavfi', '-i', f'color=navy:s=160x90:r=10:d={seconds}', '-copyts', *sources, '-map', '0',
           *(arg for i in range(len(tracks)) for arg in ('-map', i + 1)), '-c:v', 'libx264', '-g', '10', '-threads', '1',
           *codecs, *options, path)


def cues(text):
    """[(start, end, x, y, w, h, frame, image)]"""
    found = []
    for start, end, body in re.findall(r'^([\d:.]+) --> ([\d:.]+)\n(.*)$', text, re.M):
        *numbers, data = body.split(' ')
        x, y, w, h, *frame = map(int, numbers)
        clock = [sum(float(n) * 60 ** i for i, n in enumerate(reversed(t.split(':')))) for t in (start, end)]
        found.append((*clock, x, y, w, h, tuple(frame), Image.open(io.BytesIO(base64.b64decode(data))).convert('RGBA')))
    return found


class Pictures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cls.sup = cls.root / 'full.sup'
        cls.sup.write_bytes(b''.join(line(*args) for args in LINES))

    def read(self, codec, path, *, track=0, begin=0):
        out = self.root / 'out.vtt'
        subprocess.run([sys.executable, '-I', tv_pictures.__file__, codec, str(track), str(begin), str(out),
                        FFMPEG, '-nostdin', '-v', 'error', '-i', str(path)], check=True, timeout=60)
        return cues(out.read_text())

    def check(self, found, last=22):
        self.assertEqual([tuple(round(n, 1) for n in c[:2]) for c in found], [(2, 4.5), (6, 8), (8.2, 10), (12, last)])
        for cue, (_, _, x, y, w, h) in zip(found, LINES):
            self.assertEqual(cue[2:7], (x, y, w, h, (1920, 1080)))
            image = cue[7]
            self.assertEqual(image.size, (w, h))
            self.assertEqual(image.getpixel((1, 1))[3], 255)
            self.assertLess(max(image.getpixel((1, 1))[:3]), 24)            # the edge
            self.assertGreater(min(image.getpixel((20, 10))[:3]), 230)      # the letter
            self.assertEqual(image.getpixel((w // 2 + 20, h // 3 + 2))[3], 0)    # the hole

    def test_blu_ray_pictures_keep_time_place_and_colours_and_the_last_one_stays(self):
        path = self.root / 'film.mkv'
        film(path, [self.sup])
        self.check(self.read('hdmv_pgs_subtitle', path))

    def test_a_blu_ray_file_starts_its_clock_with_the_film(self):
        # Its packets hold one part of a picture each, and its clock does not start at zero.
        path = self.root / 'film.m2ts'
        film(path, [self.sup], '-f', 'mpegts', '-mpegts_m2ts_mode', '1')
        info = json.loads(subprocess.check_output(media.probe_command(str(path))))
        begin = float(info['format']['start_time'])
        self.assertGreater(begin, 1)
        self.check(self.read('hdmv_pgs_subtitle', path, begin=begin))

    def test_broadcast_pictures_end_when_the_page_is_cleared(self):
        path = self.root / 'dvb.mkv'
        sup = self.root / 'closed.sup'
        sup.write_bytes(b''.join(line(*args) for args in [*LINES[:3], (12, 14, *LINES[3][2:])]))
        film(path, [sup], codecs=('-c:s', 'dvbsub'), before=['-fix_sub_duration'])
        self.check(self.read('dvb_subtitle', path), last=14)

    def test_dvd_pictures(self):
        path = self.root / 'dvd.mkv'
        film(path, [self.sup], codecs=('-c:s', 'dvdsub', '-s:s', '1920x1080'))
        found = self.read('dvd_subtitle', path)
        self.assertEqual([round(c[0], 1) for c in found], [2, 6, 8.2, 12])
        self.assertEqual([c[2:6] for c in found], [args[2:] for args in LINES])
        self.assertEqual(found[0][7].getpixel((420, 35))[3], 0)
        self.assertEqual(found[0][7].getpixel((20, 10)), (255, 255, 255, 255))

    def test_a_damaged_picture_does_not_cost_the_next_ones(self):
        sup = self.root / 'broken.sup'
        sup.write_bytes(line(*LINES[0], broken=True) + b''.join(line(*args) for args in LINES[1:]))
        path = self.root / 'broken.mkv'
        film(path, [sup])
        self.assertEqual([round(c[0], 1) for c in self.read('hdmv_pgs_subtitle', path)], [6, 8.2, 12])


class Choice(unittest.TestCase):
    def tracks(self, *rows):
        return [media.track(dict(codec_type='subtitle', codec_name=codec, tags=dict(language=lang), disposition=flags), i)
                for i, (codec, lang, flags) in enumerate(rows)]

    def test_text_wins_over_a_picture_of_the_same_language(self):
        subs = self.tracks(('hdmv_pgs_subtitle', 'eng', {'default': 1}), ('subrip', 'eng', {'hearing_impaired': 1}),
                           ('hdmv_pgs_subtitle', 'fra', {}), ('subrip', 'fra', {'forced': 1}))
        self.assertEqual(media.default_sub(subs, None, 'en'), 1)
        self.assertEqual(media.default_sub(subs, None, 'fr'), 2)      # a forced track only holds signs
        self.assertEqual([s['picture'] for s in subs], [True, False, True, False])

    def test_a_remembered_choice_stays_on_the_same_kind(self):
        one = self.tracks(('subrip', 'eng', {}), ('hdmv_pgs_subtitle', 'eng', {}))
        other = self.tracks(('hdmv_pgs_subtitle', 'eng', {}), ('ass', 'eng', {}))
        self.assertEqual(media.remembered(other, media.track_signature(one[0]), -1), 1)
        self.assertEqual(media.remembered(other, media.track_signature(one[1]), -1), 0)


class Reader(unittest.TestCase):
    def media(self, **state):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        m = media.Media(Path(temp.name), 'sid', True)
        m.url, m.subs = str(Path(temp.name) / 'film.mkv'), [dict(i=0), dict(i=1, codec='hdmv_pgs_subtitle', picture=True)]
        for key, value in state.items():
            setattr(m, key, value)
        started = []
        self.enterContext(patch.object(m, 'spawn', side_effect=lambda a, **_: started.append(a) or Mock(poll=lambda: None)))
        self.enterContext(patch.object(media, 'terminate'))
        return m, started

    def test_a_jump_far_ahead_reads_again_from_there(self):
        for track in (0, 1):
            m, started = self.media()
            for pos in (0, 1, 120, 240, 4800, 4801, 4700):
                m.subtitles(0, track, -1, pos)
            self.assertEqual([float(a[a.index('-ss') + 1]) if '-ss' in a else 0 for a in started], [0, 180, 4740, 4640])

    def test_a_growing_film_has_its_first_lines_at_once(self):
        for track in (0, 1):
            m, started = self.media(url='http://127.0.0.1:1/raw/x?k=1', progressive=True, random_seek=True)
            m.subtitles(0, track, -1, 600)
            self.assertEqual(started[0][started[0].index('-readrate_initial_burst') + 1], '48')

    def test_the_end_of_a_reader_takes_what_it_has_started_along(self):
        stubborn = 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print("up", flush=True); time.sleep(60)'
        proc = subprocess.Popen([sys.executable, '-c', f'import subprocess, sys; subprocess.run([sys.executable, "-c", {stubborn!r}])'],
                                start_new_session=True, stdout=subprocess.PIPE)
        self.addCleanup(proc.stdout.close)
        self.assertEqual(proc.stdout.readline(), b'up\n')
        media.terminate(proc)
        self.assertTrue(select.select([proc.stdout], [], [], 5)[0], 'it still runs')
        self.assertEqual(proc.stdout.read(), b'')

    def test_a_large_picture_fits_a_page(self):
        cue = b'00:00:01.000 --> 00:00:02.000\n0 0 9 9 9 9 ' + b'A' * 400_000 + b'\n\n'
        page, _ = media.subtitle_page(io.BytesIO(cue), -1)
        self.assertGreater(len(page), 400_000)


if __name__ == '__main__':
    unittest.main()
