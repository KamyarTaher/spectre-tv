"""Local-only premiere publication, scheduling, catalog and authoring tests."""
import contextlib
import copy
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from server.config import Settings
from server import app
from server import core
import spotlight as cli
import spotlight_audio as audio
from server import tv_catalog as catalog
from server import tv_db
from server import tv_spotlights as spots


def campaign(**overrides):
    m = dict(schema_version=1, slug='event', enabled=True, media_type='tv', tmdb_id=44,
             starts_at='2025-12-10T01:00:00+01:00', ends_at='2099-12-11T00:00:00Z',
             priority=50, kicker='Premiere', countdown_to=None, placement='home-hero',
             entry='scene.js', style='scene.css', revision='123456abcdef',
             fallback_palette=dict(base='#000000', ambient='#0e0e0e', highlight='#ffbbcc'),
             audio=dict(src='theme.12345678.mp3', origin='source', gain=.25,
                        sample_rate=48000, loop_samples=1152000))
    return {**m, **overrides}


class Local(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "packages"
        self.root.mkdir()
        self.path = self.root / 'registry.json'
        self.use(patch.dict(os.environ, SPECTRE_SPOTLIGHTS_REGISTRY=str(self.path), SPECTRE_SPOTLIGHTS_ENABLED='1'))
        self.use(patch.object(cli, 'PACKAGES', self.root))
        self.app = app.create_app(Settings(self.root/'movies', self.root/'series', self.root.parent/'state'))
        self.use(patch.object(catalog, '_get_live_downloads', return_value=({}, [])))
        self.use(patch.object(tv_db, 'get_secret', return_value='configured'))
        self.http = self.use(patch.object(catalog, '_tmdb_session', side_effect=AssertionError('network')))
        self.write()

    def use(self, change):
        self.addCleanup(change.stop)
        return change.start()

    def write(self, *entries):
        cli.atomic(self.path, cli.encode(dict(version=1, spotlights=entries)))


class Registry(Local):
    def test_exact_boundaries_timezones_ties_and_future_clock(self):
        first = campaign(ends_at='2025-12-11T00:00:00Z')
        start, end = spots.validate_manifest(first, published=True)
        self.assertEqual(start, spots.instant('2025-12-09T19:00:00-05:00'))
        self.write(first)
        self.assertEqual(spots.select(start - 1)[1]['next_change_ms'], start * 1000)
        self.assertEqual(spots.select(start)[0], first)
        self.assertEqual(spots.select(end)[1]['next_change_ms'], end * 1000 + 1)
        self.assertEqual(spots.select(end + .001), (None, None))
        later = campaign(slug='later', starts_at='2025-12-10T00:01:00Z')
        self.write(first, later, dict(later, slug='alpha'), campaign(slug='max', priority=51,
                                                                       starts_at='2025-12-10T00:02:00Z'))
        self.assertEqual(spots.select(start)[0]['slug'], 'event')
        self.assertEqual(spots.select(start + 60)[0]['slug'], 'alpha')
        self.assertEqual(spots.select(start + 120)[0]['slug'], 'max')

    def test_reload_replacement_same_mtime_in_place_change_kill_and_invalid(self):
        self.write(campaign())
        stamp = self.path.stat().st_mtime_ns
        with patch.object(spots, 'read_json', wraps=spots.read_json) as read:
            spots.select()[0]['audio'].clear()
            self.assertTrue(spots.select()[0]['audio'])
            self.assertEqual(read.call_count, 1)
            self.write(campaign(slug='other'))
            os.utime(self.path, ns=(stamp, stamp))
            self.assertEqual(spots.select()[0]['slug'], 'other')
            self.path.write_text(self.path.read_text().replace('other', 'third'))
            os.utime(self.path, ns=(stamp + 10000000, stamp + 10000000))
            self.assertEqual(spots.select()[0]['slug'], 'third')
        with patch.dict(os.environ, SPECTRE_SPOTLIGHTS_ENABLED='0'):
            self.assertEqual(spots.select(), (None, None))
        self.write(campaign(), campaign())
        self.assertEqual(spots.select(), (None, None))
        for data in ('{', '[]', '{"version":1,"version":1,"spotlights":[]}', 'null'):
            self.path.write_text(data)
            self.assertEqual(spots.select(), (None, None))
        self.path.unlink()
        self.assertEqual(spots.select(), (None, None))

    def test_strict_schema(self):
        for bad in (dict(unknown=42), dict(enabled=1), dict(tmdb_id=True), dict(tmdb_id=0),
                    dict(priority=1001), dict(slug='../outside'), dict(entry='other.js'), dict(style='https://a'),
                    dict(starts_at='2026-01-01T00:00:00'), dict(countdown_to='2100-01-01T00:00Z'),
                    dict(ends_at='2025-12-10T00:00Z'), dict(audio=None), dict(kicker='x' * 37),
                    dict(kicker='<img>'), dict(fallback_palette={}), dict(revision='stale'),
                    dict(audio={**campaign()['audio'], 'src': '../theme.12345678.mp3'})):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                spots.validate_manifest(campaign(**bad), published=True)


class Catalog(Local):
    def test_warm_home_compacts_live_episode_preserves_first_shelf_and_snapshot(self):
        self.write(campaign())
        key = ('tv', 44)
        info = dict(season_number=2, episode_number=7, name='The sequel', resume_ticks=123456, played_pct=40)
        local = dict(by_tmdb={key: {'target': info}}, resumes=[(key, info)], items=[])
        self.use(patch.object(catalog.tv_library, 'index', return_value=local))
        card = dict(id=44, media_type='tv', title='The show')
        snapshot = dict(configured=dict(tmdb=True), hero=[card], rows=[dict(id='spectre-library', items=[card])])
        original = copy.deepcopy(snapshot)
        fp = catalog._home_fingerprint()
        tv_db.cache_set('tmdb_cache', 'home_snap:home', dict(data=snapshot, fp=fp, ts=time.time()), 3600)
        detail = dict(id=44, name='The show', images={'logos': [dict(iso_639_1='en', file_path='/test.png')]})
        tv_db.cache_set('tmdb_cache', catalog._tmdb_cache_key('/tv/44', catalog._DETAIL_TMDB_PARAMS), detail, 3600)
        with patch.object(catalog, 'tmdb_get') as remote:
            first = catalog.get_home(limit=1, offset=0)
            self.assertEqual(first['rows'][0]['id'], 'continue-watching')
            self.assertEqual(first['hero'][0], first['rows'][0]['items'][0])
            self.assertNotIn('logo', first['hero'][0])
            data = self.app.test_client().get('/api/tv/home?limit=1&offset=0').get_json()
            item = data['spotlight']['item']
            self.assertEqual((item['season_number'], item['episode_number'], item['resume_ticks']), (2, 7, 123456))
            self.assertEqual(item['logo'], 'https://image.tmdb.org/t/p/original/test.png')
            self.assertNotIn('play', item)
            more = self.app.test_client().get('/api/tv/home?limit=4&offset=1').get_json()
            for page in (more, catalog.slice_home(first, offset=1)):
                self.assertEqual(page['hero'], [])
                self.assertNotIn('spotlight', page)
                self.assertNotIn('spotlight_clock', page)
            remote.assert_not_called()
        self.http.assert_not_called()
        self.assertEqual(catalog._HOME_CACHE[str(tv_db.db_path()), 'home']['data'], original)
        self.assertEqual(tv_db.cache_get('tmdb_cache', 'home_snap:home')['data'], original)

    def test_off_shelf_cache_and_dislike(self):
        self.write(campaign())
        data = {'rows': [dict(items=[dict(id=44, media_type='movie', title='Wrong type')])]}
        raw = dict(id=44, name='Coming soon', first_air_date='2099-01-01', backdrop_path='/art.jpg')
        tv_db.cache_set('tmdb_cache', '/tv/44?language=en-US', raw, 300)
        with patch.object(catalog, '_schedule_spotlight') as schedule:
            item = catalog.home_spotlight(data)['spotlight']['item']
            self.assertEqual(item['title'], 'Coming soon')
            self.assertTrue(item['is_unreleased'])
            self.assertEqual(item['backdrop_hd'], 'https://image.tmdb.org/t/p/original/art.jpg')
            self.assertEqual(item['backdrop'], 'https://image.tmdb.org/t/p/w1280/art.jpg')
            schedule.assert_not_called()
            with patch.object(catalog, '_get_user_signals', return_value=({}, {('tv', 44): {'reaction': 'dislike'}})):
                self.assertNotIn('spotlight', catalog.home_spotlight(data))
        self.http.assert_not_called()

    def test_detail_premiere_uses_originals_only_for_matching_visible_title(self):
        self.write(campaign())
        client = self.app.test_client()
        base = 'https://image.tmdb.org/t/p/'
        card = dict(id=44, media_type='tv', title='The show', backdrop_hd=base + 'w1280/art.jpg',
                    logo=base + 'w500/logo.png', backdrop=base + 'w780/art.jpg')
        with patch.object(catalog, 'get_details', side_effect=lambda mt, tid: dict(card, media_type=mt, id=tid)):
            data = client.get('/api/tv/detail/tv/44').get_json()
            self.assertEqual(data['spotlight'], campaign())
            self.assertGreater(data['spotlight_clock']['next_change_ms'], data['spotlight_clock']['now_ms'])
            item = data['item']
            self.assertEqual(item['backdrop_hd'], base + 'original/art.jpg')
            self.assertEqual(item['backdrop'], base + 'w1280/art.jpg')
            self.assertEqual(item['logo'], base + 'original/logo.png')
            for path in ('tv/45', 'movie/44'):
                other = client.get('/api/tv/detail/' + path).get_json()
                self.assertIn('spotlight_clock', other)
                self.assertNotIn('spotlight', other)
                self.assertEqual(other['item']['backdrop_hd'], card['backdrop_hd'])
            card['reaction'] = 'dislike'
            disliked = client.get('/api/tv/detail/tv/44').get_json()
            self.assertNotIn('spotlight', disliked)
            self.assertEqual(disliked['item'], card)
        self.http.assert_not_called()

    def test_detail_clock_and_optional_metadata_failures_do_not_break_detail(self):
        self.write(campaign())
        card = dict(id=44, media_type='tv', title='A show', logo='https://example.org/t/p/w500/art.png')
        self.assertEqual(set(catalog.detail_spotlight('tv', 44, card, now=0)), {'spotlight_clock'})
        self.assertEqual(catalog.detail_spotlight('tv', 44, card, now=spots.instant(campaign()['ends_at']) + 1), {})
        with patch.dict(os.environ, SPECTRE_SPOTLIGHTS_ENABLED='0'):
            self.assertEqual(catalog.detail_spotlight('tv', 44, card), {})
        with patch.object(spots, 'select', side_effect=RuntimeError('registry')):
            self.assertEqual(catalog.detail_spotlight('tv', 44, card), {})
        with patch.object(catalog, 'get_details', return_value=card), \
                patch.object(catalog, 'detail_spotlight', side_effect=ValueError('bad data')):
            self.assertEqual(self.app.test_client().get('/api/tv/detail/tv/44').get_json(), dict(ok=True, item=card))
        catalog._upgrade_spotlight_art(card)
        self.assertEqual(card['logo'], 'https://example.org/t/p/w500/art.png')
        card.update(logo='https://image.tmdb.org/t/p/w500/vector.svg', backdrop_path='/card.jpg')
        catalog._upgrade_spotlight_art(card)
        self.assertEqual(card['logo'], 'https://image.tmdb.org/t/p/original/vector.png')
        self.assertEqual(card['backdrop_hd'], 'https://image.tmdb.org/t/p/original/card.jpg')

    def test_cold_miss_deduplicates_without_blocking_and_catalog_yields_to_player(self):
        self.write(campaign())
        with patch.object(catalog.threading, 'Thread') as thread:
            for _ in range(2):
                event = catalog.home_spotlight({'rows': []})
                self.assertNotIn('spotlight', event)
                clock = event['spotlight_clock']
                self.assertEqual(clock['next_change_ms'] - clock['now_ms'], 30000)
            thread.assert_called_once()
            with patch.object(core, 'stream_active', return_value=True):
                thread.call_args.kwargs['target']()
                self.assertEqual(catalog.warm_home_snapshots(), 0)
        self.http.assert_not_called()
        with patch.object(core, 'stream_active', return_value=False), \
                patch.object(catalog, '_refresh_home', return_value=({}, True)), \
                patch.object(catalog, 'detail_metadata') as warm:
            self.assertEqual(catalog.warm_home_snapshots(), 3)
            warm.assert_called_once_with('tv', 44)

    def test_normal_days_tabs_and_decorator_failure(self):
        base = dict(rows=[], hero=[])
        with patch.object(catalog, '_browse_snapshot', return_value=base):
            self.assertIs(catalog.get_home(), base)
            with patch.object(catalog, 'home_spotlight', side_effect=ValueError('bad metadata')) as decorate:
                for tab in ('movies', 'series', 'mylist'):
                    self.assertIs(catalog.get_home(tab), base)
                decorate.assert_not_called()
                self.assertEqual(self.app.test_client().get('/api/tv/home').status_code, 200)

    def test_radar_includes_zero_vote_premiere_and_distinct_types(self):
        day = (dt.date.today() + dt.timedelta(days=38)).isoformat()
        tv_db.cache_set('tmdb_cache', '/trending/tv/day?language=en-US',
                        dict(results=[dict(id=4, name='Series', vote_count=0, first_air_date=day)]), 60)
        tv_db.cache_set('tmdb_cache', '/tv/8?language=en-US',
                        dict(id=8, name='Retour', next_episode_to_air=dict(air_date=day, episode_number=1,
                                                                            season_number=2)), 60)
        tv_db.cache_set('tmdb_cache', '/movie/7?language=en-US', dict(id=7, title='Film'), 60)
        tv_db.cache_set('tmdb_cache', '/movie/7/release_dates?', dict(results=[
            dict(iso_3166_1='US', release_dates=[dict(type=i, release_date=day) for i in (3, 4)])]), 60)
        result = self.app.test_client().get('/api/tv/spotlights/radar?days=45').get_json()
        self.assertEqual({r['event'] for r in result['candidates']},
                         {'theatrical', 'digital', 'new-series', 'returning-season'})
        self.http.assert_not_called()


class Authoring(Local):
    def command(self, args, code=0):
        log = io.StringIO()
        with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            result = cli.main(args)
        self.assertEqual(result, code, log.getvalue())
        return log.getvalue()

    def draft(self, slug='new-event', code=0):
        self.command(['new', slug, '--type', 'movie', '--id', '42', '--start', '2026-01-01T00:00:00Z',
                      '--end', '2026-02-01T00:00:00Z', '--countdown', '2026-01-22T15:00:00Z'], code)
        return self.root / slug

    def test_only_bare_disabled_stub_and_atomic_empty_registry(self):
        folder = self.draft()
        self.assertEqual({p.name for p in folder.iterdir()}, {'manifest.json', 'scene.js', 'scene.css'})
        self.assertFalse(json.loads((folder / 'manifest.json').read_text())['enabled'])
        self.command(['validate'])
        self.command(['build-registry'])
        self.assertEqual(json.loads(self.path.read_text()), dict(version=1, spotlights=[]))
        self.command(['validate', '../bad'], 1)
        self.command(['validate', 'missing'], 1)
        self.draft(code=1)
        self.command(['new', 'x', '--type', 'tv', '--id', '1', '--start', 'bad', '--end', 'bad'], 1)
        self.assertFalse((self.root / 'x').exists())

    def test_nested_css_escaped_selectors_keyframes_and_paths(self):
        sheet = self.draft() / 'scene.css'
        for css in ('.a{transition-duration:1s}', '.a{transition:all 1s}', '.a{transition-property:opacity,width}',
                    '@media screen {.a{transition:opacity .3s, color 1s}}',
                    '.a{-webkit-backdrop-filter:blur(9px)}', r'.a:h\61 s(*){}', '.a{pointer-events:auto!important}',
                    '@-webkit-keyframes a { from { left: 1px } }', '@keyframes b {to{filter:blur(1px)}}',
                    '.a {background:url(../x)}', '@import "other.css";', '.a {transition:var(--x)}'):
            with self.subTest(css=css):
                sheet.write_text(css)
                self.command(['validate', 'new-event'], 1)
        sheet.write_text('.a {transition: transform 1s cubic-bezier(.1, .2, .3, 1), opacity .2s}')
        self.command(['validate'])

    def test_bad_files_and_dates_leave_registry_untouched(self):
        folder = self.draft()
        script = folder / 'scene.js'
        original = script.read_text()
        registry = self.path.read_bytes()
        for source in ('export function', 'export function mount(){return {pause(){},resume(){}}}',
                       original.replace('resume() {}', 'resume() {throw Error()}'),
                       original + ' // api_key="example"', 'x' * 49153, 'import "../elsewhere.js";' + original):
            script.write_text(source)
            self.command(['build-registry'], 1)
            self.assertEqual(self.path.read_bytes(), registry)
        script.write_text(original)
        sheet = folder / 'scene.css'
        sheet.write_bytes(b' ' * 16385)
        self.command(['validate'], 1)
        sheet.unlink()
        sheet.symlink_to(script)
        self.command(['validate'], 1)
        sheet.unlink()
        sheet.write_text('/*draft*/')
        path = folder / 'manifest.json'
        m = json.loads(path.read_text())
        for bad in (dict(slug='wrong'), dict(ends_at=m['starts_at']), dict(enabled=True), dict(extra=True)):
            path.write_text(json.dumps({**m, **bad}))
            self.command(['validate'], 1)

    def test_validator_exercises_both_stages_and_one_mobile_layer_limit(self):
        script = self.draft() / 'scene.js'
        scene = """export function mount(ctx) {
          if (!['home', 'detail'].includes(ctx.surface) || ctx.overCanvas === ctx.canvas) throw Error();
          const brush = ctx.overCanvas.getContext('2d');
          ctx.onResize((size, over) => {
            if (ctx.overSize.width !== over.width || ctx.overCanvas.height !== over.height) throw Error();
          });
          ctx.onFrame(() => brush.fillRect(ctx.pointer.x, ctx.pointer.y, 1, 1));
          ctx.root.layer('light');
          ctx.root.layer('edge', {over: true});
          return {pause() {}, resume() {}, dispose};
        }
        export function dispose() {}
        """
        script.write_text(scene)
        self.command(['validate'])
        for broken in ("if (ctx.surface === 'detail') throw Error();",
                       "if (ctx.isMobile) { ctx.root.layer('third'); ctx.root.layer('fourth', {over: true}); }"):
            script.write_text(scene.replace('return {pause', broken + ' return {pause'))
            self.assertIn('scene lifecycle failed', self.command(['validate'], 1))

    def test_content_revision_and_stale_assets_rejected(self):
        folder = self.draft()
        path = folder / 'manifest.json'
        content = b'fixture sound'
        name = 'theme.' + hashlib.sha256(content).hexdigest()[:12] + '.mp3'
        m = json.loads(path.read_text())
        m.update(enabled=True, audio={**campaign()['audio'], 'src': name})
        path.write_text(json.dumps(m))
        self.command(['build-registry'], 1)
        (folder / name).write_bytes(content)
        with patch('spotlight_validate.verify_audio'):
            self.command(['build-registry'], 1)
            (folder / 'scene.js').write_text(cli.STUB.replace('SPOTLIGHT_DRAFT', 'finished')
                                             .replace('return {', 'ctx.root.layer("local"); return {'))
            css = folder / 'scene.css'
            css.write_text('.local {opacity:.6}')
            self.command(['build-registry'])
            first = json.loads(self.path.read_text())['spotlights'][0]['revision']
            self.command(['validate', '--published'])
            css.write_text('.local {opacity:.7}')
            self.command(['validate', '--published'], 1)
            self.command(['build-registry'])
            self.assertNotEqual(first, json.loads(self.path.read_text())['spotlights'][0]['revision'])
            (folder / name).write_bytes(b'changed')
            self.command(['validate'], 1)

    def test_music_format_model_defaults_overrides_and_mismatches(self):
        self.draft()
        args = ['audio', 'new-event', '--elevenlabs-prompt', 'Piano', '--dry-run']
        with patch.object(audio, 'api_key') as key:
            endpoint, payload = json.loads(self.command(args))['request']
            self.assertEqual(endpoint, '/v1/music?output_format=mp3_48000_192')
            self.assertEqual(payload, dict(prompt='Piano', music_length_ms=25000, force_instrumental=True,
                                           model_id='music_v2_5'))
            second = json.loads(self.command(args + ['--model', 'music_v2']))['request']
            self.assertEqual(second[1]['model_id'], 'music_v2')
            for flags in ([], ['--model', 'eleven_text_to_sound_v2']):
                sound = json.loads(self.command(args + ['--kind', 'sound', *flags]))['request']
                self.assertEqual(sound[1]['model_id'], 'eleven_text_to_sound_v2')
            self.command(args + ['--kind', 'sound', '--model', 'music_v2_5'], 1)
            self.command(args + ['--model', 'eleven_text_to_sound_v2'], 1)
            key.assert_not_called()

    def test_composition_plan_validation_and_payload_shape(self):
        self.draft()
        plan_path = self.root / 'plan.json'
        plan = dict(chunks=[
            dict(text='[Instrumental Intro]', duration_ms=10000,
                 positive_styles=['cinematic late-romantic film orchestra', 'E minor', 'solo concert celesta'],
                 negative_styles=['vocals', 'singer', 'harpsichord', 'sleigh bells'],
                 context_adherence='high'),
            dict(text='[Instrumental Swell]', duration_ms=12000,
                 positive_styles=['soaring strings', 'concert harp', 'orchestral horns'],
                 negative_styles=['vocals', 'pop', 'drums'],
                 context_adherence='high'),
            dict(text='[Instrumental Outro]', duration_ms=8000,
                 positive_styles=['solo concert celesta return', 'whispered muted strings'],
                 negative_styles=['vocals', 'brass', 'silence'],
                 context_adherence='high'),
        ])
        plan_path.write_text(json.dumps(plan))
        args = ['audio', 'new-event', '--composition-plan', str(plan_path), '--duration', '26', '--crossfade', '2']
        with patch.object(audio, 'api_key') as key:
            endpoint, payload = json.loads(self.command(args + ['--dry-run']))['request']
            self.assertEqual(endpoint, '/v1/music?output_format=mp3_48000_192')
            self.assertEqual(payload, dict(composition_plan=plan, model_id='music_v2_5'))
            self.assertNotIn('prompt', payload)
            self.assertNotIn('force_instrumental', payload)
            self.assertNotIn('music_length_ms', payload)
            self.command(args + ['--kind', 'sound', '--dry-run'], 1)
            self.command(args + ['--start-sec', '1', '--dry-run'], 1)
            self.command(args + ['--model', 'music_v2', '--dry-run'], 1)
            short = copy.deepcopy(plan)
            short['chunks'][2]['duration_ms'] = 3000
            plan_path.write_text(json.dumps(short))
            self.command(args + ['--dry-run'], 1)
            vocal = copy.deepcopy(plan)
            vocal['chunks'][0]['text'] = '[Verse 1]\nSinging words here'
            plan_path.write_text(json.dumps(vocal))
            self.command(args + ['--dry-run'], 1)
            secret = copy.deepcopy(plan)
            secret['chunks'][0]['positive_styles'].append('api_key="leaked"')
            plan_path.write_text(json.dumps(secret))
            self.command(args + ['--dry-run'], 1)
            v2_plan = dict(
                positive_global_styles=['orchestral film score'],
                negative_global_styles=['vocals'],
                sections=[dict(section_name='Main', duration_ms=28000, lines=[],
                               positive_local_styles=['strings'], negative_local_styles=[])],
            )
            plan_path.write_text(json.dumps(v2_plan))
            self.command(args + ['--dry-run'], 1)
            v2_ep, v2_body = json.loads(self.command(args + ['--model', 'music_v2', '--dry-run']))['request']
            self.assertEqual(v2_ep, '/v1/music?output_format=mp3_48000_192')
            self.assertEqual(v2_body, dict(composition_plan=v2_plan, model_id='music_v2'))
            long_plan = dict(chunks=[
                dict(text='[Main Theme A]', duration_ms=42000, positive_styles=['solo celesta'], negative_styles=['vocals'], context_adherence='high'),
                dict(text='[Main Theme B]', duration_ms=44000, positive_styles=['symphony'], negative_styles=['vocals'], context_adherence='high'),
                dict(text='[Main Theme Reprise]', duration_ms=40000, positive_styles=['solo celesta'], negative_styles=['vocals'], context_adherence='high'),
            ])
            plan_path.write_text(json.dumps(long_plan))
            long_args = ['audio', 'new-event', '--composition-plan', str(plan_path), '--duration', '120', '--crossfade', '3']
            self.assertEqual(json.loads(self.command(long_args + ['--dry-run']))['loop_seconds'], 120.0)
            self.command(long_args + ['--save-raw', str(self.root / 'new-event/raw.mp3'), '--dry-run'], 1)
            key.assert_not_called()

    def test_generation_only_on_explicit_request_no_retry_on_quota(self):
        self.draft()
        args = ['audio', 'new-event', '--elevenlabs-prompt', 'Slow original instrumental']
        with patch.object(audio, 'api_key', return_value='fictional-value') as key, \
                patch.object(audio.http.client, 'HTTPSConnection') as connect:
            self.assertIn('25000', self.command(args + ['--dry-run']))
            key.assert_not_called()
            self.command(args + ['--kind', 'sound', '--duration', '30'], 1)
            self.command(args + ['--duration', '14'], 1)
            connect.return_value.getresponse.return_value.status = 429
            log = self.command(args, 1)
            self.assertIn('429', log)
            self.assertNotIn('fictional-value', log)
            self.assertEqual(connect.return_value.request.call_count, 1)
            response = connect.return_value.getresponse.return_value
            response.status, response.getheader.return_value, response.read.return_value = 200, 'audio/mpeg', b'raw'
            with patch.object(audio, 'master', return_value=b'encoded') as master:
                self.command(args + ['--kind', 'sound'])
                master.assert_called_once()
                request = connect.return_value.request.call_args.args
                self.assertEqual(request[1], '/v1/sound-generation')
                self.assertTrue(json.loads(request[2])['loop'])
                self.assertEqual(request[3]['xi-api-key'], 'fictional-value')
        m = json.loads((self.root / 'new-event/manifest.json').read_text())
        self.assertEqual(m['audio']['origin'], 'elevenlabs')
        self.assertNotIn('fictional-value', json.dumps(m))

    def test_audio_key_is_only_read_on_request(self):
        with patch.dict(os.environ, ELEVENLABS_API_KEY='test-fixture'):
            self.assertEqual(audio.api_key(), 'test-fixture')
        with patch.dict(os.environ, ELEVENLABS_API_KEY=''):
            with self.assertRaisesRegex(ValueError, 'ELEVENLABS_API_KEY'):
                audio.api_key()

    def test_source_pipeline_and_argument_guards(self):
        folder = self.draft()
        source = self.root / 'track.wav'
        source.touch()
        args = ['audio', 'new-event', '--source', str(source)]
        self.command(args + ['--start-sec', '-1'], 1)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(args + ['--elevenlabs-prompt', 'anything'])
        stats = dict(input_i=-20, input_tp=-3, input_lra=2, input_thresh=-30, target_offset=0)

        def encode(*cmd):
            Path(cmd[-1]).write_bytes(b'example')

        with patch.object(audio, 'ffmpeg', side_effect=encode) as ff, patch.object(audio, 'measure', return_value=stats), \
                patch.object(audio, 'verify_audio') as verify:
            self.command(args + ['--start-sec', '2.5'])
            self.assertIn('acrossfade=ns=48000:c1=qsin:c2=qsin', str(ff.call_args_list[0]))
            self.assertIn('loudnorm=I=-18:TP=', str(ff.call_args_list[1]))
            self.assertEqual(verify.call_args.args[1], 1152000)
            self.assertIn('-write_xing', ff.call_args.args)
            self.assertEqual(ff.call_args.args[ff.call_args.args.index('-b:a') + 1], '192k')
        descriptor = json.loads((folder / 'manifest.json').read_text())['audio']
        self.assertEqual((folder / descriptor['src']).read_bytes(), b'example')
        self.assertIn(hashlib.sha256(b'example').hexdigest()[:16], descriptor['src'])

    def test_duplicate_art_and_oversized_or_missing_asset_fail_closed(self):
        one, two = self.draft('one'), self.draft('two')
        for folder in (one, two):
            (folder / 'scene.css').write_text('.original { opacity: .8 }')
        self.assertIn('duplicate creative content', self.command(['validate'], 1))
        (two / 'scene.css').write_text('.second { background: url("assets/fog.12345678.png") }')
        self.assertIn('CSS URL', self.command(['validate', 'two'], 1))
        (two / 'assets').mkdir()
        (two / 'assets/fog.12345678.png').write_bytes(bytes(1536 * 1024 + 1))
        self.assertIn('combined art', self.command(['validate', 'two'], 1))

    def test_4k_art_obeys_per_edge_and_combined_decoded_limits(self):
        from PIL import Image
        assets = self.draft() / 'assets'
        assets.mkdir()

        def add(size):
            buf = io.BytesIO()
            Image.new('RGB', size).save(buf, format='PNG')
            data = buf.getvalue()
            path = assets / ('art.' + hashlib.sha256(data).hexdigest()[:12] + '.png')
            path.write_bytes(data)
            return path

        add((3840, 2160))
        self.command(['validate'])
        too_wide = add((3841, 1))
        self.assertIn('oversized or animated texture', self.command(['validate'], 1))
        too_wide.unlink()
        add((1080, 1080))
        self.assertIn('decoded textures', self.command(['validate'], 1))

    def test_registry_cli_checks_publication_and_explicit_empty_source(self):
        self.command(['validate', '--published'])
        self.write(campaign())
        self.assertIn('orphaned', self.command(['validate'], 1))
        self.path.unlink()
        self.command(['validate'], 1)

    def test_audio_gate_rejects_over_budget_and_wrong_sample_count(self):
        theme = self.root / 'too-big.mp3'
        theme.write_bytes(bytes(audio.MAX_AUDIO + 1))
        with self.assertRaisesRegex(ValueError, 'oversized'):
            audio.verify_audio(theme, 1152000)
        spots.validate_manifest(campaign(audio={**campaign()['audio'], 'loop_samples': 120 * 48000}), published=True)
        with self.assertRaises(ValueError):
            spots.validate_manifest(campaign(audio={**campaign()['audio'], 'loop_samples': 151 * 48000}), published=True)
        theme.write_bytes(b'sound')
        probe = Mock(stdout=json.dumps(dict(streams=[dict(codec_name='mp3', channels=2, sample_rate='48000')])))
        with patch.object(audio, 'run', return_value=probe), patch.object(audio, 'ffmpeg', return_value=Mock(stdout=bytes(64))):
            with self.assertRaisesRegex(ValueError, 'duration'):
                audio.verify_audio(theme, 1152000)
