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
