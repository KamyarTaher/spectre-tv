"""Local streaming timing and resource regressions. All media and network fixtures are local."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest.mock import Mock, call, patch

from server import core
from server import streamer
from server import tv_db
from server import tv_library
from server import tv_stream_media as media
from lt_stub import stream as source

import lt_stub


HASH = 'a' * 40
BODY = dict(media_type='movie', tmdb_id=42, client='first')


def reply(data):
    return Mock(**{'json.return_value': data})


class StreamingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for name in ('STATE',):
            change = patch.object(core, name, self.root / name)
            change.start()
            self.addCleanup(change.stop)
        self.media_dir = self.root / 'media'
        self.media_dir.mkdir()
        self.enterContext(patch.object(streamer.tv_thumbs, 'schedule'))


class Pieces(StreamingTest):
    def test_raw_coalesces_only_verified_bytes_and_closes_sendfile_fds(self):
        path = self.media_dir / 'video.mkv'
        path.write_bytes(b'v' * 32)
        engine = lt_stub.Engine(path, 32, 4)
        engine.verify(0, 1, 2, 4, 5, 6, 7)
        p = lt_stub.reader(self, engine)
        chunks = p.chunks(1, 24)
        fd, start, stop = next(chunks)
        self.assertEqual((start, stop), (1, 12))
        chunks.close()
        with self.assertRaises(OSError):
            os.fstat(fd)
        engine.verify()
        self.assertEqual(p.read(12, 4), b'vvvv')
        handler = object.__new__(streamer.Handler)
        handler.headers_for = Mock()
        handler.command, handler.headers = 'GET', {'Range': 'bytes=2-23'}
        handler.disconnected = lambda: False
        handler.connection = Mock()
        handler.connection.sendfile.return_value = 22
        handler.send_media(p.size, 'video/test', pieces=p)
        sent = handler.connection.sendfile
        sent.assert_called_once()
        self.assertEqual(sent.call_args.args[1:], (2, 22))
        self.assertTrue(sent.call_args.args[0].closed)


@unittest.skipIf(source is None, 'Optional spectre-lt reader unavailable')
class BlockReads(StreamingTest):
    """The picture on screen may be read before the hash of its pieces. What is kept never is."""
    def setUp(self):
        super().setUp()
        self.manager = streamer.Manager(self.root)
        self.addCleanup(lambda: self.manager.stop(self.manager.active))
        self.addCleanup(source._verified_only.clear)
        self.path = self.media_dir / 'video.mkv'
        self.path.write_bytes(bytes(range(1, 33)))
        self.engine = lt_stub.Engine(self.path, 32, 8)
        self.p = lt_stub.reader(self, self.engine)

    def session(self, **body):
        src = streamer.Video(infohash=HASH, file={'index': 0, 'name': 'video.mkv', 'size': 32}, lt_owned=True)
        s = self.manager.active = streamer.Session(self.root, ('movie', 77, 0, 0), src, body)
        s.pieces = self.p
        s.media.duration, s.media.suffix, s.media.progressive = 100.0, '.mkv', True
        s.media.url = f'http://127.0.0.1:1/raw/{s.sid}?k={s.secret}'
        s.media.play = dict(mode='B', audio_sel=-1, start=0, t0=0, variant=1)
        s.media.variant = 1
        s.probed.set()
        return s

    def test_short_replies_join_up_and_only_the_picture_asks_for_them(self):
        self.engine.write(0, 5)
        chunks = self.p.chunks(1, 12, verified=False)
        view, a, b = next(chunks)
        self.assertEqual((bytes(view), a, b), (bytes(range(2, 6)), 1, 5))
        self.assertTrue(self.p.early)
        self.assertNotIn(0, self.p.ready)
        self.engine.write(0, 8)
        self.engine.write(1, 6)
        self.assertEqual(b''.join(bytes(v) for v, *_ in chunks), bytes(range(6, 13)))
        self.assertFalse(self.p.disk_verified)
        with self.assertRaises(ValueError):
            self.p.read_verified(0, 4)
        self.engine.early.clear()
        with self.assertRaises(InterruptedError):       # A plain read keeps waiting for the hash.
            stop = time.monotonic() + .5
            next(self.p.chunks(0, 4, lambda: time.monotonic() > stop))
        self.assertFalse(self.engine.early)
        reply = dict(ok=True, ready=True, unverified=True, data_offset=0, ram_bytes=b'x')
        with patch.object(self.p.rpc_client, 'call', return_value=reply), self.assertRaises(InterruptedError):
            self.p.read(0, 1)                           # Whatever the engine answers.

    def test_probe_and_subtitles_stay_verified_and_one_setting_turns_it_off(self):
        self.engine.write(0, 8)
        s = self.session()
        server = streamer.DaemonHTTPServer(('127.0.0.1', 0), streamer.Handler)
        server.manager = self.manager
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f'http://127.0.0.1:{server.server_address[1]}'
        picture = s.media._variant_url().replace('http://127.0.0.1:1', base)
        plain = s.media.url.replace('http://127.0.0.1:1', base)

        def get(url):
            self.engine.early.clear()
            req = urllib.request.Request(url, headers={'Range': 'bytes=0-7'})
            try:
                with urllib.request.urlopen(req, timeout=1) as r:
                    return r.read()
            except (TimeoutError, OSError):
                return None

        self.assertEqual(get(picture), bytes(range(1, 9)))
        self.assertTrue(self.engine.early)
        spawned = []
        s.media.subs = [{'i': 0}]
        with patch.object(s.media, 'spawn', side_effect=lambda args, **kw: spawned.append(args) or Mock(poll=lambda: 0, pid=1)):
            s.media.subtitles(1, 0, -1, 0)
            with patch.object(media, 'read_probe', return_value=b'{}'), patch.object(media, 'terminate'), \
                    self.assertRaises(ValueError):
                s.media._probe_once(s.media.url, '.mkv', self.p, False)
        self.assertEqual(get(plain + '&probe=1'), bytes(range(1, 9)))   # An analysis that says so.
        subtitles, probe = (next(a for a in args if '/raw/' in a).replace('http://127.0.0.1:1', base) for args in spawned)
        self.assertEqual(probe, plain)
        for url in (subtitles, subtitles + '&probe=1', probe):
            self.assertIsNone(get(url), url)
            self.assertFalse(self.engine.early, url)
        self.p.early = True
        self.p.distrust()
        self.assertIsNone(get(picture))
        self.assertIsNone(get(plain + '&probe=1'))
        self.assertFalse(self.engine.early)

    def test_a_failed_player_puts_its_file_back_on_verified_reads(self):
        self.engine.write(0, 8)
        s = self.session()
        self.assertFalse(self.p.distrust())             # Nothing unverified was read: not the reason.
        self.assertTrue(self.p.blocks_allowed())
        next(self.p.chunks(0, 4, verified=False))
        with patch.object(s.media, 'select'), patch.object(self.manager, '_opening_snapshot', return_value={}), \
                patch.object(tv_library, 'save'):
            self.manager.request('select', dict(sid=s.sid, pos=0, lane='B'))
            self.assertTrue(self.p.blocks_allowed())    # A jump is not a failure.
            next(self.p.chunks(0, 4, verified=False))
            self.manager.request('select', dict(sid=s.sid, pos=0, lane='B', recover=True))
        self.assertFalse(self.p.blocks_allowed())
        again = lt_stub.piece_file(HASH, meta=self.engine.meta())
        self.assertFalse(again.blocks_allowed())
        other = lt_stub.Engine(self.path, 32, 8, index=1)
        self.assertTrue(lt_stub.piece_file(HASH, meta=other.meta()).blocks_allowed())
        clock = time.monotonic()
        with patch.object(source.time, 'monotonic', side_effect=lambda: clock):
            clock += 590
            self.assertFalse(again.blocks_allowed())
            clock += 20                                 # Ten minutes later it gets another chance,
            self.assertTrue(again.blocks_allowed())
            again.early = True
            self.assertTrue(again.distrust())           # and loses it again the same way.
            self.assertFalse(again.blocks_allowed() or again.distrust())

    def test_a_muxer_that_dies_on_blocks_gets_one_verified_attempt_before_the_error(self):
        self.engine.write(0, 8)
        s = self.session()
        s.media.buffered = Mock(side_effect=OSError('Could not prepare video'))
        with patch.object(s.media, 'select') as select:
            self.assertEqual(s.snapshot()['phase'], 'error')
            select.assert_not_called()
            next(self.p.chunks(0, 4, verified=False))
            self.assertEqual(s.snapshot()['phase'], 'buffering')
            select.assert_called_once_with(0, -1, 'B')
            self.assertFalse(self.p.blocks_allowed())
            self.assertEqual(s.snapshot()['phase'], 'error')
            select.assert_called_once()

    def test_after_a_jump_the_bytes_the_muxer_already_has_count_as_its_reserve(self):
        k = self.long_film()
        self.engine.write(2, 1024 * k)
        self.engine.write(3, 500 * k)
        self.engine.verify(0)
        s = self.session()
        self.p.begin_selection()
        self.assertEqual(self.p.handed_bytes(2048 * k), 0)
        list(self.p.chunks(0, 6, verified=False))       # FFmpeg reads the header again, then jumps.
        stream = self.p.chunks(2100 * k, 4096 * k, verified=False)
        next(stream)
        next(stream)
        self.assertEqual(self.p.handed_bytes(2100 * k), 972 * k)    # Counted once the muxer asks for more.
        stream.close()
        self.assertEqual((self.p.handed_bytes(3000 * k), self.p.handed_bytes(2048 * k)), (72 * k, 0))
        s._seek_cues = [(0, 0), (40, 2100 * k), (42, 2300 * k), (46, 3000 * k), (50, 3500 * k)]
        s.media.play = dict(mode='B', audio_sel=-1, start=40, t0=40, variant=1)
        s.media.buffered = Mock(return_value=2)
        for early, phase in ((False, 'buffering'), (True, 'ready')):
            s.phase, self.p.early = 'buffering', early
            self.assertEqual(s.snapshot()['phase'], phase)
        # The throttle, the aim and the next episode keep counting verified film only.
        self.assertEqual(s._seek_lead_seconds(self.p, {'start': 40}, 100.0), 0)

    def long_film(self):
        k = 1024                                        # Long enough for a middle that is not the end.
        self.path.write_bytes(bytes(8192 * k))
        self.engine = lt_stub.Engine(self.path, 8192 * k, 1024 * k)
        self.p = lt_stub.reader(self, self.engine)
        return k

    def test_reading_on_in_a_piece_served_early_is_not_a_jump(self):
        k = self.long_film()
        self.engine.write(3, 128 * k)
        first = self.p.chunks(3072 * k, 3272 * k, verified=False)
        next(first)
        epoch = self.p._cursor_epoch
        for start in (3076 * k, 3080 * k):              # A second connection, a bit further, then on.
            self.assertEqual(len(self.p.read(start, 4 * k, verified=False)), 4 * k)
        self.assertEqual((self.p._cursor_epoch, self.engine.jumps), (epoch, [3072 * k]))
        self.engine.write(3, 256 * k)
        self.assertTrue(list(first))                    # The first connection is still served.
        self.engine.write(5, 128 * k)
        self.p.read(5120 * k, 10, verified=False)
        self.assertEqual((self.p._cursor_epoch, self.engine.jumps), (epoch + 1, [3072 * k, 5120 * k]))

    @staticmethod
    def info(duration, *languages):
        sound = [dict(index=i, codec_name='aac', codec_type='audio', channels=2, tags=dict(language=name))
                 for i, name in enumerate(languages, 1)]
        return dict(streams=[dict(index=0, codec_name='h264', codec_type='video'), *sound], format=dict(duration=duration))

    def analysed(self, pos=0, *, blocks=None, confirm=(), **body):
        """A title nobody has analysed, with an ffprobe that needs 40 KiB of it. blocks is what it finds before
        the hash, confirm what happens to the attempts on verified bytes before one works."""
        s, right, urls, confirm = self.session(**body), self.info('100', 'fre', 'eng'), [], list(confirm)
        s.key = ('tv', 77, 1, 1)

        def ffprobe(m, url, suffix, pieces, seekable):
            early, beside = url.endswith('&probe=1'), url.endswith('&sub=1')
            urls.append(url.replace(s.media.url, ''))
            if early:
                pieces.read(0, 40_000, verified=False)
            else:
                pieces.read(0, 40_000, track_cursor=not beside)
            found = (blocks or right) if early else confirm.pop(0)() if beside and confirm else right
            found = found() if callable(found) else found
            if isinstance(found, Exception):
                raise found
            return found, media.inspect(found)

        def muxer(_args, **_options):               # A real process: closing the session kills its group.
            return subprocess.Popen(['sleep', '60'], start_new_session=True)

        self.addCleanup(s.close)
        for change in (patch.object(media, 'CONFIRM_SECONDS', .01), patch.object(s.media, 'spawn', side_effect=muxer),
                       patch.object(media.Media, '_probe_once', ffprobe)):
            change.start()
            self.addCleanup(change.stop)
        s.media.probe(s.media.url, '.mkv', self.p, pos, 'B')
        return s, media.cue_cache_key(self.p), urls

    def confirmed(self, s):
        for thread in threading.enumerate():
            if thread.name == 'probe-confirm':
                thread.join(3)
                self.assertFalse(thread.is_alive())
        self.assertFalse(s.media.provisional)

    def test_nothing_of_an_analysis_on_blocks_is_stored_before_verified_bytes_confirm_it(self):
        k = self.long_film()
        self.engine.write(0, 500 * k)                   # Piece 0 is not complete, and the film can start.
        with patch.object(media, 'mkv_head_skew', side_effect=lambda head: len(head) / k) as skew, \
                patch.object(tv_library, 'save') as save, patch.object(tv_db, 'remember_series') as series:
            s, key, urls = self.analysed(blocks=self.info('60', 'fre', 'eng', 'ger'))
            self.assertEqual((s.media.provisional, s.media.duration, s.media.video_proc is not None), (True, 60, True))
            self.assertGreater(s.media.av_skew, 0)      # An early jump already knows how far the sound runs ahead.
            self.assertLessEqual(s.media.av_skew, 500)
            self.assertEqual(self.p.handed, (0, 0))     # ffprobe had those bytes, the muxer did not.
            s.save(dict(pos=55))                        # Nearly the end, if one believes the blocks.
            s.remember(dict(audio=1, sub=-1))
            with self.assertRaises(ValueError):
                s.remember(dict(audio=7, sub=-1))
            time.sleep(.1)
            self.assertEqual((s.pos, urls, media.cached_probe(key)), (55, ['&probe=1'], None))
            save.assert_not_called()
            series.assert_not_called()
            self.engine.verify(0)
            self.confirmed(s)
            self.assertEqual((s.media.duration, len(s.media.audio), s.media.av_skew), (100, 2, 1024))
            self.assertEqual(skew.call_args.args[0], bytes(1024 * k))
            entry, _ = media.cached_probe(key)
            self.assertEqual((entry['info'], entry['av_skew']), (self.info('100', 'fre', 'eng'), 1024))
            s.save({})                                  # The next beat makes up for it, once.
            s.save({})
            save.assert_called_once_with(s.key, 55, 100, False)
            series.assert_called_once()
            save.reset_mock()                           # The first playlist ended too early. The film did not.
            s.save(dict(pos=60, ended=True))
            save.assert_called_once_with(s.key, 60, 100, False)
            s.media.play['duration'] = 100
            s.save(dict(pos=60, ended=True))
            save.assert_called_with(s.key, 60, 100, True)
            self.assertEqual(series.call_args.args[1:], (media.track_signature(next(a for a in s.media.audio if a['i'] == 1)), media.track_signature(None)))

    def test_a_title_closed_before_the_confirmation_leaves_nothing_behind(self):
        k = self.long_film()
        self.engine.write(0, 500 * k)
        s, key, _ = self.analysed()
        with patch.object(tv_library, 'save') as save:
            s.close(dict(pos=95))
        save.assert_not_called()
        self.assertIsNone(media.cached_probe(key))
        for thread in threading.enumerate():
            if thread.name == 'probe-confirm':
                thread.join(3)
                self.assertFalse(thread.is_alive())

    def test_a_position_is_kept_before_the_confirmation_with_a_runtime_known_elsewhere(self):
        k = self.long_film()
        self.engine.write(0, 500 * k)
        s, _, _ = self.analysed(blocks=self.info('9000', 'fre'))
        season = dict(episodes=[dict(episode_number=1, runtime=50)])
        with patch.object(tv_library, '_season_data', return_value=season):
            s.save(dict(pos=1200))
            row = tv_library.progress(s.key)
            self.assertEqual((row['position_ticks'], row['runtime_ticks'], row['played']), (1200 * 10**7, 3000 * 10**7, 0))
            s.save(dict(pos=2990, ended=True))          # Where the end is, only the file can tell.
        self.assertEqual(tv_library.progress(s.key), row)
        self.assertEqual(tv_library.known_runtime(s.key), 3000)     # From that row now.
        self.assertEqual(tv_library.known_runtime(('movie', 5, 0, 0)), 0)
        from server import tv_catalog
        tv_db.cache_set('tmdb_cache', tv_catalog._tmdb_cache_key('/movie/5', tv_catalog._PREVIEW_TMDB_PARAMS), dict(runtime=90), 60)
        self.assertEqual(tv_library.known_runtime(('movie', 5, 0, 0)), 5400)
        self.engine.verify(0)
        self.confirmed(s)
        with patch.object(tv_library, 'save') as save:
            s.pos = 1200
            s.save({})                                  # The same place again, with the runtime of the file.
        save.assert_called_once_with(s.key, 1200, 100, False)

    def test_an_analysis_cut_short_by_the_end_of_the_session_or_the_download_is_not_stored(self):
        k = self.long_film()

        def cut(how):
            def ffprobe():
                how()
                return self.info('100', 'fre')          # What ffprobe says of half a header, with status 0.
            return ffprobe

        for how in (lambda: self.p.done.set(), lambda: setattr(self.p, 'error', 'gone')):
            self.p.close()
            self.engine.verified.clear()
            self.p = lt_stub.reader(self, self.engine)
            self.engine.write(0, 500 * k)
            s, key, urls = self.analysed(confirm=[cut(how)])
            self.engine.verify(0)
            for thread in threading.enumerate():
                if thread.name == 'probe-confirm':
                    thread.join(3)
                    self.assertFalse(thread.is_alive())
            self.assertEqual(urls, ['&probe=1', '&sub=1'])
            self.assertTrue(s.media.provisional)
            self.assertIsNone(media.cached_probe(key))
        self.p.close()                                  # The same for an analysis on verified bytes alone.
        self.p = lt_stub.reader(self, self.engine)
        s = self.session()
        read = self.p.read

        def last_read(*args, **options):
            data = read(*args, **options)
            if args[1] == 40_000:                       # ffprobe, not the look at the first bytes.
                self.p.error = 'gone'
            return data

        with patch.object(self.p, 'read', side_effect=last_read), self.assertRaises(InterruptedError):
            self.analysed(30)
        self.assertIsNone(media.cached_probe(key))

    def test_the_confirmation_survives_failures_and_jumps(self):
        k = self.long_film()
        self.engine.write(0, 500 * k)

        def jump():
            self.p.begin_selection()                    # Cut short by a jump, ffprobe made do with what it had.
            return self.info('3', 'fre')

        s, key, urls = self.analysed(confirm=[lambda: OSError(), jump, lambda: ValueError(), lambda: TimeoutError()])
        self.engine.verify(0)
        self.confirmed(s)
        self.assertEqual(urls, ['&probe=1'] + ['&sub=1'] * 5)
        self.assertEqual((s.media.duration, s.media.refused), (100, 1))
        self.assertTrue(media.cached_probe(key))

    def test_the_analysis_that_counts_never_moves_the_picture(self):
        k = self.long_film()
        self.engine.write(0, 500 * k)
        s, _, urls = self.analysed()
        self.p.seek_hint(5120 * k)
        epoch, last = self.p._cursor_epoch, self.p.last_read_byte
        self.engine.verify(0)
        self.confirmed(s)
        self.assertEqual((self.p._cursor_epoch, self.p.last_read_byte), (epoch, last))
        self.assertEqual(urls[1:], ['&sub=1'])          # Which /raw serves beside the cursor, as it does subtitles.

    def test_a_muxer_that_dies_on_an_unconfirmed_analysis_waits_for_the_confirmed_one(self):
        k = self.long_film()
        self.engine.write(0, 500 * k)
        s, _, _ = self.analysed(blocks=self.info('60', 'fre', 'eng', 'ger'))
        s.phase, s.media.buffered = 'buffering', Mock(side_effect=OSError)
        s.probed.set()
        for _ in range(3):
            self.assertEqual(s.snapshot()['phase'], 'buffering')
        self.assertTrue(self.p.blocks_allowed())        # Nothing is started again before it is known what.
        s.media.maintain()                              # The other screens are still served.
        # A jump need not wait, and keeps the soundtrack.
        with patch.object(tv_library, 'save'):
            answer = self.manager.request('select', dict(sid=s.sid, pos=0, lane='B', audio=1, gen=1))
        self.assertEqual((answer['phase'], s.media.play['audio_sel']), ('buffering', 1))
        self.p.early = False                            # Even if that muxer only got verified bytes,
        self.assertTrue(s.media.guessed)                # its tracks came from the first analysis.
        self.assertEqual(s.snapshot()['phase'], 'buffering')
        variant = s.media.variant
        self.engine.verify(0)
        self.confirmed(s)
        self.p.early = True
        self.assertEqual(s.snapshot()['phase'], 'buffering')
        self.assertEqual((s.media.variant, s.media.play['audio_sel'], s.media.guessed), (variant + 1, 1, False))
        self.assertFalse(self.p.blocks_allowed())
        self.assertEqual(s.snapshot()['phase'], 'error')    # Once.

    def test_a_soundtrack_only_the_blocks_knew_gives_way_and_a_hopeless_file_ends(self):
        k = self.long_film()
        self.engine.write(0, 500 * k)
        s, _, _ = self.analysed(blocks=self.info('60', 'fre', 'eng', 'ger'))
        s.phase, s.media.buffered = 'buffering', Mock(side_effect=OSError)
        s.probed.set()
        s.media.play['audio_sel'] = 2
        s.media.refused = 2                             # Verified bytes cannot be analysed at all.
        self.assertEqual(s.snapshot()['phase'], 'error')
        s.media.refused = 0
        self.engine.verify(0)
        self.confirmed(s)
        self.assertEqual(s.snapshot()['phase'], 'buffering')
        self.assertEqual(s.media.play['audio_sel'], 0)
        with patch.object(tv_library, 'save'):
            with self.assertRaises(ValueError):         # From now on the player knows better.
                self.manager.request('select', dict(sid=s.sid, pos=0, lane='B', audio=2, gen=1))
            s.media.guessed = True                      # It still shows what the blocks said.
            self.manager.request('select', dict(sid=s.sid, pos=0, lane='B', audio=2, gen=2))
        self.assertEqual((s.media.play['audio_sel'], s.media.guessed), (0, False))

    def test_a_failed_skew_measure_is_not_stored_as_no_skew(self):
        self.long_film()
        self.engine.verify(0)
        with patch.object(self.p, 'read_verified', side_effect=ValueError):
            s, key, _ = self.analysed()
        self.assertFalse(s.media.provisional)
        self.assertEqual(s.media.av_skew, 0.0)
        self.assertNotIn('av_skew', media.cached_probe(key)[0])

    def test_each_screen_gets_its_verified_attempt(self):
        other = lt_stub.piece_file(HASH, meta=self.engine.meta())
        self.p.early = other.early = True
        self.assertTrue(self.p.distrust() and other.distrust())
        self.assertFalse(self.p.distrust() or other.distrust())

    def test_a_muxer_started_again_during_the_jump_does_not_end_the_session(self):
        self.engine.write(0, 8)
        s = self.session()
        s.media.audio, s.media.buffered = [], Mock(side_effect=OSError)

        def select(pos, *_args):
            s.media.variant += 1
            if not self.p.blocks_allowed():
                self.engine.verify(0)  # Only verified bytes can feed the recovery muxer.
            next(self.p.chunks(0, 4, verified=False))
            s.media.play = dict(mode='B', audio_sel=-1, start=pos, t0=pos, variant=s.media.variant)

        with patch.object(s.media, 'select', side_effect=select) as again, patch.object(tv_library, 'save'):
            answer = self.manager.request('select', dict(sid=s.sid, pos=0, lane='B', gen=1))
        self.assertEqual(again.call_count, 2)
        self.assertEqual((answer['phase'], answer['gen']), ('buffering', 1))
        self.manager.sessions.clear()                   # A session that is gone still says so.
        with self.assertRaises(InterruptedError):
            self.manager._opening_snapshot(s, 0, s.media.variant)

    def test_only_a_start_from_the_beginning_is_analysed_on_blocks(self):
        k = self.long_film()
        self.engine.write(0, 500 * k)

        def refused():
            self.engine.verify(0)
            return ValueError('Cannot analyze video')

        s, key, urls = self.analysed(blocks=refused)
        self.assertEqual(urls, ['&probe=1', '&probe=1', ''])    # It fails on blocks: verified bytes decide.
        self.assertTrue(media.cached_probe(key))
        self.assertFalse(s.media.provisional)
        for change, pos in ((True, 30), (False, 0)):
            self.p.blocks_allowed = Mock(return_value=change)
            with tv_db.tv_db() as c:
                c.execute('DELETE FROM tmdb_cache')
            s, key, urls = self.analysed(pos)
            self.assertEqual(urls, [''])
            self.assertTrue(media.cached_probe(key))

    def test_a_start_from_blocks_does_not_wait_for_a_reserve_of_whole_pieces(self):
        s = self.session()
        s.pieces = Mock(complete=False, error='', size=100_000, prefix=0, width=16_000, random_seek=True,
                        dl={'speed': 2000}, observed_rate=0, last_read_byte=0, advanced=time.monotonic(), early=False)
        for early, phase in ((False, 'buffering'), (True, 'ready')):
            s.phase, s.pieces.early = 'buffering', early
            s.media.buffered = Mock(return_value=4)
            self.assertEqual(s.snapshot()['phase'], phase)


def ebml(tag, payload=b''):
    return bytes.fromhex(tag) + bytes([128 + len(payload)]) + payload


def transport(stream_id, random_access=True):
    # One TS packet with a PES start and an adaptation field.
    header = b'\x47\x41\x00\x30\x01' + bytes([64 if random_access else 0])
    return (header + b'\x00\x00\x01' + bytes([stream_id])).ljust(188, b'\xff')


class Muxer(StreamingTest):
    def test_v56_apple_hevc_guardrails_and_audio(self):
        hdr = dict(codec_name='hevc', profile='Main 10', pix_fmt='yuv420p10le', color_transfer='smpte2084')
        for video, expected in (
            (dict(codec_name='hevc', profile='Main', pix_fmt='yuv420p'), 'B'),
            (hdr, 'B'),
            (dict(hdr, pix_fmt='yuv422p10le'), 'C'),
            (dict(hdr, codec_name='av1'), 'C'),
            (dict(hdr, codec_tag_string='dvh1'), 'C'),
            (dict(hdr, side_data_list=[dict(dv_profile=5)]), 'C'),
            (dict(hdr, side_data_list=[dict(dv_profile=7, dv_bl_signal_compatibility_id=1)]), 'C'),
            (dict(hdr, side_data_list=[dict(dv_profile=8, dv_bl_signal_compatibility_id=0)]), 'C'),
            (dict(hdr, side_data_list=[dict(dv_profile=8, dv_bl_signal_compatibility_id=1)]), 'B'),
            (dict(hdr, extradata_size=23), 'C'),
            (dict(hdr, extradata_size=131), 'B'),
        ):
            self.assertEqual(media.choose_lane(video, None, '.mkv', False, hevc_fmp4=True), expected)
        self.assertEqual(media.choose_lane(hdr, None, '.mkv', False), 'C')
        self.assertEqual(media.choose_lane(hdr, None, '.mkv', False, 'C', hevc_fmp4=True), 'C')
        self.assertEqual(media.choose_lane(hdr, None, '.mkv', False, fits=False, hevc_fmp4=True), 'C')
        for webos, codec, eac3, want in ((True, 'eac3', True, 'copy'), (False, 'aac', False, 'copy'),
                                          (False, 'eac3', True, 'copy'), (False, 'eac3', False, 'aac'),
                                          (False, 'dts', True, 'aac')):
            with self.subTest(webos=webos, codec=codec, eac3=eac3):
                directory = self.root / f'{webos}-{codec}-{eac3}'
                directory.mkdir()
                m = media.Media(directory, 'local', webos)
                self.addCleanup(m.close)
                m.set_caps(dict(hevc_fmp4=True, eac3=eac3))
                m.url, m.suffix, m.progressive = 'http://127.0.0.1/raw/test?k=x', '.mkv', True
                m.video, m.audio, m.subs, m.duration = hdr, [dict(i=0, codec=codec, sub_sel=-1)], [], 300
                with patch.object(m, 'spawn', return_value=None) as spawn:
                    play = m.select(0, 0, 'B')
                args = spawn.call_args.args[0]
                self.assertEqual(play['mode'], 'B')
                self.assertEqual(play['container'], 'ts' if webos else 'fmp4')
                self.assertEqual(args[args.index('-c:a') + 1], want)
                self.assertEqual(args[args.index('-c:v') + 1], 'copy')
                self.assertEqual('-hls_segment_type' in args, not webos)
                if want == 'aac':
                    self.assertEqual(args[args.index('-ac') + 1], '2')
                    self.assertEqual(args[args.index('-b:a') + 1], '192k')

    def test_v56_lane_c_bitrate_follows_video_bps_with_link_and_concurrency_caps(self):
        video = dict(codec_name='hevc', width=1920, height=1080, bit_rate='2130000')
        self.assertEqual(media.transcode_rate(0, video=video), 5_325_000)
        self.assertEqual(media.transcode_rate(0, video=dict(video, bit_rate='800000')), 3_000_000)
        self.assertEqual(media.transcode_rate(0, video=dict(video, bit_rate='9000000')), 10_000_000)
        self.assertEqual(media.transcode_rate(0, video=dict(video, width=3840, height=2160)), 10_000_000)
        self.assertEqual(media.transcode_rate(0, video=dict(video, bit_rate='N/A')), 10_000_000)
        self.assertEqual(media.transcode_rate(400_000, video=video), 2_300_000)
        self.assertEqual(media.transcode_rate(0, 4_000_000, video=video), 4_000_000)
        video.update(bit_rate=None, tags={'BPS-eng': '2130000'})
        args = media.command('movie.mkv', self.root, 'C', [0], 0, None, False, video)
        self.assertEqual(args[args.index('-b:v')+1], '5325000')

    def test_v56_real_main10_eac3_fmp4_remux_seek_and_decode(self):
        ff = media.FFMPEG if os.access(media.FFMPEG, os.X_OK) else shutil.which('ffmpeg')
        fp = media.FFPROBE if os.access(media.FFPROBE, os.X_OK) else shutil.which('ffprobe')
        if not ff or not fp:
            self.skipTest('FFmpeg and ffprobe required')
        ver = subprocess.check_output([ff, '-version'], text=True, timeout=5).splitlines()[0]
        if re.search(r'ffmpeg version 8\.0(?:\.[01])?(?:\b|-)', ver):
            self.skipTest('FFmpeg 8.0/8.0.1 has upstream -readrate/-copyts seek hang (fixed in >=8.1)')
        encoders = subprocess.check_output([ff, '-hide_banner', '-encoders'], timeout=5)
        if b'libx265' not in encoders or b'eac3' not in encoders:
            self.skipTest('FFmpeg needs libx265 and eac3')
        movie = self.root / 'hdr.mkv'
        subprocess.run([ff, '-v', 'error', '-nostdin', '-f', 'lavfi', '-i', 'testsrc2=size=192x108:rate=24',
                        '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000', '-t', '17.5',
                        '-c:v', 'libx265', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p10le',
                        '-x265-params', 'keyint=144:min-keyint=1:scenecut=0:open-gop=0:pools=2:log-level=error',
                        '-force_key_frames', '0,4,10,13',
                        '-c:a', 'eac3', '-b:a', '192k', str(movie)], check=True, timeout=30)
        out = self.root / 'hls'
        out.mkdir()
        m = media.Media(out, 'apple', False)
        self.addCleanup(m.close)
        m.set_caps(dict(hevc_fmp4=True, eac3=True))
        with patch.object(media, 'FFMPEG', ff), patch.object(media, 'FFPROBE', fp):
            m.probe(str(movie), '.mkv', None, 0)
            for pos, first in ((0, 0), (10, 10), (11.5, 10)):
                if pos:
                    m.select(pos, 0, 'B')
                self.assertEqual(m.video_proc.wait(timeout=10), 0)
                self.assertGreater(m.buffered(), 7)
                self.assertEqual((m.play['mode'], m.play['container']), ('B', 'fmp4'))
                self.assertAlmostEqual(m.play['t0'], first, delta=.05)
                self.assertEqual(m.play['start'], pos)
                playlist = m.manifest()
                for tag in ('#EXT-X-VERSION:7', '#EXT-X-MAP:URI="init.mp4"', '#EXT-X-INDEPENDENT-SEGMENTS',
                            '#EXT-X-ENDLIST', f'#EXT-X-START:TIME-OFFSET={pos-first:.6f},PRECISE=YES'):
                    self.assertIn(tag, playlist)
                durations = [float(x) for x in re.findall(r'#EXTINF:([0-9.]+),', playlist)]
                self.assertAlmostEqual(sum(durations), m.duration - first, delta=.1)
                self.assertEqual(durations[:-1], [4, 6, 3] if not pos else [3])
                self.assertAlmostEqual(durations[-1], 4.5, delta=.1)
                with m.segment(m.variant, None) as init, m.segment(m.variant, 0) as frag:
                    data = init.read() + frag.read()
                probe = json.loads(subprocess.check_output([fp, '-v', 'error', '-show_streams', '-of', 'json',
                                                            'pipe:0'], input=data, timeout=10))
                video, audio = probe['streams']
                self.assertEqual((video['profile'], video['codec_tag_string'], audio['codec_name']),
                                 ('Main 10', 'hvc1', 'eac3'))
                self.assertAlmostEqual(float(video['start_time']), first, delta=.1)
                self.assertAlmostEqual(float(audio['start_time']), first, delta=.2)
                subprocess.run([ff, '-v', 'error', '-xerror', '-nostdin', '-i', str(m.folder / 'index.m3u8'),
                                '-f', 'null', '-'], timeout=15, check=True)
                self.assertFalse(list(m.folder.glob('*.tmp')))

            if source is None:
                return  # Local playback above is independent of the optional reader.
            # The same film as a loopback growing source.
            size, width = movie.stat().st_size, 65536
            last = (size - 1) // width
            meta = dict(file_size=size, file_path=str(movie), piece_length=width, first_piece=0, last_piece=last,
                        verified=list(range(last + 1)), prefix=width, complete=False, dl={'speed': 5_000_000})
            src = streamer.Video(infohash=HASH, file=dict(index=0, size=size, name=movie.name), lt_owned=True)
            manager = streamer.Manager(self.root)
            self.addCleanup(manager.stop_all)
            s = manager.active = streamer.Session(self.root, ('movie', 197, 0, 0), src, dict(caps={'hevc_fmp4': True}))
            p = s.pieces = lt_stub.piece_file(HASH, meta=meta, reader_id=s.sid)
            p.fd = os.open(movie, os.O_RDONLY)
            p.disk_verified.update(p.ready)
            p.seek_hint = Mock()
            p.need_tail = Mock()
            server = streamer.DaemonHTTPServer(('127.0.0.1', 0), streamer.Handler)
            server.manager = manager
            self.addCleanup(server.server_close)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)
            base = f'http://127.0.0.1:{server.server_port}'
            s.media.probe(f'{base}/raw/{s.sid}?k={s.secret}', '.mkv', p, 0, 'B')
            self.assertEqual(s.media.video_proc.wait(timeout=15), 0)
            s.probed.set()
            self.assertEqual(s.snapshot()['phase'], 'ready')
            self.assertIn('aac', s.media.video_proc.args)
            manager.request('select', dict(sid=s.sid, pos=11.5, gen=1, lane='B', recover=True,
                                           caps={'hevc_fmp4': True, 'eac3': True}))
            self.assertEqual(s.media.video_proc.wait(timeout=15), 0)
            play = s.snapshot()['play']
            self.assertEqual(play['container'], 'fmp4')
            self.assertEqual((play['t0'], play['start']), (10, 11.5))
            self.assertEqual(s.media.video_proc.args[s.media.video_proc.args.index('-c:a') + 1], 'copy')
            p.seek_hint.assert_called_with(m.cues[2][1])
            subprocess.run([ff, '-v', 'error', '-xerror', '-nostdin', '-i', base + play['url'],
                            '-f', 'null', '-'], timeout=15, check=True)

            # The same mid-GOP resume on webOS keeps the IDR in TS cut zero.
            # Otherwise FFmpeg starts video at 13s and loses 1.5s of the scene.
            tv_dir = self.root / 'webos'
            tv_dir.mkdir()
            tv = media.Media(tv_dir, 'tv', True)
            self.addCleanup(tv.close)
            tv.probe(str(movie), '.mkv', p, 11.5, 'B')
            self.assertEqual(tv.video_proc.wait(timeout=15), 0)
            self.assertGreater(tv.buffered(), 3.5)
            self.assertEqual((tv.play['container'], tv.play['t0'], tv.play['start']), ('ts', 10, 11.5))
            self.assertIn('#EXTINF:3.500000,\ns00000.ts', tv.manifest())
            self.assertTrue(media._ts_keyframe(tv.folder / 's00000.ts'))
            self.assertLess(media._ts_av_lead_gap(tv.folder / 's00000.ts'), .2)

    def test_sniff_stays_inside_first_shared_piece_and_validates_box_sizes(self):
        def sniff(data, suffix):
            p = Mock(first=7, size=10**8)
            p.span.return_value = (0, len(data))
            p.read.return_value = data
            tail = media._needs_tail(p, suffix)
            p.read.assert_called_once_with(0, len(data))
            return tail

        tracks = ebml('1654ae6b')
        cluster = ebml('1f43b675')
        pointer = ebml('53ab', bytes.fromhex('1654ae6b')) + ebml('53ac', b'\x10\x00\x00')
        seek = ebml('114d9b74', ebml('4dbb', pointer))
        for elements, expected in ((tracks + cluster, False), (seek, True), (seek + tracks, False),
                                   (seek + b'\x00', True), (cluster + tracks, False),
                                   (cluster, True), (ebml('ec', b'padding'), False)):
            self.assertEqual(sniff(ebml('18538067', elements), '.mkv'), expected)
        ftyp = (12).to_bytes(4, 'big') + b'ftypisom'
        large = (1).to_bytes(4, 'big') + b'mdat' + (2**33).to_bytes(8, 'big')
        for suffix in ('.mp4', '.m4v'):
            self.assertTrue(sniff(ftyp + large, suffix))
            self.assertFalse(sniff(ftyp + b'\x00\x00\x00\x08moov' + large, suffix))
            self.assertFalse(sniff(ftyp + large[:-2], suffix))
            self.assertFalse(sniff(ftyp + b'\x00\x00\x00\x00mdat', suffix))
            self.assertFalse(sniff(ftyp + b'\x00\x00\x00\x08mdat', suffix))

    def test_tail_priority_released_before_selection_even_on_probe_error(self):
        m = media.Media(self.root, 'local', True)
        p = Mock(size=10**6)
        p.read.return_value = (100000).to_bytes(4, 'big') + b'mdat'
        actions = Mock()
        p.need_tail, p.release_tail = actions.need, actions.release
        m._probe_once, m.select = actions.probe, actions.select
        url = 'http://127.0.0.1/raw/test'
        actions.probe.return_value = ({}, ({}, [], [], 1800))
        m.probe(url, '.m4v', p, 0)
        self.assertEqual(actions.mock_calls, [call.need(), call.probe(url, '.m4v', p, seekable=True),
                                             call.release(), call.select(0, -1, None)])
        actions.reset_mock()
        actions.probe.side_effect = ValueError('invalid')
        with self.assertRaises(ValueError):
            m.probe(url, '.m4v', p, 0)
        actions.release.assert_called_once_with()
        actions.probe.assert_called_once()
        actions.select.assert_not_called()

    def growing(self, pos):
        m = media.Media(self.root, 'local', True)
        m.url, m.suffix, m.progressive = 'http://127.0.0.1/raw/test', '.mkv', True
        m.video, m.audio, m.subs, m.duration = dict(codec_name='hevc', profile='Main'), [], [], 300
        with patch.object(m, 'spawn', return_value=Mock(**{'poll.return_value': None})) as spawn:
            m.select(pos, -1, 'B')
        return m, spawn.call_args.args[0]

    def test_seek_skips_audio_only_cuts_without_child_processes(self):
        m, args = self.growing(30)
        self.assertNotIn('-reference_stream', args)  # No audio selected.
        args = media.command(m.url, m.folder, 'B', m.times, 0, dict(i=1, codec='aac'), True,
                             m.video, progressive=True)
        self.assertEqual(args[args.index('-reference_stream')+1], 'a:0')
        self.assertEqual(args.count('-ss'), 1)
        self.assertGreater(args.index('-ss'), args.index('-i'))
        self.assertEqual(args[args.index('-ss')+1], '30')
        for i in range(7):
            (m.folder / f's{i:05}.ts').write_bytes(transport(0xc0 if i < 5 else 0xe0))
        with patch.object(media.subprocess, 'run', side_effect=AssertionError('extra ffprobe')), \
                patch.object(m, '_has_video', wraps=m._has_video) as scan:
            self.assertEqual(m.buffered(), media.GRID)
            self.assertEqual(m.buffered(), media.GRID)
            self.assertEqual(scan.call_count, 6)
        self.assertEqual((m.skip, m.play['t0'], m.play['start']), (5, 40, 40))
        self.assertNotIn('s00004.ts', m.manifest())
        path = m.folder / 's00007.ts'
        path.write_bytes(transport(0xe0, False))
        self.assertIsNone(media._ts_keyframe(path))

    def test_zero_start_waits_for_a_closed_cut_without_scanning_for_idr(self):
        m, args = self.growing(0)
        self.assertNotIn('-ss', args)
        (m.folder / 's00000.ts').write_bytes(b'first')
        with patch.object(m, '_has_video', side_effect=AssertionError('extra scan')):
            self.assertEqual(m.buffered(), 0)
            with patch.object(m.closed, 'wait', side_effect=lambda _: (m.folder / 's00001.ts').touch()) as wait, \
                    patch.object(m, '_produced', wraps=m._produced) as scan:
                with m.segment(m.variant, 0) as f:
                    self.assertEqual(f.read(), b'first')
                scan.assert_called_once()
                wait.assert_called_once_with(.02)
            self.assertEqual(m.buffered(), media.GRID)

    def test_subtitle_switch_off_and_close_reap_each_real_child(self):
        directory = self.root / 'session'
        directory.mkdir()
        m = media.Media(directory, 'local', True)
        m.url, m.subs = 'local', [dict(i=0), dict(i=1)]
        spawn = m.spawn
        children = []

        def child(_):
            proc = spawn([sys.executable, '-c', 'import time; time.sleep(60)'])
            children.append(proc)
            return proc

        try:
            with patch.object(m, 'spawn', side_effect=child):
                for idx in (0, 0, 1, -1, 1):
                    m.subtitles(0, idx, -1, 0)
                self.assertEqual(len(children), 3)
                self.assertTrue(all(p.poll() is not None for p in children[:-1]))
                self.assertIsNone(children[-1].poll())
        finally:
            m.close()
        self.assertTrue(all(p.returncode is not None and p.stdout is None for p in children))
        self.assertFalse(directory.exists())


class Playback(StreamingTest):
    def setUp(self):
        super().setUp()
        self.manager = streamer.Manager(self.root)
        self.addCleanup(lambda: self.manager.stop(self.manager.active))

    def test_lt_attach_yields_until_current_first_cut_or_timeout_after_seek(self):
        src = streamer.Video(infohash=HASH, file=dict(index=0, name='film.mp4'), lt_owned=True)
        s = self.manager.active = streamer.Session(self.root, ('movie', 42, 0, 0), src, {})
        s.pieces = Mock(complete=False, size=100_000_000, prefix=6_000_000, width=1_000_000,
                        first=0, last=99, ready={0, 1}, changed=threading.Condition(), random_seek=True,
                        dl={'speed': 5_000_000}, error='', file_path='film.mp4', last_read_byte=0)
        s.pieces.verified_lead_bytes.return_value = 6_000_000
        m = s.media
        m.progressive, m.duration, m.variant = True, 100, 1
        m.play = dict(mode='B', audio_sel=-1, start=0, t0=0)
        m.buffered = Mock(return_value=8)
        s.probed.set()
        limits = []
        s.protect = lambda: limits.append(core.setting('stream_active')['lt_attach_yield'])

        def select(pos, audio, lane):
            m.play = dict(mode=lane, audio_sel=audio, start=pos, t0=pos)

        with patch.object(time, 'monotonic', return_value=s.t_created + 1) as clock, \
                patch.object(m, 'select', side_effect=select), patch.object(tv_library, 'save'):
            for i, cut in enumerate(('s00000.ts', 's00000.m4s', None)):
                m.fmp4 = cut == 's00000.m4s'
                m.times = [i * 10, i * 10 + 4]
                if i:
                    snap = self.manager.request('select', dict(sid=s.sid, pos=i * 10, lane='B'))
                    self.assertFalse(limits[-2])
                else:
                    snap = s.snapshot()
                self.assertEqual(snap['phase'], 'ready')
                self.assertTrue(s.active_info()['lt_attach_yield'])
                state = core.setting('stream_active')
                self.assertTrue(state['lt_tail_pending'])
                self.assertTrue(state['lt_attach_yield'])
                self.assertTrue(limits[-1])
                started = clock.return_value
                count = len(limits)
                clock.return_value += .5
                s.snapshot()
                for name in ('index.m3u8', 'init.mp4', 's00001.ts', 's00001.m4s'):
                    s.note_hls_served(m.variant, name, 188, started, started)
                s.note_hls_served(m.variant - 1, 's00000.ts', 188, started, started)
                s.note_hls_served(m.variant, 's00000.ts', 0, started, started)
                self.assertEqual(len(limits), count)
                if cut:
                    s.note_hls_served(m.variant, cut, 188, started, started)
                    s.note_hls_served(m.variant, cut, 188, started, started)
                else:
                    clock.return_value = started + 4.49
                    self.manager.maintain()
                    self.assertTrue(s.active_info()['lt_attach_yield'])
                    clock.return_value = started + 4.5
                    self.manager.maintain()
                self.assertFalse(s.active_info()['lt_attach_yield'])
                self.assertFalse(core.setting('stream_active')['lt_attach_yield'])
                self.assertEqual(limits[count:], [False])

    def test_buffer_floor_changes_only_on_fast_packs_and_never_exceeds_remaining(self):
        self.assertEqual(streamer.startup_buffer(3000, 1000, 60), 2)
        self.assertEqual(streamer.startup_buffer(3000, 1000, 60, 12000), 4)
        self.assertEqual(streamer.startup_buffer(3000, 1000, 60, 3000), 3)
        self.assertEqual(streamer.startup_buffer(2999, 1000, 60, 12000), 30)
        self.assertEqual(streamer.startup_buffer(500, 1000, 3, 12000), 3)

    def test_warm_open_and_seek_can_return_first_closed_cut_without_status(self):
        file = dict(progress=.5)
        src = streamer.Video(infohash=HASH, file=file)

        def prepare(s, *_):
            s.phase = 'buffering'
            s.pieces = Mock(prefix=50000, size=100000, complete=False, dl={'speed': 3000},
                            advanced=time.monotonic(), error='')
            s.media.progressive, s.media.duration = True, 100
            s.media.play = dict(mode='B', audio_sel=-1, start=0, t0=0)
            s.media.buffered = Mock(side_effect=[0, 2, 0, 2])
            s.probed.set()
            s.probed.wait = Mock(wraps=s.probed.wait)
            s.media.closed.wait = Mock(side_effect=unlocked)

        def unlocked(delay):
            self.assertFalse(self.manager.lock._is_owned())
            self.assertFalse(self.manager.opens.locked())
            self.assertLessEqual(delay, .02)

        with patch.object(streamer, 'resolve', return_value=src), patch.object(streamer.Session, 'prepare', prepare):
            opened = self.manager.open(BODY)
        self.assertEqual(opened['phase'], 'ready')
        s = self.manager.active
        s.probed.wait.assert_called_once_with(.6)
        with patch.object(s.media, 'select'), patch.object(tv_library, 'save'):
            selected = self.manager.request('select', dict(sid=s.sid, pos=10, lane='B'))
        self.assertEqual(selected['phase'], 'ready')
        self.assertEqual(s.media.closed.wait.call_count, 2)
        s.pieces.playing.clear.assert_called_once()

    def test_cold_episode_does_not_wait_for_siblings_and_can_preempt_a_warm_open(self):
        warm = streamer.Video(file=dict(progress=.1))
        cold = streamer.Video(file=dict(progress=0))

        def preempt(delay):
            self.assertEqual(delay, .6)
            self.assertFalse(self.manager.lock._is_owned())
            self.assertFalse(self.manager.opens.locked())
            other = self.manager.open(dict(BODY, client='next'))
            self.assertEqual(other['phase'], 'buffering')

        def prepare(s, *_):
            s.phase = 'buffering'
            s.pieces = Mock(prefix=0, error='', dl={}, advanced=time.monotonic())
            s.probed.wait = Mock(side_effect=preempt if s.source is warm else AssertionError('cold wait'))

        with patch.object(streamer, 'resolve', side_effect=[warm, cold]), \
                patch.object(streamer.Session, 'prepare', prepare), self.assertRaises(InterruptedError):
            self.manager.open(BODY)
        self.assertIs(self.manager.active.source, cold)

    def episode(self):
        key = ('tv', 42, 1, 1)
        src = streamer.Video(infohash=HASH, lt_owned=True)
        s = self.manager.active = streamer.Session(self.root, key, src, dict(title='Show'))
        s.media.duration = 1800
        s.media.play = dict(mode='B', start=0, t0=0)
        s.pieces = Mock(complete=True, error='', prefix=0, dl={})
        s.prefs['prefetch'] = True
        s.next = dict(season=1, episode=2, ready=False)
        s.phase = 'ready'
        s.probed.set()
        return s

    def test_next_episode_can_be_disabled(self):
        s = self.episode()
        s.next['ready'] = True
        self.assertEqual(s.snapshot()['play']['next']['episode'], 2)
        s.prefs['prefetch'] = False
        self.assertIsNone(s.snapshot()['play']['next'])

    def test_cancelled_open_never_disables_active_episode_and_stale_beat_variant_ignored(self):
        # H1: Opening E02 while E01 plays, then disconnecting before activation, leaves E01 untouched.
        s = self.episode()
        s.media.variant = 3
        with patch.object(streamer, 'resolve', return_value=streamer.Video()), \
                patch.object(tv_library, 'open_video') as opened:
            with self.assertRaises(InterruptedError):
                self.manager.open(dict(media_type='tv', tmdb_id=42, season=1, episode=2,
                                       title='Show', client='second'), disconnected=lambda: True)
        self.assertIs(self.manager.active, s)
        opened.assert_not_called()

        # M5: A delayed beat carrying an older variant must not overwrite a newer seek position.
        s.pos = 90
        with patch.object(tv_library, 'save') as save:
            self.manager.request('beat', dict(sid=s.sid, pos=12, variant=2))
            save.assert_not_called()
            self.assertEqual(s.pos, 90)
            self.manager.request('beat', dict(sid=s.sid, pos=95, variant=3))
            save.assert_called_once()
            self.assertEqual(s.pos, 95)

    def test_buffering_holds_until_60s_lead_then_steps_down_once_and_logs_ready(self):
        protect_states = []
        self.manager.protect = lambda: protect_states.append(dict(core.setting('stream_active') or {}))
        file = dict(index=0, name='Wanted.mkv', size=1_000_000, progress=0.02)
        src = streamer.Video(infohash=HASH, file=file)
        pieces = Mock(h=HASH, file_index=0, file_path='film.mkv', prefix=10_000, size=1_000_000, complete=False, dl={'speed': 5_000},
                      observed_rate=0, advanced=time.monotonic(), error='', width=4096)

        def fake_probe(m, url, suffix, p, start, lane):
            m.progressive = True
            m.duration = 1000
            m.play = dict(mode='C', audio_sel=-1, start=0, t0=0)
            m.buffered = Mock(return_value=4)

        with patch.object(streamer, 'resolve', return_value=src), \
                patch.object(tv_library, 'open_video', return_value=pieces), \
                patch.object(media.Media, 'probe', fake_probe):
            with self.assertLogs(streamer.log, level='INFO') as logs:
                opened = self.manager.open(dict(BODY, title='Wanted', device='tv'))
        self.assertEqual(opened['phase'], 'ready')
        s = self.manager.active
        self.assertIsNotNone(s.t_created)
        self.assertIsNotNone(s.t_probed)
        self.assertIsNotNone(s.t_ready)
        self.assertLessEqual(s.t_created, s.t_probed)
        self.assertLessEqual(s.t_probed, s.t_ready)
        ready_logs = [line for line in logs.output if 'Stream ready' in line]
        self.assertEqual(len(ready_logs), 1)
        self.assertIn("lane=C source=growing", ready_logs[0])
        self.assertNotIn(s.sid, ready_logs[0])
        self.assertNotIn(s.secret, ready_logs[0])

        # At 10s lead (< 60s), phase is 'ready' yet buffering MUST stay True (15 MiB/s fast fill).
        self.assertTrue(s.active_info()['buffering'])
        self.assertTrue(core.setting('stream_active')['buffering'])

        # Unknown duration also keeps buffering=True.
        s.media.duration = 0
        self.assertTrue(s.active_info()['buffering'])
        s.media.duration = 1000

        # At 59s lead (< 60s) and at 70s extent minus pos=20 (50s lead < 60s), still buffering=True.
        count_before = len(protect_states)
        pieces.prefix = 59_000
        self.manager.request('beat', dict(sid=s.sid, pos=0))
        self.assertTrue(s.active_info()['buffering'])
        self.assertEqual(len(protect_states), count_before)

        pieces.prefix = 70_000
        self.manager.request('beat', dict(sid=s.sid, pos=20))
        self.assertTrue(s.active_info()['buffering'])
        self.assertEqual(len(protect_states), count_before)

        # Crossing 60s lead (80s extent - 20s pos = 60s) steps down and triggers protect() ONCE.
        pieces.prefix = 80_000
        self.manager.request('beat', dict(sid=s.sid, pos=20))
        self.assertFalse(s.active_info()['buffering'])
        self.assertEqual(len(protect_states), count_before + 1)
        self.assertFalse(protect_states[-1]['buffering'])

        # Subsequent beat / snapshot / maintain must NOT re-trigger protect().
        pieces.prefix = 95_000
        self.manager.request('beat', dict(sid=s.sid, pos=20))
        self.manager.request('status', dict(sid=s.sid))
        self.manager.maintain()
        self.assertEqual(len(protect_states), count_before + 1)

        # Step-down also works through Manager.maintain() between heartbeats.
        s.phase = 'buffering'
        pieces.prefix = 30_000
        s.pos = 0
        s.publish()
        self.assertTrue(core.setting('stream_active')['buffering'])
        s.phase = 'ready'
        pieces.prefix = 65_000
        self.manager.maintain()
        self.assertEqual(len(protect_states), count_before + 2)
        self.assertFalse(protect_states[-1]['buffering'])
        self.manager.maintain()
        self.assertEqual(len(protect_states), count_before + 2)

    def test_concurrent_lane_c_caps_transcode_bitrate_and_preserves_single_session(self):
        self.assertEqual(media.transcode_rate(0), 10_000_000)
        self.assertEqual(media.transcode_rate(0, max_rate=6_000_000), 6_000_000)
        self.assertEqual(media.transcode_rate(400_000, max_rate=6_000_000), 2_300_000)

        f1 = self.media_dir / 'film1.mkv'
        f2 = self.media_dir / 'film2.mkv'
        f1.write_bytes(b'1' * 1024)
        f2.write_bytes(b'2' * 1024)
        fixture = {
            'format': {'duration': '3600'},
            'streams': [
                {'codec_type': 'video', 'codec_name': 'hevc', 'profile': 'Main 10', 'width': 3840, 'height': 2160},
                {'codec_type': 'audio', 'codec_name': 'aac', 'channels': 2, 'tags': {'language': 'fra'}},
            ],
        }
        sources = {
            1: streamer.Video(path=f1, infohash='1' * 40),
            2: streamer.Video(path=f2, infohash='2' * 40),
        }
        spawned_cmds = []

        def fake_spawn(self_m, args, **kwargs):
            if args and args[0] == media.FFMPEG:
                spawned_cmds.append((self_m.sid, args))
            return Mock(**{'poll.return_value': None})

        with patch.object(streamer, 'resolve', side_effect=lambda b, **kw: sources[b['tmdb_id']]), \
                patch.object(media.Media, '_probe_once', return_value=(fixture, media.inspect(fixture))), \
                patch.object(media.Media, 'spawn', fake_spawn), \
                patch.object(media, 'terminate'):
            # Single Lane C session gets full 10 Mbit/s.
            r1 = self.manager.open(dict(media_type='movie', tmdb_id=1, title='One', device='tv', client='c1', lane='C'))
            s1 = self.manager.sessions[r1['sid']]
            self.assertTrue(s1.probed.wait(2))
            self.assertEqual(s1.media.play['mode'], 'C')
            self.assertEqual(s1.media.max_transcode_rate, 0)
            s1_args = media.command(s1.media.url, s1.media.folder, 'C', s1.media.times, 0, s1.media.selected,
                                    False, s1.media.video, max_rate=s1.media._effective_max_transcode_rate())
            self.assertEqual(int(s1_args[s1_args.index('-b:v') + 1]), 10_000_000)

            # Second concurrent Lane C session caps transcode bitrate to 6 Mbit/s.
            r2 = self.manager.open(dict(media_type='movie', tmdb_id=2, title='Two', device='mac', client='c2', lane='C'))
            s2 = self.manager.sessions[r2['sid']]
            self.assertTrue(s2.probed.wait(2))
            self.assertEqual(s2.media.play['mode'], 'C')
            self.assertEqual(s2.media.max_transcode_rate, 6_000_000)
            s2_args = media.command(s2.media.url, s2.media.folder, 'C', s2.media.times, 0, s2.media.selected,
                                    False, s2.media.video, max_rate=s2.media._effective_max_transcode_rate())
            self.assertEqual(int(s2_args[s2_args.index('-b:v') + 1]), 6_000_000)

            # Stopping the first session restores uncapped single-session rate for the survivor.
            self.manager.request('stop', {'sid': s1.sid})
            self.assertEqual(s2.media.max_transcode_rate, 0)
            self.assertEqual(s2.media._effective_max_transcode_rate(), 0)
            self.manager.request('stop', {'sid': s2.sid})

            # Non-Lane-C sibling (Lane A) does NOT cap a single Lane C session.
            r_a = self.manager.open(dict(media_type='movie', tmdb_id=1, title='One', device='tv', client='c3',
                                         caps={'webos': True}))
            s_a = self.manager.sessions[r_a['sid']]
            self.assertTrue(s_a.probed.wait(2))
            self.assertEqual(s_a.media.play['mode'], 'A')
            r_c = self.manager.open(dict(media_type='movie', tmdb_id=2, title='Two', device='mac', client='c4', lane='C'))
            s_c = self.manager.sessions[r_c['sid']]
            self.assertTrue(s_c.probed.wait(2))
            self.assertEqual(s_c.media.max_transcode_rate, 0)
            self.assertEqual(s_c.media._effective_max_transcode_rate(), 0)
            self.manager.stop_all()

    def test_health_exposes_sanitized_active_sessions(self):
        empty = self.manager.request('health', {})
        self.assertFalse(empty['active'])
        self.assertEqual(empty['count'], 0)
        self.assertEqual(empty['sessions'], [])
        for key in ('active', 'count', 'max_sessions', 'pids', 'cache_bytes', 'sessions'):
            self.assertIn(key, empty)

        f1 = self.media_dir / 'a.mkv'
        f2 = self.media_dir / 'b.mkv'
        f1.write_bytes(b'a')
        f2.write_bytes(b'b')
        sources = {
            10: streamer.Video(path=f1, infohash='1' * 40),
            20: streamer.Video(path=f2, infohash='2' * 40),
        }
        with patch.object(streamer, 'resolve', side_effect=lambda b, **kw: sources[b['tmdb_id']]), \
                patch.object(streamer.Session, 'load_segments'), \
                patch.object(tv_library, 'next_episode', return_value=None), \
                patch.object(media.Media, 'probe'):
            r1 = self.manager.open(dict(media_type='movie', tmdb_id=10, title='Inception', device='tv', client='c1'))
            r2 = self.manager.open(dict(media_type='tv', tmdb_id=20, season=1, episode=3, title='Severance',
                                        device='mac', client='c2'))
            s1, s2 = self.manager.sessions[r1['sid']], self.manager.sessions[r2['sid']]
            s1.phase, s1.media.play = 'ready', {'mode': 'B'}
            s2.phase, s2.paused, s2.media.play = 'ready', True, {'mode': 'C'}
            health = self.manager.request('health', {})
            self.assertTrue(health['active'])
            self.assertEqual(health['count'], 2)
            self.assertEqual(health['max_sessions'], streamer.MAX_SESSIONS)
            by_sid = {item['sid']: item for item in health['sessions']}
            self.assertEqual(set(by_sid), {s1.sid, s2.sid})
            self.assertEqual(set(by_sid[s1.sid]), {'sid', 'title', 'key', 'device', 'paused', 'phase', 'lane', 'age_s'})
            self.assertEqual(by_sid[s1.sid]['title'], 'Inception')
            self.assertEqual(by_sid[s1.sid]['key'], ['movie', 10, 0, 0])
            self.assertEqual(by_sid[s1.sid]['device'], 'tv')
            self.assertFalse(by_sid[s1.sid]['paused'])
            self.assertEqual(by_sid[s1.sid]['phase'], 'ready')
            self.assertEqual(by_sid[s1.sid]['lane'], 'B')
            self.assertIsInstance(by_sid[s1.sid]['age_s'], int)
            self.assertEqual(by_sid[s2.sid]['key'], ['tv', 20, 1, 3])
            self.assertTrue(by_sid[s2.sid]['paused'])
            self.assertEqual(by_sid[s2.sid]['lane'], 'C')
            # Never leak session secrets or filesystem paths in /health.
            serialized = json.dumps(health)
            self.assertNotIn(s1.secret, serialized)
            self.assertNotIn(s2.secret, serialized)
            self.assertNotIn(str(f1), serialized)
            self.manager.stop_all()

    def test_language_preferences_and_db_validation(self):
        self.assertEqual(tv_db.get_prefs()['audio_language'], '')
        for pref in ('ja', 'eng', ''):
            updated = tv_db.set_prefs({'audio_language': pref})
            self.assertEqual(updated['audio_language'], pref)
            self.assertEqual(tv_db.get_prefs()['audio_language'], pref)
        with self.assertRaises(ValueError):
            tv_db.set_prefs({'audio_language': 'invalid'})
        clip = self.media_dir / 'multi.mkv'
        clip.write_bytes(b'mkv')
        multi_info = {
            'format': {'duration': '1800'},
            'streams': [
                {'codec_type': 'video', 'codec_name': 'h264', 'pix_fmt': 'yuv420p', 'width': 1920, 'height': 1080},
                {'codec_type': 'audio', 'codec_name': 'ac3', 'channels': 6, 'tags': {'language': 'ita'}, 'disposition': {'default': 1}},
                {'codec_type': 'audio', 'codec_name': 'ac3', 'channels': 6, 'tags': {'language': 'eng'}, 'disposition': {'original': 1}},
                {'codec_type': 'subtitle', 'codec_name': 'subrip', 'tags': {'language': 'ita', 'title': 'Forced'}, 'disposition': {'forced': 1}},
                {'codec_type': 'subtitle', 'codec_name': 'subrip', 'tags': {'language': 'ita', 'title': 'Full'}, 'disposition': {}},
                {'codec_type': 'subtitle', 'codec_name': 'subrip', 'tags': {'language': 'eng', 'title': 'English'}, 'disposition': {}},
            ],
        }

        for pref, expected in [('', 1), ('it', 0), ('en', 1)]:
            d = self.root / f'media-{pref}'
            d.mkdir()
            m = media.Media(d, 'sid', True, audio_pref=pref)
            m.subtitle_pref = 'it'
            self.addCleanup(m.close)
            with patch.object(m, '_probe_once', return_value=(multi_info, media.inspect(multi_info))):
                play = m.probe(str(clip), '.mkv', None, 0)
            self.assertEqual((play['audio_sel'], play['sub_sel']), (expected, 1))
        tv_db.set_prefs(dict(audio_language='it', subtitle_language='en'))
        s = streamer.Session(self.root, ('movie', 99, 0, 0), streamer.Video(path=clip), {})
        self.addCleanup(s.close)
        self.assertEqual((s.media.audio_pref, s.media.subtitle_pref), ('it', 'en'))

    def test_ts_av_lead_gap_and_lane_b_seek_aligns_start_past_video_hole(self):
        def pes_packet(stream_id, pts_sec, *, rai=False):
            pts = int(round(pts_sec * 90000))
            b0 = 0x21 | (((pts >> 30) & 0x07) << 1)
            b1 = (pts >> 22) & 0xFF
            b2 = 0x01 | (((pts >> 15) & 0x7F) << 1)
            b3 = (pts >> 7) & 0xFF
            b4 = 0x01 | ((pts & 0x7F) << 1)
            pes = b'\x00\x00\x01' + bytes([stream_id, 0, 0, 0x80, 0x80, 5, b0, b1, b2, b3, b4])
            adapt = b'\x01' + bytes([0x40 if rai else 0x00])
            hdr = b'\x47\x41\x00\x30' + adapt
            return (hdr + pes).ljust(188, b'\xff')

        ts_hole = self.root / 'hole.ts'
        ts_hole.write_bytes(pes_packet(0xBD, 0.000) + pes_packet(0xE0, 1.203, rai=True))
        with patch.object(media.subprocess, 'run', side_effect=AssertionError('unexpected ffprobe')):
            self.assertAlmostEqual(media._ts_av_lead_gap(ts_hole), 1.203, places=3)

        # In Media.buffered() for Lane B seek (stamp > 0), play['start'] aligns past the 1.203s hole!
        def make_media(tag):
            d = self.root / tag
            d.mkdir()
            m_obj = media.Media(d, tag, True)
            m_obj.url, m_obj.suffix, m_obj.progressive = f'http://127.0.0.1/raw/{tag}', '.mkv', True
            m_obj.video, m_obj.audio, m_obj.subs, m_obj.duration = dict(codec_name='hevc', profile='Main'), [], [], 1000.0
            return m_obj

        m = make_media('gap-sid')
        with patch.object(m, 'spawn', return_value=Mock(**{'poll.return_value': None})):
            m.select(426.0, -1, 'B')
        (m.folder / 's00000.ts').write_bytes(pes_packet(0xBD, 0.000) + pes_packet(0xE0, 1.203, rai=True))
        (m.folder / 's00001.ts').write_bytes(pes_packet(0xBD, 2.000))
        with patch.object(media.subprocess, 'run', side_effect=AssertionError('unexpected ffprobe')):
            self.assertEqual(m.buffered(), media.GRID)
        self.assertEqual(m.play['t0'], 426.0)
        self.assertAlmostEqual(m.play['start'], 427.203, places=3)

        # Gap > GRID - 0.1 clamps safely at t0 + GRID - 0.1; gap <= 0.35 leaves start at t0.
        m2 = make_media('gap-clamp')
        with patch.object(m2, 'spawn', return_value=Mock(**{'poll.return_value': None})):
            m2.select(200.0, -1, 'B')
        (m2.folder / 's00000.ts').write_bytes(pes_packet(0xC0, 0.000) + pes_packet(0xE0, 1.980, rai=True))
        (m2.folder / 's00001.ts').write_bytes(pes_packet(0xC0, 2.000))
        self.assertEqual(m2.buffered(), media.GRID)
        self.assertAlmostEqual(m2.play['start'], 200.0 + media.GRID - 0.1, places=3)

        m3 = make_media('gap-small')
        with patch.object(m3, 'spawn', return_value=Mock(**{'poll.return_value': None})):
            m3.select(200.0, -1, 'B')
        (m3.folder / 's00000.ts').write_bytes(pes_packet(0xC0, 0.000) + pes_packet(0xE0, 0.250, rai=True))
        (m3.folder / 's00001.ts').write_bytes(pes_packet(0xC0, 2.000))
        self.assertEqual(m3.buffered(), media.GRID)
        self.assertEqual(m3.play['start'], 200.0)

    def test_snap_keeps_keyframe_within_150ms_of_seek(self):
        cues = [(0, 10), (420, 20), (430, 30)]
        for stamp in (419.85, 420, 420.02, 420.15):
            self.assertEqual(media.cue_snap_forward(cues, stamp), (420, 20))
        self.assertEqual(media.cue_snap_forward(cues, 420.151), (430, 30))
        self.assertIsNone(media.cue_snap_forward(cues, 400))

    def lt_session(self, width=8 * 1024**2, count=100):
        size = count * width
        src = streamer.Video(infohash=HASH, file={'index': 0, 'name': 'movie.mkv', 'size': size},
                                lt_owned=True)
        meta = dict(file_size=size, piece_length=width, last_piece=count - 1, verified=[0, count-1], prefix=width)
        s = self.manager.active = streamer.Session(self.root, ('movie', 77, 0, 0), src, {})
        s.media.duration = 1000.0
        s.media.suffix = '.mkv'
        s.media.progressive = True
        s.media.play = dict(mode='B', audio_sel=-1, start=0, t0=0, variant=1)
        s.media.variant = 1
        s.probed.set()
        s.phase = 'ready'
        s.t_ready = time.monotonic()
        s.pieces = lt_stub.piece_file(HASH, meta=meta, reader_id=s.sid)
        s.pieces.dl = dict(speed=1234567, peers=30, disk_queue=7)
        s.pieces.seek_hint = Mock()
        s.pieces.need_tail = Mock()
        return s

    def test_piece_snap_both_lanes_excludes_precise_actions_and_obeys_4_5_second_bound(self):
        s = self.lt_session()
        p = s.pieces
        edge = 44 * p.width
        media.save_mkv_cues(s._cue_cache_key(), [(0, 0), (400, edge-5000), (406, edge+100), (410, edge+1000)])
        with patch.object(s.media, 'select') as select, patch.object(tv_library, 'save'), \
                patch.object(self.manager, '_opening_snapshot', return_value={'phase': 'buffering'}):
            for lane in ('B', 'C'):
                for flag in ('', 'recover', 'skip_intro', 'resume', 'audio_change'):
                    with self.subTest(lane=lane, flag=flag):
                        select.reset_mock()
                        p.seek_hint.reset_mock()
                        extra = {flag: True} if flag else {}
                        self.manager.request('select', dict(sid=s.sid, pos=401.5, lane=lane, **extra))
                        select.assert_called_once_with(401.5 if flag else 406, -1, lane)
                        p.seek_hint.assert_called_once_with(edge-5000 if flag else edge+100)
                        self.assertEqual(s.pos, 401.5 if flag else 406)
                for pos in (401.49, 406.5):
                    select.reset_mock()
                    self.manager.request('select', dict(sid=s.sid, pos=pos, lane=lane))
                    select.assert_called_once_with(pos, -1, lane)

    def test_pointing_at_the_timeline_fetches_that_place_before_the_jump(self):
        s = self.lt_session()
        p = s.pieces
        p.aim = Mock()
        at = 40 * p.width + 100
        media.save_mkv_cues(s._cue_cache_key(), [(0, 0), (400, at), (900, 90 * p.width)])

        def aim(pos, **extra):
            return self.manager.request('aim', dict(sid=s.sid, pos=pos, **extra))['ahead']

        with patch.object(s, '_verified_lead_seconds', return_value=11.0):
            self.assertFalse(aim(402), 'the picture on screen comes first')
        with patch.object(s, '_verified_lead_seconds', return_value=60.0), \
                patch.object(s, 'publish') as publish, patch.object(s, 'protect') as protect:
            self.assertFalse(s.active_info()['lt_opening'])
            self.assertTrue(aim(402))
            p.aim.assert_called_once_with(at)
            p.seek_hint.assert_not_called()
            self.assertTrue(s.active_info()['lt_opening'], 'at the speed of a start')
            self.assertTrue(aim(404))
            self.assertEqual((publish.call_count, protect.call_count), (1, 1))
            self.assertFalse(s._aim_over())
            p.ready.add(40)
            self.assertFalse(aim(402), 'already there')
            self.assertTrue(s._runway_stepped_down())
            self.assertFalse(s.active_info()['lt_opening'], 'back to the pace of the film')
            s.phase = 'buffering'
            self.assertFalse(aim(900), 'a jump is under way')
            s.phase = 'ready'
            with patch.object(s, '_exact_cue_byte', return_value=None):
                self.assertFalse(aim(700), 'without its index an MKV cannot tell where')
        self.assertRaises(ValueError, aim, -1)

    def test_interactive_scrub_skips_unverified_multi_piece_gop_only(self):
        for width in (2 * 1024**2, 1024**2, 512 * 1024):
            s = self.lt_session(width=width, count=1000)
            s.media.duration = 5000
            p = s.pieces
            prev = 398 * width + 128 * 1024
            following = prev + 4_740_000
            if width == 2 * 1024**2:
                self.assertEqual((p.piece(prev), p.piece(following)), (398, 400))
            media.save_mkv_cues(s._cue_cache_key(), [(0, 0), (2180.178, prev), (2188.019, following)])
            with patch.object(s.media, 'select') as select, patch.object(tv_library, 'save'), \
                    patch.object(self.manager, '_opening_snapshot', return_value={'phase': 'buffering'}):
                for lane in ('B', 'C'):
                    for verified in (False, True):
                        with self.subTest(width=width, lane=lane, verified=verified):
                            (p.ready.add if verified else p.ready.discard)(398)
                            select.reset_mock()
                            p.seek_hint.reset_mock()
                            self.manager.request('select', dict(sid=s.sid, pos=2186.5, lane=lane))
                            snap = width >= 1024**2 and not verified
                            select.assert_called_once_with(2188.019 if snap else 2186.5, -1, lane)
                            p.seek_hint.assert_called_once_with(following if snap else prev)

    def test_scrub_across_large_piece_requires_byte_savings_or_long_preroll(self):
        s = self.lt_session()
        p = s.pieces
        prev, following = 40 * p.width, 41 * p.width + 1
        media.save_mkv_cues(s._cue_cache_key(), [(0, 0), (400, prev), (405, following)])
        with patch.object(s.media, 'select') as select, patch.object(tv_library, 'save'), \
                patch.object(self.manager, '_opening_snapshot', return_value={'phase': 'buffering'}):
            for pos, expected in ((402.9, 402.9), (403, 405)):
                select.reset_mock()
                self.manager.request('select', dict(sid=s.sid, pos=pos, lane='B'))
                select.assert_called_once_with(expected, -1, 'B')

    def test_v56_cue_runway_ignores_linear_and_last_read_islands_and_logs_seek_stats(self):
        s = self.lt_session()
        p, m = s.pieces, s.media
        edge = 44 * p.width
        media.save_mkv_cues(s._cue_cache_key(), [(0, 0), (400, edge-5000), (402, edge-1000), (404, edge+100)])
        p.ready.update({40, 41, 43, 80, 81})
        p.last_read_byte = 80 * p.width
        m.buffered = Mock(return_value=2)

        def select(pos, audio, lane):
            m.play = dict(mode=lane, audio_sel=audio, start=pos, t0=pos, variant=m.variant)

        with self.assertLogs(streamer.log, level='INFO') as logs, patch.object(m, 'select', side_effect=select), \
                patch.object(tv_library, 'save'):
            data = self.manager.request('select', dict(sid=s.sid, pos=400, lane='C', recover=True))
            self.assertEqual(data['phase'], 'buffering')
            self.assertEqual(data['lead_s'], 2)
            p.last_read_byte = 80 * p.width
            p.ready.remove(43)
            self.assertEqual(s._seek_lead_seconds(p, m.play, m.duration), 0)
            self.assertEqual(s.snapshot()['phase'], 'buffering')
            p.ready.update({43, 44})
            self.assertEqual(s._seek_lead_seconds(p, m.play, m.duration), 4)
            self.assertEqual(s.snapshot()['phase'], 'ready')
        events = [line for line in logs.output if 'Seek start' in line or 'Seek ready' in line]
        self.assertEqual(len(events), 2)
        for line in events:
            self.assertIn('peers=30 payload_rate=1234567 disk_queue=7', line)

    def test_v56_inflight_beat_and_out_of_order_select_cannot_publish_stale_ready(self):
        s = self.lt_session()
        m = s.media
        s.phase = 'buffering'
        entered, release = threading.Event(), threading.Event()

        def measure():
            if not entered.is_set():
                entered.set()
                self.assertTrue(release.wait(5))
                return 8
            return 0

        def select(pos, audio, lane):
            m.play = dict(mode=lane, audio_sel=audio, start=pos, t0=pos, variant=m.variant)

        def hint(_):
            self.assertEqual(s.select_gen, 1)
            self.assertEqual(s.phase, 'buffering')

        m.buffered = Mock(side_effect=measure)
        s.pieces.seek_hint.side_effect = hint
        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(tv_library, 'save'), \
                patch.object(s, 'protect'), \
                patch.object(m, 'select', side_effect=select) as selected, \
                patch.object(self.manager, '_opening_snapshot', side_effect=lambda sess, *_: sess.snapshot()):
            old = pool.submit(self.manager.request, 'beat', dict(sid=s.sid, variant=1, pos=5))
            try:
                self.assertTrue(entered.wait(2))
                result = self.manager.request('select', dict(sid=s.sid, gen=3, pos=510, lane='C'))
                self.assertEqual(result['phase'], 'buffering')
                self.manager.request('select', dict(sid=s.sid, gen=2, pos=130, lane='B'))
                self.manager.request('select', dict(sid=s.sid, gen=3, pos=510, lane='C'))
                selected.assert_called_once_with(510, -1, 'C')
                self.manager.request('beat', dict(sid=s.sid, variant=1, pos=2, paused=True))
            finally:
                release.set()
            self.assertEqual(old.result(2)['phase'], 'buffering')
        self.assertFalse(s.paused)
        self.assertEqual(s.pos, 510)
        self.assertFalse(s.pieces.playing.is_set())
        self.assertEqual(s.phase, 'buffering')

    def test_v56_fmp4_event_refresh_atomic_fragments_and_handler_mime(self):
        s = self.lt_session()
        m = s.media
        m.fmp4 = True
        m.play.update(container='fmp4')
        m.folder = s.directory / 'v1'
        m.folder.mkdir()
        m.video_proc = Mock(**{'poll.return_value': None})
        self.addCleanup(setattr, m, 'video_proc', None)
        head = ('#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-PLAYLIST-TYPE:EVENT\n#EXT-X-INDEPENDENT-SEGMENTS\n'
                '#EXT-X-MAP:URI="init.mp4"\n#EXTINF:4.500000,\ns00000.m4s\n')
        (m.folder / 'init.mp4').write_bytes(b'init')
        (m.folder / 's00000.m4s').write_bytes(b'closed')
        (m.folder / 's00001.m4s.tmp').write_bytes(b'partial')
        index = m.folder / 'index.m3u8'
        index.write_text(head)
        self.assertEqual(m.buffered(), 4.5)
        self.assertEqual(m.local_window(), [0, 4.5])
        self.assertNotIn('s00001', m.manifest())
        (m.folder / 's00001.m4s.tmp').rename(m.folder / 's00001.m4s')
        index.write_text(head + '#EXTINF:7.750000,\ns00001.m4s\n#EXT-X-ENDLIST\n')
        os.utime(index, (time.time()+1,) * 2)
        self.assertIn('#EXTINF:7.750000,', m.manifest())
        self.assertEqual(m.local_window(), [0, 12.25])
        self.assertEqual(m.times, [0, 4.5])
        h = object.__new__(streamer.Handler)
        h.server, h.headers, h.command = Mock(manager=self.manager), {'Host':'localhost'}, 'GET'
        h.connection, h.headers_for, h.wfile = Mock(), Mock(), Mock()
        h.connection.sendfile.side_effect = lambda f, start, length: length
        with self.assertLogs(streamer.log, level='INFO') as logs:
            for name in ('index.m3u8', 'init.mp4', 's00000.m4s', 's00001.m4s'):
                h.path = f'{streamer.PREFIX}m/{s.sid}/v1/{name}'
                h.dispatch()
                self.assertEqual(h.headers_for.call_args.args[1],
                                 'application/vnd.apple.mpegurl' if name == 'index.m3u8' else 'video/mp4')
                self.assertIn(f'name={name} arrival_ms=', logs.output[-1])
        h.path = f'{streamer.PREFIX}m/{s.sid}/v1/s00000.ts'
        with self.assertRaises(streamer.Problem):
            h.dispatch()
        h.path = f'/raw/{s.sid}?k={s.secret}&v=0'
        with self.assertRaises(InterruptedError):
            h.dispatch()

    def test_v56_new_destination_during_seek_hint_skips_obsolete_muxer(self):
        s = self.lt_session()
        entered, release = threading.Event(), threading.Event()

        def hint(_):
            if not entered.is_set():
                entered.set()
                self.assertTrue(release.wait(5))

        s.pieces.seek_hint.side_effect = hint
        with patch.object(s.media, 'select') as select, patch.object(tv_library, 'save'), \
                patch.object(self.manager, '_opening_snapshot', return_value={'phase': 'buffering'}), \
                ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.manager.request, 'select', dict(sid=s.sid, gen=1, pos=150, lane='B'))
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.manager.request('beat', dict(sid=s.sid, variant=1, pos=3))['phase'], 'buffering')
                second = pool.submit(self.manager.request, 'select', dict(sid=s.sid, gen=2, pos=420, lane='C'))
                until = time.monotonic() + 2
                while s.client_gen < 2 and time.monotonic() < until:
                    time.sleep(.005)
                self.assertEqual(s.client_gen, 2)
            finally:
                release.set()
            first.result(2)
            second.result(2)
            select.assert_called_once_with(420, -1, 'C')
            self.assertEqual((s.pos, s.applied_gen), (420, 2))

    def test_cue_byte_offset_and_select_uses_exact_mkv_cue_when_tail_verified(self):
        def ebml_uint(v):
            n = max(1, (v.bit_length() + 7) // 8)
            return v.to_bytes(n, 'big')

        def ebml_vint_size(n):
            if n < 127:
                return bytes([0x80 | n])
            if n < 16383:
                return bytes([0x40 | (n >> 8), n & 0xFF])
            return bytes([0x20 | (n >> 16), (n >> 8) & 0xFF, n & 0xFF])

        def el(tag_hex, body):
            return bytes.fromhex(tag_hex) + ebml_vint_size(len(body)) + body

        # Build a valid EBML MKV with SeekHead -> Cues near EOF (4 * 64 KiB = 256 KiB).
        piece_len = 65536
        total_size = 4 * piece_len
        # Scale = 1_000_000 ns (1 ms). Cues at 0s (rel 5000), 420s (rel 120000), 425.5s (rel 150000), 430s (rel 180000).
        cue_entries = b''
        for ms, rel_off in ((0, 5000), (420_000, 120_000), (425_500, 150_000), (430_000, 180_000)):
            pos_el = el('b7', el('f7', b'\x01') + el('f1', ebml_uint(rel_off)))
            cue_entries += el('bb', el('b3', ebml_uint(ms)) + pos_el)
        cues_el = el('1c53bb6b', cue_entries)
        info_el = el('1549a966', el('2ad7b1', ebml_uint(1_000_000)))
        seg_hdr = bytes.fromhex('18538067') + bytes([0x10 | ((total_size - 8) >> 24),
                                                     ((total_size - 8) >> 16) & 0xFF,
                                                     ((total_size - 8) >> 8) & 0xFF,
                                                     (total_size - 8) & 0xFF])
        base = len(seg_hdr)
        cues_abs = total_size - len(cues_el)
        cues_rel = cues_abs - base
        seek_entry = el('4dbb', el('53ab', bytes.fromhex('1c53bb6b')) + el('53ac', ebml_uint(cues_rel)))
        seek_head = el('114d9b74', seek_entry)
        head_bytes = seg_hdr + seek_head + info_el
        cluster_pad = b'\x1f\x43\xb6\x75\x81\x00' + b'\x00' * (cues_abs - len(head_bytes) - 6)
        mkv_bytes = head_bytes + cluster_pad + cues_el
        self.assertEqual(len(mkv_bytes), total_size)

        mkv_path = self.root / 'krypton.mkv'
        mkv_path.write_bytes(mkv_bytes)

        # Direct cue_byte_offset lookup lands on exact cluster for 425.5s when seeking to 426.62s!
        exact = media.cue_byte_offset(mkv_path, total_size, 426.62)
        self.assertEqual(exact, base + 150_000)
        # Unverified span returns None immediately (never blocks).
        self.assertIsNone(media.cue_byte_offset(mkv_path, total_size, 426.62, can_read=lambda a, n: False))
        self.assertIsNone(media.cue_byte_offset(self.root / 'movie.mp4', total_size, 426.62))

        # Small pieces keep the exact requested time and the preceding cue.
        src = streamer.Video(infohash=HASH, file={'index': 0, 'name': 'krypton.mkv', 'size': total_size}, lt_owned=True)
        s = self.manager.active = streamer.Session(self.root, ('movie', 101, 0, 0), src, {'title': 'Krypton'})
        s.media.duration = 1000.0
        s.media.progressive = True
        s.media.play = dict(mode='B', audio_sel=-1, start=0, t0=0)
        s.probed.set()
        s.phase = 'ready'
        pf = Mock(
            h=HASH, complete=False, error='', size=total_size, width=piece_len, first=0, last=3,
            offset=0, prefix=piece_len, random_seek=True, file_path=mkv_path,
            ready={0, 3}, changed=threading.Condition(), dl={'speed': 5_000_000},
            observed_rate=0, advanced=time.monotonic(), last_read_byte=0, source=src,
        )
        pf.span.side_effect = lambda i: (i * piece_len, (i + 1) * piece_len)
        pf.read_verified = None
        pf.piece.side_effect = lambda b: max(0, min(total_size - 1, int(b))) // piece_len
        pf.verified_lead_bytes.return_value = 0
        s.pieces = pf
        self.assertIsNone(media.cached_mkv_cues(s._cue_cache_key()))
        with patch.object(s.media, 'select') as select, patch.object(s.media, 'buffered', return_value=0), \
             patch.object(tv_library, 'save'):
            self.manager.request('select', dict(sid=s.sid, pos=426.62, lane='B'))
        select.assert_called_once_with(426.62, -1, 'B')
        pf.seek_hint.assert_called_once_with(base + 150_000)
        pf.need_tail.assert_not_called()

        # Recovery keeps the requested timestamp and hints the preceding cluster.
        pf.seek_hint.reset_mock()
        with patch.object(s.media, 'select') as select, patch.object(s.media, 'buffered', return_value=0), \
             patch.object(tv_library, 'save'):
            self.manager.request('select', dict(sid=s.sid, pos=426.62, lane='B', recover=True))
        select.assert_called_once_with(426.62, -1, 'B')
        pf.seek_hint.assert_called_once_with(base + 150_000)
        pf.need_tail.assert_not_called()

        # Even if tail is later unverified, cached cues still supply the exact offset immediately
        # while urgently fetching the missing tail for FFmpeg!
        pf.seek_hint.reset_mock()
        pf.need_tail.reset_mock()
        pf.ready = {0}
        with patch.object(s.media, 'select'), patch.object(s.media, 'buffered', return_value=0), \
             patch.object(tv_library, 'save'):
            self.manager.request('select', dict(sid=s.sid, pos=500.0, lane='B'))
        pf.seek_hint.assert_called_once_with(base + 180_000)
        pf.need_tail.assert_called_once_with(urgent=True)

        # With cold cue cache and unverified MKV tail: calls need_tail(urgent=True) and MUST NOT
        # send a wasteful linear-guess seek_hint!
        cold_hash = 'b' * 40
        src2 = streamer.Video(infohash=cold_hash, file={'index': 0, 'name': 'cold.mkv', 'size': total_size}, lt_owned=True)
        s.source = src2
        pf.h = cold_hash
        pf.source = src2
        pf.ready = {0}
        pf.seek_hint.reset_mock()
        pf.need_tail.reset_mock()
        with patch.object(s.media, 'select'), patch.object(s.media, 'buffered', return_value=0), \
             patch.object(tv_library, 'save'):
            self.manager.request('select', dict(sid=s.sid, pos=500.0, lane='B'))
        pf.need_tail.assert_called_once_with(urgent=True)
        pf.seek_hint.assert_not_called()

        # Non-MKV (.mp4) or tail-ready MKV without cues falls back to linear estimate!
        mp4_path = self.root / 'movie.mp4'
        mp4_path.write_bytes(b'\x00' * total_size)
        src3 = streamer.Video(infohash='c' * 40, file={'index': 0, 'name': 'movie.mp4', 'size': total_size}, lt_owned=True)
        s.source = src3
        pf.h = 'c' * 40
        pf.source = src3
        pf.file_path = mp4_path
        pf.ready = {0}
        pf.seek_hint.reset_mock()
        pf.need_tail.reset_mock()
        with patch.object(s.media, 'select'), patch.object(s.media, 'buffered', return_value=0), \
             patch.object(tv_library, 'save'):
            self.manager.request('select', dict(sid=s.sid, pos=500.0, lane='B'))
        pf.need_tail.assert_called_once_with(urgent=True)
        pf.seek_hint.assert_called_once_with(int(total_size * 0.5))

    def test_mkv_cues_secondary_seekhead_non_track1_shared_cache_and_sqlite_caching(self):
        def ebml_uint(v):
            n = max(1, (v.bit_length() + 7) // 8)
            return v.to_bytes(n, 'big')

        def ebml_vint_size(n):
            if n < 127:
                return bytes([0x80 | n])
            if n < 16383:
                return bytes([0x40 | (n >> 8), n & 0xFF])
            return bytes([0x20 | (n >> 16), (n >> 8) & 0xFF, n & 0xFF])

        def el(tag_hex, body):
            return bytes.fromhex(tag_hex) + ebml_vint_size(len(body)) + body

        # Build an mkvmerge-style MKV:
        # - Primary SeekHead points ONLY to a secondary SeekHead (0x114D9B74) near EOF.
        # - Secondary SeekHead points to Cues (0x1C53BB6B) AND loops back to primary SeekHead (must not loop).
        # - Cues use CueTrack = 2 (audio is track 1, video is track 2 -> no track 1 cues at all!).
        piece_len = 65536
        total_size = 4 * piece_len
        cue_entries = b''
        for ms, rel_off in ((0, 4096), (300_000, 90_000), (610_500, 175_000)):
            pos_el = el('b7', el('f7', b'\x02') + el('f1', ebml_uint(rel_off)))
            cue_entries += el('bb', el('b3', ebml_uint(ms)) + pos_el)
        cues_el = el('1c53bb6b', cue_entries)
        info_el = el('1549a966', el('2ad7b1', ebml_uint(1_000_000)))
        seg_hdr = bytes.fromhex('18538067') + bytes([0x10 | ((total_size - 8) >> 24),
                                                     ((total_size - 8) >> 16) & 0xFF,
                                                     ((total_size - 8) >> 8) & 0xFF,
                                                     (total_size - 8) & 0xFF])
        base = len(seg_hdr)
        # Place Cues just before secondary SeekHead at the end of piece 3.
        cues_abs_est = total_size - 512
        # Build secondary SeekHead pointing to primary (rel=0, loop guard test) + Cues.
        cues_rel = (total_size - 128 - len(cues_el)) - base
        sec_seek_entries = (
            el('4dbb', el('53ab', bytes.fromhex('114d9b74')) + el('53ac', ebml_uint(0)))
            + el('4dbb', el('53ab', bytes.fromhex('1c53bb6b')) + el('53ac', ebml_uint(cues_rel)))
        )
        sec_seek_head = el('114d9b74', sec_seek_entries)
        sec_abs = total_size - len(sec_seek_head)
        cues_abs = sec_abs - len(cues_el)
        # Rebuild secondary SeekHead with exact cues_rel!
        cues_rel = cues_abs - base
        sec_seek_entries = (
            el('4dbb', el('53ab', bytes.fromhex('114d9b74')) + el('53ac', ebml_uint(0)))
            + el('4dbb', el('53ab', bytes.fromhex('1c53bb6b')) + el('53ac', ebml_uint(cues_rel)))
        )
        sec_seek_head = el('114d9b74', sec_seek_entries)
        sec_abs = total_size - len(sec_seek_head)
        cues_abs = sec_abs - len(cues_el)
        self.assertEqual(cues_abs - base, cues_rel)
        self.assertGreater(cues_abs_est, 0)

        prim_entry = el('4dbb', el('53ab', bytes.fromhex('114d9b74')) + el('53ac', ebml_uint(sec_abs - base)))
        prim_seek_head = el('114d9b74', prim_entry)
        head_bytes = seg_hdr + prim_seek_head + info_el
        cluster_pad = b'\x1f\x43\xb6\x75\x81\x00' + b'\x00' * (cues_abs - len(head_bytes) - 6)
        mkv_bytes = head_bytes + cluster_pad + cues_el + sec_seek_head
        self.assertEqual(len(mkv_bytes), total_size)

        # 1. Direct mkv_cues() follows secondary SeekHead and extracts non-track-1 (track 2) cues.
        cues = media.mkv_cues(lambda a, n: mkv_bytes[a:a + n], total_size)
        self.assertEqual(cues, [(0.0, base + 4096), (300.0, base + 90_000), (610.5, base + 175_000)])

        # 2. LtPieceFile.read_verified() serves shared first & last pieces purely from shared_cache
        #    with NO file on disk, and cue_byte_offset() caches cues in SQLite so a second call
        #    works with path=None and zero disk/read_fn I/O!
        meta = {
            'file_path': '', 'file_size': total_size, 'file_offset': 0,
            'piece_length': piece_len, 'first_piece': 0, 'last_piece': 3,
            'shared_pieces': [0, 3], 'verified': [0, 3], 'prefix': piece_len, 'complete': False,
        }
        def shared(command, **kw):
            offset, count = kw['read_offset'], kw['read_size']
            return dict(ok=True, ready=True, data_offset=offset, shared_bytes=mkv_bytes[offset:offset+count])
        pf = lt_stub.piece_file('d' * 40, file_index=2, meta=meta, reader_id='r-shared', rpc_client=Mock(call=shared))
        self.addCleanup(pf.close)
        # Unverified middle piece raises ValueError immediately (non-blocking).
        with self.assertRaises(ValueError):
            pf.read_verified(piece_len, 16)

        ck = media.cue_cache_key(pf)
        self.assertEqual(ck, f'probe:t:{"d" * 40}:2:{total_size}')
        off = media.cue_byte_offset(None, total_size, 615.0, read_fn=pf.read_verified, cache_key=ck)
        self.assertEqual(off, base + 175_000)

        # Second call hits SQLite cache with path=None and read_fn=None (zero I/O!).
        cached_off = media.cue_byte_offset(None, 0, 305.0, cache_key=ck)
        self.assertEqual(cached_off, base + 90_000)

    def test_lt_piece_file_cursor_epoch_supersedes_stale_reader_and_urgent_need_tail(self):
        fpath = self.media_dir / 'epoch.mkv'
        piece_len = 256 * 1024
        size = 32 * piece_len
        fpath.write_bytes(b'\x11' * size)
        meta = {
            'file_path': str(fpath), 'file_size': size, 'file_offset': 0,
            'piece_length': piece_len, 'first_piece': 0, 'last_piece': 31,
            'shared_pieces': [], 'verified': [0], 'prefix': piece_len, 'complete': False,
        }
        pf = lt_stub.piece_file('e' * 40, meta=meta, reader_id='r-epoch')
        self.addCleanup(pf.close)
        pf.fd = os.open(fpath, os.O_RDONLY)
        pf.disk_verified.add(0)
        rpc_calls = []

        def fake_rpc(cmd, timeout=5.0, **kw):
            rpc_calls.append((cmd, kw))
            if cmd == 'wait_piece':
                return dict(ok=True, ready=True, piece=kw['piece_index'], prefix=piece_len, complete=False, disk_verified=True)
            return {'ok': True}

        with patch.object(pf.rpc_client, 'call', side_effect=fake_rpc):
            # 1. need_tail passes urgent=True by default (bumping _cursor_epoch) and urgent=False for background warming.
            pf.need_tail()
            self.assertEqual(pf._cursor_epoch, 1)
            pf.need_tail(urgent=False)
            self.assertEqual(pf._cursor_epoch, 1)
            nt_calls = [kw for cmd, kw in rpc_calls if cmd == 'need_tail']
            self.assertEqual([c['urgent'] for c in nt_calls], [True, False])
            rpc_calls.clear()

            # 2. Old chunks() generator captures current epoch (1) and reads piece 0.
            old_gen = pf.chunks(0, 2 * piece_len)
            fd0, a0, b0 = next(old_gen)
            self.assertEqual((a0, b0), (0, piece_len))
            self.assertEqual(pf.last_read_byte, 0)

            # 3. A new seek_hint supersedes the old generator by bumping _cursor_epoch.
            pf.seek_hint(10 * piece_len)
            self.assertEqual(pf._cursor_epoch, 2)
            pf.last_read_byte = 10 * piece_len
            rpc_calls.clear()

            # 4. Cancel the stale read before even requesting a secondary deadline.
            with self.assertRaises(InterruptedError):
                next(old_gen)
            old_gen.close()
            self.assertFalse(rpc_calls)
            self.assertEqual(pf.last_read_byte, 10 * piece_len)

            # An identical FFmpeg jump shares the hint, a new selection must re-issue it.
            self.assertEqual(pf.seek_hint(10 * piece_len), 2)
            self.assertFalse(rpc_calls)
            pf.begin_selection()
            pf.seek_hint(10 * piece_len)
            pf.seek_hint(10 * piece_len)
            self.assertEqual([cmd for cmd, _ in rpc_calls], ['seek_hint'])

            # 5. A new chunks() generator at piece 11 calls seek_hint and keeps track_cursor=True!
            rpc_calls.clear()
            new_gen = pf.chunks(11 * piece_len, 12 * piece_len)
            next(new_gen)
            new_gen.close()
            wait_new = [kw for cmd, kw in rpc_calls if cmd == 'wait_piece' and kw.get('piece_index') == 11]
            self.assertEqual(len(wait_new), 1)
            self.assertTrue(wait_new[0]['track_cursor'])

    def test_resume_prepare_uses_cached_cues_and_snapshot_warms_tail_non_urgently(self):
        h = 'f' * 40
        total_size = 4 * 65536
        ck = f'probe:t:{h}:0:{total_size}'
        media.save_mkv_cues(ck, [(0.0, 5000), (425.0, 150_000), (800.0, 220_000)])

        src = streamer.Video(infohash=h, file={'index': 0, 'name': 'resume.mkv', 'size': total_size}, lt_owned=True)
        events = []
        pf = Mock(
            h=h, file_index=0, complete=False, error='', size=total_size, width=65536, first=0, last=3,
            offset=0, prefix=65536, random_seek=True, file_path=self.root / 'resume.mkv',
            ready={0}, changed=threading.Condition(), dl={'speed': 5_000_000},
            observed_rate=0, advanced=time.monotonic(), last_read_byte=0, source=src,
            _last_hint_piece=-1,
        )
        pf.read_verified = None
        pf.seek_hint.side_effect = lambda off: events.append(('seek_hint', off))
        pf.need_tail.side_effect = lambda urgent=True: events.append(('need_tail', urgent))
        pf.verified_lead_bytes.return_value = 65536

        def fake_probe(m_self, url, suffix, pieces, pos, lane):
            events.append(('probe', pos))
            m_self.progressive = True
            m_self.duration = 1000.0
            m_self.play = dict(mode='B', audio_sel=-1, start=pos, t0=pos)

        s = streamer.Session(self.root, ('movie', 303, 0, 0), src, {'title': 'Resume', 'start': 426.0})
        self.addCleanup(s.close)
        with patch.object(tv_library, 'open_video', return_value=pf), \
             patch.object(media.Media, 'probe', fake_probe):
            s.prepare(None, 8093)
            self.assertTrue(s.probed.wait(2))
        # Exact cached cue hint runs BEFORE media.probe(), and need_tail(urgent=True) runs since tail not ready!
        self.assertEqual(events[:3], [('seek_hint', 150_000), ('need_tail', True), ('probe', 426.0)])

        # On snapshot() ready with thin runway (5s < 20s), do NOT preempt Piece 1 with background tail warm;
        # once runway reaches >= 20s (25s), tail warms gently with urgent=False!
        s2 = streamer.Session(self.root, ('movie', 304, 0, 0), src, {'title': 'Warm', 'start': 0})
        self.addCleanup(s2.close)
        s2.probed.set()
        s2.phase = 'ready'
        s2.media.duration = 1000.0
        s2.media.progressive = True
        s2.media.play = dict(mode='B', audio_sel=-1, start=0, t0=0)
        pf2 = Mock(
            h=h, file_index=0, complete=False, error='', size=1_000_000, width=65536, first=0, last=15,
            offset=0, prefix=5_000, random_seek=True, file_path=self.root / 'warm.mkv',
            ready={0}, changed=threading.Condition(), dl={'speed': 5_000_000},
            observed_rate=0, advanced=time.monotonic(), last_read_byte=0, source=src,
        )
        s2.pieces = pf2
        s2.snapshot()
        pf2.need_tail.assert_not_called()
        self.assertFalse(s2._tail_warmed)
        pf2.prefix = 25_000
        s2.snapshot()
        # 25_000 / 1_000_000 * 1000s = 25.0s >= 20s -> warms gently with urgent=False!
        pf2.need_tail.assert_called_once_with(urgent=False)
        self.assertTrue(s2._tail_warmed)

    def test_random_seek_requires_two_cuts_or_verified_lead_even_on_fast_links(self):
        src = streamer.Video(infohash=HASH, file={'index': 0, 'name': 'film.mkv', 'size': 100_000})
        s = self.manager.active = streamer.Session(self.root, ('movie', 404, 0, 0), src, {})
        s.probed.set()
        s.media.duration = 100
        s.media.progressive = True
        s.pieces = Mock(complete=False, error='', size=100_000, prefix=1000, width=4096,
                        random_seek=True, dl={'speed': 50_000}, observed_rate=0, last_read_byte=0)
        s._seek_cues = [(0, 0), (50, 35_000), (52, 37_000), (54, 38_999), (94, 98_000)]
        for pos, primed, verified, phase in (
            (50, 2, 0, 'buffering'),
            (50, 2, 3999, 'buffering'),
            (50, 2, 4000, 'ready'),
            (50, 4, 0, 'ready'),
            (94, 2, 0, 'buffering'),
            (94, 2, 2000, 'ready'),
        ):
            with self.subTest(pos=pos, primed=primed, verified=verified):
                s.phase = 'buffering'
                s.media.play = dict(mode='B', audio_sel=-1, start=pos, t0=pos)
                s.media.buffered = Mock(return_value=primed)
                s.pieces.verified_lead_bytes.return_value = verified
                self.assertEqual(s.snapshot()['phase'], phase)
        s._seek_cues = None
        s.phase = 'buffering'
        s.pieces.verified_lead_bytes.return_value = 50_000
        self.assertEqual(s.snapshot()['phase'], 'buffering')

    def test_fast_link_startup_buffer_krypton_and_seek_stall_ignores_unrelated_progress(self):
        # Fast link (ratio = 11.75 / 1.4 = 8.39 >= 5.0): 16 MiB piece floor = 1.5 * 16 MiB / 11.75 MB/s ~= 2.14s < 3.95s!
        krypton_need = streamer.startup_buffer(11_750_000, 1_400_000, 2500, 16 * 1024**2)
        self.assertLess(krypton_need, 3.95)
        self.assertGreaterEqual(krypton_need, 2.0)
        # Existing ratio == 3.0 behavior stays exact.
        self.assertEqual(streamer.startup_buffer(3000, 1000, 60, 12000), 4)
        self.assertEqual(streamer.startup_buffer(3000, 1000, 60, 3000), 3)

        # Seek stall detection ignores unrelated p.advanced bumps!
        src = streamer.Video(infohash=HASH, file={'index': 0, 'name': 'stall.mkv', 'size': 1_000_000}, lt_owned=True)
        s = self.manager.active = streamer.Session(self.root, ('movie', 404, 0, 0), src, {'title': 'Stall'})
        s.probed.set()
        s.phase = 'ready'
        s.media.duration = 1000.0
        s.media.progressive = True
        s.media.play = dict(mode='B', audio_sel=-1, start=0, t0=0)
        pf = Mock(
            h=HASH, complete=False, error='', size=1_000_000, width=65536, first=0, last=15,
            offset=0, prefix=65536, random_seek=True, file_path=self.root / 'stall.mkv',
            ready={0}, changed=threading.Condition(), dl={'speed': 5_000_000},
            observed_rate=0, advanced=100.0, last_read_byte=0, source=src,
        )
        pf.verified_lead_bytes.return_value = 0
        s.pieces = pf
        now = [100.0]

        def fake_select(pos, audio, lane):
            s.media.play = dict(mode='B', audio_sel=-1, start=pos, t0=pos)

        with patch.object(streamer.time, 'monotonic', side_effect=lambda: now[0]), \
             patch.object(self.manager, '_opening_snapshot', side_effect=lambda sess, *a, **kw: sess.snapshot()), \
             patch.object(s.media, 'select', side_effect=fake_select), \
             patch.object(s.media, 'buffered', return_value=0), \
             patch.object(tv_library, 'save'):
            self.manager.request('select', dict(sid=s.sid, pos=600.0, lane='B'))
            # At +10s with unrelated prefix pieces updating p.advanced: still buffering.
            now[0] = 110.0
            pf.advanced = 110.0
            self.assertEqual(s.snapshot()['phase'], 'buffering')
            # At +21s, even though p.advanced was JUST bumped by sequential prefix download,
            # seek has zero progress -> MUST report 'stalled'!
            now[0] = 121.0
            pf.advanced = 121.0
            self.assertEqual(s.snapshot()['phase'], 'stalled')
            # Once target seek bytes arrive (seek_lead jumps to 5s), stall clears cleanly!
            s._seek_cues = [(600, 700_000), (605, 704_999)]
            pf.verified_lead_bytes.return_value = 5_000
            self.assertEqual(s.snapshot()['phase'], 'buffering')

    def test_first_hls_delivery_logged_once_per_variant_without_identifiers(self):
        src = streamer.Video(path=self.root / 'film.mkv')
        s = self.manager.active = streamer.Session(self.root, ('movie', 202, 0, 0), src, {})
        s.probed.set()
        m = s.media
        m.duration, m.progressive, m.variant, m.suffix = 100, False, 1, '.mkv'
        m.play = dict(mode='B', audio_sel=-1, start=0, t0=0)
        m.manifest = Mock(return_value='#EXTM3U\n')
        cut = self.root / 'cut.ts'
        cut.write_bytes(b'x' * 188)
        m.segment = Mock(side_effect=lambda *a, **kw: cut.open('rb'))
        h = object.__new__(streamer.Handler)
        h.server = Mock(manager=self.manager)
        h.headers_for, h.wfile, h.connection = Mock(), Mock(), Mock()
        h.connection.sendfile.return_value = 188
        h.headers = {'Host':'127.0.0.1'}

        def request(name, method='GET'):
            h.command = method
            h.path = f'{streamer.PREFIX}m/{s.sid}/v{m.variant}/{name}'
            h.dispatch()

        with patch.object(streamer.time, 'monotonic', return_value=s.t_created + 1) as clock, \
             self.assertLogs(streamer.log, level='INFO') as logs:
            request('index.m3u8', 'HEAD')
            h.connection.sendfile.return_value = 0
            with self.assertRaises(InterruptedError):
                request('s00000.ts')
            h.connection.sendfile.return_value = 188
            clock.return_value += 1
            for name in ('index.m3u8', 's00000.ts', 's00001.ts', 's00002.ts'):
                request(name)
                request(name)
            with patch.object(m, 'select', side_effect=lambda *a: setattr(m, 'variant', 2)), \
                 patch.object(m, 'prespawn'), patch.object(tv_library, 'save'):
                self.manager.request('select', dict(sid=s.sid, pos=50, lane='B'))
            clock.return_value += 0.25
            request('index.m3u8')
        self.assertEqual([r.getMessage() for r in logs.records if 'HLS first' in r.msg], [
            'HLS first served v=1 name=index.m3u8 arrival_ms=2000 wait_ms=0 send_ms=0 bytes=8',
            'HLS first served v=1 name=s00000.ts arrival_ms=2000 wait_ms=0 send_ms=0 bytes=188',
            'HLS first served v=1 name=s00001.ts arrival_ms=2000 wait_ms=0 send_ms=0 bytes=188',
            'HLS first served v=2 name=index.m3u8 arrival_ms=250 wait_ms=0 send_ms=0 bytes=8',
        ])

    def test_select_bumps_variant_before_teardown_and_status_long_polls_buffering(self):
        import urllib.request

        # 1. Media.select() increments variant and wakes pieces.changed BEFORE _clear_video().
        m = media.Media(self.root, 'var-order', True)
        m.url, m.suffix, m.progressive = 'http://127.0.0.1/raw/v', '.mkv', True
        m.video, m.audio, m.subs, m.duration = dict(codec_name='hevc', profile='Main'), [], [], 600.0
        cond = threading.Condition()
        m._pieces_changed = cond
        seen = []
        orig_clear = m._clear_video

        def spy_clear(*args, **kwargs):
            seen.append(('clear_video', m.variant))
            return orig_clear(*args, **kwargs)

        woken = threading.Event()

        def waiter():
            with cond:
                cond.wait(2.0)
                woken.set()

        th = threading.Thread(target=waiter, daemon=True)
        th.start()
        time.sleep(0.02)
        with patch.object(m, '_clear_video', side_effect=spy_clear), \
             patch.object(m, 'spawn', return_value=Mock(**{'poll.return_value': None})):
            m.select(0, -1, 'B')
        self.assertEqual(seen, [('clear_video', 1)])
        self.assertTrue(woken.wait(1.0))

        # 2. GET /api/tv/stream/status short-polls up to 0.5s while buffering and returns ready
        #    immediately once the seek cut closes, logging 'Seek ready'.
        src = streamer.Video(infohash=HASH, file={'index': 0, 'name': 'film.mkv', 'size': 100_000})
        s = self.manager.active = streamer.Session(self.root, ('movie', 202, 0, 0), src, {'title': 'PollTest'})
        s.probed.set()
        s.t_ready = time.monotonic() - 10.0
        s.t_seek = time.monotonic()
        s.phase = 'buffering'
        s.media.duration = 100.0
        s.media.progressive = True
        s.media.play = dict(mode='B', variant=2, audio_sel=-1, start=20.0, t0=20.0)
        s.pieces = Mock(complete=False, error='', size=100_000, prefix=50_000, width=4096,
                        random_seek=False, dl={'speed': 50_000}, observed_rate=0, advanced=time.monotonic())
        ready_flag = {'primed': 0}
        s.media.buffered = Mock(side_effect=lambda: ready_flag['primed'])

        server = streamer.ThreadingHTTPServer(('127.0.0.1', 0), streamer.Handler)
        server.manager = self.manager
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        threading.Timer(0.08, lambda: ready_flag.__setitem__('primed', 4)).start()
        t0 = time.monotonic()
        with self.assertLogs(streamer.log, level='INFO') as logs:
            with urllib.request.urlopen(
                f'http://127.0.0.1:{server.server_port}/api/tv/stream/status?sid={s.sid}', timeout=3
            ) as resp:
                body = json.loads(resp.read())
        elapsed = time.monotonic() - t0
        self.assertEqual(body['phase'], 'ready')
        self.assertLess(elapsed, 0.45)
        self.assertTrue(any('Seek ready' in line for line in logs.output), logs.output)
