"""What the rows promise and what the search forgives."""
import datetime
import unittest
from unittest.mock import Mock, patch

import requests

import test_tv_catalog_fast as fast
from test_tv_catalog_fast import catalog, film, library, tv_db


def day(offset):
    return str(datetime.date.today() + datetime.timedelta(days=offset))


class Case(unittest.TestCase):
    enter_patch, local = fast.Catalog.enter_patch, fast.Catalog.local

    def setUp(self):
        fast.Catalog.setUp(self)
        self.pages = {}
        self.asked = []

    def tmdb(self, path, params=None, **kwargs):
        params = dict(params or {})
        self.asked.append((path, params))
        answer = self.pages.get((path, params.get('query') or params.get('page')), self.pages.get(path))
        if answer is None:
            raise RuntimeError('TMDB unavailable')
        return answer

    def online(self):
        self.enter_patch(catalog, 'tmdb_get', self.tmdb)


class ReleaseDay(unittest.TestCase):
    def test_the_date_decides_and_not_when_tmdb_counts_the_episode(self):
        """On the day itself TMDB still names the first episode as the next one, and no episode as shown."""
        def begins(day, **raw):
            return {'first_air_date': day, 'status': 'Returning Series', 'number_of_episodes': 8, 'last_episode_to_air': None,
                    'next_episode_to_air': {'season_number': 1, 'episode_number': 1, 'air_date': day},
                    'seasons': [{'season_number': 1, 'episode_count': 8, 'air_date': day}], **raw}
        for status in 'Returning Series', 'Planned':
            show = begins(day(0), status=status)
            self.assertFalse(catalog._release_state(show, 'tv')['is_unreleased'], status)
            self.assertEqual(catalog._season_summary(show['seasons'][0], show)['aired_episodes_count'], 1)
        self.assertTrue(catalog._release_state(begins(day(1)), 'tv')['is_unreleased'])
        weekly = {'last_episode_to_air': {'season_number': 3, 'episode_number': 2, 'air_date': day(-7)},
                  'next_episode_to_air': {'season_number': 3, 'episode_number': 3, 'air_date': day(0)}}
        season = {'season_number': 3, 'episode_count': 6, 'air_date': day(-14)}
        self.assertEqual(catalog._season_summary(season, weekly)['aired_episodes_count'], 3)


class Progress(Case):
    def test_a_title_opened_for_a_moment_is_not_in_progress(self):
        film_key, show = ('movie', 1, 0, 0), ('tv', 2)
        self.local(film_key)
        library.save(film_key, 3, 7200)
        for episode in (1, 3):
            self.local((*show, 1, episode))
        library.save((*show, 1, 1), 1300, 2600)
        library.save((*show, 1, 3), 3, 2600)
        index = library.index()
        self.assertEqual([(key, info['episode_number']) for key, info in index['resumes']], [(show, 1)])
        self.assertEqual(index['by_tmdb']['movie', 1]['resume_ticks'], 0)
        self.assertEqual(library.progress(film_key)['position_ticks'], 3 * library.TICKS, 'the position itself is kept')
        library.save(film_key, 121, 7200)
        self.assertEqual({key for key, _ in library.index()['resumes']}, {show, ('movie', 1)})
        # Five per cent of a short episode is enough.
        library.save(('tv', 5, 1, 1), 70, 1320)
        self.assertEqual(library.playback(library.progress(('tv', 5, 1, 1)))['resume_ticks'], 70 * library.TICKS)

    def test_a_film_rewound_to_its_start_for_a_moment_stays_in_progress(self):
        key = ('movie', 1, 0, 0)
        library.save(key, 2700, 8160)
        library.save(key, 100, 8160)
        self.assertEqual(library.playback(library.progress(key))['resume_ticks'], 2700 * library.TICKS)
        library.save(key, 600, 8160)
        self.assertEqual(library.playback(library.progress(key))['resume_ticks'], 600 * library.TICKS)

    def test_a_glance_does_not_make_a_finished_title_unwatched(self):
        key = ('movie', 1, 0, 0)
        library.save(key, 7000, 7200)
        library.save(key, 1, 7200)
        self.assertTrue(library.progress(key)['played'])
        library.save(key, 600, 7200)
        self.assertFalse(library.progress(key)['played'], 'a real second viewing')

    def test_a_watched_film_stays_watched_after_its_file_is_gone(self):
        library.save(('movie', 7, 0, 0), 7000, 7200)
        tv_db.cache_set('tmdb_cache', '/movie/7?language=en-US', dict(
            id=7, title='Seen', genres=[dict(id=878, name='Science-Fiction')], vote_average=8.0), 3600)
        context = catalog._context()
        card = catalog._normalize_tmdb_item(film(7, 'Seen'), 'movie', context)
        self.assertEqual((card['played'], card['available']), (True, False))
        self.assertGreater(context['profile']['genre_weights'][878], 0)
        self.assertEqual(context['profile']['seeds'][0][1:], ('movie', 7, 'Seen', 'played'))
        self.online()
        self.pages['/movie/7/recommendations'] = {'results': [
            film(n, f'Film {n}') for n in range(20, 28)] + [film(7, 'Seen')]}
        recommended, because = catalog._personalized_rows(context)
        self.assertEqual(because[0]['title'], 'Because you watched Seen')
        self.assertNotIn(7, [c['id'] for row in (recommended, *because) for c in row['items']])

    def test_the_reason_of_a_suggestion_is_true(self):
        self.online()
        for origin, title in (('loved', 'Because you liked Film'), ('listed', 'Film is on your list')):
            self.pages['/movie/9/recommendations'] = {'results': [film(n, f'Film {n}') for n in range(20, 28)]}
            context = catalog._context()
            context['profile']['seeds'] = [(9.0, 'movie', 9, 'Film', origin)]
            self.assertEqual([r['title'] for r in catalog._personalized_rows(context)[1]], [title])
        context['profile']['seeds'] = [(9.0, 'movie', 9, 'Film', 'owned')]
        self.assertEqual(catalog._personalized_rows(context)[1], [], 'a file nobody watched explains nothing')

    def test_the_next_episode_of_a_finished_one_is_dated_in_time(self):
        self.online()
        library.save(('tv', 3, 3, 4), 2600, 2600, ended=True)
        library.save(('tv', 4, 1, 1), 900, 2600)
        self.pages['/tv/3/season/3'] = {'episodes': []}
        self.assertEqual(catalog.warm_next_episodes(), 1)
        self.assertEqual([path for path, _ in self.asked], ['/tv/3/season/3', '/tv/3/season/4'])


class Rows(Case):
    def test_the_score_has_one_value_per_title_and_can_say_no(self):
        profile = {'genre_weights': {878: 6.0, 28: 3.0, 10749: -3.0}}
        score = catalog._compute_match_score
        self.assertGreaterEqual(score([878, 28], 8.4, profile), 85)
        self.assertLess(score([878], 4.0, profile), 60)
        self.assertLess(score([10749], 6.5, profile), 60)
        self.assertEqual(score([], 0, {'genre_weights': {}}), 55)
        context = catalog._context()
        cards = [catalog._normalize_tmdb_item(film(1, 'Film'), 'movie', context) for _ in range(2)]
        self.assertEqual(cards[0]['match_score'], cards[1]['match_score'])

    def test_a_row_leaves_out_what_the_three_rows_above_show(self):
        cards = lambda *ids: [dict(media_type='movie', id=n) for n in ids]
        rows = [dict(id='new-on-video', items=cards(*range(30))),
                dict(id='just-dropped-tv', items=[dict(media_type='tv', id=1)]),
                dict(id='popular-movies', items=cards(*range(10, 40))),
                dict(id='top10-movies', items=cards(*range(10))),
                dict(id='recommended-for-you', items=cards(*range(12)))]
        catalog._spread_rows(rows)
        ids = {row['id']: [c['id'] for c in row['items']] for row in rows}
        self.assertEqual(ids['new-on-video'], list(range(10, 28)), 'the ranking below keeps its titles for itself')
        self.assertEqual(ids['popular-movies'], [*range(28, 40)])
        self.assertEqual(ids['top10-movies'], list(range(10)), 'a ranking stays complete')
        self.assertEqual(ids['recommended-for-you'], [10, 11, *range(8)], 'never fewer than ten titles')

    def test_a_genre_row_holds_its_own_genre_and_loses_no_title_between_pages(self):
        self.online()
        for page in range(1, 9):
            self.pages['/discover/movie', page] = {'total_pages': 8, 'results': [
                film(page * 100 + n, 'T', genre_ids=[53] if n < 5 else [28, 53]) for n in range(20)]}
        context, seen, page = catalog._context(), [], 1
        while page <= 8:
            cards, page, more = catalog._fetch_expandable_cards('movie-g-53', context, start_page=page, target=12, max_hops=4)
            seen += [c['id'] for c in cards]
            self.assertTrue(all(c['genre_ids'][0] == 53 for c in cards))
        self.assertFalse(more)
        self.assertEqual(seen, [p * 100 + n for p in range(1, 9) for n in range(5)])
        self.assertTrue(all('region' not in params for _, params in self.asked))

    def test_two_genre_lists_advance_together(self):
        self.online()
        for page in range(1, 7):
            self.pages['/discover/movie', page] = {'total_pages': 6, 'results': [
                film(page * 100 + n, 'Film', genre_ids=[35]) for n in range(20)]}
            self.pages['/discover/tv', page] = {'total_pages': 6, 'results': [
                dict(film(page * 1000 + n, 'Series', genre_ids=[35]), media_type='tv') for n in range(2)]}
        context, seen, page, more = catalog._context(), [], 1, True
        while more:
            cards, page, more = catalog._search_genre_page(35, 35, 'all', context, page=page)
            seen += [(c['media_type'], c['id']) for c in cards]
        self.assertEqual((len(seen), len(set(seen))), (132, 132))

    def test_documentaries_for_a_living_room(self):
        self.online()
        self.pages['/discover/movie', 1] = {'total_pages': 1, 'results': [
            film(1, 'Blue Planet', genre_ids=[99], overview='Oceans.'),
            film(2, 'X-Rated: The Greatest Adult Movies', genre_ids=[99], overview='A story.'),
            film(3, 'No overview', genre_ids=[99])]}
        cards, *_ = catalog._fetch_expandable_cards('movie-g-99', catalog._context())
        self.assertEqual([c['id'] for c in cards], [1])

    def test_the_weekly_top_ten_is_out_and_readable(self):
        self.online()
        show = lambda n, **extra: dict(film(n, f'Series {n}', overview='Recap', first_air_date='2024-01-01', name=f'Series {n}'),
                                       media_type='tv', release_date='', **extra)
        self.pages['/trending/tv/week', None] = {'results': [
            show(1), dict(show(2), first_air_date=day(9)), dict(show(3), overview=''),
            dict(show(4), title='', name='葬送', original_title='', original_name='葬送'),
            dict(show(5), genre_ids=[10764])]}
        self.pages['/trending/tv/week', 2] = {'results': [show(1), *[show(n) for n in range(10, 30)]]}
        top = catalog._top10_series(catalog._context())
        self.assertEqual([(c['id'], c['rank']) for c in top], [(1, 1), *[(n + 8, n) for n in range(2, 11)]])

    def test_certification_follows_the_configured_region(self):
        detail = dict(content_ratings={'results': [
            {'iso_3166_1': 'US', 'rating':'TV-MA'}, {'iso_3166_1':'GB', 'rating':'15'}]})
        self.assertEqual(catalog._extract_certification(detail, 'tv'), 'TV-MA')
        with patch.object(catalog, 'REGION', 'GB'):
            self.assertEqual(catalog._extract_certification(detail, 'tv'), '15')

    def test_genre_and_character_names(self):
        raw = dict(film(1, 'Series'), media_type='tv', genres=[dict(id=10765, name='Science-Fiction & Fantasy'),
                                                              dict(id=10768, name='War & Politics')])
        self.assertEqual(catalog._normalize_tmdb_item(raw, 'tv', catalog._context())['genres'],
                         ['Sci-Fi & Fantasy', 'War & Politics'])
        self.assertEqual([catalog._character(c) for c in ('Rocky (voice)', 'Self - Host', 'Anna (uncredited)', 'Selfridge', None)],
                         ['Rocky (voice)', '', 'Anna', 'Selfridge', ''])

    def test_the_whole_list_is_on_its_own_tab(self):
        with tv_db.tv_db() as c:
            c.executemany("INSERT INTO watchlist(media_type,tmdb_id,title,added_at) VALUES ('movie',?,?,?)",
                          [(n, f'Film {n}', n) for n in range(1, 31)])
        self.enter_patch(catalog, '_title_metadata', Mock(return_value={}))
        context = catalog._context()
        self.assertEqual(len(catalog._watchlist_row(context)['items']), 24)
        self.assertEqual(len(catalog._watchlist_row(context, all_titles=True)['items']), 30)


class Upstream(Case):
    def test_one_lost_connection_is_not_an_error_page(self):
        good = Mock(status_code=200, **{'json.return_value': {'id': 1}})
        for first in (requests.ConnectionError(), requests.Timeout(), Mock(status_code=502)):
            session = Mock(**{'get.side_effect': [first, good]})
            with patch.object(catalog, '_tmdb_session', return_value=session), patch.object(catalog.time, 'sleep'):
                self.assertEqual(catalog.tmdb_get('/movie/1', bypass_cache=True), {'id': 1})
        refused = Mock(**{'get.return_value': Mock(status_code=401)})
        with patch.object(catalog, '_tmdb_session', return_value=refused), self.assertRaises(PermissionError):
            catalog.tmdb_get('/movie/2', bypass_cache=True)
        self.assertEqual(refused.get.call_count, 1)

    def test_a_title_seen_on_a_row_opens_without_tmdb(self):
        self.online()
        with self.assertRaises(RuntimeError):
            catalog.get_details('movie', 1)
        tv_db.cache_set('tmdb_cache', '/movie/1?language=en-US', film(1, 'Dune', overview='Arrakis'), 3600)
        detail = catalog.get_details('movie', 1)
        self.assertEqual((detail['title'], detail['overview'], detail['cast'], detail['similar']), ('Dune', 'Arrakis', [], []))

class Search(Case):
    def setUp(self):
        super().setUp()
        self.online()
        self.pages['/search/multi'] = {'results': []}
        self.pages['/search/person'] = {'results': []}
        known = [film(1, 'Inception', vote_count=38000), film(2, 'Gladiator', vote_count=19000),
                 film(3, 'The Lord of the Rings: The Return of the King', vote_count=25000), film(4, 'Interstellar', vote_count=37000),
                 dict(film(5, 'Squid Game', vote_count=16000), media_type='tv'), film(6, 'Unknown', vote_count=60)]
        tv_db.cache_set('tmdb_cache', '/trending/all/week?language=en-US', {'results': known}, 3600)
        tv_db.cache_set('tmdb_cache', '/movie/8?x', dict(film(8, 'Dune', vote_count=9000), credits=dict(
            cast=[dict(name='Timothée Chalamet', popularity=60.0)], crew=[])), 3600)
        catalog._VOCAB_CACHE.clear()

    def titles(self, query):
        return [c['title'] for c in catalog.search_catalog(query)['results']]

    def test_a_typing_error_still_finds_a_known_title(self):
        for typed, title in (('incepton', 'Inception'), ('gladiatuer', 'Gladiator'), ('squid gmae', 'Squid Game'),
                             ('lord of the rngs', 'The Lord of the Rings: The Return of the King')):
            self.assertEqual(self.titles(typed)[:1], [title], typed)
        self.assertEqual(self.titles('zzyzx'), [])
        # Somebody published a film spelt like the mistake.
        self.pages['/search/multi', 'interstelar'] = {'results': [film(90, 'Interstelar', vote_count=2, popularity=.5)]}
        self.assertEqual(self.titles('interstelar'), ['Interstellar', 'Interstelar'])

    def test_a_mistyped_actor_opens_their_films(self):
        self.pages['/search/person', 'Timothée Chalamet'] = {'results': [
            dict(id=50, name='Timothée Chalamet', popularity=60.0, known_for_department='Acting')]}
        self.pages['/person/50/combined_credits'] = {'cast': [film(8, 'Dune', character='Paul'), film(9, 'Wonka', character='Willy')]}
        self.assertEqual(set(self.titles('timothé chalamet')), {'Dune', 'Wonka'})

    def test_a_surname_opens_the_filmography_unless_it_is_a_word_of_known_titles(self):
        person = lambda name, department='Directing': dict(id=60, media_type='person', name=name, popularity=9.0,
                                                           known_for_department=department, known_for=[])
        self.pages['/person/60/combined_credits'] = {'crew': [film(1, 'Inception', job='Director', vote_count=38000)]}
        obscure = film(91, 'Nolan the Cave Child', vote_count=3)
        self.pages['/search/multi', 'nolan'] = {'results': [
            obscure, dict(person('Nolan', 'Acting'), id=61, popularity=.04), person('Christopher Nolan')]}
        self.assertEqual(self.titles('nolan')[0], 'Inception')
        self.pages['/search/multi', 'di caprio'] = {'results': [person('Leonardo DiCaprio', 'Acting')]}
        self.pages['/person/60/combined_credits']['cast'] = [film(1, 'Inception', character='Cobb', vote_count=38000)]
        self.assertEqual(self.titles('di caprio')[0], 'Inception')
        self.pages['/search/multi', 'lupin'] = {'results': [film(92, 'Lupin', vote_count=2000), person('Marc Lupin', 'Acting')]}
        self.assertEqual(self.titles('lupin')[0], 'Lupin')

    def test_a_year_picks_the_right_film(self):
        self.pages['/search/multi', 'dune'] = {'results': [
            film(70, 'Dune', release_date='1984-12-14', vote_count=3000), film(8, 'Dune', release_date='2021-09-15', vote_count=9000)]}
        self.assertEqual([c['year'] for c in catalog.search_catalog('dune 2021')['results']][0], 2021)
        self.assertEqual([c['year'] for c in catalog.search_catalog('dune 1984')['results']][0], 1984)
        self.pages['/search/multi', 'dune']['results'].append(
            film(73, 'Dune : Part Two', original_title='Dune: Part Two', release_date='2024-02-27', vote_count=7000))
        self.pages['/search/multi', 'dune 2'] = {'results': [film(74, 'Millennium 2', vote_count=4000)]}
        self.assertEqual(self.titles('dune 2'), ['Dune : Part Two', 'Dune', 'Dune', 'Millennium 2'])
        self.pages['/search/multi', 'blade runner 2049'] = {'results': [film(71, 'Blade Runner 2049', release_date='2017-10-04')]}
        self.pages['/search/multi', 'blade runner'] = {'results': [film(72, 'Blade Runner', release_date='1982-06-25', vote_count=13000)]}
        self.assertEqual(self.titles('blade runner 2049')[0], 'Blade Runner 2049')

    def test_a_number_nobody_wrote_in_a_title_counts_the_films_of_the_series(self):
        first = film(200, 'Fast and Furious', vote_count=9000, release_date='2001-06-22')
        self.pages['/search/multi', 'fast and furious'] = {'results': [first]}
        self.pages['/movie/200'] = dict(first, belongs_to_collection={'id': 9485})
        self.pages['/collection/9485'] = {'parts': [
            film(209, 'F9', release_date='2003-01-01'), first, film(210, 'Fast X', release_date='2023-05-17'),
            film(299, 'Undated', release_date='')]}
        self.assertEqual(self.titles('fast and furious 2')[0], 'F9')
        self.assertEqual(self.titles('fast and furious 3')[0], 'Fast X')
        self.assertEqual(self.titles('fast and furious 7')[0], 'Fast and Furious')
        self.pages['/collection/9485']['parts'].append(film(211, 'Fast & Furious 9', release_date='2021-05-19'))
        self.assertEqual(self.titles('fast and furious 9')[0], 'Fast & Furious 9')

    def test_one_slip_is_allowed_and_a_different_word_is_not(self):
        same = catalog._one_slip
        for a, b in (('gmae', 'game'), ('otter', 'oter'), ('stangers', 'stranger'), ('ofice', 'office')):
            self.assertTrue(same(a, b), (a, b))
        for a, b in (('love', 'live'), ('dune', 'dude')):
            self.assertTrue(same(a, b), 'one letter: the votes decide')
        for a, b in (('star', 'scar2'), ('gam', 'game'), ('matrix', 'martin'), ('nolan', 'dylan'), ('batman', 'badger')):
            self.assertFalse(same(a, b), (a, b))


if __name__ == '__main__':
    unittest.main()
