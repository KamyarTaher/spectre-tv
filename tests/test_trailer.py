"""Trailers: the right voice, a full-speed ranged fetch, and a finished MP4 served with ranges."""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
from urllib.parse import urlsplit
import urllib.request
import zipfile


from server import streamer
from server import tv_catalog
from server import tv_stream_media
from server import tv_trailer

ROOT = tv_trailer.ROOT
FFMPEG = tv_stream_media.FFMPEG if os.access(tv_stream_media.FFMPEG, os.X_OK) else shutil.which('ffmpeg')
BLOCKED = 'ERROR: The uploader has not made this video available in your country'
LOCAL, OTHER = {'key': '0GpEwQeO6hg', 'lang': 'en', 'name': 'Trailer'}, {'key': 'm8JUmBgHejI', 'lang': 'it', 'name': 'Final Trailer'}


def entry(*urls, duration=143, spares=()):
    return {'tracks': [{'url': u, 'hosts': [urlsplit(u).netloc, *spares], 'ua': 'test', 'ranged': True} for u in urls],
            'duration': duration}


class TrailerCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.enterContext(mock.patch.object(streamer.core, "STATE", Path(self.temp.name)/"state"))
        self.addCleanup(self.temp.cleanup)
        for cache in (tv_trailer._pos_cache, tv_trailer._neg_cache, tv_trailer._lookups, tv_trailer._jobs, tv_trailer._hunts,
                      tv_trailer._choices):
            cache.clear()
        for patch in (mock.patch.object(tv_trailer, 'ROOT', Path(self.temp.name) / 'trailers'),
                      mock.patch.object(tv_trailer, 'find_ytdlp', return_value='/bin/yt-dlp')):
            patch.start()
            self.addCleanup(patch.stop)


class TestVersionChoice(TrailerCase):
    def test_key_allowlist(self):
        self.assertEqual(tv_trailer.clean_key('m8JUmBgHejI'), 'm8JUmBgHejI')
        for bad in ('../etc/passwd', 'abc;rm -rf /', 'short', None, '--exec=x y'):
            self.assertEqual(tv_trailer.clean_key(bad), '')

    def choose(self, *items, playable=(), hits=(), until='found', **kw):
        """The key and voice chosen, the videos looked up and the searches made."""
        looked, asked = [], []
        tv_trailer._choices.clear()

        def extract(_, key):
            looked.append(key)
            year = playable.get(key) if isinstance(playable, dict) else None
            return (dict(entry('https://v', 'https://a'), year=year), None) if key in playable else (None, BLOCKED)

        def search(query):
            asked.append(query)
            return list(hits)

        with mock.patch.object(tv_trailer, '_extract', side_effect=extract), \
                mock.patch.object(tv_trailer, '_search', side_effect=search), \
                mock.patch.object(tv_trailer, 'ready', return_value=Path('x.mp4')):
            found, error = tv_trailer.resolve_trailer(list(items), until=until, **kw)
        return found and (found['key'], found['voice']), looked, asked

    def test_selected_language_then_subtitled_then_alternative(self):
        subs = dict(LOCAL, key='subs0000001', name='Trailer with subtitles')
        all_keys = {subs['key'], LOCAL['key'], OTHER['key']}
        self.assertEqual(self.choose(subs, OTHER, LOCAL, playable=all_keys)[0], (LOCAL['key'], 'EN'))
        self.assertEqual(self.choose(subs, OTHER, LOCAL, playable=all_keys, spoken='it')[0], (OTHER['key'], 'IT'))
        tv_trailer._pos_cache.clear()
        self.assertEqual(self.choose(subs, OTHER, playable=all_keys)[0], (subs['key'], 'EN'))
        clip = dict(LOCAL, key='clip0000001', type='Clip')
        self.assertEqual(self.choose(clip, OTHER, playable={'clip0000001', OTHER['key']})[0], (OTHER['key'], 'IT'))

    RUNNER = {'title': 'Runner', 'original_title': 'Runner', 'year': 2026}

    def test_a_local_trailer_blocked_here_is_replaced_by_another_local_one(self):
        blocked = dict(LOCAL, name='THE RACE Trailer 4K (2026) | Alan Ritchson')
        video = lambda key, title, seconds=120, views=1000: dict(id=key, title=title, duration=seconds, view_count=views)
        hits = [video('other000001', 'THE RUNNER Trailer (2026) Gal Gadot', views=9e6),
                video('translated1', 'Official trailer for Runner', views=9e6),
                video('subtitled01', 'RUNNER Trailer subtitled (2026)', views=9e6),
                video('review00001', 'RUNNER Trailer (2026) review', 1600, 9e6),
                video('remake00001', 'RUNNER Trailer (1999)', views=9e6),
                video('small000001', 'THE RACE Trailer (2026) Action', views=50),
                video('right000001', 'The Race - Official Trailer', views=20)]
        found, looked, asked = self.choose(blocked, OTHER, film=self.RUNNER, hits=hits,
                                           playable={'right000001': 2026, 'small000001': 2026, OTHER['key']: 2026})
        self.assertEqual(found, ('right000001', 'EN'), 'an official one first')
        self.assertEqual(sorted(asked), ['Runner 2026 official trailer en-US', 'the race 2026 official trailer en-US'])
        self.assertEqual(sorted(looked), sorted([blocked['key'], OTHER['key'], 'right000001']))
        self.assertEqual(self.choose(blocked, OTHER, film=self.RUNNER, playable={'right000001'})[2], [], 'kept for a day')

    def test_without_a_local_trailer_the_search_and_the_fallback_run_together(self):
        both = threading.Barrier(2, timeout=5)
        with mock.patch.object(tv_trailer, '_extract', side_effect=lambda *_: both.wait() and None or (entry('https://v'), None)), \
                mock.patch.object(tv_trailer, '_search', side_effect=lambda _: both.wait() and None or []):
            found, _ = tv_trailer.resolve_trailer([OTHER], film=self.RUNNER, until='found')
        self.assertEqual((found['key'], found['voice'], both.broken), (OTHER['key'], 'IT', False))

    def test_another_film_of_the_same_name_is_not_taken_for_this_one(self):
        undated = dict(id='undated0001', title='Dune - Official Trailer', duration=200, view_count=1)
        film = {'title': 'Dune', 'original_title': 'Dune', 'year': 2021}
        self.assertEqual(self.choose(OTHER, film=film, hits=[undated], playable={'undated0001': 2020, OTHER['key']: 2020})[0], ('undated0001', 'EN'))
        for cache in (tv_trailer._pos_cache, tv_trailer._hunts):
            cache.clear()
        self.assertEqual(self.choose(OTHER, film=film, hits=[undated], playable={'undated0001': 2024, OTHER['key']: 2020})[0], (OTHER['key'], 'IT'))
        old = dict(film, year=1984)
        self.assertEqual(self.choose(OTHER, film=old, hits=[undated], playable={'undated0001': 2020, OTHER['key']: 2020})[0], (OTHER['key'], 'IT'))

    def test_a_failed_search_still_leaves_the_english_trailer(self):
        with mock.patch.object(tv_trailer, '_search', side_effect=OSError('offline')), \
                mock.patch.object(tv_trailer, '_extract', return_value=(entry('https://v'), None)):
            self.assertEqual(tv_trailer.resolve_trailer([OTHER], film=self.RUNNER, until='found')[0]['voice'], 'IT')

    def test_a_click_checks_the_runner_up_at_the_same_time(self):
        both = threading.Barrier(2, timeout=5)

        def extract(_, key):
            both.wait()     # Passes only when two versions are looked up together.
            return (None, BLOCKED) if key == LOCAL['key'] else (entry('https://v', 'https://a'), None)

        second = dict(OTHER, key='second00001')
        with mock.patch.object(tv_trailer, '_extract', side_effect=extract), mock.patch.object(tv_trailer, 'ready', return_value=Path('x')):
            self.assertEqual(tv_trailer.resolve_trailer([dict(OTHER, key=LOCAL['key']), second])[0]['key'], 'second00001')

    def test_a_page_preparing_a_trailer_looks_up_one_version_and_the_click_joins_it(self):
        release, calls = threading.Event(), []

        def extract(_, key):
            calls.append(key)
            release.wait(5)
            return entry('https://v'), None

        with mock.patch.object(tv_trailer, '_extract', side_effect=extract):
            answers = []
            threads = [threading.Thread(target=lambda: answers.append(tv_trailer.resolve_trailer([LOCAL, OTHER], until='found')))
                       for _ in range(3)]
            for t in threads:
                t.start()
            time.sleep(.1)
            release.set()
            for t in threads:
                t.join(5)
        self.assertEqual(calls, [LOCAL['key']])
        self.assertEqual({a[0]['key'] for a in answers}, {LOCAL['key']})

    def test_an_expiring_url_is_never_kept_past_its_own_deadline(self):
        soon = f'https://v/play?expire={int(time.time()) + 1200}&n=1'
        with mock.patch.object(tv_trailer, '_extract', return_value=(entry(soon), None)):
            tv_trailer.lookup('expiring123').result(5)
        left = tv_trailer._pos_cache['expiring123']['exp'] - time.monotonic()
        self.assertTrue(300 < left < 601, left)

    def test_the_spare_hosts_come_from_the_url_youtube_gave(self):
        url = 'https://rr5---sn-2oh0j5-53.googlevideo.com/videoplayback?expire=1&mn=sn-2oh0j5-53%2Csn-1giz7n7l&fvip=4&n=x'
        self.assertEqual(tv_trailer._hosts(url), ['rr5---sn-2oh0j5-53.googlevideo.com',
                         'rr4---sn-1giz7n7l.googlevideo.com', 'rr4---sn-2oh0j5-53.googlevideo.com'])
        for odd in ('https://host/x', 'https://host/x?mn=evil.example%2F&fvip=1', 'https://host/x?mn=sn-a&fvip=1.evil'):
            self.assertEqual(tv_trailer._hosts(odd), ['host'])

    def test_yt_dlp_is_asked_for_direct_files_first_and_for_manifests_only_if_there_are_none(self):
        info = {'duration': 90, 'requested_formats': [
            {'url': 'https://v', 'protocol': 'https', 'http_headers': {'User-Agent': 'UA'}},
            {'url': 'https://a.m3u8', 'protocol': 'm3u8_native'}]}
        runs = [subprocess.CompletedProcess([], 1, '', 'ERROR: Requested format is not available.'),
                subprocess.CompletedProcess([], 0, json.dumps(info), '')]
        with mock.patch.object(tv_trailer.subprocess, 'run', side_effect=runs) as run:
            found, _ = tv_trailer._extract('/bin/yt-dlp', OTHER['key'])
        self.assertIn('youtube:skip=hls,dash,translated_subs', run.call_args_list[0].args[0])
        self.assertNotIn('--extractor-args', run.call_args_list[1].args[0])
        self.assertEqual([t['ranged'] for t in found['tracks']], [True, False])
        self.assertEqual((found['tracks'][0]['ua'], found['duration']), ('UA', 90))


@unittest.skipUnless(FFMPEG, 'FFmpeg is required')
class TestRangedFetch(TrailerCase):
    @classmethod
    def setUpClass(cls):
        cls.media = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.media.cleanup)
        base = [FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi']
        out = ['-movflags', 'frag_keyframe+empty_moov+default_base_moof', '-f', 'mp4']
        cls.files = {'/v': Path(cls.media.name) / 'v.mp4', '/a': Path(cls.media.name) / 'a.mp4'}
        subprocess.run([*base, '-i', 'testsrc2=size=320x180:rate=24:duration=12', '-c:v', 'libx264', '-threads', '1', '-g', '24',
                        '-pix_fmt', 'yuv420p', *out, str(cls.files['/v'])], check=True)
        subprocess.run([*base, '-i', 'sine=frequency=440:duration=12', '-c:a', 'aac', *out, str(cls.files['/a'])], check=True)

    def setUp(self):
        super().setUp()
        test = self
        self.ranges, self.drop, self.status, self.gate = [], 0, 206, None

        class Origin(BaseHTTPRequestHandler):
            def do_GET(self):
                header = self.headers.get('Range', '')
                test.ranges.append((self.path, header))
                start, _, end = header.removeprefix('bytes=').partition('-')
                if self.path == '/stub':
                    self.send_error(403)
                    return
                data = test.files[self.path].read_bytes()
                if test.status != 206 or not end:
                    # YouTube throttles an open-ended request: the fetch must never send one.
                    self.send_error(test.status if test.status != 206 else 429)
                    return
                body = data[int(start):int(end) + 1]
                self.send_response(206)
                self.send_header('Content-Range', f'bytes {start}-{int(start) + len(body) - 1}/{len(data)}')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                if self.path == '/v' and test.drop and int(start):
                    test.drop -= 1
                    self.wfile.write(body[:len(body) // 2])
                    self.close_connection = True
                    self.connection.close()
                    return
                if self.path == '/v' and test.gate and int(start):
                    test.gate.wait(10)
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        self.origin = self.serve(Origin)
        self.app = self.serve(streamer.Handler)
        self.lookups = []

        def extract(_, key):
            self.lookups.append(key)
            return entry(self.origin + '/v', self.origin + '/a', duration=12), None

        for patch in (mock.patch.object(tv_stream_media, 'FFMPEG', FFMPEG), mock.patch.object(tv_trailer, 'RANGE', 150_000),
                      mock.patch.object(tv_trailer, '_extract', side_effect=extract)):
            patch.start()
            self.addCleanup(patch.stop)

    def serve(self, handler):
        server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        server.daemon_threads = True
        server.manager = self.manager = mock.Mock()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .02}, daemon=True).start()
        return 'http://127.0.0.1:%d' % server.server_port

    def get(self, key=OTHER['key'], **headers):
        url = f'{self.app}/api/tv/stream/trailer/{key}.mp4'
        return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=15)

    def duration(self, data):
        path = Path(self.temp.name) / 'check.mp4'
        path.write_bytes(data)
        text = subprocess.run([FFMPEG, '-hide_banner', '-i', str(path), '-f', 'null', '-'],
                              capture_output=True, text=True).stderr
        self.assertNotIn('Invalid data', text)
        self.assertIn('Video: h264', text)
        self.assertIn('Audio: aac', text)
        hours, minutes, seconds = text.rpartition('time=')[2].split()[0].split(':')
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)

    def test_the_finished_file_is_indexed_first_and_served_with_ranges(self):
        with self.get(Range='bytes=0-') as r:
            self.assertEqual(r.status, 206)
            served = r.read()
        path = tv_trailer.ROOT / f"{OTHER['key']}.mp4"
        data = path.read_bytes()
        self.assertEqual(data, served)
        self.assertLess(data.find(b'moov'), data.find(b'mdat'), 'the index comes first')
        self.assertAlmostEqual(self.duration(data), 12, delta=.3)
        self.assertTrue(all(r.split('-')[1] for _, r in self.ranges), self.ranges)
        self.assertGreater(len(self.ranges), 3)
        asked = len(self.ranges)
        self.get().read()
        self.assertEqual((len(self.ranges), self.lookups), (asked, [OTHER['key']]), 'nothing is fetched twice')
    def test_two_viewers_and_the_warmed_button_share_one_download(self):
        self.gate = threading.Event()
        tv_trailer.resolve_trailer([OTHER], until='started')
        answers = []
        viewers = [threading.Thread(target=lambda: answers.append(self.get().read())) for _ in range(2)]
        for v in viewers:
            v.start()
        time.sleep(.2)
        self.assertEqual(answers, [], 'never an unfinished file')
        self.gate.set()
        for v in viewers:
            v.join(15)
        self.assertEqual(answers, [(tv_trailer.ROOT / (OTHER["key"] + ".mp4")).read_bytes()] * 2)
        self.assertEqual(sorted(p for p, r in self.ranges if r == 'bytes=0-149999'), ['/a', '/v'], 'one request per track')

    def live(self, key=OTHER['key']):
        return urllib.request.urlopen(f'{self.app}/api/tv/stream/trailer/{key}.live.mp4', timeout=15)

    def test_a_trailer_begins_while_it_is_still_arriving(self):
        self.gate = threading.Event()
        with self.live() as r:
            self.assertEqual((r.status, r.headers['Content-Type'], r.headers['Content-Length']), (200, 'video/mp4', None))
            first = r.read(30_000)
            self.assertIn(b'moof', first)
            length, clock = first[first.index(b'mehd') + 8:], first[first.index(b'mvhd') + 16:]
            self.assertEqual(int.from_bytes(length[:8], 'big') / int.from_bytes(clock[:4], 'big'), 12, 'a television stops where the length says so')
            self.assertEqual(self.kept(), [], 'the rest has not even left YouTube')
            self.gate.set()
            self.assertAlmostEqual(self.duration(first + r.read()), 12, delta=.3)
        self.assertTrue(tv_trailer.ready(OTHER['key']))
        self.assertEqual(self.kept(), [f"{OTHER['key']}.mp4"])
        self.assertEqual(list(tv_trailer.ROOT.glob('*.live')), [])
        with self.live() as r:
            self.assertEqual(r.read(), (tv_trailer.ROOT / (OTHER["key"] + ".mp4")).read_bytes(), 'then the finished file answers')
        self.assertEqual(self.lookups, [OTHER['key']])

    def test_a_trailer_cut_on_its_way_never_looks_finished(self):
        self.gate = threading.Event()
        with self.live() as r:
            r.read(30_000)
            self.status = 403
            self.gate.set()
            with self.assertRaises(http.client.IncompleteRead):
                r.read()

    def test_a_page_left_open_downloads_ahead_only_while_nobody_watches(self):
        def ask():
            body = json.dumps({'keys': [OTHER], 'until': 'idle'}).encode()
            request = urllib.request.Request(self.app + '/api/tv/stream/trailer/resolve', data=body, headers={'Content-Type': 'application/json'})
            with urllib.request.urlopen(request, timeout=15) as r:
                self.assertEqual(json.load(r)['key'], OTHER['key'])

        self.manager.sessions = {'sid': mock.Mock(held=False)}
        ask()
        self.assertEqual((self.ranges, dict(tv_trailer._jobs)), ([], {}))
        self.manager.sessions = {}
        ask()
        self.assertEqual(list(tv_trailer._jobs), [OTHER['key']])
        self.assertTrue(tv_trailer.ready(OTHER['key']))

    def fetched(self, key=OTHER['key']):
        self.get(key).read()
        return self.duration((tv_trailer.ROOT / f'{key}.mp4').read_bytes())

    def test_a_dropped_connection_resumes_where_it_stopped(self):
        self.drop = 2
        self.assertAlmostEqual(self.fetched(), 12, delta=.3)
        starts = [int(r[6:].split('-')[0]) for path, r in self.ranges if path == '/v']
        self.assertEqual(starts[:2], [0, 150_000])
        # Whether the half that arrived is kept depends on the urllib3 version. Going back to zero never does.
        self.assertIn(starts[2], (150_000, 225_000))
        self.assertEqual(starts, sorted(starts))

    def test_a_silent_edge_is_replaced_by_its_spare(self):
        dead = 'http://127.0.0.1:9'
        found = entry(dead + '/v', dead + '/a', duration=12, spares=[urlsplit(self.origin).netloc])
        with mock.patch.object(tv_trailer, '_extract', return_value=(found, None)):
            self.assertAlmostEqual(self.fetched(), 12, delta=.3)

    def test_a_refused_url_is_looked_up_once_more_then_reported(self):
        self.status = 403
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.get()
        self.assertEqual(caught.exception.code, 502)
        self.assertEqual(self.lookups, [OTHER['key']] * 2)
        self.assertEqual((tv_trailer._pos_cache, dict(tv_trailer._jobs)), ({}, {}))
        self.assertEqual(list(tv_trailer.ROOT.iterdir()), [])

    def test_a_link_that_stops_early_is_replaced_before_anybody_waits_for_it(self):
        def extract(_, key):
            self.lookups.append(key)
            found = entry(self.origin + '/v', self.origin + ('/stub' if len(self.lookups) == 1 else '/a'), duration=12)
            for track, path in zip(found['tracks'], ('/v', '/a')):
                track['size'] = self.files[path].stat().st_size
            return found, None

        with mock.patch.object(tv_trailer, '_extract', side_effect=extract):
            tv_trailer.resolve_trailer([OTHER], until='found')
            self.assertEqual(self.lookups, [OTHER['key']] * 2)
            self.assertTrue(all(int(a) == int(b) for _, r in self.ranges for a, b in [r[6:].split('-')]), 'one byte each')
            self.assertAlmostEqual(self.fetched(), 12, delta=.3)
        self.assertEqual(len(self.lookups), 2)

    def test_a_download_that_dies_midway_is_never_shown_shorter_and_the_next_version_is(self):
        def extract(_, key):
            self.lookups.append(key)
            track = '/gone' if key == LOCAL['key'] else '/v'
            return entry(self.origin + track, self.origin + '/a', duration=12), None

        self.files['/gone'] = self.files['/v']
        self.addCleanup(self.files.pop, '/gone')
        whole = self.files['/v'].read_bytes()
        real = tv_trailer.requests.Session.get

        def get(session, url, **kw):
            if url.endswith('/gone') and not kw['headers']['Range'].startswith('bytes=0-'):
                raise tv_trailer.requests.ConnectionError('gone')
            return real(session, url, **kw)

        with mock.patch.object(tv_trailer, '_extract', side_effect=extract), mock.patch.object(tv_trailer.time, 'sleep'), \
                mock.patch.object(tv_trailer.requests.Session, 'get', get):
            found, _ = tv_trailer.resolve_trailer([LOCAL, OTHER])
        self.assertGreater(len(whole), 150_000)
        self.assertEqual(found['key'], OTHER['key'])
        self.assertEqual(self.kept(), [f"{OTHER['key']}.mp4"])

    def kept(self):
        return sorted(p.name for p in tv_trailer.ROOT.glob('*.mp4'))

    def test_the_trailer_used_longest_ago_makes_room(self):
        self.get().read()
        size = (tv_trailer.ROOT / f"{OTHER['key']}.mp4").stat().st_size
        with mock.patch.object(tv_trailer, '_room', return_value=int(size * 2.5)):
            self.get('second00001').read()
            self.get().read()           # Seen again: the other one leaves first.
            self.get('third000001').read()
        self.assertEqual(self.kept(), sorted([f"{OTHER['key']}.mp4", 'third000001.mp4']))

    def test_with_little_free_disk_the_films_come_first(self):
        usage = lambda free: mock.patch.object(tv_trailer.shutil, 'disk_usage', return_value=mock.Mock(free=free))
        with usage(100 << 30):
            self.assertEqual(tv_trailer._room(), tv_trailer.KEEP_BYTES)
        with usage(50 << 30):
            self.assertEqual(tv_trailer._room(), tv_trailer.MAX_BYTES)

    def restart(self):
        for cache in (tv_trailer._pos_cache, tv_trailer._neg_cache, tv_trailer._jobs, tv_trailer._hunts, tv_trailer._choices):
            cache.clear()
        tv_trailer.load()

    def test_a_known_title_starts_at_once_also_after_a_restart(self):
        film = {'title': 'Runner', 'year': 2026}
        with mock.patch.object(tv_trailer, '_search', return_value=[]):
            first, _ = tv_trailer.resolve_trailer([OTHER], film=film)
        (tv_trailer.ROOT / 'half.new').write_bytes(b'x')
        self.restart()
        self.assertEqual(sorted(p.name for p in tv_trailer.ROOT.iterdir()), sorted([f"{OTHER['key']}.mp4", 'choices.json']))
        with mock.patch.object(tv_trailer, '_search', side_effect=AssertionError), \
                mock.patch.object(tv_trailer, '_extract', side_effect=AssertionError):
            for until in ('found', 'started', 'ready'):
                again, _ = tv_trailer.resolve_trailer([OTHER], film=film, until=until)
                self.assertEqual((again, again['here']), (first, True), until)
        self.assertAlmostEqual(self.fetched(), 12, delta=.3)
        # The file made room for others: its version is still known, one lookup is enough.
        self.lookups.clear()
        (tv_trailer.ROOT / f"{OTHER['key']}.mp4").unlink()
        with mock.patch.object(tv_trailer, '_search', side_effect=AssertionError):
            self.assertTrue(tv_trailer.resolve_trailer([OTHER], film=film)[0]['here'])
        self.assertEqual(self.lookups, [OTHER['key']])

    def test_a_version_taken_down_since_is_replaced(self):
        second = dict(OTHER, key='second00001')
        chosen, _ = tv_trailer.resolve_trailer([OTHER, second])
        self.assertEqual(chosen['key'], OTHER['key'])
        self.restart()
        (tv_trailer.ROOT / f"{OTHER['key']}.mp4").unlink()
        real = tv_trailer._extract
        with mock.patch.object(tv_trailer, '_extract', side_effect=lambda b, key: (None, BLOCKED) if key == OTHER['key'] else real(b, key)):
            self.assertEqual(tv_trailer.resolve_trailer([OTHER, second])[0]['key'], 'second00001')
        self.assertEqual(tv_trailer.resolve_trailer([OTHER, second], until='found')[0]['key'], 'second00001')

    def test_the_shelves_are_fetched_ahead_a_few_at_a_time_and_never_during_a_film(self):
        keys = [f'shelf00000{i}' for i in range(5)]
        shelf = [{'keys': [dict(OTHER, key=key)], 'film': {'title': key, 'year': 2026}} for key in keys]
        blocked = [{'keys': [dict(LOCAL)], 'film': {'title': 'Blocked', 'year': 2026}}]
        real = tv_trailer._extract
        stock = lambda items=shelf, **kw: tv_trailer.stock(items, limit=2, pause=0, **kw)
        with mock.patch.object(tv_trailer, '_search', return_value=[]), \
                mock.patch.object(tv_trailer, '_extract', side_effect=lambda b, key: (None, BLOCKED) if key == LOCAL['key'] else real(b, key)):
            self.assertEqual(stock(busy=lambda: True), 0)
            self.assertEqual((self.lookups, self.kept()), ([], []))
            self.assertEqual(stock(blocked + shelf), 2)
            self.assertEqual(self.kept(), ['shelf000000.mp4'])
            self.assertEqual(stock(blocked + shelf), 2, 'what plays nowhere here is not asked for again today')
            self.assertEqual(self.kept(), [k + '.mp4' for k in keys[:3]])
            self.assertEqual(stock(blocked + shelf), 2)
            self.assertEqual((self.kept(), self.lookups), ([k + '.mp4' for k in keys], keys))
            self.assertEqual(stock(blocked + shelf), 0)
            # A title nobody shows any more leaves before the shelves do.
            size = tv_trailer._jobs[keys[0]].size
            tv_trailer.resolve_trailer([dict(OTHER, key='elsewhere01')])
            stock()
            with mock.patch.object(tv_trailer, '_room', return_value=int(size * 5.5)):
                tv_trailer._evict()
        self.assertEqual(self.kept(), [k + '.mp4' for k in keys])

    def test_a_third_download_waits_for_its_turn(self):
        self.gate = threading.Event()
        for key in ('first000001', 'second00001', 'third000001'):
            tv_trailer.resolve_trailer([dict(OTHER, key=key)], until='started')
        time.sleep(.3)
        self.assertEqual(sum(r == 'bytes=0-149999' and p == '/v' for p, r in self.ranges), 2)
        self.gate.set()
        self.assertEqual(tv_trailer.ready('third000001').name, 'third000001.mp4')


class TestResident(unittest.TestCase):
    """yt-dlp kept in memory, with a small stand-in for the real one."""
    FAKE = '''
import os, time
class YoutubeDL:
    def __init__(self, options): self.options = options
    def __enter__(self): return self
    def __exit__(self, *_): pass
    def extract_info(self, url, download, process):
        if 'slow' in url: time.sleep(.6)
        if 'gone' in url: raise RuntimeError("ERROR: Video unavailable")
        if 'die' in url: os._exit(3)
        if not process: return {'entries': iter([{'id': 'a', 'title': url, 'duration': 90, 'view_count': 5, 'noise': 1}])}
        return {'duration': 90, 'upload_date': '20260101', 'formats': ['noise'], 'requested_formats': [
            {'url': 'https://v/' + str(os.getpid()), 'protocol': 'https', 'filesize': 7, 'http_headers': {'User-Agent': 'UA'}, 'x': 1}]}
'''

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.release = Path(temp.name) / 'yt-dlp'       # A zip archive, like the real one.
        with zipfile.ZipFile(self.release, 'w') as archive:
            archive.writestr('yt_dlp.py', self.FAKE)
        resident = tv_trailer.Resident()
        self.addCleanup(lambda: resident.proc and resident.proc.stdin.close())
        for patch in (mock.patch.object(tv_trailer, 'find_ytdlp', return_value=str(self.release)),
                      mock.patch.object(tv_trailer, '_resident', resident)):
            patch.start()
            self.addCleanup(patch.stop)

    def track(self, key='video000001'):
        found, reason = tv_trailer._extract(tv_trailer.find_ytdlp(), key)
        return (found['tracks'][0] if found else None), reason

    def test_one_process_answers_several_questions_at_a_time(self):
        with mock.patch.object(tv_trailer.subprocess, 'run', side_effect=AssertionError):
            track, _ = self.track()
            self.assertEqual((track['size'], track['ua'], track['ranged']), (7, 'UA', True))
            slow = threading.Thread(target=self.track, args=('slow0000001',))
            slow.start()
            time.sleep(.1)
            self.assertEqual(self.track()[0]['url'], track['url'], 'the same process')
            self.assertTrue(slow.is_alive(), 'a slow answer holds nobody up')
            slow.join()
            self.assertEqual(self.track('gone0000001'), (None, 'ERROR: Video unavailable'))
            self.assertEqual(tv_trailer._search('Dune'), [{'id': 'a', 'title': 'ytsearch8:Dune', 'duration': 90, 'view_count': 5}])
            os.utime(self.release, (1, 1))
            self.assertNotEqual(self.track()[0]['url'], track['url'], 'an update starts a new one')

    def test_when_it_stops_a_new_process_answers_instead(self):
        info = {'duration': 90, 'requested_formats': [{'url': 'https://cli', 'protocol': 'https'}]}
        with mock.patch.object(tv_trailer.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, json.dumps(info), '')):
            self.assertEqual(self.track('die00000001')[0]['url'], 'https://cli')
        self.assertTrue(self.track()[0]['url'].startswith('https://v/'), 'and the next question starts it again')


class TestShelf(unittest.TestCase):
    def test_the_titles_seen_first_on_each_tab_are_asked_for_first_and_exactly_as_the_page_does(self):
        item = lambda i, kind='movie': {'media_type': kind, 'id': i}
        tabs = {'home': [{'items': [item(1), item(2), item(3)]}, {'items': [item(4), item(1)]}],
                'series': [{'items': [item(9, 'tv')]}]}

        def raw(_, i):
            video = {'site': 'YouTube', 'key': f'key{i:08}', 'type': 'Trailer', 'iso_639_1': 'en', 'name': 'BA', 'official': True}
            return {'videos': {'results': [] if i == 2 else [video]}, 'id': i}

        card = lambda r, kind, ctx: {'title': f"T{r['id']}", 'original_title': 'O', 'year': 2026, 'id': r['id'], 'poster': 'x'}
        with mock.patch.object(tv_catalog.tv_db, 'get_secret', return_value='k'), \
                mock.patch.object(tv_catalog.core, 'stream_active', return_value=None), \
                mock.patch.object(tv_catalog, 'get_home', side_effect=lambda tab: {'rows': tabs.get(tab)}), \
                mock.patch.object(tv_catalog, 'detail_metadata', side_effect=raw), \
                mock.patch.object(tv_catalog, '_context', return_value={}), \
                mock.patch.object(tv_catalog, '_normalize_tmdb_item', side_effect=card):
            shelf = tv_catalog.trailer_shelf(limit=3)
        self.assertEqual([s['film'] for s in shelf], [{'title': t, 'original_title': 'O', 'year': 2026} for t in ('T1', 'T9', 'T3')])
        self.assertEqual(shelf[0]['keys'], tv_catalog._extract_trailers(raw('', 1)['videos']))


if __name__ == '__main__':
    unittest.main()
