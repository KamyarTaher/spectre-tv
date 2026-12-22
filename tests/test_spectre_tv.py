"""Catalog metadata, preferences and household actions."""
import datetime
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent

from server import tv_db
from server import tv_catalog
from server import tv_library
from server import app as spectre_app
from server.config import Settings

class SpectreTVTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.media_dir = Path(tmp.name).resolve()
        self.client = spectre_app.create_app(Settings(self.media_dir / 'movies', self.media_dir / 'series',
                                                      self.media_dir / 'state')).test_client()

    def test_preview_images_and_theatrical_state(self):
        raw = {'id': 10, 'release_date': datetime.date.today().isoformat(), 'poster_path': '/p.jpg',
               'backdrop_path': '/b.jpg', 'title': 'Test'}
        ctx = {'library': {'by_tmdb': {}}, 'watchlist': {}, 'reactions': {},
               'downloads': {}, 'profile': {'genre_weights': {}}}
        card = tv_catalog._normalize_tmdb_item(raw, 'movie', ctx)
        self.assertTrue(card['in_theaters'])
        self.assertFalse(card['available'])
        self.assertTrue(card['poster'].endswith('/w342/p.jpg'))
        self.assertTrue(card['backdrop'].endswith('/w780/b.jpg'))
        self.assertTrue(card['backdrop_hd'].endswith('/w1280/b.jpg'))

    def test_movie_sources_include_streaming_and_physical_dates_without_provider_bias(self):
        with patch.object(tv_catalog, 'tmdb_get', return_value={'results': []}) as get:
            tv_catalog._movie_sources()
        feeds = [call.args[1] for call in get.call_args_list if call.args[0] == '/discover/movie']
        self.assertTrue(any(f.get('with_release_type') == '4|5' and 'release_date.lte' in f for f in feeds))
        self.assertTrue(any(f.get('with_watch_monetization_types') == 'flatrate' and
                            not f.get('with_watch_providers') for f in feeds))

    def test_scan_cached_search_and_exact_episodes(self):
        root = self.media_dir / 'series' / 'Example' / 'Season 03'
        root.mkdir(parents=True)
        (root/'Example.3x01.mkv').write_bytes(b'video')
        (root/'Example.S03E02.sample.mp4').write_bytes(b'sample')
        (root/'Example.S02E02.mkv').write_bytes(b'other season')
        with patch.object(tv_db, 'get_secret', return_value='key'), \
             patch.object(tv_catalog, 'tmdb_get', return_value={'results': [{'name': 'Example', 'id': 42}]}) as get:
            tv_library.scan()
            tv_library.scan()
            get.assert_called_once()
        tv_library.save(('tv', 42, 3, 1), 472, 1000)
        raw = {'episodes': [{'episode_number': i, 'air_date': date} for i, date in enumerate(
            ['2020-01-01', datetime.date.today().isoformat(), '2999-01-01', ''], 1)]}
        with patch.object(tv_catalog, 'tmdb_get', return_value=raw), \
             patch.object(tv_db, 'get_secret', return_value='key'):
            season = tv_catalog.get_season_episodes(42, 3)
            self.assertEqual(season['total_episodes_count'], 4)
            self.assertEqual(season['aired_episodes_count'], 2)
            self.assertTrue(season['is_season_ongoing'])
            eps = season['episodes']
            self.assertEqual([e['is_aired'] for e in eps], [True, True, False, False])
            self.assertEqual([e['available'] for e in eps], [True, False, False, False])
            self.assertEqual(eps[0]['played_pct'], 47.2)
            self.assertEqual(eps[0]['resume_ticks'], 4720000000)

    def test_secrets_permissions_and_masking(self):
        tv_db.set_secrets({'tmdb_api_key': 'test-fixture-key'})
        mode = stat.S_IMODE(os.stat(tv_db.secrets_path()).st_mode)
        self.assertEqual(mode, 0o600)

        r = self.client.get('/api/tv/config')
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertTrue(body['config']['tmdb'])
        self.assertNotIn('test-fixture-key', r.get_data(as_text=True))

    def test_watchlist_and_reactions_routes(self):
        r1 = self.client.post('/api/tv/watchlist', json={'media_type': 'movie', 'tmdb_id': 693134, 'title': 'Dune 2'})
        self.assertEqual(r1.status_code, 200)
        self.assertTrue(r1.get_json()['in_watchlist'])

        r2 = self.client.post('/api/tv/watchlist', json={'media_type': 'movie', 'tmdb_id': 693134, 'title': 'Dune 2'})
        self.assertEqual(r2.status_code, 200)
        self.assertFalse(r2.get_json()['in_watchlist'])

        r3 = self.client.post('/api/tv/react', json={
            'media_type': 'movie', 'tmdb_id': 693134, 'reaction': 'love', 'genre_ids': [878, 12], 'title': 'Dune 2'
        })
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.get_json()['reaction'], 'love')

        profile = tv_catalog._build_taste_profile(
            {'items': []},
            {('movie', 693134): {'reaction': 'love', 'genres_json': '[878, 12]', 'title': 'Dune 2'}},
            {},
        )
        self.assertGreater(profile['genre_weights'].get(878, 0), 0)
        high = tv_catalog._compute_match_score([878, 12], 8.4, profile)
        low = tv_catalog._compute_match_score([10749], 5.1, profile)
        self.assertGreater(high, low)

    def test_upcoming_series_top10_filters_and_ranks(self):
        tomorrow = (datetime.date.today() + datetime.timedelta(days=5)).isoformat()
        premieres = [
            {'id': 101, 'name': 'Cloud Harbor', 'first_air_date': tomorrow, 'poster_path': '/hp.jpg',
             'popularity': 35.0, 'vote_count': 0, 'original_language': 'en', 'overview': 'New series.'},
            {'id': 102, 'name': 'No overview', 'first_air_date': tomorrow, 'poster_path': '/s.jpg',
             'popularity': 4.0, 'vote_count': 0, 'original_language': 'ja', 'overview': ''},
            {'id': 103, 'name': 'All Elite Wrestling: Dynamite', 'first_air_date': tomorrow, 'poster_path': '/w.jpg',
             'popularity': 200.0, 'vote_count': 90, 'original_language': 'en', 'overview': 'Catch.'},
        ]
        returning = [
            {'id': 201, 'name': 'Only Murders in the Building', 'first_air_date': '2021-08-31', 'poster_path': '/om.jpg',
             'popularity': 220.0, 'vote_count': 2400, 'original_language': 'en', 'overview': 'Season 6.'},
            {'id': 202, 'name': 'Disliked Show', 'first_air_date': '2023-01-01', 'poster_path': '/d.jpg',
             'popularity': 300.0, 'vote_count': 500, 'original_language': 'en', 'overview': 'Nope.'},
        ]

        def fake_tmdb(path, params=None, ttl=0):
            if params and 'first_air_date.lte' in params:
                return {'results': premieres}
            return {'results': returning}

        ctx = {
            'library': {'by_tmdb': {}}, 'downloads': {}, 'active_downloads': [], 'requests': [],
            'watchlist': set(), 'reactions': {},
            'profile': {'genre_weights': {}, 'seeds': [], 'disliked': {('tv', 202)}},
        }
        with patch.object(tv_catalog, 'tmdb_get', side_effect=fake_tmdb):
            cards = tv_catalog._upcoming_series_top10(ctx, days=15)
        ids = [c['id'] for c in cards]
        self.assertEqual(ids, [101, 201])
        self.assertEqual([c['rank'] for c in cards], [1, 2])
        self.assertEqual(cards[0].get('play'), {'state': 'unavailable'})

    def test_upcoming_movies_top10_filters_clean_and_reissues(self):
        recent = (datetime.date.today() - datetime.timedelta(days=60)).isoformat()
        soon = (datetime.date.today() + datetime.timedelta(days=6)).isoformat()
        new_items = [
            {'id': 301, 'title': 'Digger', 'release_date': recent, 'poster_path': '/p1.jpg',
             'popularity': 65.0, 'vote_count': 4000, 'original_language': 'en', 'overview': 'Science fiction.'},
            {'id': 302, 'title': 'Classic 1998', 'release_date': '1998-05-01', 'poster_path': '/p2.jpg',
             'popularity': 90.0, 'vote_count': 5000, 'original_language': 'en', 'overview': 'Blu-ray reissue.'},
            {'id': 305, 'title': 'Already streaming', 'release_date': recent, 'poster_path': '/p5.jpg',
             'popularity': 180.0, 'vote_count': 5000, 'original_language': 'en', 'overview': 'Out now.'},
        ]
        us_items = [
            {'id': 303, 'title': 'Already here', 'release_date': recent, 'poster_path': '/p3.jpg',
             'popularity': 200.0, 'vote_count': 6000, 'original_language': 'en', 'overview': 'Home video.'},
            {'id': 304, 'title': 'Cliff Booth', 'release_date': soon, 'poster_path': '/p4.jpg',
             'popularity': 68.0, 'vote_count': 3000, 'original_language': 'en', 'overview': 'Drama.'},
        ]

        def fake_tmdb(path, params=None, ttl=0):
            if path == '/movie/301/release_dates':
                return {'results': [{'iso_3166_1': 'US', 'release_dates': [{'type': 3, 'release_date': recent}, {'type': 4, 'release_date': soon}]}]}
            if path == '/movie/304/release_dates':
                return {'results': [{'iso_3166_1': 'US', 'release_dates': [{'type': 4, 'release_date': soon}]}]}
            if path == '/movie/305/release_dates':
                # Already dropped digitally 60 days ago, even though a second SVOD window is upcoming!
                return {'results': [{'iso_3166_1': 'US', 'release_dates': [{'type': 4, 'release_date': recent}, {'type': 4, 'release_date': soon}]}]}
            return {'results': new_items + us_items}

        ctx = {
            'library': {'by_tmdb': {('movie',303): {'title':'Local'}}}, 'downloads': {},
            'watchlist': set(), 'reactions': {},
            'profile': {'genre_weights': {}, 'seeds': [], 'disliked': set()},
        }
        with patch.object(tv_catalog, 'tmdb_get', side_effect=fake_tmdb):
            cards = tv_catalog._upcoming_movies_top10(ctx, days=15)
        self.assertEqual([c['id'] for c in cards], [301, 304])
        self.assertEqual([c['rank'] for c in cards], [1, 2])
        self.assertEqual(cards[0].get('play'), {'state': 'unavailable'})
