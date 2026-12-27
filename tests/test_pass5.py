"""Chapter timing, next episodes and saved tracks."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from server import core
from server import streamer
from server import tv_catalog
from server import tv_db
from server import tv_library
from server import tv_segments
from server import tv_stream_media as media

DAY = 86400


def response(value):
    return Mock(**{'json.return_value': value, 'status_code': 200})


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.enterContext(patch.object(core, 'STATE', self.root/'state'))
        self.enterContext(patch.object(tv_db, 'get_secret', return_value=''))


class Player(Fixture):
    def test_movie_credits_use_the_movie_api_and_never_offer_a_late_intro(self):
        data = dict(imdb_id='tt1234567', is_movie=True, media_type='movie', season=0, episode=0,
                    intro=dict(start_sec=1650, end_sec=1700), outro=dict(start_sec=1600, end_sec=1750),
                    post_credits=dict(start_sec=1750, end_sec=1800))
        key = ('movie', 7, 0, 0)
        session = streamer.Session(self.root, key, streamer.Video(), dict(imdb_id='tt1234567'))
        with patch.object(tv_segments.requests, 'get', return_value=response(data)) as get:
            session.load_segments()
            session.load_segments()
            get.assert_called_once()
            self.assertEqual(get.call_args.kwargs['params'], dict(imdb_id='tt1234567', is_movie='true'))
            self.assertEqual(tv_segments.introdb('tt1234567', 1, 1), {}, 'not a TV episode')
        session.probed.set()
        session.media.duration, session.media.play = 1800, dict(mode='A')
        marks = session.snapshot()['play']['segments']
        self.assertNotIn('intro', marks)
        self.assertEqual(marks['post_credit_scenes'][0]['seek_from'], 1600)
        self.assertEqual(tv_segments.merge({}, session.remote_segments, 1910), {}, 'another cut')
        session.save(dict(pos=1780))
        self.assertFalse(tv_library.progress(key)['played'])
        session.save(dict(pos=1800, ended=True))
        self.assertTrue(tv_library.progress(key)['played'])

    def test_the_files_own_credits_can_have_several_scenes(self):
        names = [('ED', 1700, 1730), ('Mid-Credits Scene', 1730, 1750),
                 ('Credits', 1750, 1780), ('Scène post-générique', 1780, 1795),
                 ('After Credits', 1781, 1799), ('Stinger', 18, 23)]
        chapters = tv_segments.chapters([dict(tags=dict(title=n), start_time=a, end_time=b)
                                         for n, a, b in reversed(names)], 1800)
        other = dict(post_credits=dict(start_sec=1710, end_sec=1720))
        for _ in range(2):
            scenes = tv_segments.merge(chapters, other, 1800)['post_credit_scenes']
            self.assertEqual([(s['seek_from'], s['start'], s['end']) for s in scenes],
                             [(1700, 1730, 1750), (1750, 1780, 1799)])
        self.assertNotIn('seek_from', chapters['post_credit_scenes'][0])
        self.assertEqual(len(chapters['post_credit_scenes']), 3)

    def test_a_marked_ending_leaves_a_tail_and_guesses_never_jump(self):
        remote = dict(outro=dict(start_sec=1300, end_sec=1390))
        marks = tv_segments.merge({}, remote, 1440)
        self.assertEqual(marks['post_credit_scenes'], [dict(start=1390, end=1440, tail=True, seek_from=1300)])
        for marker in (dict(guess=True), dict(confidence=.4)):
            local = dict(outro=dict(start=1300, end=1390, **marker))
            self.assertNotIn('seek_from', tv_segments.merge(local, {}, 1440)['post_credit_scenes'][0])
        self.assertNotIn('post_credit_scenes', tv_segments.merge({}, dict(remote, no_outro=True), 1440))
        invalid = [None, {}, dict(start_sec=0, end_sec=105), dict(start_sec=1400, end_sec='NaN')]
        self.assertEqual(tv_segments.merge({}, dict(post_credits=invalid), 1440), {})

    def test_anime_credits_align_by_both_boundaries_and_runtime(self):
        remote = dict(outro=dict(start_sec=1291, end_sec=1381))
        after = dict(duration=1439, ending=dict(start=1300, end=1390, scene_end=1410, preview_start=1410))
        marks = tv_segments.merge({}, remote, 1430, after, episode=True)
        self.assertEqual(marks['preview']['start'], 1401)
        scene = marks['post_credit_scenes'][0]
        self.assertEqual((scene['seek_from'], scene['start'], scene['end']), (1291, 1381, 1401))
        local = dict(post_credit_scenes=[dict(start=1381, end=1400)])
        combined = tv_segments.merge(local, remote, 1430, after, episode=True)
        self.assertEqual((combined['post_credits']['end'], combined['preview']['start']), (1400, 1401))
        local['post_credit_scenes'][0]['end'] = 1410
        self.assertNotIn('preview', tv_segments.merge(local, remote, 1430, after, episode=True))
        key = ('tv', 7, 1, 2)
        s = streamer.Session(self.root, key, streamer.Video(), {})
        s.media.duration, s.media.play = 1430, dict(mode='A')
        s.remote_segments, s.filler_scenes = remote, after
        s.save(dict(pos=1390))
        self.assertEqual(tv_library.playback(tv_library.progress(key))['resume_ticks'], 1390 * tv_library.TICKS)
        s.save(dict(pos=1403))
        self.assertTrue(tv_library.progress(key)['played'])
        self.assertEqual(set(tv_segments.merge({}, remote, 1440, after, episode=True)), {'outro'}, 'different cut')
        preview = dict(duration=1439, ending=dict(start=1300, end=1390, preview_start=1390))
        marks = tv_segments.merge({}, remote, 1430, preview, episode=True)
        self.assertNotIn('post_credits', marks)
        self.assertEqual(marks['preview']['start'], 1381)
        mixed = dict(duration=1439, ending=dict(start=1300, end=1439, mixed=True))
        self.assertNotIn('seek_from', tv_segments.merge({}, remote, 1430, mixed, episode=True)['post_credits'])

    def test_previews_are_not_post_credit_scenes(self):
        for name in ('Ed Meets Max', 'A sneak preview of the city', 'Aperçu du quartier'):
            self.assertFalse(tv_segments.chapters([dict(tags=dict(title=name), start_time=1380, end_time=1410)], 1410))
        for name in ('Next Episode Preview', 'Dans le prochain épisode', '次回予告'):
            rows = [dict(tags=dict(title='ED'), start_time=1290, end_time=1380),
                    dict(tags=dict(title=name), start_time=1380, end_time=1410)]
            local = tv_segments.chapters(rows, 1410)
            episode = tv_segments.merge(local, {}, 1410, episode=True)
            self.assertEqual(set(episode), {'outro', 'preview'})
            self.assertEqual(episode['preview']['start'], 1380)
            self.assertNotIn('preview', tv_segments.merge(local, {}, 1410))
        self.assertEqual(set(tv_segments.merge({}, dict(outro=dict(start_sec=1290, end_sec=1380)),
                                               1410, episode=True)), {'outro'}, 'no offer for an unlabelled tail')

    def test_halfway_requires_complete_or_five_minutes_of_lead(self):
        key = ('tv', 7, 1, 1)
        s = streamer.Session(self.root, key, streamer.Video(), {})
        s.next = dict(season=1, episode=2, name='Two')
        s.media.duration = 1800
        s.pieces = Mock(complete=False, size=1800, prefix=1199)
        with patch.object(tv_library,'lookup', return_value=self.root/'two.mkv') as call, \
                patch.object(streamer.tv_thumbs, 'schedule') as schedule:
            for s.pos in (None, 899, 900):
                s.prefetch({})
            self.assertFalse(s.prefetched)
            s.pieces.prefix = 1200
            s.prefetch({})
            s.prefetch({})
            call.assert_called_once_with(('tv', 7, 1, 2))
            schedule.assert_called_once_with(self.root/'two.mkv')
            s.prefetched = False
            s.pieces = None
            s.prefs['prefetch'] = False
            s.prefetch({})
            self.assertFalse(s.prefetched)
            s.prefs['prefetch'] = True
            s.prefetch({})
            self.assertTrue(s.prefetched)

    def test_next_episode_metadata_excludes_unreleased(self):
        tv_db.cache_set('tmdb_cache','/tv/7/season/1?language=en-US',
                        {'episodes':[dict(episode_number=2,air_date='2999-01-01')]},300)
        self.assertIsNone(tv_library.next_episode(('tv',7,1,1)))

    def test_chapters_overrides_and_introdb_cache(self):
        raw = [dict(tags={'title':name}, start_time=str(a), end_time=str(b)) for name,a,b in
               [('Recap',0,35),('OP',35,122),('Chapter 03',122,1500),('End credits',1500,1602)]]
        local = tv_segments.chapters(raw, 1600)
        self.assertEqual({k:(m['start'],m['end']) for k,m in local.items()},
                         {'recap':(0,35),'intro':(35,122),'outro':(1500,1600)})
        data = dict(intro=dict(start_sec=33,end_sec=144,confidence=.92),
                    recap=dict(start_sec=0,end_sec=30),outro=dict(start_sec=1500,end_sec=1600),
                    post_credits=dict(start_sec=1570,end_sec=1580))
        with patch.object(tv_segments.requests, 'get', return_value=response(data)) as get:
            for _ in range(2):
                remote = tv_segments.introdb('tt1234567',1,2)
            get.assert_called_once()
            self.assertEqual(get.call_args.kwargs['params']['episode'], 2)
        merged = tv_segments.merge({'intro':local['intro']},remote,1600)
        self.assertEqual(merged['intro']['end'],122)
        self.assertEqual(merged['post_credits']['start'],1570)
        self.assertEqual(merged['outro']['start'],1500)
        self.assertEqual(merged['recap']['end'],30)
        with tv_db.tv_db() as c:
            expires = c.execute("SELECT expires_at FROM tmdb_cache WHERE cache_key LIKE 'introdb:%'").fetchone()[0]
            self.assertAlmostEqual(expires - time.time(), 30*DAY, delta=3)

    def test_probe_parses_mkv_and_uses_remembered_track(self):
        m = media.Media(self.root, 'session', False)
        tracks = [dict(codec_type='video',codec_name='h264',pix_fmt='yuv420p')]
        for code in ('fra', 'eng'):
            tracks.append(dict(codec_type='audio',codec_name='aac',tags={'language':code}))
        source = self.root / 'sample.mkv'
        source.write_bytes(b'test')
        m.preferences = {'audio':media.track_signature(media.track(tracks[2],1)), 'subtitle':{'off':True}}
        proc = Mock()
        import json
        data = dict(format=dict(duration=2000), streams=tracks, chapters=[
            dict(tags=dict(title='Previously on'), start_time='0.0', end_time='35.0'),
            dict(tags=dict(title='Opening Credits'), start_time='35', end_time='99'),
            dict(tags=dict(title='Ending'), start_time='1950', end_time='2000')])
        with patch.object(m, 'spawn', return_value=proc) as spawn, patch.object(media, 'terminate'), \
                patch.object(media, 'read_probe', return_value=json.dumps(data)):
            play = m.probe(str(source),'.mkv',None,0)
        self.assertIn('-show_chapters',spawn.call_args.args[0])
        self.assertEqual(play['audio_sel'],1)
        self.assertEqual(set(play['segments']),{'recap','intro','outro'})

    def test_missing_invalid_late_or_offline_markers(self):
        for start,end in ((-2,4),(0,1),(4,2),(15,20),('NaN',12),(None,9)):
            self.assertIsNone(tv_segments.window(start,end,10))
        with patch.object(tv_segments.requests,'get',side_effect=tv_segments.requests.Timeout):
            self.assertEqual(tv_segments.introdb('tt1234567',1,1),{})
        with patch.object(tv_segments.requests,'get',return_value=Mock(status_code=404)):
            self.assertEqual(tv_segments.introdb('tt1234567',1,2),{})
        s = streamer.Session(self.root, ('tv',7,1,1), streamer.Video(), {})
        s.probed.set()
        s.media.duration, s.media.play = 1800, dict(mode='A')
        self.assertEqual(s.snapshot()['play']['segments'], {})
        s.remote_segments = dict(intro=dict(start_sec=15,end_sec=90))
        self.assertEqual(s.snapshot()['play']['segments']['intro']['start'],15)

    def test_exact_series_tracks_survive_reordering_and_disabled_subs(self):
        s = streamer.Session(self.root, ('tv',7,1,1), streamer.Video(), {})
        s.media.audio = [dict(i=0, language='it'), dict(i=1, language='en')]
        s.media.subs = [dict(i=2, language='it', forced=False)]
        s.remember(dict(audio=1, sub=2, subtitle_size='large'))
        new = streamer.Session(self.root, ('tv',7,1,2), streamer.Video(), {})
        prefs = new.media.preferences
        self.assertEqual(media.remembered([dict(i=0, language='en'),dict(i=1, language='it')], prefs['audio'], 1), 0)
        self.assertEqual(media.remembered(s.media.subs, prefs['subtitle'], -1), 2)
        self.assertEqual(new.prefs['subtitle_size'],'large')
        self.assertFalse(tv_db.series_prefs(8))
        s.remember(dict(audio=0, sub=-1))
        self.assertEqual(media.remembered(s.media.subs, tv_db.series_prefs(7)['subtitle'], 2), -1)
        with self.assertRaises(ValueError):
            s.remember(dict(audio=75, sub=2))


    def test_personalized_rows_filter_and_boost_quality(self):
        ctx = dict(profile=dict(seeds=[(6,'movie',99,'Film','played')],disliked=set()),
                   library=dict(items=[],by_tmdb={('movie',5):{'title':'Local'}}))
        recs = [dict(id=i,poster_path='/poster',vote_count=votes,vote_average=rating,release_date=str(year))
                for i,(votes,rating,year) in enumerate([(119,9,2023),(300,5.99,2020),(120,7,1999),
                 (1500,7.5,1984),(200,7,2012),(200,7,2024),(400,6,2017),(500,8,2001),(120,6,2020)])]
        with patch.object(tv_catalog,'tmdb_get',return_value={'results':recs}), \
                patch.object(tv_catalog,'_normalize_tmdb_item',side_effect=lambda raw,*a,**kw:raw):
            recommended, because = tv_catalog._personalized_rows(ctx)
        for row in [recommended,*because]:
            self.assertEqual(row['items'][0]['id'],5)
            self.assertEqual({r['id'] for r in row['items']},set(range(3,9)))
        self.assertEqual(len(because),1)
