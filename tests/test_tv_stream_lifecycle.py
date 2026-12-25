"""Resource and cancellation regressions. Uses temporary files and loopback sockets."""
from concurrent.futures import ThreadPoolExecutor
import errno
import io
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from server import core
from server import streamer
from server import tv_db
from server import tv_library
from server import tv_segments
from server import tv_stream_media as media
import lt_stub

KEY = ('movie', 4, 0, 0)
BODY = dict(media_type='movie', tmdb_id=4, client='first')
HASH = 'a' * 40


class Lifecycle(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.media_dir = self.root / 'media'
        self.media_dir.mkdir()
        self.enterContext(patch.object(core, 'STATE', self.root / 'state'))
        self.enterContext(patch.object(streamer.tv_thumbs, 'schedule'))
        self.cache = self.root / 'cache'
        self.cache.mkdir()
        self.path = self.media_dir / 'test.mkv'
        self.path.write_bytes(b'test')
        self.manager = streamer.Manager(self.cache)
        self.addCleanup(lambda: self.manager.stop(self.manager.active))

    def session(self):
        self.manager.active = streamer.Session(self.cache, KEY, streamer.Video(path=self.path), BODY)
        return self.manager.active

    def test_a_failing_state_file_leaves_no_stream_behind(self):
        session = Mock()
        self.manager.sessions['a' * 32] = session
        with patch.object(self.manager, 'publish_active', side_effect=OSError('disk full')), self.assertLogs('spectre.streamer', 'ERROR'):
            self.manager.stop_all()
        session.close.assert_called_once()
        self.assertFalse(self.manager.sessions)

    def test_probe_pipe_timeout_size_limit_and_reaping(self):
        m = self.session().media
        for code, exc in [('import time;time.sleep(60)', TimeoutError),
                          ('import sys;sys.stdout.buffer.write(b"x"*200000)', ValueError)]:
            proc = m.spawn([sys.executable, '-c', code], stdout=subprocess.PIPE)
            try:
                with self.assertRaises(exc), patch.object(media, 'MAX_PROBE_BYTES', 100000):
                    media.read_probe(proc, .15 if exc is TimeoutError else 3)
            finally:
                media.terminate(proc)
            self.assertIsNotNone(proc.returncode)
            self.assertTrue(proc.stdout.closed)
        proc = m.spawn([sys.executable, '-c', 'print("output")'], stdout=subprocess.PIPE)
        self.assertEqual(media.read_probe(proc, 3), b'output\n')
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(proc.stdout.closed)

    def test_direct_play_defers_mkv_tail_and_remux_reads_it_only_once(self):
        m = self.session().media
        m.screen = True
        m.suffix, m.url = '.mkv', str(self.path)
        m.subs = []
        m.video, m.duration, m.audio = dict(codec_name='hevc', profile='Main 10'), 24, []
        with patch.object(media, 'mkv_cues', return_value=[(0, 1), (6, 5), (12, 9)]) as tail:
            self.assertEqual(m.select(0, -1, None)['mode'], 'A')
            tail.assert_not_called()
            self.assertEqual(m.select(0, -1, 'B')['mode'], 'B')
            with patch.object(media, 'playlist', wraps=media.playlist) as build:
                self.assertEqual(m.manifest(), m.manifest())
                build.assert_called_once()
                m.select(12, -1, 'B')
                m.manifest()
                self.assertEqual(build.call_count, 2)
            tail.assert_called_once()

    def test_a_direct_film_resumes_on_the_indexed_picture_just_before(self):
        m = self.session().media
        m.suffix, m.url = '.mkv', str(self.path)
        m.subs, m.duration, m.audio = [], 5000, []
        m.video = dict(codec_name='hevc', profile='Main 10')
        cues = [(0, 1), (600, 5), (602.5, 9), (640, 13)]
        with patch.object(media, 'mkv_cues', return_value=cues) as tail:
            m.screen = True
            for wanted, start in ((604, 602.5), (602.5, 602.5), (601, 600), (630, 630), (0.5, 0)):
                play = m.select(wanted, -1, None)
                self.assertEqual((play['mode'], play['start']), ('A', start), wanted)
            self.assertEqual(m.keys(m.variant), [0, 600, 602.5, 640])
            tail.assert_called_once()       # Read for the first resume, then kept.
            with self.assertRaises(InterruptedError):
                m.keys(m.variant - 1)
        # A computer decodes its way there at once: the exact place.
        m.screen, m.cues, m.cues_read = False, [], False
        m.suffix, m.video = '.mp4', dict(codec_name='h264', pix_fmt='yuv420p')
        self.assertEqual(m.select(604, -1, None)['start'], 604)
        self.assertEqual(m.keys(m.variant), [])

    def test_a_held_title_is_nobodys_viewing_until_ok(self):
        body = dict(BODY, device='tv', hold=True, caps={'webos': True})
        with patch.object(streamer.Session, 'prepare', lambda s, *a: s.probed.set()), \
                patch.object(streamer, 'resolve', return_value=streamer.Video(path=self.path)) as resolve, \
                patch.object(tv_library, 'lookup', return_value=None) as here, \
                patch.object(tv_library, 'save') as save:
            with self.assertRaises(streamer.Problem) as refused:
                self.manager.open(body)
            self.assertEqual(refused.exception.status, 409)
            resolve.assert_not_called()     # Holding a title never downloads it.

            here.return_value = self.path
            sid = self.manager.open(body)['sid']
            held = self.manager.sessions[sid]
            held.media.play, held.media.duration = dict(mode='A', t0=0), 5000
            self.assertEqual(self.manager.request('health', {})['count'], 0)
            self.assertFalse(self.manager.request('health', {})['active'])
            self.manager.publish_active()
            self.assertFalse(core.stream_active(), 'downloads and maintenance go on as if nobody watched')
            self.manager.request('beat', dict(sid=sid, paused=True, pos=700))
            save.assert_not_called()
            self.manager.maintain()

            # Two other screens start a film: the held title leaves, not one of them.
            for device in ('phone', 'mac'):
                self.manager.open(dict(BODY, client=device, device=device))
            self.assertEqual(sorted(s.device for s in self.manager.sessions.values()), ['mac', 'phone'])
            with self.assertRaises(streamer.Problem):
                self.manager.open(dict(body, client='again'))       # And it does not push one out to come back.
            self.manager.stop_all()
            save.reset_mock()

            sid = self.manager.open(body)['sid']
            self.assertEqual(self.manager.open(dict(body, hold=None))['sid'], sid, 'OK keeps the session, and its video')
            self.assertFalse(self.manager.sessions[sid].held)
            self.assertEqual(self.manager.request('health', {})['count'], 1)
            self.assertIn(list(KEY), core.stream_active()['keys'])
            s = self.manager.sessions[sid]
            s.media.play, s.media.duration = dict(mode='A', t0=0), 5000
            self.manager.request('stop', dict(sid=sid, pos=700))
            self.assertEqual(save.call_args.args[:2], (KEY, 700))

    def test_no_audio_and_unknown_codec_preserve_native_indices(self):
        video = dict(codec_type='video', codec_name='h264')
        attachment = dict(video, disposition={'attached_pic': 1})
        info = dict(format=dict(duration=60), streams=[attachment, video, dict(codec_type='audio')])
        actual, audio, _, _ = media.inspect(info)
        self.assertIs(actual, video)
        self.assertEqual(media.default_audio(audio, True), -1)
        info['streams'].extend([dict(codec_type='audio', codec_name='aac', tags={'language': 'eng'}),
                                dict(codec_type='subtitle', codec_name='subrip', tags={'title': 'Full captions'})])
        _, audio, subs, _ = media.inspect(info)
        self.assertEqual(audio[0]['i'], 1)
        self.assertEqual(audio[0]['sub_sel'], -1)
        args = media.command('local', self.cache, 'B', [0, 6], 0, audio[0], True, video)
        self.assertIn('0:V:0', args)
        self.assertIn('0:a:1', args)

    def test_subtitle_pages_bound_memory_rewind_and_wait_for_partial_cues(self):
        m = self.session().media
        m.subs, m.sub_id = [dict(i=3)], 3
        path = m.directory / 'sub.vtt'
        def cue(n):
            return f'00:{n//60:02}:{n%60:02}.000 --> 00:09:59.000\r\nLine {n}\r\n\r\n'.encode()
        path.write_bytes(b'WEBVTT\r\n\r\n' + b''.join(cue(i) for i in range(200)) + cue(200)[:-2])
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('no full reads')):
            first = m.subtitles(0, 3, -1, 0)
            self.assertEqual(first.count(b'-->'), 150)
            self.assertNotIn(b'\r', first)
            second = m.subtitles(0, 3, 149, 0)
            self.assertEqual(second.count(b'-->'), 50)
            self.assertGreater(m.sub_offset, 5000)
            self.assertNotIn(b'Line 200', second)
            with path.open('ab') as out:
                out.write(b'\r\n')
            self.assertIn(b'Line 200', m.subtitles(0, 3, 199, 0))
            self.assertEqual(m.subtitles(0, 3, -1, 0), first)
        with self.assertRaises(ValueError):
            media.subtitle_page(io.BytesIO(b'x'*(media.MAX_CUE_BYTES+1)), -1)

    def test_final_simultaneous_cues_are_acknowledged_together(self):
        data = (b'WEBVTT\n\n00:00.000 --> 00:02.000\nFirst\n\n'
                b'00:04.000 --> 00:05.000\nOne\n\n00:04.000 --> 00:06.000\nTwo\n')
        page, offset = media.subtitle_page(io.BytesIO(data), -1)
        self.assertIn(b'First', page)
        self.assertNotIn(b'One', page)
        self.assertNotIn(b'Two', page)
        final, _ = media.subtitle_page(io.BytesIO(data[offset:]), 0, complete=True)
        self.assertIn(b'One', final)
        self.assertIn(b'Two', final)
        self.assertNotIn(b'First', final)

    def test_final_cue_survives_the_supervisor_reaping_ffmpeg_first(self):
        m = self.session().media
        m.subs, m.sub_id = [dict(i=3)], 3
        path = m.directory / 'sub.vtt'
        path.write_bytes(b'WEBVTT\n\n00:00.000 --> 00:02.000\nOne\n\n00:04.000 --> 00:05.000\nFinal\n')
        m.sub_proc = Mock(poll=lambda: None)
        self.assertNotIn(b'Final', m.subtitles(0, 3, -1, 0))
        m.sub_proc = Mock(poll=lambda: 0, returncode=0)
        m.maintain()
        self.assertIsNone(m.sub_proc)
        self.assertIn(b'Final', m.subtitles(0, 3, 0, 0))
        self.assertNotIn(b'One', m.subtitles(0, 3, 0, 0))
        self.assertEqual(m.subtitles(0, 3, 4, 0), b'WEBVTT\n\n')

    def test_late_probe_and_stop_do_not_replace_new_playback(self):
        first = self.session()
        first.publish()
        self.manager.stop(first)
        other = self.session()
        other.publish()
        first.publish()
        first.close()
        self.assertEqual(core.stream_active()['sid'], other.sid)

    def test_aborted_new_open_leaves_existing_viewer(self):
        old = self.session()
        with patch.object(streamer, 'resolve', return_value=streamer.Video(infohash=HASH)), \
                self.assertRaises(InterruptedError):
            self.manager.open(dict(BODY, client='other'), disconnected=lambda: True)
        self.assertIs(self.manager.active, old)

    def test_a_slow_lookup_never_holds_up_the_next_title(self):
        searching, found = threading.Event(), threading.Event()

        def resolve(body):
            if body['client'] == 'slow':
                searching.set()
                self.assertTrue(found.wait(5))
            return streamer.Video(path=self.path)

        with patch.object(streamer, 'resolve', side_effect=resolve), patch.object(media.Media, 'probe'), ThreadPoolExecutor(1) as pool:
            slow = pool.submit(self.manager.open, dict(BODY, client='slow', device='tv'))
            try:
                self.assertTrue(searching.wait(2))
                self.assertTrue(self.manager.request('health', {})['active'], 'a title being found is not an idle server')
                elsewhere = self.manager.open(dict(BODY, client='phone', device='phone'))
                current = self.manager.open(dict(BODY, tmdb_id=5, client='next', device='tv'))
            finally:
                found.set()
            # Its result comes back last. The screen keeps what was asked for since.
            with self.assertRaises(InterruptedError):
                slow.result(timeout=3)
        self.assertEqual(list(self.manager.sessions), [elsewhere['sid'], current['sid']])
        self.assertEqual(self.manager.opening, 0)
        self.manager.stop_all()

    def test_open_can_preempt_a_local_probe_and_cancelled_clients_are_bounded(self):
        started, release = threading.Event(), threading.Event()
        def probe(*_):
            if not started.is_set():
                started.set()
                release.wait(3)
        with patch.object(streamer, 'resolve', side_effect=lambda b: streamer.Video(path=self.path)), \
             patch.object(media.Media, 'probe', probe), ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.manager.open, BODY)
            try:
                self.assertTrue(started.wait(1))
                other = pool.submit(self.manager.open, dict(BODY, client='other'))
                sid = other.result(timeout=1)['sid']
                self.assertEqual(sid, self.manager.active.sid)
            finally:
                release.set()
            with self.assertRaises(InterruptedError):
                first.result(timeout=1)
        for i in range(800):
            self.manager.request('stop', {'client': str(i)})
        self.assertLessEqual(len(self.manager.cancelled), 512)

    def test_invalid_position_bad_selection_and_duplicate_beat_preserve_last_save(self):
        s = self.session()
        s.media.play, s.media.duration = dict(mode='A', audio_sel=-1), 100
        with patch.object(tv_library, 'save') as save:
            for pos in (35, 35, 6000, 10**500, float('nan')):
                self.manager.request('beat', dict(sid=s.sid, pos=pos))
            with self.assertRaises(ValueError):
                self.manager.request('select', dict(sid=s.sid, pos=90, lane='bogus'))
            self.manager.stop(s)
            save.assert_called_once_with(KEY, 35, 100, False)

    def test_aborted_sendfile_closes_the_duplicate_fd_and_treats_socket_as_gone(self):
        engine = lt_stub.Engine(self.path, 4, 4)
        engine.verify()
        p = lt_stub.reader(self, engine)
        handler = object.__new__(streamer.Handler)
        handler.command, handler.headers, handler.connection = 'GET', {}, Mock()
        handler.headers_for = Mock()
        handler.disconnected = lambda: False
        handles = []
        def fail(file, *_):
            handles.append(file.fileno())
            raise OSError(errno.ENOTCONN, 'disconnected')
        handler.connection.sendfile.side_effect = fail
        handler.dispatch = lambda: handler.send_media(4, 'video/test', pieces=p, cancelled=lambda: False)
        with patch.object(streamer.log, 'warning') as warning:
            handler.handle_request()
            self.assertTrue(handler.close_connection)
            warning.assert_not_called()
        with self.assertRaises(OSError):
            os.fstat(handles[0])
        self.assertEqual(os.pread(p.fd, 4, 0), b'test')
        with self.assertRaises(streamer.Problem):
            streamer.interval('bytes=' + '1'*5000 + '-', 4)

    def test_intro_outage_uses_stale_markers_and_malformed_chapters_are_ignored(self):
        data = dict(intro=dict(start_sec=2, end_sec=14))
        tv_db.cache_set('tmdb_cache', 'introdb:tt1234567:1:2', data, -1)
        with patch.object(tv_segments.requests, 'get', side_effect=core.requests.Timeout):
            self.assertEqual(tv_segments.introdb('tt1234567', 1, 2), data)
        with patch.object(tv_db, 'cache_get', side_effect=sqlite3.OperationalError('locked')):
            self.assertFalse(tv_segments.introdb('tt1234567', 1, 2))
        self.assertEqual(tv_segments.chapters([None, dict(tags=1)], 100), {})
