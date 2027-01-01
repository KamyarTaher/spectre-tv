"""Filler episodes and scenes of an anime: two lists that must count alike, and a playback that never waits."""
import datetime
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import core, streamer, tv_catalog, tv_db, tv_fillers, tv_library, tv_routes
from server.config import LANGUAGE

ANIME = dict(name='Hero × School', original_name='ヒーロー', original_language='ja', genres=[dict(id=16)],
             seasons=[dict(season_number=n) for n in (0, 1, 2)], alternative_titles=dict(results=[]))
KINDS = ['manga_canon', 'filler', 'filler', 'mixed_canon/filler', 'manga_canon', 'filler']
DATES = [f'2020-01-{d:02}' for d in (1, 8, 15, 22, 29)] + ['2020-02-05']

EPISODES = [dict(season=1 + n // 3, episode=1 + n % 3, date=d) for n, d in enumerate(DATES)]


def page(dates=DATES, kinds=KINDS):
    return '<table>' + ''.join(
        f'<tr class="{kind} odd"><td class="Number">{n}</td><td class="Title"><a href="/x">It&#039;s {n}</a></td>'
        f'<td class="Date">{date}</td></tr>' for n, (kind, date) in enumerate(zip(kinds, dates), 1)) + '</table>'


def index(name='Hero x School (Hiro)', slug='hero-school'):
    others = ''.join(f'<li><a href="/shows/other-{n}">Other {n}</a></li>' for n in range(60))
    return f'{others}<li><a href="/shows/{slug}">{name}</a></li>'


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.raw = ANIME
        self.asked = []
        for target, name, value in ((core, 'STATE', self.root / 'state'), (tv_fillers, 'PAUSE', 0),
                                    (tv_catalog, 'tmdb_get', self.tmdb), (tv_fillers.requests, 'get', self.get)):
            mocked = patch.object(target, name, value)
            mocked.start()
            self.addCleanup(mocked.stop)
        self.pages = {'': index(), '/hero-school': page()}

    def tmdb(self, path, params=None, ttl=0):
        if '/season/' not in path:
            return self.raw
        first = 3 * (int(path.rsplit('/', 1)[1]) - 1)
        name = 'Quite another' if first else 'Name'
        return dict(episodes=[dict(episode_number=n + 1, air_date=DATES[first + n], name=f'{name} {first + n + 1}')
                              for n in range(3)])

    def get(self, url, **_):
        self.asked.append(url)
        answer = self.pages[url.removeprefix(tv_fillers.GUIDE)]
        if isinstance(answer, Exception):
            raise answer
        return Mock(text=answer)

    def labels(self):
        tv_fillers.warm(7, wait=10)
        return tv_fillers.cached(7).get('kinds', {})


class Episodes(Fixture):
    def test_the_running_number_becomes_season_and_episode(self):
        self.assertEqual(self.labels(), {'1:2': 'full', '1:3': 'full', '2:1': 'half', '2:3': 'full'})
        self.assertEqual(tv_fillers.cached(7)['numbers']['2:1'], 4)
        self.assertEqual(tv_fillers.parse(page())[2], ('full', '2020-01-08', "It's 2"))
        tv_fillers.warm(7, wait=10)
        self.assertEqual(len(self.asked), 2, 'asked once a week')

    def test_a_list_that_counts_differently_labels_nothing(self):
        self.pages['/hero-school'] = page(dates=[f'2011-0{m}-01' for m in range(1, 7)])
        self.assertEqual(self.labels(), {})

    def test_a_wrong_date_between_two_right_ones_does_no_harm(self):
        for wrong in ('2009-01-01', ''):
            guide = tv_fillers.parse(page(dates=[*DATES[:2], wrong, *DATES[3:]]))
            self.assertEqual(tv_fillers.label(EPISODES, guide)['kinds'],
                             {'1:2': 'full', '1:3': 'full', '2:1': 'half', '2:3': 'full'})

    def test_nothing_is_known_after_the_two_lists_part(self):
        weeks = [(datetime.date(2020, 1, 1) + datetime.timedelta(weeks=n)).isoformat() for n in range(30)]
        episodes = [dict(season=1, episode=n + 1, date=d) for n, d in enumerate(weeks)]
        guide = {n: ('full', d, '') for n, d in enumerate([*weeks[:26], 'recap', *weeks[26:]], 1)}
        self.assertEqual(len(tv_fillers.label(episodes, guide)['kinds']), 26)

    def test_lists_almost_without_dates_prove_nothing(self):
        guide = tv_fillers.parse(page(dates=[DATES[0], '', '', '', '', '']))
        self.assertEqual(tv_fillers.label(EPISODES, guide), {})

    def test_an_empty_page_does_not_end_the_search(self):
        self.pages[''] = index('Hero x School (OVA)', 'hero-ova') + index('Hero x School (2020)')
        self.pages['/hero-ova'] = '<table></table>'
        self.assertEqual(self.labels()['1:2'], 'full')

    def test_two_series_of_the_same_name_are_told_apart_by_their_dates(self):
        self.pages[''] = index('Hero x School (1999)', 'hero-old') + index('Hero x School (2020)')
        self.pages['/hero-old'] = page(dates=[f'1999-0{m}-01' for m in range(1, 7)])
        self.assertEqual(self.labels()['1:2'], 'full')

    def test_only_an_anime_is_looked_up(self):
        for other in (dict(original_language='en'), dict(genres=[dict(id=18)])):
            tv_db.cache_set('tmdb_cache', 'fillers:7', {}, -1)
            self.raw = dict(ANIME, **other)
            self.assertEqual(self.labels(), {})
        self.assertEqual(self.asked, [])

    def test_an_unreachable_guide_keeps_what_was_known(self):
        self.labels()
        with tv_db.tv_db() as c:
            c.execute('UPDATE tmdb_cache SET expires_at=?', (time.time() - 1,))
        self.pages[''] = ConnectionError()
        self.assertEqual(self.labels()['1:2'], 'full')

    def test_a_background_task_waits_for_the_refresh_of_an_old_answer(self):
        tv_db.cache_set('tmdb_cache', 'fillers:7', {}, -1)
        self.assertEqual(self.labels()['1:2'], 'full')

    def test_the_first_season_does_not_wait_and_the_page_can_read_just_the_labels_later(self):
        path = tv_catalog._tmdb_cache_key('/tv/7', tv_catalog._DETAIL_TMDB_PARAMS)
        tv_db.cache_set('tmdb_cache', path, ANIME, -5)
        app = Flask(__name__)
        app.register_blueprint(tv_routes.tv_bp)
        client = app.test_client()
        gate = threading.Event()
        refresh = tv_fillers._refresh

        def slow(tid):
            gate.wait(5)
            refresh(tid)

        with patch.object(tv_fillers, '_refresh', side_effect=slow) as lookup, \
                patch.object(tv_db, 'get_secret', return_value='key'), \
                patch.object(tv_catalog, '_get_live_downloads', return_value=({}, [])):
            try:
                began = time.monotonic()
                for n in (1, 2, 1):
                    season = client.get(f'/api/tv/season/7/{n}').get_json()['season']
                    self.assertTrue(season['fillers_pending'])
                    self.assertEqual([e['filler'] for e in season['episodes']], [None] * 3)
                self.assertIsNone(client.get('/api/tv/fillers/7').get_json()['kinds'])
                self.assertLess(time.monotonic() - began, 1)
            finally:
                gate.set()
                tv_fillers.warm(7, wait=5)
            lookup.assert_called_once_with(7)
        self.assertEqual(client.get('/api/tv/fillers/7').get_json()['kinds'],
                         {'1:2': 'full', '1:3': 'full', '2:1': 'half', '2:3': 'full'})
        tv_db.cache_set('tmdb_cache', 'fillers:7', {}, 60)
        self.assertEqual(client.get('/api/tv/fillers/7').get_json()['kinds'], {})
        self.assertEqual(len(self.asked), 2)

    def test_all_processes_together_keep_the_delay_of_the_guide(self):
        # The times the delay is counted from, not those of the requests: the note is written to disk in between, and a
        # slow write would move one request closer to the next.
        asked, note = [], tv_db.kv_set
        with patch.object(tv_fillers, 'PAUSE', .2), \
                patch.object(tv_db, 'kv_set', side_effect=lambda key, value: asked.append(value) or note(key, value)), \
                patch.object(tv_fillers.requests, 'get', return_value=Mock(text='')) as get:
            jobs = [threading.Thread(target=tv_fillers._page, args=('x',)) for _ in range(3)]
            for job in jobs:
                job.start()
            for job in jobs:
                job.join()
        self.assertEqual((len(asked), get.call_count), (3, 3))
        self.assertTrue(all(b - a >= .19 for a, b in zip(asked, asked[1:])), asked)

    def test_a_guide_that_is_down_is_not_asked_for_every_series(self):
        self.pages[''] = ConnectionError()
        for tid in (7, 8, 9):
            tv_fillers.warm(tid, wait=5)
            self.assertEqual(tv_fillers.cached(tid), {})
        self.assertEqual(len(self.asked), 1)

    def test_the_season_of_an_anime_opened_from_the_search_carries_the_labels(self):
        self.labels()
        path = tv_catalog._tmdb_cache_key('/tv/7', tv_catalog._DETAIL_TMDB_PARAMS)
        tv_db.cache_set('tmdb_cache', path, ANIME, -5)
        with patch.object(tv_db, 'get_secret', return_value='key'), patch.object(tv_catalog, '_get_live_downloads', return_value=({}, [])):
            season = tv_catalog.get_season_episodes(7, 1)
        self.assertFalse(season['fillers_pending'])
        self.assertEqual([e['filler'] for e in season['episodes']], [None, 'full', 'full'])

    def test_a_series_that_is_no_anime_never_waits(self):
        tv_db.cache_set('tmdb_cache', f'/tv/7?language={LANGUAGE}', dict(ANIME, original_language='en'), 60)
        with patch.object(tv_catalog, '_get_live_downloads', return_value=({}, [])), \
                patch.object(tv_fillers, 'warm') as warm:
            self.assertFalse(tv_catalog.get_season_episodes(7, 1)['fillers_pending'])
        warm.assert_not_called()

    def test_the_story_goes_on_after_every_filler_in_a_row(self):
        labels = dict(kinds={'1:2': 'full', '1:3': 'full', '2:1': 'half'})
        follow = {(1, 1): (1, 2), (1, 2): (1, 3), (1, 3): (2, 1)}

        def following(key):
            after = follow.get(key[2:])
            return after and dict(season=after[0], episode=after[1])
        self.assertEqual(tv_fillers.next_story(('tv', 7, 1, 1), labels, following=following), dict(season=2, episode=1))
        del follow[1, 3]
        self.assertIsNone(tv_fillers.next_story(('tv', 7, 1, 1), labels, following=following))


class Scenes(Fixture):
    def test_a_scene_after_credits_is_different_from_a_preview(self):
        stamps = [(1300, 'Credits'), (1390, 'Canon'), (1410, 'Preview')]
        self.assertEqual(tv_fillers.ending(stamps, 1440), dict(start=1300, end=1390, scene_end=1410, preview_start=1410))
        self.assertEqual(tv_fillers.ending(stamps[::2], 1440), dict(start=1300, end=1410, preview_start=1410))
        self.assertIsNone(tv_fillers.ending([(1400, 'Preview'), (1410, 'Canon')], 1440))
        self.assertIsNone(tv_fillers.ending([(1300, 'Credits'), (1390, 'Unknown')], 1440))
        self.assertTrue(tv_fillers.ending([(1300, 'Mixed Credits')], 1440)['mixed'])
        self.MARKS = stamps
        self.posted = []
        with patch.object(tv_fillers.requests, 'post', self.post):
            data = tv_fillers.scenes(7, 1, 1, 1)
        self.assertEqual(data['scenes'], [])
        self.assertEqual(data['ending']['scene_end'], 1410)

    MARKS = [(0, 'Branding'), (15, 'Intro'), (105, 'Canon'), (200, 'Filler'), (300, 'Transition'), (310, 'Filler'),
             (500, 'Canon'), (900, 'Filler'), (910, 'Canon'), (1000, 'Filler'), (1300, 'Credits'), (1390, 'Filler')]

    def test_a_scene_runs_through_the_break_and_stops_at_the_story_and_the_credits(self):
        self.assertEqual(tv_fillers.runs(self.MARKS, 1440), [[200, 500], [1000, 1300]])

    def post(self, url, json, **_):
        self.posted.append(json['variables'])
        if 's' in json['variables']:
            data = dict(searchShows=[dict(id='a', name='Hero x School'), dict(id='b', name='Hero x School 2')])
        else:
            data = dict(findEpisodesByShowId=[
                dict(number='1', absoluteNumber='1', name='Name 1!', baseDuration=1440,
                     timestamps=[dict(at=a, type=dict(name=k)) for a, k in self.MARKS]),
                dict(number='2', absoluteNumber='2', name='Name 2', baseDuration=1440, timestamps=[])])
        return Mock(**{'json.return_value': dict(data=data)})

    def test_the_marks_belong_to_the_episode_of_that_number_and_title(self):
        self.posted = []
        with patch.object(tv_fillers.requests, 'post', self.post):
            marked = tv_fillers.scenes(7, 1, 1, 1)
            self.assertEqual(marked, dict(duration=1440, scenes=[[200, 500], [1000, 1300]]))
            self.assertIsNone(tv_fillers.scenes(7, 1, 2, 2), 'almost the same title')
            self.assertIsNone(tv_fillers.scenes(7, 2, 2, 1), 'the same number in a remake')
        self.assertEqual(self.posted, [dict(s='Hero × School'), dict(i='a')], 'asked once, for the series of that very name')
        self.assertEqual(tv_fillers.fitting(marked, 1441)[0], dict(start=200, end=500))
        self.assertEqual(tv_fillers.fitting(marked, 1420), [], 'another cut has the story elsewhere')
        self.assertEqual(tv_fillers.fitting(None, 1440), [])
        for duration in (None, 0, '1440', float('nan')):
            self.assertEqual(tv_fillers.fitting(dict(marked, duration=duration), 1440), [])

    def test_marks_that_say_too_little_are_left_out(self):
        marks = [dict(at=0, type=dict(name='Filler')), dict(at=300, type=dict(name='Canon'))]
        whole = dict(number='1', absoluteNumber='25', name='Name 1', baseDuration=1440, timestamps=marks)
        for change in (dict(baseDuration=None), dict(name=''), dict(name='Episode 1'), dict(timestamps=None),
                       dict(timestamps=marks + [dict(at=120, type=None)]), dict(timestamps=[None]), {}):
            answers = [[dict(id='a', name='Hero x School')], [dict(whole, **change)]]
            with patch.object(tv_fillers, '_ask', side_effect=answers):
                self.assertEqual(len(tv_fillers._marked('Hero x School')), 0 if change else 1)
        with patch.object(tv_fillers, '_marked', return_value=[['name 1', '25', 1440, [[0, 300]]]]):
            self.assertIsNone(tv_fillers.scenes(7, 1, 1, 1), 'the first of season two is not the first of all')

    def test_an_answer_without_data_is_not_asked_for_again_at_every_episode(self):
        with patch.object(tv_fillers.requests, 'post', return_value=Mock(**{'json.return_value': dict(data=None)})) as post:
            for episode in (1, 2, 3):
                self.assertIsNone(tv_fillers.scenes(7, 1, episode, episode))
        post.assert_called_once()

    def play(self, key, following, **body):
        tv_db.cache_set('tmdb_cache', f'/tv/7?language={LANGUAGE}', ANIME, 60)
        tv_db.cache_set('tmdb_cache', 'fillers:7', dict(kinds={'1:2': 'full', '1:3': 'full'}, numbers={}), 3600)
        with patch.object(tv_library, 'next_episode', side_effect=following):
            s = streamer.Session(self.root, ('tv', 7, *key), streamer.Video(), body)
            s.load_fillers()
        s.probed.set()
        s.media.duration, s.media.play = 1440, dict(mode='A')
        return s

    def test_the_player_hears_of_the_labels_and_of_the_next_story(self):
        s = self.play((1, 2), lambda key, fetch=False: dict(season=1, episode=key[3] + 1))
        play = s.snapshot()['play']
        self.assertEqual((play['filler'], play['next_story'], play['next']['filler']),
                         ('full', dict(season=1, episode=4), 'full'))
        self.assertNotIn('fillers', play['segments'])
        s.filler_scenes = dict(duration=1440, scenes=[[200, 500]])
        self.assertEqual(s.snapshot()['play']['segments']['fillers'], [dict(start=200, end=500)])

    def test_a_series_that_ends_on_a_filler_keeps_its_labels(self):
        def following(key, fetch=False):
            if key[3] == 3:
                raise RuntimeError('404')
            return dict(season=1, episode=key[3] + 1)
        play = self.play((1, 2), following).snapshot()['play']
        self.assertEqual((play['filler'], play['next_story']), ('full', None))

    def test_a_film_held_ready_looks_nothing_up(self):
        film = self.root / 'x.mkv'
        film.write_bytes(b'film')
        for hold, calls in ((True, 0), (False, 1)):
            s = streamer.Session(self.root, ('tv', 7, 1, 2), streamer.Video(path=film), dict(hold=hold))
            with patch.object(s, 'load_fillers') as load, patch.object(s, 'load_segments'), \
                    patch.object(s.media, 'probe'), patch.object(tv_library, 'next_episode', return_value=None):
                s.prepare(None, 0)
                s.probed.wait(5)
            self.assertEqual(load.call_count, calls)


if __name__ == '__main__':
    unittest.main()
