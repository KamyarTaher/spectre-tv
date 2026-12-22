"""Continue Watching, fuzzy search, probe caching and concurrent playback."""
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from server import core
from server import streamer
from server import tv_catalog
from server import tv_db
from server import tv_library
from server import tv_segments
from server import tv_stream_media as media


from server.config import Settings
from server.app import create_app


class DeepElevationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = self.media_dir = Path(temp.name).resolve()
        self.state_dir = self.root / 'state'
        for folder in ('series','movies'):
            (self.root / folder).mkdir()
        self.enterContext(patch.object(streamer.tv_thumbs, 'schedule'))
        create_app(Settings(self.root / 'movies', self.root / 'series', self.state_dir))

    def test_chapters_guard_mid_episode_theme_and_op(self):
        chaps = [
            {'start_time': '100', 'end_time': '190', 'tags': {'title': 'Theme music'}},
            {'start_time': '2400', 'end_time': '2520', 'tags': {'title': 'Theme music'}},
        ]
        segs = tv_segments.chapters(chaps, 2520)
        self.assertEqual((segs['intro']['start'], segs['intro']['end']), (100.0, 190.0))
        self.assertEqual((segs['outro']['start'], segs['outro']['end']), (2400.0, 2520.0))

    def test_continue_watching_deduplicates_series_to_one_card_and_respects_dismiss(self):
        show_dir = self.media_dir / 'series' / 'Example {tmdb-60708}' / 'Season 01'
        show_dir.mkdir(parents=True)
        for ep in (1, 2, 4):
            p = show_dir / f'Gotham.S01E{ep:02d}.mkv'
            p.write_bytes(b'x' * 2048)
        tv_library.scan(lookup=False)
        tv_db.cache_set('tmdb_cache', '/tv/60708/season/1?language=en-US', {
            'episodes': [
                {'episode_number': 1, 'name': 'Pilot', 'air_date': '2014-09-22'},
                {'episode_number': 2, 'name': 'Selina', 'air_date': '2014-09-29'},
                {'episode_number': 3, 'name': 'Balloonman', 'air_date': '2014-10-06'},
                {'episode_number': 4, 'name': 'Arkham', 'air_date': '2014-10-13'},
            ],
        }, 3600)
        # Watch E01 partially, then E02 partially (newer). Only ONE card (E02) should appear.
        tv_library.save(('tv', 60708, 1, 1), 600, 2700)
        time.sleep(0.02)
        tv_library.save(('tv', 60708, 1, 2), 900, 2700)
        idx = tv_library.index()
        gotham_cards = [v for k, v in idx['resumes'] if k == ('tv', 60708)]
        self.assertEqual(len(gotham_cards), 1)
        self.assertEqual(gotham_cards[0]['episode_number'], 2)

        # Episode three is missing. Do not skip the gap.
        time.sleep(0.02)
        tv_library.save(('tv', 60708, 1, 2), 2650, 2700, ended=True)
        idx2 = tv_library.index()
        gotham_next = [v for k, v in idx2['resumes'] if k == ('tv', 60708)]
        self.assertEqual(gotham_next, [])

        # Dismiss from Continue Watching hides card while preserving watched history.
        tv_library.mark_progress({'action': 'dismiss', 'media_type': 'tv', 'tmdb_id': 60708})
        idx3 = tv_library.index()
        self.assertEqual([v for k, v in idx3['resumes'] if k == ('tv', 60708)], [])
        self.assertTrue(tv_library.season_state(60708, 1)[1][2]['played'])

    def test_permissive_fuzzy_search_finds_snacks_of_tokyo_and_actor_known_for(self):
        tokyo = {
            'id': 339988, 'media_type': 'movie', 'title': 'The Snacks of Tokyo',
            'original_title': 'あん', 'poster_path': '/p.jpg', 'backdrop_path': '/b.jpg',
            'popularity': 18.0, 'release_date': '2015-05-30', 'vote_average': 7.5,
        }
        actor_film = {
            'id': 111, 'media_type': 'movie', 'title': 'Actor Movie',
            'poster_path': '/a.jpg', 'backdrop_path': '/ab.jpg', 'popularity': 25.0,
        }

        def fake_tmdb(path, params=None, **kwargs):
            q = (params or {}).get('query', '').lower()
            if 'snacks' in q or 'snack' in q:
                return {'results': [tokyo]}
            if 'kiki' in q:
                return {'results': [{'id': 9, 'media_type': 'person', 'name': 'Kirin Kiki', 'known_for': [actor_film]}]}
            return {'results': []}

        with patch.object(tv_db, 'get_secret', side_effect=lambda k: 'token' if k == 'tmdb_api_key' else ''), \
             patch.object(tv_catalog, 'tmdb_get', side_effect=fake_tmdb), \
             patch.object(tv_catalog, '_get_live_downloads', return_value=({}, [])):
            for query in ('snack of', 'the snack of to', 'thesnack'):
                res = tv_catalog.search_catalog(query=query)
                self.assertTrue(res['results'], f'Expected match for {query!r}')
                self.assertEqual(res['results'][0]['id'], 339988)
            actor_res = tv_catalog.search_catalog(query='kiki')
            self.assertEqual(actor_res['results'][0]['id'], 111)

    def test_buffered_settles_on_last_cut_and_ignores_ffprobe_timeout(self):
        m = media.Media(self.root / 'm', 'sid', True)
        m.folder = self.root / 'm' / 'v1'
        m.folder.mkdir(parents=True)
        (m.folder / 's00000.ts').write_bytes(b'0' * 188)
        m.times = [100, 102]
        m.play = {'t0': 100, 'start': 100}
        m.settled = False
        m.scanned = 0
        m.video_proc = MagicMock()
        m.video_proc.poll.return_value = None
        # Timeout on fallback ffprobe must return 0 (not ready yet), not crash playback.
        with patch.object(media, '_ts_keyframe', return_value=None), \
             patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('ffprobe', 2)):
            self.assertEqual(m.buffered(), 0)
            self.assertFalse(m.settled)
        # When muxer exits 0 with audio-only cuts after final keyframe, settle on last cut cleanly.
        m.video_proc.poll.return_value = 0
        with patch.object(media, '_ts_keyframe', return_value=False):
            self.assertEqual(m.buffered(), media.GRID)
            self.assertTrue(m.settled)

    def test_media_probe_persistent_cache_avoids_second_ffprobe(self):
        f = self.root / 'clip.mkv'
        f.write_bytes(b'0' * 1024)
        valid_info = {
            'format': {'duration': '120'},
            'streams': [
                {'codec_type': 'video', 'codec_name': 'h264', 'width': 1920, 'height': 1080},
                {'codec_type': 'audio', 'codec_name': 'aac', 'channels': 2, 'tags': {'language': 'fre'}},
            ],
        }
        m1 = media.Media(self.root / 'm1', 's1', True)
        m2 = media.Media(self.root / 'm2', 's2', True)
        with patch.object(media.Media, '_probe_once', return_value=(valid_info, media.inspect(valid_info))) as p1, \
             patch.object(media.Media, 'select', return_value={'mode': 'A'}):
            m1.probe(str(f), '.mkv', None, 0)
            m2.probe(str(f), '.mkv', None, 0)
        self.assertEqual(p1.call_count, 1)

    def test_mylist_puts_watchlist_first_and_library_last(self):
        mov = self.media_dir / 'movies' / 'Demo (2024) {tmdb-101}.mkv'
        mov.write_bytes(b'x' * 2048)
        tv_library.scan(lookup=False)
        with tv_db.tv_db() as c:
            c.execute('INSERT INTO watchlist (media_type, tmdb_id, title, added_at) VALUES (?,?,?,?)',
                      ('movie', 202, 'Saved Film', time.time()))
        tv_library.save(('movie', 101, 0, 0), 300, 1200)
        with patch.object(tv_db, 'get_secret', return_value='key'), \
             patch.object(tv_catalog, '_title_metadata', return_value={
                 ('movie', 202): {'id': 202, 'title': 'Saved Film', 'release_date': '2024-01-01'},
                 ('movie', 101): {'id': 101, 'title': 'Demo', 'release_date': '2024-01-01'},
             }), \
             patch.object(tv_library, 'downloads', return_value=[]):
            home = tv_catalog.get_home('mylist')
        ids = [r['id'] for r in home['rows']]
        self.assertEqual(ids[:2], ['my-list', 'continue-watching'])
        self.assertEqual(ids[-1], 'spectre-library')

    def test_two_devices_stream_simultaneously_and_third_evicts_with_taken_410(self):
        cache = self.root / 'stream-cache'
        cache.mkdir()
        f1 = self.media_dir / 'movies' / 'One (2024).mkv'
        f2 = self.media_dir / 'movies' / 'Two (2024).mkv'
        f3 = self.media_dir / 'movies' / 'Three (2024).mkv'
        for f in (f1, f2, f3):
            f.write_bytes(b'x' * 2048)
        mgr = streamer.Manager(cache)
        self.addCleanup(mgr.stop_all)
        h1, h2, h3 = '1' * 40, '2' * 40, '3' * 40
        sources = {
            1: streamer.Video(path=f1, infohash=h1),
            2: streamer.Video(path=f2, infohash=h2),
            3: streamer.Video(path=f3, infohash=h3),
        }
        with patch.object(streamer, 'resolve', side_effect=lambda b, **kw: sources[b['tmdb_id']]), \
             patch.object(media.Media, 'probe'):
            s_tv = mgr.open({'media_type': 'movie', 'tmdb_id': 1, 'title': 'One', 'device': 'tv', 'client': 'c1'})
            s_mac = mgr.open({'media_type': 'movie', 'tmdb_id': 2, 'title': 'Two', 'device': 'mac', 'client': 'c2'})
            self.assertNotEqual(s_tv['sid'], s_mac['sid'])
            health = mgr.request('health', {})
            self.assertTrue(health['active'])
            self.assertEqual(health['count'], 2)
            sa = core.stream_active()
            self.assertEqual(set(sa['hashes']), {h1, h2})
            # Same device replacing its own title never evicts the other device.
            s_tv2 = mgr.open({'media_type': 'movie', 'tmdb_id': 3, 'title': 'Three', 'device': 'tv', 'client': 'c1b'})
            self.assertEqual(mgr.request('health', {})['count'], 2)
            self.assertEqual(mgr.request('status', {'sid': s_mac['sid']})['sid'], s_mac['sid'])
            # Pausing Mac makes Mac the preferred eviction victim when a 3rd device opens.
            mgr.request('beat', {'sid': s_mac['sid'], 'paused': True})
            s_phone = mgr.open({'media_type': 'movie', 'tmdb_id': 1, 'title': 'One', 'device': 'phone', 'client': 'c3'})
            self.assertEqual(mgr.request('health', {})['count'], 2)
            with self.assertRaises(streamer.Problem) as evicted_exc:
                mgr.request('beat', {'sid': s_mac['sid']})
            self.assertEqual(evicted_exc.exception.status, 410)
            self.assertEqual(evicted_exc.exception.extra.get('code'), 'taken')
            self.assertIn('another device', str(evicted_exc.exception))
            # TV and Phone keep streaming cleanly; stopping Phone keeps TV protected in stream_active.
            self.assertEqual(mgr.request('status', {'sid': s_tv2['sid']})['sid'], s_tv2['sid'])
            mgr.request('stop', {'sid': s_phone['sid']})
            self.assertEqual(core.stream_active()['count'], 1)
            self.assertEqual(core.stream_active()['sid'], s_tv2['sid'])
            mgr.request('stop', {'sid': s_tv2['sid']})
            self.assertEqual(core.stream_active(), {})

if __name__ == '__main__':
    unittest.main()
