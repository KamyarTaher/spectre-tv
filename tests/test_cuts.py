"""The cuts of a film: read from names, offered on its page, opened and resumed as chosen."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from server import streamer, tv_cuts, tv_db, tv_library, tv_stream_media
from server.app import create_app
from server.config import Settings

TMDB = 603
FILM = ('movie', TMDB, 0, 0)
BODY = {'media_type': 'movie', 'tmdb_id': TMDB}


class Names(unittest.TestCase):
    def test_a_name_tells_its_cut_and_a_title_is_never_taken_for_one(self):
        for name, cut in {
            'X.Men.2014.THE.ROGUE.CUT.MULTI.VFF.1080p': 'rogue', 'X.Men.The.Rogue.Cut.2014.MULTI.VFF': 'rogue',
            'Saw.Directors.Cut.2004.VFF.1080p': 'director', 'Spawn.1997.DIRECTOR.S.CUT.MULTI': 'director',
            "Film (2010) Director's Cut": 'director', 'Dark.City.1998.DC.Hybrid.MULTi': 'director',
            'L.Exorciste.1973.EXTENDED.DC.MULTI': 'director', 'Riddick.2013.CUSTOM.UNRATED.DC.MULTI': 'director',
            'Harry.Potter.2001.MULTI.VF2.1080p.AC3.5.1.EXTENDED.x264': 'extended', 'Film.2010.Version.Longue.VFF': 'extended',
            'Dumb.1994.UNRATED.EXTENDED.MULTi': 'extended', 'American.Pie.1999.UNRATED.MULTI': 'unrated',
            'Mohicans.1992.REMASTERED.THEATRICAL.MULTI': 'cinema', 'Aliens.1986.Special.Edition.MULTI': 'special',
            'Mad.Max.Fury.Road.Black.And.Chrome.Edition.2017.MULTI': 'mono', 'Logan.2017.NOIR.EDITION.MULTI': 'mono',
            'Matrix.1999.BONUS.VOSTFR.480p': 'bonus', 'Film (1982) {edition-Final Cut}': 'final', 'Astro.Boy.Bonus.2009.MULTI': 'bonus', 'Film [BONUS] Année 1 [720p x265]': 'bonus',
        }.items():
            self.assertEqual(tv_cuts.tagged(name), cut, name)
        for name in ('Uncut.Gems.2019.MULTI', 'The.Cut.2014.MULTI', 'The.Final.Cut.2004.MULTI', 'DC.2026.VOSTFR',
                     'LEGO.DC.Comics.Super.Heros.2018.MULTI', 'Une.Aussi.Longue.Absence.1961.VFF', 'Blade.Runner.2049.2017.MULTI',
                     'The.Dark.Knight.Le.Chevalier.noir.2008.MULTI', 'Le.Guide.Pervers.Du.Cinema.2006.DOC', 'Film.2014.IMAX.MULTI',
                     'The.Thing.Collectors.Edition.1982.1982.MULTI', 'Bonus Track', 'Bonus Track 1080p', 'Film.2020.MULTI+BONUS.1080p', '', None):
            self.assertIsNone(tv_cuts.tagged(name), name)

    def test_two_names_for_the_long_version_make_one_choice_under_the_usual_name(self):
        ids = lambda *args, **kw: [c['id'] for c in tv_cuts.choices(*args, **kw)]
        self.assertEqual(ids([], ['extended', 'extended', 'director', 'cinema']), ['cinema', 'extended'])
        self.assertEqual(ids([], ['rogue', 'rogue', 'extended', 'cinema']), ['cinema', 'rogue'])
        self.assertEqual(ids([], ['director', 'final', 'extended', 'cinema']), ['cinema', 'director', 'final', 'extended'])
        self.assertEqual(ids([], ['cinema', 'mono', 'extended']), ['cinema', 'mono', 'extended'])
        self.assertEqual(tv_cuts.meant('extended', ['extended', 'director', 'cinema']), {'extended', 'director'})
        self.assertEqual(tv_cuts.meant('extended', ['director', 'cinema']), {'director'})
        self.assertEqual(tv_cuts.meant('cinema', ['director', 'extended']), set())

    def test_one_cut_is_no_choice_and_the_file_that_is_there_comes_first(self):
        self.assertEqual(tv_cuts.choices(['cinema'], ['cinema', 'bonus']), [])
        self.assertEqual(tv_cuts.choices([], []), [])
        two = tv_cuts.choices(['extended'], ['cinema'], ['cinema'])
        self.assertEqual([(c['id'], c['on_disk'], c['selected']) for c in two], [('cinema', False, False), ('extended', True, True)])
        self.assertEqual([c['label'] for c in two], ['Theatrical', 'Extended'])
        self.assertEqual([c['selected'] for c in tv_cuts.choices([], ['cinema', 'rogue'], [None, 'rogue'])], [False, True])


class Films(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.enterContext(patch.dict(os.environ, SPECTRE_TORRENTS_DIR='', SPECTRE_ALLOWED_HOSTS='', SPECTRE_SPOTLIGHTS_ENABLED='0'))
        self.long = self.file('Film (2014) {tmdb-603}/Film (2014) Extended.mkv', 30)
        self.usual = self.file('Film (2014) {tmdb-603}/Film (2014).mkv', 20)
        self.app = create_app(Settings(self.root / 'Movies', self.root / 'Series', self.root / 'data'), None)
        tv_library.scan(lookup=False)

    def file(self, name, size):
        path = self.root / 'Movies' / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'x' * size)
        return path

    def page(self):
        cuts = self.app.test_client().get(f'/api/tv/detail/movie/{TMDB}').get_json()['item']['cuts']
        return [(c['id'], c['on_disk'], c['selected']) for c in cuts]

    def test_the_page_offers_the_files_and_the_one_asked_for_opens(self):
        self.assertEqual(self.page(), [('cinema', True, False), ('extended', True, True)])
        for cut, path in ((None, self.long), ('extended', self.long), ('director', self.long), ('cinema', self.usual)):
            video = streamer.resolve({**BODY, 'cut': cut})
            self.assertEqual((video.path, video.cut), (path, 'cinema' if path == self.usual else 'extended'))
        with self.assertRaises(streamer.Problem):
            streamer.resolve({**BODY, 'cut': 'mono'})
        for wrong in ('bonus', '../x', 5):
            with self.assertRaises(ValueError):
                streamer.resolve({**BODY, 'cut': wrong})

    def test_each_cut_tells_its_length_once_it_was_played_and_never_a_guess(self):
        def lengths():
            cuts = self.app.test_client().get(f'/api/tv/detail/movie/{TMDB}').get_json()['item']['cuts']
            return {c['id']: c['runtime'] for c in cuts}

        def played(path, minutes, rate):
            info = {'streams': [{'codec_type': 'video', 'codec_name': 'h264', 'avg_frame_rate': rate},
                                {'codec_type': 'audio', 'codec_name': 'aac'}], 'format': {'duration': str(minutes * 60)}}
            tv_stream_media.save_probe(tv_stream_media.cue_cache_key(path), info)
        self.assertEqual(lengths(), {'cinema': None, 'extended': None})
        tv_db.cache_set('tmdb_cache', '/movie/603?language=en-US', {'runtime': 153}, 1000)
        played(self.long, 152.5, '25/1')            # Sped up: it says nothing about the cut.
        self.assertEqual(lengths(), {'cinema': 153, 'extended': None})
        played(self.long, 158.8, '24000/1001')
        played(self.usual, 152.3, '24000/1001')
        self.assertEqual(lengths(), {'cinema': 153, 'extended': 159})
        with tv_db.tv_db() as c:
            c.execute("DELETE FROM tmdb_cache WHERE cache_key LIKE 'probe:%'")
        self.assertEqual(lengths(), {'cinema': 153, 'extended': 159})

    def test_the_cut_watched_is_the_one_resumed(self):
        tv_library.save(FILM, 1800, 7200, cut='cinema')
        self.assertEqual(tv_library.lookup(FILM), self.usual)
        self.assertEqual(self.page(), [('cinema', True, True), ('extended', True, False)])
        self.assertEqual(streamer.resolve(BODY).cut, 'cinema')
        # A file that plays stays the one served, whatever is remembered meanwhile.
        self.assertEqual(tv_library.lookup(FILM, 'extended'), self.long)
        tv_library.save(FILM, 30, 7200, cut='extended')
        self.assertEqual(tv_library.watched_cut(FILM), 'cinema')

    def test_another_cut_goes_on_at_the_same_moment(self):
        moment = lambda cut: round(tv_library.same_moment(tv_library.progress(FILM), FILM, cut))
        tv_db.cache_set('tmdb_cache', '/movie/603?language=en-US', {'runtime': 120}, 1000)
        self.assertEqual(moment('cinema'), 0)
        tv_library.save(FILM, 4000, 9000, cut='extended')
        self.assertEqual((moment('extended'), moment('cinema')), (4000, 4000 * 7200 // 9000 - 60))
        tv_library.save(FILM, 4000, 7200, cut='cinema')
        self.assertEqual(moment('extended'), 3940)

    def test_three_long_cuts_are_three_choices_and_extras_are_none(self):
        director = self.file('Film (2014) {tmdb-603}/Film (2014) DC.mkv', 40)
        final = self.file('Film (2014) {tmdb-603}/Film (2014) {edition-Final Cut}.mkv', 50)
        self.file('Film (2014) {tmdb-603}/Film (2014) Bonus.mkv', 90)
        tv_library.scan(lookup=False)
        self.assertEqual([c[0] for c in self.page()], ['cinema', 'final', 'director', 'extended'])
        for cut, path in (('extended', self.long), ('director', director), ('final', final), (None, final)):
            self.assertEqual(streamer.resolve({**BODY, 'cut': cut}).path, path)

    def test_a_single_cut_is_no_choice(self):
        self.long.unlink()
        tv_library.scan(lookup=False)
        self.assertEqual(self.page(), [])
        self.assertEqual(streamer.resolve(BODY).path, self.usual)


if __name__ == '__main__':
    unittest.main()
