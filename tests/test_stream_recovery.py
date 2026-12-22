"""Reader restarts, close failures and absent markers."""
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from server import core
from server import streamer
from server import tv_db
from server import tv_segments
import lt_stub

H = 'a' * 40


def answer(data):
    return Mock(**{'json.return_value': data})


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.enterContext(patch.object(core, 'STATE', root/'state'))


class Playback(Case):
    def test_a_reader_registers_again_after_an_engine_restart(self):
        meta = dict(file_index=0, file_size=1024, piece_length=1024, first_piece=0, last_piece=0)
        reader = lt_stub.piece_file(H, meta=meta, reader_id='tv')
        reader._attached = True
        calls, down = [], [3]
        attached = set()

        def rpc(cmd, **kw):
            calls.append(cmd)
            if down[0]:
                down[0] -= 1
                raise OSError('absent')
            if cmd == 'attach':
                attached.add(kw['reader_id'])
            return {'ok': True, 'complete': cmd == 'status' and 'tv' in attached}

        with patch.object(reader.rpc_client, 'call', rpc), patch.object(reader.done, 'wait'):
            reader.run()
        self.assertEqual(calls, ['status', 'attach', 'attach', 'attach', 'status'])
        self.assertEqual((reader.error, reader.complete), ('', True))

    def test_a_reader_closed_while_it_registers_again_does_not_stay_registered(self):
        meta = dict(file_index=0, file_size=1024, piece_length=1024, first_piece=0, last_piece=0)
        reader = lt_stub.piece_file(H, meta=meta, reader_id='tv')
        calls, readers = [], set()

        def rpc(cmd, **kw):
            calls.append(cmd)
            if cmd == 'attach':
                reader.done.set()  # Back is pressed while the answer travels.
                readers.add(kw['reader_id'])
            elif cmd == 'detach':
                readers.discard(kw['reader_id'])
            return {'ok': True}

        reader._lost = True
        with patch.object(reader.rpc_client, 'call', rpc), self.assertRaises(InterruptedError):
            reader._rpc('status')
        self.assertEqual((calls, readers), (['attach', 'detach'], set()))

    def test_an_engine_that_stays_down_ends_playback_before_the_player_gives_up(self):
        meta = dict(file_index=0, file_size=1024, piece_length=1024, first_piece=0, last_piece=0)
        reader = lt_stub.piece_file(H, meta=meta)
        clock = [100.0]

        def slow(*a, **kw):
            clock[0] += 2.0  # A daemon that accepts and never answers costs the whole timeout.
            raise OSError('absent')

        for rpc in (slow, Mock(side_effect=OSError('absent'))):
            reader.error, clock[0] = '', 100.0
            with patch.object(reader.rpc_client, 'call', rpc), patch.object(time, 'monotonic', lambda: clock[0]), \
                    patch.object(reader.done, 'wait', lambda s: clock.__setitem__(0, clock[0] + s)):
                reader.run()
            self.assertTrue(reader.error)
            self.assertTrue(20 <= clock[0] - 100 < 30, clock[0])

    def test_one_failed_close_does_not_leave_the_other_sessions_running(self):
        manager = streamer.Manager(core.STATE / 'cache')
        broken, other = Mock(), Mock()
        broken.close.side_effect = sqlite3.OperationalError('database is locked')
        with self.assertLogs('spectre.streamer', 'ERROR'):
            manager._finish_stops([(broken, None), (other, None)])
        other.close.assert_called_once()

    def test_the_credits_of_an_unmarked_episode_are_guessed_from_its_season(self):
        with tv_db.tv_db() as c:
            for episode, runtime in ((4, 1327.69), (5, 1327.77), (6, 1327.66)):
                c.execute("INSERT INTO tv_progress VALUES ('tv',2190,4,?,1,?,0,0,1)", (episode, round(runtime * 1e7)))
        for episode, outro in ((4, {'start_sec': 1297.68, 'end_sec': 1317.99}), (5, None), (6, {'start_sec': 1297.97})):
            tv_db.cache_set('tmdb_cache', f'introdb:tt0121955:4:{episode}', {'outro': outro}, 3600)
        tv_db.cache_set('tmdb_cache', 'introdb:tt0121955:41:4', {'outro': {'start_sec': 100}}, 3600)
        self.assertAlmostEqual(tv_segments.credits_length('tt0121955', 2190, 4), 29.69, places=2)
        self.assertEqual(tv_segments.credits_length('tt0121955', 2190, 5), 0)
        self.assertEqual(tv_segments.credits_length('tt9999999', 2190, 4), 0)

    def test_a_refusal_is_logged_with_its_reason_and_nothing_private(self):
        self.assertEqual(streamer.reason(streamer.Problem(409, 'Title unavailable')), '409 Title unavailable')
        self.assertEqual(streamer.reason(OSError('https://example.invalid/sensitive')), 'OSError')
