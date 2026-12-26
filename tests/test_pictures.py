import base64
import io
import json
import os
from pathlib import Path
import random
import re
import select
import signal
import struct
import subprocess
import sys
import tempfile
import time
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


FAKE = """#!{python}
import json, os, sys, time
open(sys.argv[0] + '.pid', 'w').write(str(os.getpid()))      # First: it may be killed after any line.
out = int(sys.argv[-1].split(':')[1])
film = json.load(open(sys.argv[sys.argv.index('-i') + 1]))
print('#tb 0: 1/1000')
print('#extradata 0: %d, 0x0' % len(bytes.fromhex(film['head'])))
for start, length, data in film['packets']:
    data = bytes.fromhex(film['head'] + data)
    print('0, 0, %s, %s, %d, 0x0' % (start, length, len(data)), flush=True)
    while data:
        data = data[os.write(out, data):]
time.sleep(film['wait'])
"""


def pgs(*segments):
    return b''.join(struct.pack('>BH', kind, len(body)) + body for kind, body in segments)


def shown(*places, canvas=(1920, 1080), crop=b''):
    """The segment that says where pictures stand: (object, x, y) each."""
    return 0x16, struct.pack('>HHBHBBBB', *canvas, 0x10, 0, 0x80, 0, 0, len(places)) + b''.join(
        struct.pack('>HBBHH', number, 0, 0x80 if crop else 0, x, y) + crop for number, x, y in places)


COLOURS = 0x14, bytes([0, 0, 1, 235, 128, 128, 255])


def stored(number, w, h, data=None):
    data = (b'\1' * w + b'\0\0') * h if data is None else data
    return 0x15, struct.pack('>HBB', number, 0, 0xC0) + bytes(3) + struct.pack('>HH', w, h) + data


def dvb(*segments, page=1):
    return b'\x20\0' + b''.join(struct.pack('>BBHH', 0x0F, kind, page, len(body)) + body for kind, body in segments)


def region(number, w, h, bits, *objects):
    return 0x11, struct.pack('>BBHHBBBB', number, 8, w, h, {2: 1, 4: 2, 8: 3}[bits] << 2, 0, 0, 0) + b''.join(
        struct.pack('>HHH', *place) for place in objects)


def drawing(number, data):
    return 0x13, struct.pack('>HBHH', number, 0, len(data), 0) + data


class AnyFilm(unittest.TestCase):
    """A film can come from anywhere: one bad picture costs neither the others nor the machine."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.fake = self.root / 'ffmpeg'
        self.fake.write_text(FAKE.replace('{python}', sys.executable))
        self.fake.chmod(0o700)
        self.addCleanup(signal.signal, signal.SIGPROF, signal.getsignal(signal.SIGPROF))

    def read(self, codec, packets, *, head=b'', wait=0, **limits):
        packets = [(start, length, data.hex()) for start, length, data in packets]
        (self.root / 'film').write_text(json.dumps(dict(head=head.hex(), packets=packets, wait=wait)))
        with patch.dict(vars(tv_pictures), limits):
            tv_pictures.main(codec, '0', '0', str(self.root / 'out.vtt'), str(self.fake), '-i', str(self.root / 'film'))
        return cues((self.root / 'out.vtt').read_text())

    def test_no_bad_blu_ray_picture_costs_the_next_one(self):
        good = pgs(shown((0, 5, 6)), COLOURS, stored(0, 20, 10))
        crops = [struct.pack('>HHHH', *crop) for crop in [(0, 0, 0, 4), (2, 0, 20, 4), (0, 8, 4, 4), (0, 0, 10000, 10000)]]
        bad = {f'crop {i}': pgs(shown((0, 0, 0), crop=crop), COLOURS, stored(0, 20, 10)) for i, crop in enumerate(crops)}
        bad |= {'no frame': pgs(shown((0, 0, 0), canvas=(0, 0)), COLOURS, stored(0, 20, 10)),
                'endless frame': pgs(shown((0, 0, 0), canvas=(65535, 600)), COLOURS, stored(0, 20, 10)),
                'many large ones': pgs(shown(*[(0, 0, 0)] * 255), COLOURS, stored(0, 4096, 2304, b'\1')),
                'huge packet': good + bytes(tv_pictures.MAX_PACKET)}
        for name, data in bad.items():
            with self.subTest(name):
                found = self.read('hdmv_pgs_subtitle', [(1000, 0, good), (3000, 0, data), (5000, 0, good), (7000, 0, pgs(shown()))])
                self.assertEqual([c[:6] for c in found], [(1, 3, 5, 6, 20, 10), (5, 7, 5, 6, 20, 10)])
        for no_time in ('N/A', -2**63):
            found = self.read('hdmv_pgs_subtitle', [(1000, 0, good), (no_time, 0, good), (5000, 0, pgs(shown()))])
            self.assertEqual([c[:2] for c in found], [(1, 5)])

    def test_a_crop_shows_that_part(self):
        data = pgs(shown((0, 5, 6), crop=struct.pack('>HHHH', 4, 2, 8, 3)), COLOURS, stored(0, 20, 10))
        found = self.read('hdmv_pgs_subtitle', [(1000, 0, data), (3000, 0, pgs(shown()))])
        self.assertEqual([(c[2:6], c[7].size) for c in found], [((5, 6, 8, 3), (8, 3))])

    def test_blu_ray_pictures_that_never_end_are_forgotten(self):
        decode = tv_pictures.Pgs()
        with patch.object(tv_pictures, 'MAX_KEPT', 100_000):
            for number in range(40):
                decode(pgs(stored(number, 20, 10, bytes(9000))), b'')
            self.assertLessEqual(sum(len(o[2]) for o in decode.objects.values()), 100_000)
        _, pictures, _ = decode(pgs(shown((0, 5, 6)), COLOURS, stored(0, 20, 10)), b'')
        self.assertEqual(len(pictures), 1)

    def test_a_dvd_with_colours_that_do_not_exist(self):
        control = struct.pack('>HH', 0, 8) + bytes([3, 0x32, 0x10, 4, 0xFF, 0xF0, 5, 0, 0, 7, 0, 0, 3, 6, 0, 4, 0, 6, 1, 0xFF])
        data = struct.pack('>HH', 8 + len(control), 8) + bytes([0x55, 0x55, 0x55, 0x55]) + control
        for palette, size in (('1000000, -1' + ', ffffff' * 14, '720x480'), ('ffffff', '720x0'), ('ffffff', '720'), ('ffffff', '65535x2')):
            found = self.read('dvd_subtitle', [(1000, 2000, data)], head=f'size: {size}\npalette: {palette}\n'.encode())
            self.assertEqual([c[:6] for c in found], [(1, 3, 0, 0, 8, 4)] if size == '720x480' else [])

    def test_a_broadcast_picture_with_more_colours_than_its_region(self):
        page = 0x10, bytes([5, 8, 1, 0, 0, 0, 0, 0])
        for bits, data in ((2, b'\x12\1\xC8\0\0'), (4, b'\x12\1\xC8\0\0'), (2, b'\x11\x19\0'), (2, b'\x10\x40\0')):
            decode = tv_pictures.Dvb()
            canvas, pictures, _ = decode(dvb(page, region(1, 8, 4, bits, (7, 0, 0)), drawing(7, data)), b'')
            with self.subTest(bits=bits, data=data):
                self.assertLess(max(pictures[0][4]), 1 << bits)
                self.assertEqual(max(pictures[0][4]), data[0] == 0x10)
        with self.assertRaises(ValueError):
            decode(dvb((0x11, struct.pack('>BBHHBBBB', 1, 8, 8, 4, 7 << 2, 0, 0, 0))), b'')

    def test_only_the_page_of_a_broadcast_track_is_shown(self):
        def page(number):
            return dvb((0x10, bytes([5, 8, number, 0, 0, 10, 0, 20])), region(number, 8, 4, 2, (7, 0, 0)),
                       drawing(7, b'\x10\x55\0\0'), page=number)[2:]
        data = b'\x20\0' + page(1) + page(2)
        for head, expected in ((b'\0\1\0\1\x10', 1), (b'\0\2\0\2', 2), (b'', 2)):
            decode = tv_pictures.Dvb()
            decode(data, head)
            self.assertEqual(list(decode.page), [expected])
        self.assertEqual(list(decode.regions), [2])

    def test_broadcast_regions_stay_within_bounds(self):
        decode = tv_pictures.Dvb()
        for number in range(12):
            try:
                decode(dvb(region(number, 4096, 2304, 2, *[(7, 0, 0)] * 1000)), b'')
            except ValueError:
                pass
            self.assertLessEqual(sum(len(r[4]) for r in decode.regions.values()), 2 * tv_pictures.MAX_PIXELS)
            self.assertTrue(all(len(r[5]) <= 256 for r in decode.regions.values()))

    def test_a_large_broadcast_drawing_takes_time_in_proportion(self):
        block = [600, 100, 4, 0, bytearray(60000), []]
        began = time.process_time()
        tv_pictures.Dvb.draw(block, 0, 0, b'\x11' + b'\x11' * 200_000 + b'\0')
        self.assertLess(time.process_time() - began, 3)

    def test_a_packet_that_would_never_end_is_left(self):
        line = pgs(shown((0, 5, 6)), COLOURS, stored(0, 20, 10))
        # Runs without a pixel: nothing is drawn, and every small packet that names them reads all of them again.
        # Read twenty times it takes several seconds, and then the packet would show the line as well.
        endless = pgs(shown(*[(0, 0, 0)] * 20, (1, 5, 6)), COLOURS, stored(1, 20, 10), stored(0, 20, 10, bytes(60000)),
                      *[(0x15, struct.pack('>HBB', 0, 0, 0) + bytes(60000))] * 60)
        began = time.process_time()
        found = self.read('hdmv_pgs_subtitle', [(1000, 0, line), (2000, 0, endless), (4000, 0, line), (5000, 0, pgs(shown()))],
                          PACKET_SECONDS=.1)
        self.assertLess(time.process_time() - began, 2)
        self.assertEqual([c[:2] for c in found], [(1, 2), (4, 5)])
        # And a film full of them ends.
        self.assertEqual(self.read('hdmv_pgs_subtitle', [(1000, 0, line), (5000, 0, line)], FILM_SECONDS=0), [])

    def test_the_pictures_of_one_moment_stay_below_what_a_page_takes(self):
        noise = random.Random(1)
        def large(number):
            runs = b''.join(noise.randbytes(800).replace(b'\0', b'\1') + b'\0\0' for _ in range(700))
            return [stored(number, 800, 700, b''), *((0x15, struct.pack('>HBB', number, 0, 0) + runs[i:i + 60000])
                                                     for i in range(0, len(runs), 60000))]
        data = pgs(shown((0, 0, 0), (1, 900, 0)), COLOURS, *large(0), *large(1))
        found = self.read('hdmv_pgs_subtitle', [(1000, 0, data), (3000, 0, pgs(shown((0, 5, 6)), COLOURS, stored(0, 20, 10))),
                                                (5000, 0, pgs(shown()))])
        self.assertEqual([c[:6] for c in found], [(1, 3, 0, 0, 800, 700), (3, 5, 5, 6, 20, 10)])
        self.assertLess((self.root / 'out.vtt').stat().st_size, media.MAX_CUE_BYTES)

    def test_ffmpeg_ends_with_the_reader(self):
        line = pgs(shown((0, 5, 6)), COLOURS, stored(0, 20, 10))
        began = time.monotonic()
        self.read('hdmv_pgs_subtitle', [(n * 1000, 0, line) for n in range(1, 5)], wait=60, MAX_FILE=10)
        self.assertLess(time.monotonic() - began, 30)
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.root / 'ffmpeg.pid').read_text()), 0)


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

    def test_a_jump_far_ahead_in_a_growing_film_reads_again_beside_the_picture(self):
        for track in (0, 1):
            m, started = self.media(url='http://127.0.0.1:1/raw/x?k=1', progressive=True, random_seek=True)
            # The picture may start a little before the place asked for. That is no jump back.
            for pos in (0, 1, 30, 3600, 3599, 3601, 3630):
                m.subtitles(0, track, -1, pos)
            self.assertEqual([float(a[a.index('-ss') + 1]) if '-ss' in a else 0 for a in started], [0, 3600])
            self.assertTrue(all(any(str(arg).endswith('&sub=1') for arg in a) for a in started))
            m, started = self.media(url='http://127.0.0.1:1/raw/x?k=1', progressive=True)
            for pos in (0, 3600):       # It can only be read from its start.
                m.subtitles(0, track, -1, pos)
            self.assertEqual(len(started), 1)

    def test_the_end_of_a_converted_film_is_no_piece_of_its_own(self):
        for duration, last in ((180.021, 178), (180.9, 178), (181.5, 180), (180, 178), (.5, 0)):
            m, _ = self.media(duration=duration, video=dict(codec_name='mpeg2video', width=720, height=576), suffix='.ts')
            m.select(0, -1, 'C')
            self.assertEqual((m.play['mode'], m.times[-1], len(m.times)), ('C', last, last // 2 + 1))

    def test_the_sound_may_go_on_after_the_last_picture(self):
        # 60 s of picture: FFmpeg puts the rest of the sound into the last piece, and the listed one after it is empty.
        for written in (True, False):
            m, _ = self.media(duration=61.6, video=dict(codec_name='mpeg2video', width=720, height=576), suffix='.ts')
            m.select(0, -1, 'C')

            def convert(*_, **__):
                if written:
                    (m.folder / 's00029.ts').write_bytes(b'last')
                return Mock(poll=lambda: 0)
            with patch.object(m, 'spawn', side_effect=convert):
                if written:
                    with m.segment(m.variant, 29, wait=1) as piece:
                        self.assertEqual(piece.read(), b'last')
                    self.assertIsNone(m.segment(m.variant, 30, wait=1))
                else:                               # Nothing at all came out: that is a fault, not an end.
                    with self.assertRaises(OSError):
                        m.segment(m.variant, 29, wait=1)

    def test_an_analysis_from_before_the_clock_was_asked_for_is_made_again(self):
        video = dict(index=0, codec_type='video', codec_name='h264', width=1920, height=1080)
        for version, known in ((4, False), (media.PROBE_VERSION, True)):
            entry = dict(info=dict(format=dict(duration='60'), streams=[video]), probe_version=version)
            with patch('server.tv_db.cache_get', return_value=entry):
                self.assertEqual(media.cached_probe('film') is not None, known)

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

    def test_a_page_never_ends_between_two_of_one_start(self):
        def cue(start, size):
            return b'00:00:%02d.000 --> 00:01:00.000\n' % start + b'A' * size + b'\n\n'
        for first in ([cue(10, 265_000)], [cue(1, 1000)] * 23 + [cue(9, 225_000), cue(10, 15_000)]):
            stream = io.BytesIO(b''.join([*first, cue(10, 1000), cue(11, 1000), cue(12, 1000)]))
            page, offset = media.subtitle_page(stream, -1)
            self.assertEqual((page.count(b'00:00:10'), page.count(b'00:00:11')), (2, 0))
            stream.seek(offset)
            self.assertEqual(media.subtitle_page(stream, 10)[0].count(b'-->'), 2)
        page, _ = media.subtitle_page(io.BytesIO(cue(10, 1_000_000) * 40), -1)
        self.assertLess(len(page), 6 * 1024**2)

    def test_a_line_that_is_over_is_left_out_and_comes_again_after_a_jump_back(self):
        m, _ = self.media()
        rows = [(5, 100), (10, 20), (40, 56), (41, 56.1), (70, 80)]
        clock = lambda t: f'00:{int(t) // 60:02}:{t % 60:06.3f}'
        lines = [f'{clock(a)} --> {clock(b)}\n0 0 9 9 9 9 ' + 'A' * 100_000 + '\n\n' for a, b in rows]
        lines[1] += 'the rest of a line of text with an empty row\n\n'
        m.subtitles(0, 1, -1, 60)
        (m.directory / 'sub.vtt').write_text('WEBVTT\n\n' + ''.join(lines))
        page = lambda after, pos: [r for r in rows if f'{clock(r[0])} -->'.encode() in m.subtitles(0, 1, after, pos)]
        self.assertEqual(page(-1, 60), [(5, 100), (41, 56.1), (70, 80)])
        self.assertEqual(page(-1, 90), [(5, 100)])
        self.assertEqual(page(-1, 12), rows[:3])        # A page is full after 256 KiB.
        self.assertEqual(page(5, 150), [])
        self.assertEqual(page(5, 12), rows[1:4])

    def test_the_end_of_a_process_that_just_died(self):
        proc = Mock(pid=1, poll=lambda: None)
        with patch.object(media.os, 'killpg', side_effect=PermissionError):
            media.terminate(proc)
        proc.wait.assert_called_with()


if __name__ == '__main__':
    unittest.main()
