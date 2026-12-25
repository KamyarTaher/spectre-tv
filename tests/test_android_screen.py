from pathlib import Path
import tempfile
import unittest
from server import tv_stream_media as media

STICK = {'webos': False, 'android': {'video': {'h264': 3840, 'hevc': 3840, 'hevc10': 3840, 'av1': 1920, 'vp9': 3840},
                                     'audio': ['aac', 'eac3', 'flac'], 'dolby': []}}

class AndroidScreenTests(unittest.TestCase):
    def test_lanes(self):
        box = media.screen_of(STICK)
        h264 = dict(codec_name='h264', pix_fmt='yuv420p', width=1920)
        hdr = dict(codec_name='hevc', profile='Main 10', width=3840)
        dv = lambda p: dict(hdr, side_data_list=[dict(dv_profile=p)])
        sound = lambda c: dict(codec=c)
        for video, audio, suffix, more, want in (
            (h264, 'aac', '.mkv', {}, 'A'), (hdr, 'eac3', '.mkv', {}, 'A'), (hdr, 'flac', '.mkv', {}, 'A'),
            (hdr, 'dts', '.mkv', {}, 'B'), (hdr, 'dts', '.mkv', dict(cues=False), 'C'),
            (dict(h264, pix_fmt='yuv420p10le'), 'aac', '.mkv', {}, 'C'),
            (dict(codec_name='av1', width=3840), 'aac', '.mkv', {}, 'C'),
            (dict(codec_name='av1', width=1920), 'aac', '.mkv', {}, 'A'),
            (dict(codec_name='vp9', profile='Profile 0', width=3840), 'aac', '.mkv', {}, 'A'),
            (dict(codec_name='vp9', profile='Profile 2', width=3840), 'aac', '.mkv', {}, 'C'),
            (dict(codec_name='vc1', width=1920), 'aac', '.mkv', {}, 'C'),
            (dict(hdr, profile='Rext'), 'aac', '.mkv', {}, 'C'),
            (dv(8), 'eac3', '.mkv', {}, 'A'), (dv(7), 'eac3', '.mkv', {}, 'B'), (dv(5), 'eac3', '.mkv', {}, 'C'),
            (hdr, 'eac3', '.mkv', dict(growing=True), 'B'), (hdr, 'eac3', '.mkv', dict(fits=False), 'C'),
        ):
            with self.subTest(video=video, audio=audio, more=more):
                self.assertEqual(media.choose_lane(video, sound(audio), suffix, box, **more), want)
        dolby = box._replace(dolby=frozenset({5, 7}))
        self.assertEqual(media.choose_lane(dv(5), sound('eac3'), '.mkv', dolby), 'A')
        self.assertEqual(media.choose_lane(dv(5), sound('eac3'), '.mkv', dolby, growing=True), 'C')
        small = box._replace(video={'h264': 1920, 'hevc': 1920})
        self.assertEqual(media.choose_lane(hdr, sound('aac'), '.mkv', small), 'C')
        self.assertEqual(media.choose_lane(hdr, sound('aac'), '.mkv', None), 'C')
        deep = box._replace(video={'vp9_10': 3840})
        self.assertEqual(media.choose_lane(dict(codec_name='vp9', profile='Profile 2', width=3840), sound('aac'), '.mkv', deep), 'A')

    def test_junk_is_a_browser(self):
        for told in (None, 1, [], {}, {'video': []}, {'video': {}, 'audio': 'aac'}):
            self.assertIsNone(media.screen_of({'android': told}))

    def test_a_width_of_nothing_is_no_ability(self):
        told = {'video': {'h264': 0, 'hevc': -1, 'vp9': True, 'av1': 1920}, 'audio': ['aac']}
        self.assertEqual(media.screen_of({'android': told}).video, {'av1': 1920})

    def test_the_player_learns_how_many_soundtracks_the_file_has(self):
        # A sound FFprobe has no name for still counts in the numbers of the others.
        streams = [dict(codec_type='video', codec_name='h264', pix_fmt='yuv420p', width=1920),
                   *(dict(codec_type='audio', codec_name='aac', tags={'language': code}) for code in ('eng', 'fre')),
                   dict(codec_type='audio')]
        info = dict(format=dict(duration=60), streams=streams)
        with tempfile.TemporaryDirectory() as folder:
            m = media.Media(Path(folder), 'sid', False)
            m.set_caps(STICK)
            m.suffix, m.url = '.mp4', 'film.mp4'
            play = m.select(0, m._adopt(info, media.inspect(info)), None)
        self.assertEqual((play['mode'], len(play['audio']), play['audio_count']), ('A', 2, 3))

if __name__ == '__main__':
    unittest.main()
