"""Unit tests for v63: pure primary-genre discovery and infinite row pagination."""
import datetime
import unittest
from unittest.mock import patch


from server import tv_catalog


class TestV63GenrePurityAndPagination(unittest.TestCase):
    def test_comedy_purity_drops_sub_sub_genres_and_heavy_primary_genres(self):
        cards = [
            {'id': 1, 'title': 'Pulp Fiction', 'genre_ids': [53, 80, 35]},
            {'id': 2, 'title': 'Project Hail Mary', 'genre_ids': [878, 12, 35]},
            {'id': 3, 'title': 'Deadpool & Wolverine', 'genre_ids': [28, 35, 878]},
            {'id': 4, 'title': 'The Holiday', 'genre_ids': [10749, 35]},
            {'id': 5, 'title': 'Bad Day', 'genre_ids': [35]},
            {'id': 6, 'title': 'Home Alone', 'genre_ids': [35, 10751]},
        ]
        filtered = tv_catalog._filter_primary_genre(cards, 35, 'movie')
        ids = [c['id'] for c in filtered]
        self.assertEqual(ids, [5, 6, 4])

    def test_expandable_comedy_spec_excludes_non_comedy_heavy_genres(self):
        spec = tv_catalog._expandable_row_spec('genre-m-35')
        self.assertIsNotNone(spec)
        self.assertEqual(spec['primary_gid'], 35)
        excl = set(spec['params']['without_genres'].split(','))
        self.assertTrue({'27', '53', '80', '16', '99'}.issubset(excl))

        tv_spec = tv_catalog._expandable_row_spec('tv-g-35')
        self.assertIsNotNone(tv_spec)
        self.assertEqual(tv_spec['media_type'], 'tv')
        self.assertEqual(tv_spec['primary_gid'], 35)

    def test_filter_movie_rows_honors_waiting_ids_without_coming_to_video_row(self):
        rows = [
            {'id': 'top10-upcoming-movies', 'items': [{'id': 99, 'media_type': 'movie', 'awaiting_video': True}]},
            {'id': 'genre-m-35', 'items': [
                {'id': 99, 'media_type': 'movie'},
                {'id': 100, 'media_type': 'movie'},
            ]},
        ]
        tv_catalog._filter_movie_rows(rows, waiting_ids={99})
        self.assertEqual([c['id'] for c in rows[0]['items']], [99])
        self.assertEqual([c['id'] for c in rows[1]['items']], [100])

    def test_a_recent_film_already_on_video_stays_everywhere(self):
        recent = str(datetime.date.today() - datetime.timedelta(days=40))
        film = {'title': 'Harbor', 'release_date': recent, 'poster_path': '/a.jpg'}
        out, showing = dict(film, id=7), dict(film, id=8, title='Still showing')
        classic = dict(film, id=9, title='New edition of a classic', release_date='1999-01-01')
        ctx = {'profile': {'disliked': set(), 'genres': {}}, 'library': {'by_tmdb': {}}, 'downloads': {},
               'watchlist': {}, 'reactions': {}}
        with patch.object(tv_catalog, '_movie_sources', return_value=([out, showing], [out, classic], [], [showing, out], [])), \
             patch.object(tv_catalog, '_compute_match_score', return_value=None):
            video, top, later, popular = tv_catalog._movie_rows(ctx, return_cached=True)
            rows = [video, {'id': 'genre-m-28', 'items': [dict(c) for c in popular + later['items']]}]
            tv_catalog._filter_movie_rows(rows, waiting_ids={c['id'] for c in later['items']})
        self.assertEqual([c['id'] for c in video['items']], [7])
        self.assertEqual([c['id'] for c in top['items']], [7])
        self.assertEqual([c['id'] for c in later['items']], [8])
        self.assertEqual([c['id'] for c in rows[1]['items']], [7])

    def test_search_genre_aliases_match_genres(self):
        self.assertEqual(tv_catalog._match_search_genre('comedy'), (35, 35))
        self.assertEqual(tv_catalog._match_search_genre('Comedies'), (35, 35))
        self.assertEqual(tv_catalog._match_search_genre('Horror'), (27, 9648))
        self.assertEqual(tv_catalog._match_search_genre('sci-fi'), (878, 10765))
        self.assertIsNone(tv_catalog._match_search_genre('Cloud Harbor'))

    def test_extract_trailers_ranks_selected_language_official_trailers(self):
        videos = {'results': [
            {'site': 'YouTube', 'key': 'clipEn11111', 'iso_639_1': 'en', 'type': 'Clip', 'official': False, 'size': 720},
            {'site': 'YouTube', 'key': 'enTrail1111', 'iso_639_1': 'en', 'type': 'Trailer', 'official': True, 'size': 1080, 'name': 'Trailer'},
            {'site': 'YouTube', 'key': 'itTeas11111', 'iso_639_1': 'it', 'type': 'Teaser', 'official': True, 'size': 2160, 'name': 'Teaser'},
            {'site': 'YouTube', 'key': 'itTrail4K11', 'iso_639_1': 'it', 'type': 'Trailer', 'official': True, 'size': 2160, 'name': 'Final Trailer'},
            {'site': 'Vimeo', 'key': 'ignored1111', 'iso_639_1': 'it', 'type': 'Trailer', 'official': True, 'size': 1080},
        ]}
        ranked = tv_catalog._extract_trailers(videos, original='it')
        self.assertEqual([t['key'] for t in ranked], ['enTrail1111', 'itTrail4K11', 'itTeas11111', 'clipEn11111'])

    def test_a_film_nobody_dubbed_has_a_trailer_in_its_own_language(self):
        videos = {'results': [
            {'site': 'YouTube', 'key': 'itTrail1111', 'iso_639_1': 'it', 'type': 'Trailer', 'official': True},
            {'site': 'YouTube', 'key': 'deTrail1111', 'iso_639_1': 'de', 'type': 'Trailer', 'official': True},
        ]}
        with patch.object(tv_catalog.core, 'settings', create=True):
            keys = lambda original: [t['key'] for t in tv_catalog._extract_trailers(videos, original=original)]
            self.assertEqual(keys('it'), ['itTrail1111'])
            self.assertEqual(keys('ja'), [], 'a dub in a third language helps nobody')


if __name__ == '__main__':
    unittest.main()
