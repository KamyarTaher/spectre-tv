"""Deterministic tests with no access to a live daemon, library or GPU."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import random
import signal
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
from server import core
from server import streamer
from server import tv_library
from server import tv_stream_media as media

import lt_stub

H = 'a' * 40
BODY = dict(media_type='movie', tmdb_id=33, title='Film', year=2025, client='client')
KEY = ('movie', 33, 0, 0)


def result(data):
    return Mock(**{'json.return_value': data})


def audio(lang, title='', **flags):
    return dict(codec_type='audio', codec_name='ac3', tags=dict(language=lang, title=title),
                disposition=flags, channels=6)


def sub(lang, title='', codec='subrip', **flags):
    return dict(codec_type='subtitle', codec_name=codec, tags=dict(language=lang, title=title), disposition=flags)


def info(*tracks):
    video = dict(codec_type='video', codec_name='hevc', profile='Main 10', width=1920, height=1080)
    return dict(streams=[video, *tracks], format={'duration': '6509.408'})


class StreamTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.root = root / 'cache'
        self.root.mkdir()
        from server.config import Settings
        self.media_dir = root / 'library'
        (self.media_dir/'movies').mkdir(parents=True)
        (self.media_dir/'incomplete').mkdir()
        core.configure(Settings(self.media_dir/'movies', self.media_dir/'series', root/'state'))
        self.enterContext(patch.object(streamer.tv_thumbs, 'schedule'))
        self.path = self.media_dir/'movies'/'Film (2025) {tmdb-33}.mkv'
        self.manager = streamer.Manager(self.root)
        self.addCleanup(lambda: self.manager.stop(self.manager.active))

    def reserved(self, n=12, width=4):
        """A file the engine reserved on disk: nothing in it is verified yet."""
        path = self.media_dir/'incomplete'/self.path.name
        path.write_bytes(bytes(n))
        engine = lt_stub.Engine(path, n, width)
        return path, engine, lt_stub.reader(self, engine)

    def test_preallocated_bytes_are_never_served_and_a_closed_reader_lets_go(self):
        path, engine, p = self.reserved()
        self.assertEqual((p.prefix, p.complete), (0, False))
        path.write_bytes(b'good'*3)
        engine.verify(0, 2)
        self.assertEqual(p.read(8, 4), b'good')
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(p.read, 1, 9)
            time.sleep(.04)
            self.assertFalse(future.done())
            p.close()
            with self.assertRaises(InterruptedError):
                future.result(timeout=2)

    def test_piece_span_property(self):
        rng = random.Random(431)
        for _ in range(100):
            off, size, width = rng.randrange(200), rng.randint(1, 200), rng.randint(1, 64)
            meta = lt_stub.Engine(self.path, size, width, offset=off).meta()
            p = lt_stub.piece_file(H, meta=meta)
            self.assertEqual(sum(p.span(i)[1]-p.span(i)[0] for i in range(p.first, p.last+1)), size)
            for byte in range(size):
                piece = p.piece(byte)
                a, b = p.span(piece)
                self.assertTrue(a <= byte < b)
                self.assertEqual(piece, (off+byte)//width)

    def test_automatic_start_adapts_to_bitrate_and_never_needs_a_click(self):
        self.assertEqual(streamer.startup_buffer(1500, 1000, 3600), 2)
        self.assertEqual(streamer.startup_buffer(0, 1000, 3600), 18)
        self.assertEqual(streamer.startup_buffer(4000, 1000, 1), 1)
        self.local()
        with patch.object(media.Media, 'probe'):
            self.manager.open(BODY)
        s = self.manager.active
        s.media.duration = 100
        s.media.play = {'mode':'A', 'start':0, 't0':0}
        s.pieces = Mock(complete=False, error='', size=100000, prefix=1000, dl={'speed':4000},
                        advanced=time.monotonic())
        self.assertEqual(s.snapshot()['phase'], 'buffering')
        s.pieces.prefix = 2000
        self.assertEqual(s.snapshot()['phase'], 'ready')
        self.assertEqual(s.snapshot()['play']['mode'], 'A')
        s.pieces.playing.set.assert_called_once()
        s.pieces.dl['speed'] = 0
        self.assertEqual(s.snapshot()['phase'], 'ready')

    def test_ranges(self):
        for header, expected in [(None, (0, 10)), ('bytes=2-5', (2, 6)), ('bytes=-4', (6, 10)),
                                 ('bytes=4-', (4, 10)), ('bytes=9-20', (9, 10))]:
            self.assertEqual(streamer.interval(header, 10), expected)
        for bad in ('bytes=-', 'bytes=10-', 'bytes=2-1', 'bytes=2-4,6-7'):
            with self.assertRaises(streamer.Problem):
                streamer.interval(bad, 10)

    def test_send_survives_disconnect_in_headers_and_body(self):
        for error in (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            for stage in ('headers', 'body'):
                h = Mock(command='GET', close_connection=False)
                (h.headers_for if stage == 'headers' else h.wfile.write).side_effect = error
                streamer.Handler.send(h, {'ok': True})
                self.assertTrue(h.close_connection)

    def local(self):
        self.path.write_bytes(b'video')
        tv_library.scan(lookup=False)

    def test_disk_hit_never_opens_a_network_connection(self):
        self.local()
        with patch.object(core.requests.Session, 'request', side_effect=AssertionError):
            self.assertEqual(streamer.resolve(BODY).path, self.path)

    def test_leaving_while_the_title_is_being_found_opens_nothing(self):
        def resolving(body):
            self.manager.request('stop', {'client': body['client']})
            return streamer.Video(infohash=H)
        with patch.object(streamer, 'resolve', side_effect=resolving), self.assertRaises(InterruptedError):
            self.manager.open(BODY)
        self.assertIsNone(self.manager.active)

    def test_the_streamer_publishes_playback_state_at_open_after_probe_and_at_stop(self):
        self.local()
        calls = []
        self.manager.protect = lambda: calls.append(dict(core.setting('stream_active') or {}))
        with patch.object(media.Media, 'probe'):
            session = self.manager.open(BODY)
        self.assertEqual([c.get('sid') for c in calls], [session['sid']])
        self.manager.request('stop', {'sid': session['sid']})
        self.assertEqual(calls[-1], {})
        # A growing source publishes its bitrate once the probe knows the duration.
        video = dict(name=self.path.name, size=8_000_000, index=0, piece_range=[0, 1])
        source = streamer.Video(infohash=H, file=video)
        pieces = Mock(h=H, file_index=0, file_path='film.mkv', size=8_000_000, complete=False, error='', prefix=0, dl={}, advanced=time.monotonic())
        def probe(m, *args):
            m.duration = 4
        with patch.object(streamer, 'resolve', return_value=source), patch.object(tv_library, 'open_video', return_value=pieces), \
                patch.object(media.Media, 'probe', probe):
            self.manager.open(dict(BODY, client='other'))
            self.manager.active.probed.wait(2)
        self.assertEqual(calls[-1]['bps'], 2_000_000)
        self.assertTrue(calls[-1]['need_bandwidth'])

    def test_a_tv_clock_that_is_not_a_position_never_fails_a_heartbeat_or_a_stop(self):
        # The LG sent such positions on its "live" playlist: beat and stop answered 400.
        self.local()
        with patch.object(media.Media, 'probe'):
            session = self.manager.open(BODY)
        s = self.manager.active
        s.media.play, s.media.duration = {'mode': 'A', 'start': 0, 't0': 0}, 100
        self.manager.request('beat', dict(sid=s.sid, pos=40))
        for bad in (None, float('nan'), float('inf'), -1, 1797635129, 'x'):
            self.manager.request('beat', dict(sid=s.sid, pos=bad))
            self.assertEqual(s.pos, 40)
        self.manager.request('stop', dict(sid=session['sid'], pos=None, ended=True))
        self.assertIsNone(self.manager.active)
        self.assertEqual(tv_library.progress(KEY)['played_pct'], 40)

    def test_preemption_stopped_child_watchdog_and_saved_position(self):
        self.local()
        with patch.object(media.Media, 'probe'):
            old = self.manager.open(BODY)
            m = self.manager.active.media
            proc = m.video_proc = m.spawn([sys.executable, '-c', 'import time;time.sleep(300)'])
            os.killpg(proc.pid, signal.SIGSTOP)
            new = self.manager.open(dict(BODY, client='other'))
            self.assertNotEqual(old['sid'], new['sid'])
            self.assertIsNotNone(proc.returncode)
            with self.assertRaises(ProcessLookupError):
                os.kill(proc.pid, 0)
            self.assertFalse(m.directory.exists())
            s = self.manager.active
            s.media.play, s.media.duration = {'mode': 'A'}, 100
            self.manager.request('beat', dict(sid=s.sid, pos=50))
            self.manager.request('stop', dict(sid=old['sid']))
            self.assertIs(self.manager.active, s)
            s.beat -= 61
            self.manager.maintain()
            self.assertFalse(self.manager.active)
            self.assertFalse(list(self.root.iterdir()))
            self.assertEqual(tv_library.progress(KEY)['played_pct'], 50)

    def test_blocking_range_headers_and_cancelled_client(self):
        self.local()
        with patch.object(media.Media, 'probe'):
            self.manager.open(BODY)
        s = self.manager.active
        path, engine, s.pieces = self.reserved()
        path.write_bytes(b'good'*3)
        engine.verify(0, 2)
        server = streamer.ThreadingHTTPServer(('127.0.0.1', 0), streamer.Handler)
        server.manager = self.manager
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = 'http://127.0.0.1:%d' % server.server_port
        url = base + '/raw/' + s.sid + '?k=' + s.secret
        req = urllib.request.Request(url, headers={'Range': 'bytes=1-9'})
        with urllib.request.urlopen(req, timeout=3) as response, ThreadPoolExecutor(1) as pool:
            self.assertEqual(response.status, 206)
            self.assertEqual(response.headers['Content-Range'], 'bytes 1-9/12')
            self.assertEqual(response.headers['Content-Length'], '9')
            self.assertEqual(response.read(3), b'ood')
            future = pool.submit(response.read)
            time.sleep(.04)
            self.assertFalse(future.done())
            engine.verify()
            self.assertEqual(future.result(timeout=2), b'goodgo')
        bad = urllib.request.Request(base + '/api/tv/stream/stop', data=b'{}', headers={'Origin':'http://outside.invalid'})
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(bad, timeout=2)
        self.assertEqual(error.exception.code, 403)
        error.exception.close()
        self.assertIs(self.manager.active, s)

    def test_cancel_before_open_and_protected_soak(self):
        self.local()
        with patch.object(media.Media, 'probe'):
            self.manager.request('stop', {'client':'slow'})
            with self.assertRaises(InterruptedError):
                self.manager.open(dict(BODY, client='slow'))
            viewer = self.manager.open(BODY)
            with self.assertRaises(streamer.Problem) as error:
                self.manager.open(dict(BODY, client='test', only_if_idle=True))
            self.assertEqual(error.exception.status, 409)
            self.assertEqual(self.manager.active.sid, viewer['sid'])

    def test_backpressure_resumes_and_reaps_real_stopped_child(self):
        self.local()
        with patch.object(media.Media, 'probe'):
            session = self.manager.open(BODY)
        m = self.manager.active.media
        m.folder = m.directory / 'v1'
        m.folder.mkdir()
        for i in range(11):
            (m.folder / f's{i:05}.ts').touch()
        m.last_segment = time.monotonic()
        proc = m.video_proc = m.spawn([sys.executable, '-c', 'import time;time.sleep(300)'])
        m.maintain()
        self.assertTrue(m.paused)
        m.requested = 6
        m.maintain()
        self.assertFalse(m.paused)
        self.assertFalse((m.folder/'s00002.ts').exists())
        self.assertTrue((m.folder/'s00003.ts').exists())
        m.requested = 0
        m.maintain()
        self.assertTrue(m.paused)
        self.manager.request('stop', {'sid':session['sid']})
        self.assertIsNotNone(proc.returncode)
        self.assertFalse(list(self.root.iterdir()))

    def test_lane_matrix(self):
        h264, hevc = dict(codec_name='h264', pix_fmt='yuv420p'), dict(codec_name='hevc', profile='Main 10')
        aac, dts = dict(codec='aac'), dict(codec='dts')
        self.assertEqual(media.choose_lane(h264, aac, '.mp4', False), 'A')
        self.assertEqual(media.choose_lane(hevc, aac, '.mkv', True), 'A')
        self.assertEqual(media.choose_lane(hevc, dts, '.mkv', True), 'B')
        self.assertEqual(media.choose_lane(hevc, dts, '.mkv', False), 'C')
        self.assertEqual(media.choose_lane(h264, dts, '.mkv', True, cues=False), 'C')
        self.assertEqual(media.choose_lane(dict(h264, pix_fmt='yuv420p10le'), aac, '.mkv', True), 'C')
        self.assertEqual(media.choose_lane(hevc, aac, '.mkv', True, 'A', cues=False, growing=True), 'B')
        self.assertEqual(media.choose_lane(h264, aac, '.mp4', False, cues=False, growing=True), 'B')
        self.assertEqual(media.choose_lane(hevc, aac, '.mkv', False, growing=True), 'C')

    def test_all_languages_are_selectable_and_original_audio_avoids_description(self):
        tracks = [audio('deu'), audio('spa', 'Audio description', default=1), audio('eng', 'Original'),
                  audio('ita', 'Commentary'), audio('spa'), audio('jpn')]
        _, sound, _, _ = media.inspect(info(*tracks))
        self.assertEqual([a['i'] for a in sound], list(range(6)))
        self.assertEqual(media.default_audio(sound, False), 2)
        self.assertEqual(media.default_audio(sound, True, 'es'), 4)
        self.assertEqual(media.default_audio(sound, True, 'spa'), 4)
        self.assertEqual(media.default_audio(sound, True, 'ja'), 5)
        self.assertEqual(media.default_audio(sound, True, 'pt'), 2)
        self.assertIn('Audio description', sound[1]['label'])

    def test_subtitle_language_text_filter_and_defaults(self):
        _, sound, subs, _ = media.inspect(info(audio('deu'), sub('deu', 'Forced'),
            sub('ita', codec='dvd_subtitle'), sub('de', hearing_impaired=True), sub('ger'), sub('hin')))
        self.assertEqual([s['i'] for s in subs], [0, 1, 2, 3, 4])
        self.assertEqual(media.default_sub(subs, sound[0]), -1)
        self.assertEqual(media.default_sub(subs, sound[0], 'de'), 3)
        self.assertEqual(media.default_sub(subs, sound[0], 'hi'), 4)
        self.assertEqual(media.default_sub(subs, sound[0], 'es'), -1)
        self.assertEqual(media.default_sub(subs[:1], sound[0], 'de'), 0)
        self.assertTrue(subs[0]['forced'] and subs[2]['sdh'])

    def growing(self, **caps):
        self.local()
        with patch.object(media.Media, 'probe'):
            self.manager.open(dict(BODY, caps={'webos': True, **caps}))
        s = self.manager.active
        s.pieces = Mock(complete=False, error='', size=2600000000, prefix=1048576,
                        advanced=time.monotonic(), dl={'speed': 10000000})
        self.addCleanup(setattr, s.media, 'video_proc', None)
        self.addCleanup(setattr, s.media, 'sub_proc', None)
        return s, s.media

    def probed(self, m, s, pos=0, requested=None, proc=None):
        fixture = info(audio('deu'), audio('eng'), audio('ita', 'Original'), sub('es'), sub('ja'), sub('en'))
        probe = Mock()
        proc = proc or Mock(**{'poll.return_value': None})
        spawn = patch.object(m, 'spawn', side_effect=[probe, proc, Mock(), Mock()])
        cues = patch.object(media, 'mkv_cues', side_effect=AssertionError('tail read'))
        with spawn as spawned, cues, patch.object(media, 'read_probe', return_value=json.dumps(fixture).encode()):
            play = m.probe('http://127.0.0.1/raw/test', '.mkv', s.pieces, pos, requested)
        return play, spawned, proc

    def cuts(self, m, n):
        for i in range(n):
            (m.folder / f's{i:05}.ts').write_bytes(b'ts%d' % i)

    def test_growing_film_is_a_complete_vod_playlist_on_a_fixed_grid(self):
        s, m = self.growing()
        play, spawn, proc = self.probed(m, s)
        self.assertEqual((play['mode'], play['audio_sel'], play['sub_sel']), ('B', 2, -1))
        self.assertEqual([a['i'] for a in play['audio']], [2, 0, 1])
        self.assertEqual(spawn.call_count, 2)
        args = spawn.call_args.args[0]
        self.assertIn('0:a:2', args)
        for flag in ('-c:a', '-c:v'):
            self.assertEqual(args[args.index(flag)+1], 'copy')
        # No tail read (the cues are not downloaded) and no demuxer seek.
        self.assertEqual(args[args.index('-seekable')+1], '0')
        self.assertEqual(args[args.index('-f')+1], 'segment')
        self.assertEqual(args[args.index('-segment_time')+1], str(media.GRID))
        self.assertEqual(args[args.index('-break_non_keyframes')+1], '1')
        self.assertEqual(args[args.index('-muxdelay')+1], '0')
        self.assertNotIn('hls', args)
        manifest = m.manifest()
        # The LG player treats a playlist without ENDLIST as live: it started the film three
        # segments before the newest one (36 s in) and reported no duration.
        self.assertIn('#EXT-X-PLAYLIST-TYPE:VOD', manifest)
        self.assertTrue(manifest.endswith('#EXT-X-ENDLIST\n'))
        self.assertNotIn('EVENT', manifest)
        self.assertNotIn('#EXT-X-START', manifest)
        # A copied track is cut by time, inside its GOPs: not independent segments.
        self.assertNotIn('#EXT-X-INDEPENDENT-SEGMENTS', manifest)
        names = [line for line in manifest.splitlines() if line.endswith('.ts')]
        lengths = [float(x) for x in __import__('re').findall(r'#EXTINF:([\d.]+)', manifest)]
        self.assertEqual(names[0], 's00000.ts')
        self.assertEqual(len(names), len(m.times))
        self.assertAlmostEqual(sum(lengths), m.duration, places=3)
        self.assertEqual(set(lengths[:-1]), {float(media.GRID)})
        self.assertGreaterEqual(lengths[-1], 1)
        self.assertEqual(m.manifest(), manifest)   # never mutates while the film grows
        with self.assertRaises(ValueError):
            m.select(0, 7, 'B')
        with self.assertRaises(ValueError):
            m.subtitles(m.variant, 7, -1, 0)

    def test_growing_film_is_ready_on_its_first_closed_cut(self):
        s, m = self.growing()
        play, _, proc = self.probed(m, s)
        self.assertEqual(s.snapshot()['phase'], 'buffering')
        self.cuts(m, 1)                      # the muxer is still writing s00000
        self.assertEqual(m.buffered(), 0)
        self.assertEqual(s.snapshot()['phase'], 'buffering')
        self.cuts(m, 2)                      # s00000 is closed
        self.assertEqual(m.buffered(), media.GRID)
        ready = s.snapshot()
        self.assertEqual(ready['phase'], 'ready')
        self.assertEqual((ready['play']['t0'], ready['play']['start']), (0, 0))
        s.pieces.complete = True
        self.assertEqual(s.snapshot()['play']['url'], play['url'])
        self.assertIs(m.video_proc, proc)
        proc.poll.return_value = 1
        with self.assertRaises(OSError):
            m.buffered()

    def test_growing_resume_opens_on_the_first_cut_that_holds_a_keyframe(self):
        # The TV cannot start inside a cut without a keyframe (measured on the LG: it stalls).
        s, m = self.growing()
        play, spawn, proc = self.probed(m, s, pos=600)
        args = spawn.call_args.args[0]
        stamp = 600 - media.PREROLL
        self.assertEqual(args[args.index('-ss')+1], str(stamp))
        self.assertLess(args.index('-i'), args.index('-ss'))           # output seek: the source cannot seek
        self.assertEqual(m.times[0], stamp)
        self.cuts(m, 5)
        with patch.object(m, '_has_video', side_effect=lambda path: int(path.stem[1:]) >= 2) as scan:
            self.assertEqual(m.buffered(), 2 * media.GRID)             # cuts 2 and 3 are closed and listed
            self.assertEqual(scan.call_count, 3)
            m.buffered()
            self.assertEqual(scan.call_count, 3)                       # settled once
        start = stamp + 2 * media.GRID
        self.assertEqual((m.skip, m.play['t0'], m.play['start']), (2, start, start))
        names = [line for line in m.manifest().splitlines() if line.endswith('.ts')]
        self.assertEqual(names[0], 's00002.ts')
        self.assertEqual(s.snapshot()['phase'], 'ready')
        with self.assertRaises(ValueError):
            m.segment(m.variant, 1)                                    # before the listed window

    def test_a_film_heavier_than_the_screen_link_is_transcoded_to_fit(self):
        # A 26 Mbit/s original needs a smaller encode on a 9 Mbit/s link.
        s, m = self.growing(mbps=9.2)
        self.assertAlmostEqual(m.budget, 9.2e6 / 8 * .75)
        s.pieces.size = 18_500_000_000                                 # 6509 s: 22.7 Mbit/s
        play, spawn, _ = self.probed(m, s)
        self.assertEqual(play['mode'], 'C')
        args = spawn.call_args.args[0]
        rate = int(args[args.index('-b:v')+1])
        self.assertEqual(rate, media.transcode_rate(m.budget))
        self.assertLess(rate + 768_000, 9.2e6 * .8)
        self.assertIn('#EXT-X-INDEPENDENT-SEGMENTS', m.manifest())     # forced keyframes on the grid
        self.assertNotIn('-break_non_keyframes', args)
        s.pieces.size = m.size = 2_600_000_000                         # 3.2 Mbit/s: plays as it is
        m.video_proc = None
        with patch.object(m, 'spawn', return_value=None):
            self.assertEqual(m.select(0, 2, None)['mode'], 'B')
        self.assertEqual(media.transcode_rate(0), 10_000_000)
        self.assertEqual(media.transcode_rate(50_000), 1_500_000)
        for junk in ('fast', float('nan'), -3, 0, True, 10**9):
            self.manager.stop(self.manager.active)
            with patch.object(media.Media, 'probe'):
                self.manager.open(dict(BODY, caps={'webos': True, 'mbps': junk}))
            self.assertEqual(self.manager.active.media.budget, 0)

    def test_playlist_grid_and_numbering(self):
        self.assertEqual(media.fixed_grid(0, 10), [0, 2, 4, 6, 8])
        self.assertEqual(media.fixed_grid(0, 10.4), [0, 2, 4, 6, 8])     # the 0.4 s sliver joins the last cut
        self.assertEqual(media.fixed_grid(0, 11.5), [0, 2, 4, 6, 8, 10])
        self.assertEqual(media.fixed_grid(592, 600), [592, 594, 596, 598])
        self.assertEqual(media.fixed_grid(599.5, 600), [599.5])
        text = media.playlist([4, 6, 8], 10.4, first=1, independent=False)
        self.assertEqual([l for l in text.splitlines() if not l.startswith('#EXT-X')],
                         ['#EXTM3U', '#EXTINF:2.000000,', 's00001.ts', '#EXTINF:2.400000,', 's00002.ts'])
        self.assertIn('#EXT-X-INDEPENDENT-SEGMENTS', media.playlist([0, 6], 12))

    def test_a_cut_not_written_yet_waits_then_opens_and_a_missing_tail_is_empty(self):
        s, m = self.growing()
        _, _, proc = self.probed(m, s)
        self.cuts(m, 1)
        with self.assertRaises(TimeoutError):
            m.segment(m.variant, 0, wait=.05)        # still being written
        self.cuts(m, 2)
        with m.segment(m.variant, 0, wait=.05) as f:
            self.assertEqual(f.read(), b'ts0')
        self.assertEqual(m.requested, 0)
        with ThreadPoolExecutor(1) as pool:
            waiting = pool.submit(m.segment, m.variant, 1, 5)
            time.sleep(.1)
            self.assertFalse(waiting.done())
            self.cuts(m, 3)
            with waiting.result(timeout=2) as f:
                self.assertEqual(f.read(), b'ts1')
        proc.poll.return_value = 0                   # the film ended inside the cut before
        with m.segment(m.variant, 2, wait=.05) as f:
            self.assertEqual(f.read(), b'ts2')
        self.assertIsNone(m.segment(m.variant, 3, wait=.05))
        with self.assertRaises(ValueError):
            m.segment(m.variant, len(m.times), wait=.05)

    def test_a_stalled_download_trickles_stuffing_instead_of_timing_the_player_out(self):
        s, m = self.growing()
        _, _, proc = self.probed(m, s)
        self.cuts(m, 2)
        s.snapshot()
        server = streamer.ThreadingHTTPServer(('127.0.0.1', 0), streamer.Handler)
        server.manager = self.manager
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = 'http://127.0.0.1:%d%s' % (server.server_port, m.play['url'].rsplit('/', 1)[0])
        with urllib.request.urlopen(base + '/s00000.ts', timeout=3) as r:
            self.assertEqual((r.headers['Content-Length'], r.read()), ('3', b'ts0'))
        with patch.object(m, 'segment', side_effect=[TimeoutError(), TimeoutError(), TimeoutError(),
                                                       (m.folder / 's00001.ts').open('rb')]):
            with urllib.request.urlopen(base + '/s00001.ts', timeout=3) as r:
                self.assertEqual(r.headers['Transfer-Encoding'], 'chunked')
                self.assertIsNone(r.headers['Content-Length'])
                body = r.read()
        stuffing = streamer.NULL_TS
        self.assertEqual((len(stuffing) % 188, stuffing[:4]), (0, b'\x47\x1f\xff\x10'))
        self.assertEqual(body, stuffing * 3 + b'ts1')
        with patch.object(m, 'segment', return_value=None):
            with urllib.request.urlopen(base + '/s00002.ts', timeout=3) as r:
                self.assertEqual(r.read(), stuffing)
        # The muxer dies while the player waits: the response is cut, never a silent success.
        with patch.object(m, 'segment', side_effect=[TimeoutError(), OSError('decode')]):
            with self.assertRaises(Exception):
                urllib.request.urlopen(base + '/s00003.ts', timeout=3).read()

    def test_growing_muxer_primes_then_follows_the_player_and_wakes_on_request(self):
        s, m = self.growing()
        self.probed(m, s)
        proc = m.video_proc = m.spawn([sys.executable, '-c', 'import time;time.sleep(300)'])
        startup, playing = 24 // media.GRID, 48 // media.GRID
        self.cuts(m, startup)
        m.maintain()
        self.assertTrue(m.paused)                    # primed: stop until the player asks
        with m.segment(m.variant, 0) as f:
            self.assertEqual(f.read(), b'ts0')
        self.assertFalse(m.paused)                   # the first request wakes it at once
        self.cuts(m, playing + 8)
        m.maintain()
        self.assertTrue(m.paused)
        m.requested = 28
        m.maintain()
        self.assertFalse(m.paused)
        self.assertFalse((m.folder / 's00010.ts').exists())   # behind the player: pruned
        self.assertTrue((m.folder / 's00015.ts').exists())
        with self.assertRaises(InterruptedError):
            m.segment(m.variant, 3)                  # gone: the player asks for a new window
        self.manager.stop(self.manager.active)
        self.assertIsNotNone(proc.returncode)
        self.assertFalse(list(self.root.iterdir()))

    def test_lane_c_progressive_random_seek_alignment_and_non_progressive_copyts(self):
        av1 = dict(codec_name='av1', width=1920, height=1080)
        aac2 = dict(i=0, codec='aac', channels=2)
        ac3_6 = dict(i=0, codec='ac3', channels=6)

        # Progressive Lane C random seek (start=0, stamp=900) MUST emit -copypriorss 0 and -af aresample, NOT -c:a copy.
        for audio_tr, expect_codec in ((aac2, 'aac'), (ac3_6, 'eac3')):
            cmd = media.command('http://127.0.0.1:8093/raw/abc', self.root / 'v1', 'C',
                                [900.0, 902.0], 0, audio_tr, True, av1,
                                progressive=True, random_seek=True)
            self.assertIn('libx264', cmd)
            with patch.object(media, 'GPU', '/dev/dri/renderD128'):
                hw = media.command('file.mkv', self.root / 'v1', 'C', [0], 0, audio_tr, True, av1)
            self.assertIn('-hwaccel', hw)
            self.assertIn('h264_vaapi', hw)
            self.assertLess(cmd.index('-ss'), cmd.index('-i'))
            self.assertIn('-copypriorss', cmd)
            self.assertEqual(cmd[cmd.index('-copypriorss') + 1], '0')
            self.assertIn('-af', cmd)
            self.assertEqual(cmd[cmd.index('-af') + 1], 'aresample=async=1:first_pts=0')
            self.assertEqual(cmd[cmd.index('-c:a') + 1], expect_codec)
            self.assertNotIn('-copyts', cmd)

        # Progressive Lane C from start=0, stamp=0 keeps -c:a copy and emits neither -copypriorss nor -af.
        cmd_zero = media.command('http://127.0.0.1:8093/raw/abc', self.root / 'v1', 'C',
                                 [0.0, 2.0], 0, aac2, True, av1, progressive=True, random_seek=True)
        self.assertEqual(cmd_zero[cmd_zero.index('-c:a') + 1], 'copy')
        self.assertNotIn('-copypriorss', cmd_zero)
        self.assertNotIn('-af', cmd_zero)

        # Non-progressive Lane C VOD seek uses -copyts and MUST NOT emit -copypriorss or -af.
        vod_times = list(range(0, 960, 6))
        cmd_vod = media.command(str(self.path), self.root / 'v2', 'C', vod_times, 150,
                                aac2, True, av1, progressive=False)
        self.assertIn('-copyts', cmd_vod)
        self.assertNotIn('-copypriorss', cmd_vod)
        self.assertNotIn('-af', cmd_vod)
        self.assertEqual(cmd_vod[cmd_vod.index('-c:a') + 1], 'aac')

        # Local VOD reads ahead at 60x. Growing files keep the original 8x pace.
        s, m = self.growing()
        m.url = str(self.path)
        m.subs = [dict(i=0)]
        m.progressive = False
        spawned = []
        with patch.object(m, 'spawn', side_effect=lambda a, **kw: (spawned.append(a), Mock(**{'poll.return_value': None}))[1]), \
             patch.object(media, 'terminate'):
            m.subtitles(m.variant, 0, -1, 600)
            self.assertEqual(spawned[-1][spawned[-1].index('-readrate') + 1], '60')
            m.progressive = True
            m.sub_id = -1
            m.subtitles(m.variant, 0, -1, 600)
            self.assertEqual(spawned[-1][spawned[-1].index('-readrate') + 1], '8')

    def test_media_local_window_and_playback_seg_skip_offset(self):
        s, m = self.growing()
        play, _, proc = self.probed(m, s, pos=600)
        # Unsettled seek (skip unknown) returns None.
        self.assertIsNone(m.local_window())
        # Cuts 0..8 on disk, keyframes start at cut 2 -> settled with skip=2, t0=604.
        self.cuts(m, 9)
        with patch.object(m, '_has_video', side_effect=lambda p: int(p.stem[1:]) >= 2):
            self.assertGreater(m.buffered(), 0)
        self.assertEqual(m.skip, 2)
        self.assertEqual(m.local_window(), [0.0, 12.0])
        snap = s.snapshot()
        self.assertEqual(snap['phase'], 'ready')
        self.assertEqual(snap['local_window'], [0.0, 12.0])
        self.assertEqual(snap['play']['local_window'], [0.0, 12.0])

        # Beat at 610s sets playback_seg = skip (2) + (610 - 604) // 2 = 5.
        with patch.object(tv_library, 'save'):
            self.manager.request('beat', dict(sid=s.sid, pos=610.0))
        self.assertEqual(m.playback_seg, 5)
        # Prune cuts 2 and 3; remaining closed cuts 4..7 map to [4.0, 12.0] relative to t0.
        (m.folder / 's00002.ts').unlink()
        (m.folder / 's00003.ts').unlink()
        self.assertEqual(m.local_window(), [4.0, 12.0])

        # Selecting a new variant resets playback_seg to -1.
        with patch.object(media, 'terminate'), patch.object(m, 'spawn', return_value=proc):
            m.select(0, 2, 'B')
        self.assertEqual(m.playback_seg, -1)

    def test_manager_stop_releases_lock_before_publish_and_close_preventing_abba_deadlock(self):
        self.local()
        with patch.object(media.Media, 'probe'):
            self.manager.open(BODY)
        s = self.manager.active
        observed = []
        orig_pub = self.manager.publish_active
        orig_close = s.close

        def checked_pub():
            observed.append(('publish_active', self.manager.lock._is_owned()))
            return orig_pub()

        def checked_close(*a, **kw):
            observed.append(('session.close', self.manager.lock._is_owned()))
            return orig_close(*a, **kw)

        with patch.object(self.manager, 'publish_active', side_effect=checked_pub), \
             patch.object(s, 'close', side_effect=checked_close):
            self.manager.stop(s)
        self.assertEqual(observed, [('publish_active', False), ('session.close', False)])

        # Concurrent publish() (publish_lock -> Manager.lock) vs stop() must never AB-BA deadlock.
        with patch.object(media.Media, 'probe'):
            self.manager.open(BODY)
        s2 = self.manager.active
        entered_pub, release_pub = threading.Event(), threading.Event()
        orig_pub2 = self.manager.publish_active

        def slow_pub():
            if not entered_pub.is_set():
                entered_pub.set()
                release_pub.wait(2)
            return orig_pub2()

        with patch.object(self.manager, 'publish_active', side_effect=slow_pub):
            s2.on_publish = self.manager.publish_active
            with ThreadPoolExecutor(2) as pool:
                f_pub = pool.submit(s2.publish)
                self.assertTrue(entered_pub.wait(1))
                f_stop = pool.submit(self.manager.stop, s2)
                time.sleep(0.05)
                release_pub.set()
                f_pub.result(timeout=2)
                f_stop.result(timeout=2)
        self.assertIsNone(self.manager.active)

    def test_vbr_last_read_byte_ignores_prefix_header_and_handover_requires_a_known_path(self):
        self.local()
        with patch.object(media.Media, 'probe'):
            self.manager.open(BODY)
        s = self.manager.active
        s.probed.set()
        s.media.duration = 1000.0
        s.media.progressive = True
        s.media.play = dict(mode='B', start=600.0, t0=600.0, audio_sel=-1)
        s.start = 600.0
        s.pos = 600.0
        # 1000 MiB file, 200 MiB prefix verified, seek target at 600 MiB has only 5 MiB verified.
        p = Mock(complete=False, error='', size=1000 * 1024**2, prefix=200 * 1024**2,
                 width=1024**2, random_seek=True, last_read_byte=65536,
                 dl={'speed': 10 * 1024**2}, observed_rate=0, advanced=time.monotonic())
        p.verified_lead_bytes.side_effect = lambda b: (200 * 1024**2 - b) if b < 200 * 1024**2 else (5 * 1024**2)
        s.pieces = p
        # Header read at byte 65536 (< prefix) MUST be ignored (5s lead, NOT 200s!).
        self.assertAlmostEqual(s._verified_lead_seconds(), 5.0, places=2)
        # Real VBR cluster read past prefix (550 MiB >= prefix) IS accepted.
        p.last_read_byte = 550 * 1024**2
        self.assertAlmostEqual(s._verified_lead_seconds(), 5.0, places=2)

        # Only a file revalidated by a source can replace the reader.
        tmp_f = self.media_dir / 'unindexed' / H / 'film.mkv'
        tmp_f.parent.mkdir(parents=True)
        tmp_f.write_bytes(b'x' * 100)
        dl_f = self.media_dir / 'downloads' / H / 'film.mkv'
        dl_f.parent.mkdir(parents=True)
        dl_f.write_bytes(b'x' * 100)
        s.source.lt_owned = True
        s.source.path = None
        p.complete = True
        p.size = 100
        p.file_path = tmp_f
        with patch.object(tv_library, 'lookup', side_effect=[None, dl_f]):
            self.assertFalse(self.manager._promote_completed_local(s))
            self.assertTrue(s.media.progressive)
            p.file_path = dl_f
            self.assertTrue(self.manager._promote_completed_local(s))
            self.assertFalse(s.media.progressive)
            self.assertEqual(s.source.path, dl_f)

    def test_mkv_cues_prefers_track1_over_fallback(self):
        def el(tag_hex, body):
            n = len(body)
            sz = bytes([0x80 | n]) if n < 127 else bytes([0x40 | (n >> 8), n & 0xFF])
            return bytes.fromhex(tag_hex) + sz + body

        # Single CuePoint carrying both Track 2 (offset 9000) and Track 1 (offset 5000): Track 1 wins!
        cp_both = el('bb', el('b3', b'\x03\xe8') +
                     el('b7', el('f7', b'\x02') + el('f1', (9000).to_bytes(2, 'big'))) +
                     el('b7', el('f7', b'\x01') + el('f1', (5000).to_bytes(2, 'big'))))
        cues_both = el('1c53bb6b', cp_both)
        seg_hdr = bytes.fromhex('18538067') + b'\x01\xff\xff\xff\xff\xff\xff\xff'
        base = len(seg_hdr)
        buf_both = seg_hdr + cues_both + b'\x00' * 16384
        self.assertEqual(media.mkv_cues(lambda a, n: buf_both[a:a + n], len(buf_both)), [(1.0, base + 5000)])

        # CuePoint with ONLY Track 3 (no Track 1): fallback picks Track 3!
        cp_t3 = el('bb', el('b3', b'\x07\xd0') +
                   el('b7', el('f7', b'\x03') + el('f1', (7000).to_bytes(2, 'big'))))
        buf_t3 = seg_hdr + el('1c53bb6b', cp_t3) + b'\x00' * 16384
        self.assertEqual(media.mkv_cues(lambda a, n: buf_t3[a:a + n], len(buf_t3)), [(2.0, base + 7000)])
