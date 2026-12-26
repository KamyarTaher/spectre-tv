"""Offline catalog contracts, using scratch state and real SQLite transactions."""
from concurrent.futures import ThreadPoolExecutor
import datetime
import difflib
import json
import math
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from server.config import Settings
from server import app
from server import core
from server import tv_catalog as catalog
from server import tv_db
from server import tv_library as library


def film(tid, title, **extra):
    return dict(dict(id=tid, media_type='movie', title=title, original_title=title, poster_path=f'/{tid}.jpg',
                     backdrop_path=f'/{tid}b.jpg', popularity=30.0, vote_count=900, vote_average=7.1,
                     release_date='2021-09-15', genre_ids=[878]), **extra)


def head_fuzzy_score(q_folded, title, orig_title, popularity=0.0, rank_idx=50, vote_count=0):
    """The scoring before its cheap bounds, kept verbatim: every ratio is computed in full."""
    if not q_folded:
        return 0.0
    q_tokens = q_folded.split()
    best = 0.0
    for cand in (title, orig_title):
        cf = library.norm(cand)
        if not cf:
            continue
        score = 0.0
        if cf == q_folded:
            score = 114.0
        elif len(q_folded) >= 4 and (cf == q_folded + 's' or q_folded == cf + 's'):
            score = 109.0
        elif cf.startswith(q_folded):
            score = 98.0
        elif q_folded in cf:
            score = 86.0
        t_tokens = cf.split()
        if q_tokens and t_tokens:
            matched = 0.0
            for qt in q_tokens:
                q_stem = qt[:-1] if len(qt) >= 4 and qt.endswith('s') else qt
                tok_best = 0.0
                for tt in t_tokens:
                    t_stem = tt[:-1] if len(tt) >= 4 and tt.endswith('s') else tt
                    if tt == qt or t_stem == q_stem:
                        tok_best = 1.0
                        break
                    if tt.startswith(qt) or t_stem.startswith(q_stem):
                        tok_best = max(tok_best, 0.92)
                    elif len(qt) >= 3 and len(tt) >= 3:
                        ratio = difflib.SequenceMatcher(None, q_stem, t_stem).ratio()
                        if ratio >= 0.78:
                            tok_best = max(tok_best, ratio * 0.9)
                matched += tok_best
            score = max(score, 76.0 * (matched / len(q_tokens)))
        score = max(score, difflib.SequenceMatcher(None, q_folded, cf).ratio() * 55.0)
        if score > best:
            best = score
    pop_bonus = min(16.0, math.log1p(max(0.0, float(popularity or 0.0))) * 2.5)
    vote_bonus = min(22.0, math.log1p(max(0, int(vote_count or 0))) * 2.1)
    return best + pop_bonus + vote_bonus - min(10.0, rank_idx * 0.18)


class Catalog(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.media_dir = root / 'library'
        self.app = app.create_app(Settings(self.media_dir / 'movies', self.media_dir / 'series', root / 'state'))
        self.media_dir.mkdir()
        self.enter_patch(tv_db, 'get_secret', Mock(return_value='configured'))
        self.enter_patch(catalog, '_tmdb_session', Mock(side_effect=AssertionError('no external requests')))
        env = patch.dict(os.environ, {'SPECTRE_SPOTLIGHTS_ENABLED': '0'})
        self.addCleanup(env.stop)
        env.start()
        self.client = self.app.test_client()

    def enter_patch(self, module, name, value):
        change = patch.object(module, name, value)
        self.addCleanup(change.stop)
        return change.start()

    def local(self, key):
        mt, tid, season, episode = key
        folder = self.media_dir / ('movies' if mt == 'movie' else 'series') / f'Summer (2025) {{tmdb-{tid}}}'
        path = folder / (f'S{season:02}E{episode:02}.mkv' if mt == 'tv' else folder.name + '.mkv')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'example')
        library.scan(lookup=False)
        return path

    def test_shelf_keeps_app_fields_and_rich_internal_card(self):
        raw = dict(media_type='movie', id=1, title='Summer', poster_path='/p.jpg', backdrop_path='/b.jpg',
                   genre_ids=[35], overview='Recap', release_date='2025-01-01')
        card = catalog._normalize_tmdb_item(raw, 'movie', catalog._context())
        card.update(rank=1, awaiting_video=False, logo='', tagline='Hello', remaining_min=20,
                    episode_number=1, season_number=2, episode_label='S02 · E01', played=False)
        data = dict(hero=[card], rows=[dict(id='test', items=[card])])
        with patch.object(catalog, 'get_home', return_value=data):
            response = self.client.get('/api/tv/home')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Summer'.encode(), response.data)
        unused = {'play'}
        self.assertTrue(unused.issubset(card))
        for item in (response.json['rows'][0]['items'][0], response.json['hero'][0]):
            self.assertEqual(item, {k: v for k, v in card.items() if k not in unused})
            self.assertEqual(item['backdrop_hd'], 'https://image.tmdb.org/t/p/w1280/b.jpg')
            self.assertEqual(item['backdrop'], 'https://image.tmdb.org/t/p/w780/b.jpg')
            self.assertFalse(item['available'])

    def test_warm_overlay_is_offline_and_updates_progress_without_mutating_snapshot(self):
        key = ('movie', 1, 0, 0)
        path = self.local(key)
        card = dict(id=1, media_type='movie', title='Summer', status='available', played=True, remaining_min=2)
        initial = dict(configured=dict(tmdb=True), hero=[], rows=[dict(id='spectre-library', items=[card])])
        original = json.dumps(initial)
        library.save(key, 40, 100)
        tv_db.cache_set('tmdb_cache', 'home_snap:home', dict(data=initial, fp=catalog._home_fingerprint(),
                                                            ts=time.time()), 1800)
        with patch.object(catalog, 'tmdb_get') as get, patch.object(catalog, '_build_home') as build:
            first = catalog.get_home()
            self.assertEqual(first['hero'][0]['resume_ticks'], 40 * library.TICKS)
            self.assertEqual(first['rows'][0]['id'], 'continue-watching')
            self.assertFalse(first['hero'][0]['played'])
            library.save(key, 60, 100)
            self.assertEqual(catalog.get_home()['hero'][0]['played_pct'], 60)
            path.unlink()
            new = catalog.get_home()['hero'][0]
            self.assertFalse(new['available'])
            self.assertNotIn('remaining_min', new)
            self.assertNotIn('played', new)
            get.assert_not_called()
            build.assert_not_called()
        self.assertEqual(json.dumps(catalog._HOME_CACHE[str(tv_db.db_path()), 'home']['data']), original)

    def test_watchlist_toggle_serializes_and_snapshots_reject_mid_build_change(self):
        body = dict(media_type='movie', tmdb_id=1)
        def toggle(_):
            with self.app.test_client() as client:
                return client.post('/api/tv/watchlist', json=body).json['in_watchlist']
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sorted(pool.map(toggle, range(4))), [False, False, True, True])
        self.assertFalse(catalog._get_user_signals()[0])
        def build(tab):
            tv_db.set_prefs({'intro_sound': False})
            return {'rows': []}
        with patch.object(catalog, '_build_home', side_effect=build):
            _, persisted = catalog._refresh_home(str(tv_db.db_path()), 'home')
        self.assertFalse(persisted)
        self.assertIsNone(tv_db.cache_get('tmdb_cache', 'home_snap:home'))

    def test_completed_series_and_shelf_metadata_use_batched_reads(self):
        for tid in range(1, 12):
            key = ('tv', tid, 1, 1)
            self.local(key)
            self.local(('tv', tid, 1, 2))
            library.save(key, 100, 100)
            tv_db.cache_set('tmdb_cache', f'/tv/{tid}/season/1?language=en-US',
                            {'episodes': [dict(episode_number=2, air_date='2020-01-01')]}, -10)
            tv_db.cache_set('tmdb_cache', f'/tv/{tid}?language=en-US', dict(id=tid, name='Title'), 60)
        with patch.object(sqlite3, 'connect', wraps=sqlite3.connect) as connect, \
             patch.object(catalog, 'tmdb_get') as fetch, patch.object(library, 'lookup') as lookup:
            local = library.index()
            self.assertEqual(len(local['resumes']), 11)
            self.assertTrue(all(v['episode_number'] == 2 and v['next_up'] for _, v in local['resumes']))
            self.assertLessEqual(connect.call_count, 2)
            metadata = catalog._title_metadata(local['by_tmdb'])
            self.assertEqual(len(metadata), 11)
            self.assertLessEqual(connect.call_count, 3)
            fetch.assert_not_called()
            lookup.assert_not_called()
        with patch.object(library, 'index', side_effect=AssertionError('unrelated episodes')):
            self.assertEqual(self.client.get('/api/tv/bootstrap').json['library_count'], 11)
            self.assertEqual(self.client.get('/api/tv/downloads').json['library_count'], 11)
            with patch.object(catalog, 'tmdb_get', return_value={}):
                self.assertTrue(catalog.get_season_episodes(1, 1)['episodes'][0]['played'])

    def test_missing_symlink_and_different_size_files_are_excluded(self):
        path = self.local(('movie', 1, 0, 0))
        second = self.local(('movie', 2, 0, 0))
        other = path.with_suffix('.original')
        path.rename(other)
        path.symlink_to(other)
        second.write_bytes(b'changed size')
        self.assertEqual(library.count_titles(), 0)
        self.assertFalse(library.index()['items'])
        path.unlink()
        other.rename(path)
        folder = path.parent
        folder.rename(self.media_dir / 'moved')
        folder.symlink_to(self.media_dir / 'moved')
        self.assertEqual(library.count_titles(), 0)

    def test_bad_or_expired_cache_rows_and_wal_maintenance(self):
        tv_db.cache_set('tmdb_cache', 'expired', {'x': 1}, -10)
        tv_db.cache_set('tmdb_cache', 'fresh', {'y': 2}, 60)
        with tv_db.tv_db() as c:
            self.assertEqual(c.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
            self.assertEqual(c.execute('PRAGMA busy_timeout').fetchone()[0], 15000)
            c.execute("INSERT INTO tmdb_cache VALUES('bad', 'invalid', ?)", (time.time()+60,))
        self.assertEqual(tv_db.tmdb_many(['expired', 'bad', 'fresh'] + list(range(900))), {'fresh': {'y': 2}})
        self.assertEqual(tv_db.prune_expired_cache(0), 1)
        with self.assertRaises(ValueError):
            tv_db.set_prefs(dict(subtitle_size='extra'))
        self.assertEqual(tv_db.get_prefs()['subtitle_size'], 'normal')

    def test_upstream_failures_never_echo_urls(self):
        failure = core.requests.Timeout('https://example.invalid/?apikey=SECRET')
        catalog._tmdb_session.side_effect = failure
        self.assertNotIn('SECRET', catalog.test_tmdb_connection()['message'])

    def test_progressive_home_slicing_preserves_cache_and_backward_compatibility(self):
        key = ('movie', 1, 0, 0)
        self.local(key)
        library.save(key, 40, 100)
        def mk_card(tid, title):
            return dict(id=tid, media_type='movie', title=title, status='none')
        initial = dict(
            tab='home',
            configured=dict(tmdb=True),
            hero=[mk_card(10, 'Hero')],
            rows=[
                dict(id='row-1', title='R1', items=[mk_card(10, 'Hero')]),
                dict(id='row-2', title='R2', items=[mk_card(11, 'Two')]),
                dict(id='row-3', title='R3', items=[mk_card(12, 'Three')]),
                dict(id='row-4', title='R4', items=[mk_card(13, 'Four')]),
                dict(id='spectre-library', title='Sur Spectre', items=[mk_card(1, 'Summer')]),
            ],
            active_downloads=[],
        )
        original = json.dumps(initial)
        tv_db.cache_set(
            'tmdb_cache', 'home_snap:home',
            dict(data=initial, fp=catalog._home_fingerprint(), ts=time.time()), 1800,
        )
        with patch.object(catalog, 'tmdb_get', side_effect=AssertionError('must stay offline')), \
             patch.object(catalog, '_build_home', side_effect=AssertionError('must use cache')):
            full = self.client.get('/api/tv/home?tab=home').json
            self.assertTrue(full['ok'])
            full_ids = [r['id'] for r in full['rows']]
            self.assertEqual(full_ids, ['continue-watching', 'row-1', 'row-2', 'row-3', 'row-4', 'spectre-library'])
            self.assertEqual(len(full['hero']), 1)
            self.assertNotIn('total_rows', full)
            self.assertNotIn('has_more', full)

            page0 = self.client.get('/api/tv/home?tab=home&limit=2&offset=0').json
            self.assertEqual([r['id'] for r in page0['rows']], ['continue-watching', 'row-1'])
            self.assertEqual(len(page0['hero']), 1)
            self.assertEqual(page0['hero'][0]['id'], 1)
            self.assertEqual(page0['total_rows'], 6)
            self.assertTrue(page0['has_more'])

            page1 = self.client.get('/api/tv/home?tab=home&limit=2&offset=2').json
            self.assertEqual([r['id'] for r in page1['rows']], ['row-2', 'row-3'])
            self.assertEqual(page1['hero'], [])
            self.assertEqual(page1['total_rows'], 6)
            self.assertTrue(page1['has_more'])

            page2 = self.client.get('/api/tv/home?tab=home&limit=2&offset=4').json
            self.assertEqual([r['id'] for r in page2['rows']], ['row-4', 'spectre-library'])
            self.assertEqual(page2['hero'], [])
            self.assertEqual(page2['total_rows'], 6)
            self.assertFalse(page2['has_more'])

            past = self.client.get('/api/tv/home?tab=home&limit=2&offset=10').json
            self.assertEqual(past['rows'], [])
            self.assertEqual(past['hero'], [])
            self.assertEqual(past['total_rows'], 6)
            self.assertFalse(past['has_more'])

            limit_only = self.client.get('/api/tv/home?tab=home&limit=1').json
            self.assertEqual([r['id'] for r in limit_only['rows']], ['continue-watching'])
            self.assertEqual(len(limit_only['hero']), 1)
            self.assertEqual(limit_only['total_rows'], 6)
            self.assertTrue(limit_only['has_more'])

            offset_only = self.client.get('/api/tv/home?tab=home&offset=4').json
            self.assertEqual([r['id'] for r in offset_only['rows']], ['row-4', 'spectre-library'])
            self.assertEqual(offset_only['hero'], [])
            self.assertEqual(offset_only['total_rows'], 6)
            self.assertFalse(offset_only['has_more'])

            self.assertEqual([r['id'] for p in (page0, page1, page2) for r in p['rows']], full_ids)
        self.assertEqual(json.dumps(catalog._HOME_CACHE[str(tv_db.db_path()), 'home']['data']), original)

    def test_session_stop_validates_hex32_sid(self):
        self.app.extensions['streams'] = manager = Mock()
        manager.request.return_value = {}
        sid = 'a'*32
        self.assertEqual(self.client.post('/api/tv/sessions/no/stop').status_code, 400)
        self.assertTrue(self.client.post(f'/api/tv/sessions/{sid}/stop', json={}).json['ok'])
        manager.request.assert_called_once_with('stop', {'sid': sid})

    def test_config_post_sets_independent_language_preferences(self):
        prefs = dict(audio_language='it', subtitle_language='es')
        result = self.client.post('/api/tv/config', json={'prefs':prefs}).json
        self.assertEqual({k: result['config']['prefs'][k] for k in prefs}, prefs)
        self.assertEqual(self.client.post('/api/tv/config', json={'prefs': {'audio_language':True}}).status_code, 400)

    def test_actor_search_returns_clean_full_filmography_without_title_noise(self):
        multi = {
            'results': [
                {'id': 1136406, 'media_type': 'person', 'name': 'Tom Holland', 'popularity': 45.0,
                 'known_for_department': 'Acting',
                 'known_for': [{'id': 634649, 'media_type': 'movie', 'title': 'Spider-Man: No Way Home',
                                'poster_path': '/sm.jpg', 'popularity': 90.0, 'vote_count': 19000}]},
                {'id': 9991, 'media_type': 'movie', 'title': 'Holland', 'original_title': 'Holland',
                 'poster_path': '/h.jpg', 'popularity': 25.0, 'vote_count': 300},
                {'id': 9992, 'media_type': 'movie', 'title': 'Tom & Jerry', 'original_title': 'Tom & Jerry',
                 'poster_path': '/tj.jpg', 'popularity': 40.0, 'vote_count': 2000},
            ]
        }
        credits = {
            'cast': [
                {'id': 634649, 'media_type': 'movie', 'title': 'Spider-Man: No Way Home', 'character': 'Peter Parker',
                 'poster_path': '/sm.jpg', 'popularity': 90.0, 'vote_count': 19000, 'order': 0, 'genre_ids': [28]},
                {'id': 335787, 'media_type': 'movie', 'title': 'Uncharted', 'character': 'Nathan Drake',
                 'poster_path': '/u.jpg', 'popularity': 55.0, 'vote_count': 5800, 'order': 0, 'genre_ids': [28]},
                {'id': 80278, 'media_type': 'movie', 'title': 'The Impossible', 'character': 'Lucas',
                 'poster_path': '/imp.jpg', 'popularity': 35.0, 'vote_count': 6100, 'order': 2, 'genre_ids': [18]},
                {'id': 12345, 'media_type': 'tv', 'name': 'The Graham Norton Show', 'character': 'Self - Guest',
                 'poster_path': '/gn.jpg', 'popularity': 60.0, 'vote_count': 400, 'order': 0, 'genre_ids': [10767]},
                {'id': 12346, 'media_type': 'movie', 'title': 'Obscure Short', 'character': 'Boy',
                 'poster_path': '/os.jpg', 'popularity': 0.5, 'vote_count': 2, 'order': 9, 'release_date': '2011-01-01'},
            ],
            'crew': [],
        }

        def fake_tmdb(path, params=None, **kw):
            if path == '/search/multi':
                return multi
            if path == '/person/1136406/combined_credits':
                return credits
            return {'results': []}

        with patch.object(tv_db, 'get_secret', return_value='key'), \
             patch.object(catalog, 'tmdb_get', side_effect=fake_tmdb), \
             patch.object(library, 'downloads', return_value=[]):
            out = catalog.search_catalog('Tom Holland', media_type='all')
            titles = [r['title'] for r in out['results']]
            self.assertEqual(titles[:3], ['Spider-Man: No Way Home', 'Uncharted', 'The Impossible'])
            self.assertNotIn('Holland', titles)
            self.assertNotIn('Tom & Jerry', titles)
            self.assertNotIn('The Graham Norton Show', titles)
            self.assertNotIn('Obscure Short', titles)
            # Also works with a typo ('tom holand') and inside the Films filter tab.
            out_typo = catalog.search_catalog('tom holand', media_type='movie')
            self.assertEqual([r['title'] for r in out_typo['results'][:3]],
                             ['Spider-Man: No Way Home', 'Uncharted', 'The Impossible'])

    def test_mark_progress_unwatched_series_season_dismiss_and_tv_details_progress_flags(self):
        # Seed progress across Seasons 1 & 2 (no local files needed!) + dismiss from Continue Watching.
        library.save(('tv', 808, 1, 1), 1200, 2400)
        library.save(('tv', 808, 1, 2), 2400, 2400, ended=True)
        library.save(('tv', 808, 2, 1), 600, 2400)
        library.mark_progress({'action': 'dismiss', 'media_type': 'tv', 'tmdb_id': 808})
        self.assertIn('tv:808', tv_db.kv_get('dismissed_continue') or {})

        raw_tv = {
            'id': 808, 'name': 'Demo Show', 'overview': 'Desc', 'first_air_date': '2020-01-01',
            'number_of_seasons': 2, 'number_of_episodes': 4, 'seasons': [
                {'season_number': 1, 'name': 'S1', 'episode_count': 2, 'air_date': '2020-01-01'},
                {'season_number': 2, 'name': 'S2', 'episode_count': 2, 'air_date': '2021-01-01'},
            ],
        }
        with patch.object(catalog, 'detail_metadata', return_value=raw_tv):
            det1 = catalog.get_details('tv', 808)
            self.assertTrue(det1['has_progress'])
            self.assertEqual(det1['season_has_progress'], [1, 2])

            # Unwatch Season 1 -> deletes both S01 rows, clears dismissed_continue, leaves S02 intact.
            res_s1 = library.mark_progress({'action': 'unwatched', 'media_type': 'tv', 'tmdb_id': 808, 'season': 1})
            self.assertEqual(res_s1, {'action': 'unwatched', 'updated': 2})
            self.assertNotIn('tv:808', tv_db.kv_get('dismissed_continue') or {})
            det2 = catalog.get_details('tv', 808)
            self.assertTrue(det2['has_progress'])
            self.assertEqual(det2['season_has_progress'], [2])

            # Dismiss again, then full-series unwatched -> deletes remaining S02 row & clears dismissed_continue.
            library.mark_progress({'action': 'dismiss', 'media_type': 'tv', 'tmdb_id': 808})
            res_all = library.mark_progress({'action': 'unwatched', 'media_type': 'tv', 'tmdb_id': 808})
            self.assertEqual(res_all, {'action': 'unwatched', 'updated': 1})
            self.assertNotIn('tv:808', tv_db.kv_get('dismissed_continue') or {})
            det3 = catalog.get_details('tv', 808)
            self.assertFalse(det3['has_progress'])
            self.assertEqual(det3['season_has_progress'], [])

        # Dismissing a movie removes it from Continue Watching AND resets its progress to 0.
        library.save(('movie', 909, 0, 0), 1800, 7200)
        self.assertGreater(library.progress(('movie', 909, 0, 0))['position_ticks'], 0)
        library.mark_progress({'action': 'dismiss', 'media_type': 'movie', 'tmdb_id': 909})
        self.assertEqual(library.progress(('movie', 909, 0, 0)), {})
        self.assertEqual([v for k, v in library.index()['resumes'] if k == ('movie', 909)], [])

    def test_a_series_seen_to_date_says_the_day_of_its_next_episode(self):
        def day(n):
            return str(datetime.date.today() + datetime.timedelta(days=n))

        def card(*dates, seen=(1, 2), then=()):
            """The card of series 5 once these episodes were seen, in this order."""
            with tv_db.tv_db() as c:
                c.execute('DELETE FROM tv_progress')
            for other in range(6, 16):
                library.save(('tv', other, 1, 1), 100, 100)
            for number in seen:
                library.save(('tv', 5, 1, number), 100, 100)
            for season, listed in ((1, dates), (2, then)):
                tv_db.cache_set('tmdb_cache', f'/tv/5/season/{season}?language=en-US', {'episodes': [
                    dict(episode_number=n, air_date=date) for n, date in enumerate(listed, 1)]}, -10)
            library.invalidate_index()
            out = catalog._normalize_tmdb_item(dict(id=5, name='Series'), 'tv', catalog._context())
            return out['episode_number'], out.get('played'), out['next_up'], out.get('next_air_date')

        files = [self.local(('tv', 5, 1, number)) for number in (1, 2)]
        for name, got, expected in (
                ('the nearest day', card(day(0), day(0), day(15), day(8)), day(8)),
                ('the first episode seen again', card(day(0), day(0), day(8), seen=(1, 2, 1)), day(8)),
                ('a new season', card(day(-90), day(-83), then=[day(8), day(15)]), day(8)),
                ('no day known', card(day(-7), day(0), ''), None),
                ('a finished series', card(day(-90), day(-83)), None),
                ('an episode left out', card(day(-7), day(0), day(0), day(7), seen=(1, 3)), None),
                ('an episode of the new season', card(day(-90), day(-83), then=[day(-1), day(6)], seen=(1, 2, 1)), None)):
            self.assertEqual(got, (1, True, False, expected), name)
        self.assertEqual(library.index()['resumes'], [])
        # The day it comes out there is no date to announce.
        self.assertEqual(card(day(-7), day(0), day(0), day(7)), (1, True, False, None), 'it is not here yet')
        files.append(self.local(('tv', 5, 1, 3)))
        self.assertEqual(card(day(-7), day(0), day(0), day(7)), (3, False, True, None))
        for path in files:
            path.unlink()
        self.assertEqual(card(day(0), day(0), day(8)), (1, True, False, day(8)), 'the files are gone, not what was seen')
        self.assertEqual(card(day(0), day(0), day(8), seen=(2,)), (1, None, False, None), 'the first one was not seen')

    def test_the_index_parses_a_cached_season_again_only_when_it_changed(self):
        def day(n):
            return str(datetime.date.today() + datetime.timedelta(days=n))

        def cache(date):
            tv_db.cache_set('tmdb_cache', '/tv/5/season/1?language=en-US', {'episodes': [
                dict(episode_number=1, air_date=day(-7)), dict(episode_number=2, air_date=date)]}, -10)

        def index():
            library.invalidate_index()
            with patch.object(tv_db.json, 'loads', wraps=json.loads) as loads:
                date = library.index()['next_air_dates'].get(('tv', 5))
            return date, sum('air_date' in call.args[0] for call in loads.call_args_list)

        self.local(('tv', 5, 1, 1))
        library.save(('tv', 5, 1, 1), 100, 100)
        cache(day(8))
        self.assertEqual(index(), (day(8), 1))
        self.assertEqual(index(), (day(8), 0))
        cache(day(9))
        self.assertEqual(index(), (day(9), 1))
        with tv_db.tv_db() as c:
            c.execute('DELETE FROM tmdb_cache')
        self.assertEqual(index(), (None, 0))

    def test_a_date_kept_in_a_built_row_goes_on_its_day(self):
        local = library.index()
        for days, kept in ((1, True), (0, False)):
            date = str(datetime.date.today() + datetime.timedelta(days=days))
            card = catalog._overlay_card(dict(id=5, media_type='tv', next_air_date=date), local['by_tmdb'], {}, {}, {}, local)
            self.assertEqual(card.get('next_air_date'), date if kept else None)

    def test_the_title_page_reads_the_day_from_the_series_when_no_season_is_cached(self):
        def date(days, last=2):
            raw = dict(id=5, name='Series', overview='Recap', seasons=[],
                       last_episode_to_air=dict(season_number=1, episode_number=last, air_date='2020-01-01'),
                       next_episode_to_air=dict(season_number=1, episode_number=last + 1, air_date=str(
                           datetime.date.today() + datetime.timedelta(days=days))))
            with patch.object(catalog, 'detail_metadata', return_value=raw):
                return catalog.get_details('tv', 5).get('next_air_date')

        library.save(('tv', 5, 1, 1), 100, 100)
        self.assertFalse(date(8), 'the second one is out and was not seen')
        library.save(('tv', 5, 1, 2), 100, 100)
        self.assertEqual(date(8), str(datetime.date.today() + datetime.timedelta(days=8)))
        self.assertFalse(date(0))
        self.assertFalse(date(8, last=3))

    def test_search_hydrates_local_posters_expands_plural_and_returns_suggestions(self):
        # Local library contains Avengers : Infinity War (not returned by TMDB literal 'avenger' search).
        local_lib = {
            'items': [{
                'media_type': 'movie', 'tmdb_id': 299536, 'title': 'Avengers : Infinity War',
                'overview': 'The Avengers...', 'year': 2018, 'vote_average': 8.2,
                'genres': ['Adventure', 'Action'], 'played': False, 'runtime': 149,
            }],
            'by_tmdb': {('movie', 299536): {
                'media_type': 'movie', 'tmdb_id': 299536, 'title': 'Avengers : Infinity War',
                'overview': 'The Avengers...', 'year': 2018, 'vote_average': 8.2,
                'genres': ['Adventure', 'Action'], 'played': False, 'runtime': 149,
            }},
            'episodes': {}, 'resumes': [], 'progress_seasons': {},
        }
        # Seed cached TMDB metadata for Infinity War + Stranger Things + Tom Holland in credits.
        tv_db.cache_set('tmdb_cache', '/movie/299536?language=en-US', {
            'id': 299536, 'title': 'Avengers : Infinity War', 'original_title': 'Avengers: Infinity War',
            'poster_path': '/iw_poster.jpg', 'backdrop_path': '/iw_backdrop.jpg',
            'release_date': '2018-04-25', 'vote_average': 8.2, 'vote_count': 33700, 'popularity': 85.0,
            'genre_ids': [12, 28],
            'credits': {'cast': [{'name': 'Tom Holland', 'popularity': 60.0}], 'crew': []},
        }, 3600)
        tv_db.cache_set('tmdb_cache', '/trending/tv/week?language=en-US', {'results': [{
            'id': 66732, 'media_type': 'tv', 'name': 'Stranger Things', 'original_name': 'Stranger Things',
            'poster_path': '/st.jpg', 'backdrop_path': '/st_bg.jpg',
            'first_air_date': '2016-07-15', 'vote_average': 8.6, 'vote_count': 17500, 'popularity': 120.0,
        }]}, 3600)

        def fake_tmdb(path, params=None, **kw):
            q = (params or {}).get('query', '').lower()
            if path == '/search/multi' and q == 'avenger':
                return {'results': [
                    {'id': 21277, 'media_type': 'tv', 'name': 'Avenger', 'original_name': 'Avenger',
                     'poster_path': '/old.jpg', 'popularity': 5.0, 'vote_count': 8},
                    {'id': 1771, 'media_type': 'movie', 'title': 'Captain America : First Avenger',
                     'original_title': 'Captain America: The First Avenger',
                     'poster_path': '/cap.jpg', 'popularity': 18.6, 'vote_count': 23700},
                ]}
            if path == '/search/multi' and q == 'avengers':
                return {'results': [
                    {'id': 24428, 'media_type': 'movie', 'title': 'Avengers', 'original_title': 'The Avengers',
                     'poster_path': '/av1.jpg', 'popularity': 70.8, 'vote_count': 40750},
                    {'id': 299534, 'media_type': 'movie', 'title': 'Avengers : Endgame',
                     'original_title': 'Avengers: Endgame',
                     'poster_path': '/eg.jpg', 'popularity': 64.2, 'vote_count': 29775},
                ]}
            if path == '/search/multi' and q in ('stran', 'tom h'):
                return {'results': []}
            return {'results': []}

        with patch.object(tv_db, 'get_secret', return_value='key'), \
             patch.object(catalog, 'tmdb_get', side_effect=fake_tmdb), \
             patch.object(catalog, '_context', return_value={
                 'library': local_lib, 'downloads': {}, 'active_downloads': [],
                 'watchlist': {}, 'reactions': {}, 'profile': {'disliked': set(), 'seeds': [], 'genre_weights': {}},
             }):
            # 1. 'avenger' pulls plural 'avengers', hydrates local Infinity War poster, and outranks 8-vote 'Avenger'.
            res = catalog.search_catalog('avenger')
            by_id = {c['id']: c for c in res['results']}
            self.assertIn(299536, by_id)
            self.assertIn('/iw_poster.jpg', by_id[299536]['poster'])
            self.assertIn('/iw_backdrop.jpg', by_id[299536]['backdrop'])
            top3 = [c['id'] for c in res['results'][:3]]
            self.assertEqual(top3[0], 24428)
            self.assertIn(299536, top3)
            self.assertIn(299534, top3)
            sug_texts = [s['text'] for s in res['suggestions']]
            self.assertIn('Avengers', sug_texts)
            self.assertTrue(any('Infinity War' in t or 'Endgame' in t for t in sug_texts), sug_texts)

            # 2. Partial prefixes 'stran' and 'tom h' get instant autocomplete from cached vocab even when TMDB returns [].
            res_st = catalog.search_catalog('stran')
            self.assertEqual(res_st['results'][0]['title'], 'Stranger Things')
            self.assertIn('Stranger Things', [s['text'] for s in res_st['suggestions']])

            res_th = catalog.search_catalog('tom h')
            self.assertTrue(any(s['kind'] == 'person' and s['text'] == 'Tom Holland' for s in res_th['suggestions']),
                            res_th['suggestions'])


class Search(unittest.TestCase):
    """One ranking per query. Every response still shows the library as it is at that instant."""
    enter_patch, local = Catalog.enter_patch, Catalog.local

    def setUp(self):
        Catalog.setUp(self)
        self.calls = []
        self.answers = {}
        self.enter_patch(catalog, 'tmdb_get', self.tmdb)
        self.rank = self.enter_patch(catalog, '_search_rank', Mock(wraps=catalog._search_rank))
        catalog._SEARCH_STATE['prune'] = 0.0

    def tmdb(self, path, params=None, **kwargs):
        term = (params or {}).get('query')
        self.calls.append((path, term))
        answer = self.answers.get((path, term), self.answers.get(path, {'results': []}))
        if isinstance(answer, Exception):
            raise answer
        return answer() if callable(answer) else answer

    def cards(self, query, media_type='all'):
        return {c['id']: c for c in catalog.search_catalog(query, media_type)['results']}

    def stored(self, pattern='search:%'):
        with tv_db.tv_db() as c:
            return [r[0] for r in c.execute('SELECT cache_key FROM tmdb_cache WHERE cache_key LIKE ? ORDER BY 1', (pattern,))]

    def test_a_search_is_ranked_once_and_every_repeat_shows_the_library_as_it_is_now(self):
        key = ('movie', 11, 0, 0)
        path = self.local(key)
        self.answers['/search/multi'] = {'results': [
            film(11, 'Dune'), film(21, 'Dune : Part Two'), film(22, 'Dune (1984)'),
            dict(id=5, media_type='person', name='Dune Person', popularity=9.0, known_for=[])]}
        first = catalog.search_catalog('dune')
        self.assertEqual([c['id'] for c in first['results']], [11, 21, 22])
        self.assertEqual((first['query'], first['configured']), ('dune', {'tmdb': True}))
        self.assertEqual([x['text'] for x in first['suggestions']], ['Dune Person', 'Dune : Part Two', 'Dune (1984)'])
        self.assertEqual(sorted(self.calls), [('/search/multi', 'dune'), ('/search/multi', 'dunes')])
        self.assertTrue(first['results'][0]['available'])
        self.assertEqual(self.stored(), ['search:3:all:dune'])

        # Same query, typed again or with another case and spacing: no TMDB, no ranking, same answer.
        fuzzy = self.enter_patch(catalog, '_fuzzy_score', Mock(wraps=catalog._fuzzy_score))
        self.assertEqual(catalog.search_catalog('dune'), first)
        again = catalog.search_catalog('  DUNE ')
        self.assertEqual((again['query'], again['results'], again['suggestions']),
                         ('DUNE', first['results'], first['suggestions']))
        self.assertEqual((len(self.calls), self.rank.call_count, fuzzy.call_count), (2, 1, 0))
        runs = []
        for _ in range(20):
            started = time.perf_counter()
            catalog.search_catalog('dune')
            runs.append(time.perf_counter() - started)
        self.assertLess(min(runs), .015)

        # What changes while a title is watched, saved or downloaded is read again for every response.
        library.save(key, 40, 100)
        self.assertEqual(self.cards('dune')[11]['resume_ticks'], 40 * library.TICKS)
        self.client.post('/api/tv/watchlist', json=dict(media_type='movie', tmdb_id=22))
        self.assertTrue(self.cards('dune')[22]['in_watchlist'])
        self.client.post('/api/tv/react', json=dict(media_type='movie', tmdb_id=22, reaction='love', genre_ids=[878]))
        loved = self.cards('dune')[22]
        self.assertEqual(loved['reaction'], 'love')
        self.assertGreater(loved['match_score'], first['results'][2]['match_score'])  # The taste profile of now.
        self.enter_patch(library, 'downloads', Mock(return_value=[
            dict(media_type='movie', tmdb_id=21, season=0, episode=0, progress=40.0, speed=7, eta=9)]))
        card = self.cards('dune')[21]
        self.assertEqual((card['status'], card['download_progress']), ('downloading', 40.0))
        self.assertEqual((len(self.calls), self.rank.call_count), (2, 1))

        # The other API worker has no memory of it: it reads the ranking from SQLite.
        catalog._SEARCH_PLANS.clear()
        self.assertEqual(self.cards('dune')[21]['status'], 'downloading')
        self.assertEqual((len(self.calls), self.rank.call_count), (2, 1))

        # A title leaves the library: the ranking itself depends on it, so it is made again.
        path.unlink()
        self.assertFalse(self.cards('dune')[11]['available'])
        self.assertEqual(self.rank.call_count, 2)
        self.cards('dune')
        self.assertEqual(self.rank.call_count, 2)
        # A filter is another ranking, and so is the same one ten minutes later.
        self.assertEqual(sorted(self.cards('dune', 'movie')), [11, 21, 22])
        self.assertEqual((self.rank.call_count, self.stored()), (3, ['search:3:all:dune', 'search:3:movie:dune']))
        with patch.object(catalog, 'SEARCH_TTL', 0):
            self.cards('dune')
        self.assertEqual(self.rank.call_count, 4)
        # A very long query is answered and not kept.
        catalog.search_catalog('d' * 121)
        self.assertEqual(len(self.stored()), 2)

    def test_identical_searches_in_flight_share_one_ranking_and_a_failed_one_is_ranked_again(self):
        gate, waiting = threading.Event(), threading.Event()

        def slow():
            waiting.set()
            self.assertTrue(gate.wait(5))
            return {'results': [film(31, 'Matrix'), film(32, 'Matrix Reloaded')]}

        self.answers['/search/multi', 'matrix'] = slow
        with ThreadPoolExecutor(6) as pool:
            jobs = [pool.submit(catalog.search_catalog, 'matrix') for _ in range(6)]
            self.assertTrue(waiting.wait(5))
            time.sleep(.1)  # The five others have reached the ranking in flight.
            gate.set()
            answers = [job.result(timeout=10) for job in jobs]
        self.assertTrue(all(answer == answers[0] for answer in answers))
        self.assertEqual([c['id'] for c in answers[0]['results']], [31, 32])
        self.assertEqual(self.rank.call_count, 1)
        self.assertEqual(self.calls.count(('/search/multi', 'matrix')), 1)
        self.assertEqual(catalog._SEARCH_FLIGHTS, {})

        # TMDB down: the error reaches the caller, nothing is kept, and the next search asks again.
        self.answers['/search/multi', 'tenet'] = RuntimeError('TMDB unavailable')
        with self.assertRaises(RuntimeError):
            catalog.search_catalog('tenet')
        self.assertEqual((catalog._SEARCH_FLIGHTS, self.stored('search:%tenet')), ({}, []))
        self.answers['/search/multi', 'tenet'] = {'results': [film(41, 'Tenet')]}
        self.assertEqual([c['id'] for c in catalog.search_catalog('tenet')['results']], [41])
        self.assertEqual(self.stored('search:%tenet'), ['search:3:all:tenet'])

    def test_a_ranking_missing_an_upstream_answer_is_served_once_and_not_kept(self):
        self.answers['/search/multi', 'avenger'] = {'results': [film(51, 'Captain America : First Avenger')]}
        self.answers['/search/multi', 'avengers'] = RuntimeError('timeout')
        self.assertEqual([c['id'] for c in catalog.search_catalog('avenger')['results']], [51])
        self.assertEqual(self.stored(), [])
        # TMDB answers again: the plural franchise appears at the next keystroke, then stays.
        self.answers['/search/multi', 'avengers'] = {'results': [film(52, 'Avengers', vote_count=40000)]}
        self.assertEqual([c['id'] for c in catalog.search_catalog('avenger')['results']], [52, 51])
        self.assertEqual((self.rank.call_count, self.stored()), (2, ['search:3:all:avenger']))
        catalog.search_catalog('avenger')
        self.assertEqual(self.rank.call_count, 2)

        # A library title whose TMDB sheet cannot be read keeps its plain card, for this response only.
        path = self.media_dir / 'movies' / 'Avenger Local (2025) {tmdb-61}.mkv'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'example')
        library.scan(lookup=False)
        library.invalidate_index()
        self.answers['/movie/61'] = RuntimeError('timeout')
        plain = self.cards('avenger')[61]
        self.assertEqual((plain['title'], plain['poster'], plain['available']), ('Avenger Local', '/api/tv/frame/movie-61-0-0', True))
        self.assertEqual((self.rank.call_count, self.stored()), (3, ['search:3:all:avenger']))
        self.answers['/movie/61'] = film(61, 'Avenger Local', media_type=None)
        self.assertIn('/61.jpg', self.cards('avenger')[61]['poster'])
        self.assertIn('/61.jpg', self.cards('avenger')[61]['poster'])
        self.assertEqual(self.rank.call_count, 4)
        # A plain card that was kept is rebuilt from the library, or dropped with its file.
        plan = dict(sig=catalog._search_signature(catalog._context()), ts=time.time(), suggestions=[],
                    entries=[['local', 'movie', 61], ['local', 'movie', 99], ['tmdb', 'movie', film(51, 'First Avenger')]])
        tv_db.cache_set('tmdb_cache', 'search:3:all:kept', plan, 600)
        self.assertEqual([(c['id'], c['available']) for c in catalog.search_catalog('kept')['results']], [(61, True), (51, False)])
        for broken in (dict(plan, entries=[['local', 'movie', 'x']]), dict(plan, entries=[['tmdb', 'movie', {}]]),
                       dict(plan, entries='x'), dict(plan, sig='other'),
                       dict(plan, ts=time.time() - 601), dict(plan, suggestions=None), 'x'):
            catalog._SEARCH_PLANS.clear()
            tv_db.cache_set('tmdb_cache', 'search:3:all:kept', broken, 600)
            count = self.rank.call_count
            self.assertEqual(catalog.search_catalog('kept')['results'], [])
            self.assertEqual(self.rank.call_count, count + 1)

    def test_upstream_searches_leave_together_on_connections_that_stay_open(self):
        both = threading.Barrier(2, timeout=5)
        threads = []

        def together():
            threads.append(threading.current_thread().name)
            both.wait()
            return {'results': [film(71, 'Dragon'), film(72, 'Dragons')]}

        # The Films filter needs its own endpoint when the mixed search has few films.
        self.answers['/search/multi', 'dragon'] = together
        self.answers['/search/movie', 'dragon'] = together
        self.answers['/search/multi', 'dragons'] = {'results': []}
        self.assertEqual(sorted(self.cards('dragon', 'movie')), [71, 72])
        self.assertEqual(sorted(self.calls), [('/search/movie', 'dragon'), ('/search/multi', 'dragon'), ('/search/multi', 'dragons')])
        self.assertEqual(len([name for name in threads if name.startswith('tv-search')]), 1)
        # A typo: both forgiving variants are asked at once, on the same long-lived threads.
        variants = catalog._relaxed_queries('thepilot')
        self.assertEqual(len(variants), 2)
        both.reset()
        del threads[:]
        for variant in variants:
            self.answers['/search/multi', variant] = together
        self.answers['/search/multi', variants[1]] = together
        catalog.search_catalog('thepilot')
        self.assertEqual(len(threads), 2)
        self.assertTrue(all(name.startswith('tv-search') for name in threads))
        self.assertLessEqual(len({t.name for t in threading.enumerate() if t.name.startswith('tv-search')}), 8)
        # Nine jobs must reuse at least one of the eight workers. The pool
        # makes no promise about which worker will be picked a second time.
        local = threading.local()
        sessions = {}

        def session():
            return threading.get_ident(), core.http_session(local)

        for _ in range(9):
            worker, connection = catalog._SEARCH_POOL.submit(session).result()
            if worker not in sessions:
                sessions[worker] = connection
                self.addCleanup(connection.close)
            self.assertIs(connection, sessions[worker])
        self.assertLessEqual(len(sessions), 8)

    def test_word_and_finds_a_title_written_with_an_ampersand(self):
        self.answers['/search/multi'] = {'results': [
            film(1, 'The Life and Times of Juniper Lee'), film(2, 'The Life and Times of Grizzly Adams'),
            film(3, 'The Life & Times of Tim'), film(4, 'Sky and the Vikings'),
            film(5, 'Sky & Storm')] }
        for query, wanted in (('the life and times of tim', 3), ('the life & times of tim', 3), ('life times tim', 3),
                              ('sky and storm', 5), ('the life and times of juniper', 1)):
            self.assertEqual(catalog.search_catalog(query)['results'][0]['id'], wanted, query)

    def test_fuzzy_score_is_exactly_the_one_computed_without_shortcuts(self):
        words = ('spider man spiderman spiders avengers avenger iron captain america stranger things strange the '
                 'snacks sweets tokyo totoro maria maría stars star wars war dune dunes '
                 'batman the of and a men man holland tom toms jerry cafe café').split()
        titles = [' '.join(words[(i * 7 + j * 3) % len(words)] for j in range(1 + i % 4)) for i in range(140)]
        titles += [t[:-1] for t in titles[:30]] + [t + 's' for t in titles[30:60]] + [t.upper() for t in titles[60:70]]
        queries = [library.norm(t) for t in titles[::9]] + ['spi', 'aveng', 'stran', 'tom h', 'the snack of to', '']
        checked = 0
        for q in queries:
            for i, title in enumerate(titles):
                args = dict(popularity=(0, 8.0, 55.5)[i % 3], rank_idx=(0, 8, 20, 50)[i % 4], vote_count=(0, 120, 30000)[i % 3])
                for orig in (title, titles[-1 - i]):
                    self.assertEqual(catalog._fuzzy_score(q, title, orig, **args), head_fuzzy_score(q, title, orig, **args),
                                     (q, title, orig))
                    checked += 1
        self.assertGreater(checked, 9000)
        # The bounds do their job: a pair with nothing in common never reaches difflib.
        with patch.object(catalog.difflib, 'SequenceMatcher', side_effect=AssertionError('quadratic comparison')):
            self.assertEqual(catalog._ratio('avengers', 'totoro', .78), 0.0)
            self.assertEqual(catalog._ratio('abc', 'abcdefghijkl', .78), 0.0)
        self.assertEqual(catalog._ratio('avenger', 'avengers', .78), difflib.SequenceMatcher(None, 'avenger', 'avengers').ratio())
        self.assertEqual(catalog._ratio('', '', .78), 1.0)

    def test_vocabulary_reads_tmdb_rows_only_and_is_refreshed_without_holding_a_search(self):
        tv_db.cache_set('tmdb_cache', '/trending/tv/week?language=en-US', {'results': [
            dict(id=66732, media_type='tv', name='Stranger Things', original_name='Stranger Things',
                 poster_path='/st.jpg', vote_count=17500, popularity=120.0),
            dict(id=7, media_type='tv', name='Strange Obscure', poster_path='/o.jpg', vote_count=3, popularity=1.0),
            dict(id=9, media_type='person', name='Tom Holland', popularity=60.0)]}, 3600)
        # The same table holds cue tables, probes and home snapshots: megabytes that name no title.
        for other in ('cues:probe:t:x', 'probe:t:x', 'home_snap:home', 'piece_len:x', 'search:3:all:x'):
            tv_db.cache_set('tmdb_cache', other, {'results': [dict(id=1, media_type='movie', title='NOT-TMDB',
                                                                   poster_path='/n.jpg', vote_count=999)]}, 3600)
        with patch.object(catalog.json, 'loads', wraps=json.loads) as loads:
            titles, people = catalog._catalog_vocab()
        self.assertEqual(loads.call_count, 1)
        self.assertEqual([(mt, tid, folded, sorted(words)) for mt, tid, folded, _, words, *_ in titles],
                         [('tv', 66732, 'stranger things', ['stranger', 'things'])])
        self.assertEqual(people, [('tom holland', ['tom', 'holland'], 'Tom Holland', 60.0)])
        found = catalog.search_catalog('stran')
        self.assertEqual([c['title'] for c in found['results']], ['Stranger Things'])
        self.assertEqual(catalog.search_catalog('tom h')['suggestions'][0]['text'], 'Tom Holland')

        # Ten minutes later a search still answers from the index it has, while one thread reads again.
        tv_db.cache_set('tmdb_cache', '/discover/movie?page=1', {'results': [
            dict(id=3, title='Strasbourg', poster_path='/s.jpg', vote_count=900, popularity=20.0)]}, 3600)
        entry = catalog._VOCAB_CACHE[str(tv_db.db_path())]
        entry['until'] = 0
        release_read, reading, readers = threading.Event(), threading.Event(), []
        read = catalog._read_vocab

        def slow_read():
            readers.append(threading.current_thread())
            reading.set()
            release_read.wait(5)
            return read()

        with patch.object(catalog, '_read_vocab', slow_read):
            self.assertEqual(len(catalog._catalog_vocab()[0]), 1)
            self.assertTrue(reading.wait(5))
            self.assertEqual(len(catalog._catalog_vocab()[0]), 1)  # Not held up, and no second reader.
            release_read.set()
            deadline = time.monotonic() + 5
            while len(catalog._catalog_vocab()[0]) == 1 and time.monotonic() < deadline:
                time.sleep(.01)
        self.assertEqual([t[2] for t in catalog._catalog_vocab()[0]], ['strasbourg', 'stranger things'])
        self.assertEqual((len(readers), threading.current_thread() in readers), (1, False))
        self.assertFalse(catalog._VOCAB_CACHE[str(tv_db.db_path())]['refreshing'])

    def test_api_stores_a_ranking_and_drops_expired_ones(self):
        tv_db.cache_set('tmdb_cache', 'search:3:all:old', {'entries': []}, -5)
        tv_db.cache_set('tmdb_cache', '/search/multi?query=old', {'results': []}, -5)
        self.answers['/search/multi'] = {'results': [film(81, 'Tenet')]}
        stored, persist = threading.Event(), catalog._search_persist

        def behind(ident, plan):
            persist(ident, plan)
            stored.set()

        with patch.object(catalog, '_search_persist', behind):
            self.assertEqual([c['id'] for c in catalog.search_catalog('tenet')['results']], [81])
            self.assertTrue(stored.wait(5))
        # Search rows are pruned at the next store. TMDB rows keep their week of stale fallback.
        self.assertEqual(self.stored(), ['search:3:all:tenet'])
        self.assertEqual(self.stored('/search/multi%'), ['/search/multi?query=old'])
        catalog._SEARCH_PLANS.clear()
        catalog.search_catalog('tenet')
        self.assertEqual(self.rank.call_count, 1)

    def test_search_route_keeps_its_response_schema_on_a_first_and_a_repeated_search(self):
        self.answers['/search/multi'] = {'results': [film(91, 'Barbie')]}
        for _ in range(2):
            response = self.client.get('/api/tv/search?q=barb&type=all')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(sorted(response.json), ['configured', 'has_more', 'next_page', 'ok', 'page', 'query', 'results', 'suggestions'])
            self.assertEqual((response.json['query'], response.json['results'][0]['title']), ('barb', 'Barbie'))
            self.assertEqual(response.json['suggestions'], [dict(kind='query', text='Barbie', label='Barbie')])
        self.assertEqual(self.rank.call_count, 1)
        trending = self.client.get('/api/tv/search?q=').json
        self.assertEqual((trending['results'], trending['suggestions'], self.rank.call_count), ([], [], 1))


class Connections(unittest.TestCase):
    def test_failed_initialization_closes_the_connection(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(core, 'STATE', Path(temp)):
            for module, open_db in [(tv_db, tv_db.tv_db)]:
                with patch.object(sqlite3, 'connect') as connect, \
                     patch.object(module, '_initialize', side_effect=sqlite3.OperationalError('locked')):
                    with self.assertRaises(sqlite3.OperationalError), open_db():
                        self.fail('initialization failed')
                    connect.return_value.close.assert_called_once()
