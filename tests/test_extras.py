"""What comes with a film: listed on its page, played apart, and never taken for the film."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from server import streamer, tv_library
from server.app import create_app
from server.config import Settings
from server.sources import LocalFolderSource
from server.sources.local import extra_of

TMDB = 603
FOLDER = 'Movies/Film (2014) {tmdb-603}/'


class Extras(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.enterContext(patch.dict(os.environ, SPECTRE_TORRENTS_DIR='', SPECTRE_ALLOWED_HOSTS='', SPECTRE_SPOTLIGHTS_ENABLED='0'))
        self.film = self.file(FOLDER + 'Film (2014).mkv')
        self.making = self.file(FOLDER + 'Extras/Making of.mkv')
        self.door = self.file(FOLDER + 'Deleted Scenes/S01E03 The door.mkv')
        self.file('Movies/Lonely (2001)-trailer.mkv')
        self.app = create_app(Settings(self.root / 'Movies', self.root / 'Series', self.root / 'data'), None)
        tv_library.scan(lookup=False)

    def file(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'x' * 10)
        return path

    def get(self, path):
        return self.app.test_client().get(path).get_json()

    def test_the_usual_names_of_extras_and_what_is_not_one(self):
        for name, extra in {
            'Film (2012)-trailer.mkv': ('Film (2012)', 'Trailer', ''),
            'Film (2012)/Film (2012)-behindthescenes.mkv': ('Film (2012)', 'Behind the scenes', ''),
            'Film (2012)/On the set-featurette.mkv': ('Film (2012)', 'On the set', ''),
            'Film (2012)/Extras/Archives/Vignettes.mkv': ('Film (2012)', 'Vignettes', 'Archives'),
            'Film (2012)/Deleted Scenes/The door.mkv': ('Film (2012)', 'The door', 'Deleted Scenes'),
            'Film.2012.BONUS.1080p/Making-of.mkv': ('Film.2012.1080p', 'Making-of', ''),
            'Film.2012.BONUS.1080p.mkv': ('Film.2012.1080p', 'Extras', ''),
            'Film (2012)/Film (2012).mkv': None, 'Extras (2005).mkv': None, 'Trailers/Film (2012).mkv': None,
            'Film.2012.BONUS.1080p/Film.2012.1080p.mkv': None, 'Bonus Track.mkv': None,
        }.items():
            self.assertEqual(extra_of(Path(name)), extra, name)

    def test_the_list_is_on_the_page_of_the_film_and_nowhere_else(self):
        self.assertTrue(self.get(f'/api/tv/detail/movie/{TMDB}')['item']['bonus'])
        items = self.get(f'/api/tv/bonus/{TMDB}')['items']
        self.assertEqual([(i['title'], i['section']) for i in items], [('Making of', ''), ('S01E03 The door', 'Deleted Scenes')])
        index = tv_library.index()
        self.assertEqual([(i['media_type'], i['title']) for i in index['items']], [('movie', 'Film')])
        self.assertEqual(tv_library.count_titles(), 1)
        self.assertEqual(self.get('/api/tv/bonus/9')['items'], [])

    def test_each_one_plays_and_resumes_apart_from_the_film(self):
        number = {i['title']: i['id'] for i in tv_library.film_extras(TMDB)}
        body = {'media_type': 'bonus', 'tmdb_id': TMDB, 'episode': number['Making of']}
        video = streamer.resolve(body)
        self.assertEqual((video.path, video.cut), (self.making, None))
        self.assertEqual(streamer.resolve({**body, 'episode': number['S01E03 The door']}).path, self.door)
        self.assertEqual(streamer.resolve({'media_type': 'movie', 'tmdb_id': TMDB}).path, self.film)
        with self.assertRaises(streamer.Problem):
            streamer.resolve({**body, 'episode': 5})
        with self.assertRaises(ValueError):
            streamer.resolve({'media_type': 'bonus', 'tmdb_id': TMDB})
        tv_library.save(('bonus', TMDB, 0, number['Making of']), 300, 1200)
        self.assertEqual(tv_library.progress(('movie', TMDB, 0, 0)), {})
        self.assertEqual([round(i['played_pct']) for i in tv_library.film_extras(TMDB)], [25, 0])
        self.assertEqual((tv_library.index()['resumes'], tv_library.index()['progress_targets']), ([], {}))
        self.assertEqual(tv_library.known_runtime(('bonus', TMDB, 0, number['S01E03 The door'])), 0)

    def test_a_better_copy_keeps_its_position_and_a_film_gone_takes_its_extras_off(self):
        before = [i['id'] for i in tv_library.film_extras(TMDB)]
        self.making.rename(self.making.with_suffix('.mp4'))
        tv_library.scan(lookup=False)
        self.assertEqual([i['id'] for i in tv_library.film_extras(TMDB)], before)
        self.film.unlink()
        tv_library.scan(lookup=False)
        self.assertEqual((tv_library.film_extras(TMDB), tv_library.count_titles()), ([], 0))
        self.assertEqual({e.media_type for e in LocalFolderSource(self.root / 'Movies', self.root / 'Series').scan()}, {'bonus'})


if __name__ == '__main__':
    unittest.main()
