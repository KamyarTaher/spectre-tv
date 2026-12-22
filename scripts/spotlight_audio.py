"""Authoring-only sound generation, mastering and decoded-loop verification."""
import array
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from server.tv_spotlights import THEME, require

RATE = 48000
MAX_DURATION = 150
MAX_AUDIO = 4000000
MUSIC_MODELS = ('music_v2_5', 'music_v2')
SOUND_MODEL = 'eleven_text_to_sound_v2'


def api_key():
    key = os.environ.get('ELEVENLABS_API_KEY', '').strip()
    require(key, 'Set ELEVENLABS_API_KEY for sound generation')
    return key


def _style_list(value, label, *, required=False, limit=40):
    require(isinstance(value, list) and len(value) <= limit, f'{label} must be a list of at most {limit} strings')
    out = []
    for item in value:
        require(isinstance(item, str) and 1 <= len(item.strip()) <= 300, f'{label} items must be 1–300 char strings')
        out.append(item.strip())
    if required:
        require(out, f'{label} must not be empty')
    return out


_INSTRUMENTAL_TAG = re.compile(r'^(?:\[[^\[\]\r\n]{1,80}\]|\{[^{}\r\n]{1,120}\})(?:\s+(?:\[[^\[\]\r\n]{1,80}\]|\{[^{}\r\n]{1,120}\}))*$')


def validate_composition_plan(plan, min_ms, model='music_v2_5'):
    require(isinstance(plan, dict), 'composition_plan must be a JSON object')
    if model == 'music_v2_5':
        require(set(plan) == {'chunks'}, 'music_v2_5 composition_plan requires top-level key "chunks" only')
        raw_chunks = plan.get('chunks')
        require(isinstance(raw_chunks, list) and 1 <= len(raw_chunks) <= 12, 'chunks must have 1–12 entries')
        allowed_keys = {'text', 'duration_ms', 'positive_styles', 'negative_styles', 'context_adherence'}
        chunks, total_ms = [], 0
        for idx, chunk in enumerate(raw_chunks):
            require(isinstance(chunk, dict) and set(chunk) <= allowed_keys, f'chunk {idx} has unexpected keys')
            text = chunk.get('text', '')
            require(isinstance(text, str) and (not text.strip() or _INSTRUMENTAL_TAG.fullmatch(text.strip())),
                    f'chunk {idx} text must be empty or bracketed instrumental tags like "[Instrumental Intro]"')
            dur = chunk.get('duration_ms')
            require(isinstance(dur, int) and not isinstance(dur, bool) and 3000 <= dur <= 120000,
                    f'chunk {idx} duration_ms must be an int in 3000–120000')
            adherence = chunk.get('context_adherence', 'high')
            require(adherence in ('low', 'medium', 'high'), f'chunk {idx} context_adherence must be low, medium or high')
            chunks.append(dict(
                text=text.strip(),
                duration_ms=dur,
                positive_styles=_style_list(chunk.get('positive_styles'), f'chunk {idx} positive_styles', required=True, limit=30),
                negative_styles=_style_list(chunk.get('negative_styles', []), f'chunk {idx} negative_styles', limit=40),
                context_adherence=adherence,
            ))
            total_ms += dur
        require(min_ms <= total_ms <= 165000,
                f'composition_plan total duration ({total_ms} ms) must be between {min_ms} and 165000 ms')
        return dict(chunks=chunks)
    require(set(plan) <= {'positive_global_styles', 'negative_global_styles', 'sections'},
            'music_v2 composition_plan must have positive_global_styles, negative_global_styles, sections')
    pos_global = _style_list(plan.get('positive_global_styles'), 'positive_global_styles', required=True, limit=30)
    neg_global = _style_list(plan.get('negative_global_styles', []), 'negative_global_styles', limit=40)
    raw_sections = plan.get('sections')
    require(isinstance(raw_sections, list) and 1 <= len(raw_sections) <= 12, 'sections must have 1–12 entries')
    allowed_keys = {'section_name', 'duration_ms', 'lines', 'positive_local_styles', 'negative_local_styles'}
    sections, total_ms = [], 0
    for idx, sec in enumerate(raw_sections):
        require(isinstance(sec, dict) and set(sec) <= allowed_keys, f'section {idx} has unexpected keys')
        name = sec.get('section_name')
        require(isinstance(name, str) and 1 <= len(name.strip()) <= 100, f'section {idx} needs section_name')
        dur = sec.get('duration_ms')
        require(isinstance(dur, int) and not isinstance(dur, bool) and 3000 <= dur <= 120000,
                f'section {idx} duration_ms must be an int in 3000–120000')
        lines = sec.get('lines', [])
        require(isinstance(lines, list) and not lines,
                f'section {idx} lines must be empty ([]) for instrumental spotlight music')
        sections.append(dict(
            section_name=name.strip(),
            duration_ms=dur,
            lines=[],
            positive_local_styles=_style_list(sec.get('positive_local_styles', []), f'section {idx} positive_local_styles', limit=20),
            negative_local_styles=_style_list(sec.get('negative_local_styles', []), f'section {idx} negative_local_styles', limit=25),
        ))
        total_ms += dur
    require(min_ms <= total_ms <= 165000,
            f'composition_plan total duration ({total_ms} ms) must be between {min_ms} and 165000 ms')
    return dict(positive_global_styles=pos_global, negative_global_styles=neg_global, sections=sections)


def generation_request(kind, prompt, seconds, model=None, composition_plan=None):
    require((prompt is not None) ^ (composition_plan is not None),
            'provide exactly one of prompt or composition_plan')
    if composition_plan is not None:
        model = model or MUSIC_MODELS[0]
        require(kind == 'music' and model in MUSIC_MODELS, '--composition-plan requires --kind music and music_v2_5 or music_v2')
        plan = validate_composition_plan(composition_plan, round(seconds * 1000), model=model)
        return '/v1/music?output_format=mp3_48000_192', dict(composition_plan=plan, model_id=model)
    require(prompt and prompt.strip() and len(prompt) <= 2000, 'expected a prompt of 1–2000 characters')
    if kind == 'sound':
        require(model in (None, SOUND_MODEL), f'--kind sound requires {SOUND_MODEL}')
        require(seconds <= 30, 'sound generation supports at most 30 seconds including crossfade')
        return '/v1/sound-generation', dict(text=prompt, duration_seconds=seconds,
                                             loop=True, model_id=SOUND_MODEL)
    model = model or MUSIC_MODELS[0]
    require(kind == 'music' and model in MUSIC_MODELS, '--kind music requires music_v2_5 or music_v2')
    return '/v1/music?output_format=mp3_48000_192', dict(
        prompt=prompt, music_length_ms=round(seconds * 1000), force_instrumental=True, model_id=model)


def _safe_error_detail(raw):
    if not isinstance(raw, (bytes, bytearray)):
        return ''
    try:
        payload = json.loads(raw.decode('utf-8', errors='replace'))
        detail = payload.get('detail')
        if isinstance(detail, dict):
            msg = f"{detail.get('status', '')}: {detail.get('message', '')}".strip(': ')
        elif isinstance(detail, str):
            msg = detail
        else:
            msg = ''
    except (ValueError, TypeError, AttributeError):
        msg = ''
    msg = re.sub(r'(?i)(?:sk[-_]\S+|[a-z0-9_./+=-]{28,})', '[redacted]', msg)
    return msg[:220]


def generate(endpoint, body):
    key = api_key()
    conn = http.client.HTTPSConnection('api.elevenlabs.io', timeout=240)
    try:
        conn.request('POST', endpoint, json.dumps(body).encode(), {
            'Content-Type': 'application/json', 'Accept': 'audio/mpeg', 'xi-api-key': key})
        response = conn.getresponse()
        if response.status != 200:
            detail = _safe_error_detail(response.read(2048))
            suffix = f' ({detail})' if detail else ''
            require(False,
                    f'ElevenLabs {endpoint} HTTP {response.status}{suffix}. Check quota and endpoint access. No retry.')
        require(response.getheader('Content-Type', '').startswith('audio/'), 'ElevenLabs returned no audio')
        data = response.read(16_000_001)
        require(0 < len(data) <= 16_000_000, 'invalid ElevenLabs audio length')
        return data
    except (OSError, http.client.HTTPException, ValueError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith(('ElevenLabs', 'invalid ElevenLabs')):
            raise
        raise ValueError('ElevenLabs request failed. Check generation history before retrying.') from None
    finally:
        conn.close()


def run(*args):
    result = subprocess.run(list(map(str, args)), stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    require(result.returncode == 0, f'{args[0]} failed. Check source format, duration and installed codecs.')
    return result


def ffmpeg(*args):
    return run('ffmpeg', '-hide_banner', '-nostdin', '-y', *args)


def measure(path):
    result = ffmpeg('-i', path, '-af', 'loudnorm=I=-18:TP=-2.3:LRA=11:print_format=json', '-f', 'null', '-')
    report = result.stderr.decode(errors='replace')
    stats = json.loads(report[report.rindex('{'):report.rindex('}') + 1])
    keys = ('input_i', 'input_tp', 'input_lra', 'input_thresh', 'target_offset')
    require(all(math.isfinite(float(stats[k])) for k in keys), 'unmeasurable loudness')
    return stats


def verify_audio(path, samples):
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= MAX_AUDIO, 'missing or oversized theme')
    info = json.loads(run('ffprobe', '-v', 'error', '-show_streams', '-of', 'json', path).stdout)['streams']
    require(len(info) == 1 and info[0].get('codec_name') == ('mp3' if path.suffix == '.mp3' else 'aac')
            and info[0].get('channels') == 2 and int(info[0]['sample_rate']) == RATE, 'expected 48 kHz stereo theme')
    pcm = array.array('f', ffmpeg('-v', 'error', '-i', path, '-t', str(MAX_DURATION + 5), '-f', 'f32le', '-').stdout)
    require(15 * RATE <= samples <= MAX_DURATION * RATE and len(pcm) == 2 * samples, 'decoded duration or padding mismatch')
    if sys.byteorder != 'little':
        pcm.byteswap()
    for channel in range(2):
        edge = pcm[channel:480:2] + pcm[-480 + channel::2]
        step = max(abs(a - b) for a, b in zip(edge, edge[1:]))
        require(max(map(abs, edge)) > 0.0001 and abs(pcm[channel] - pcm[-2 + channel]) <= max(.005, 2 * step),
                'silent or discontinuous loop boundary')
    stats = measure(path)
    require(abs(float(stats['input_i']) + 18) <= .5 and float(stats['input_tp']) <= -2,
            'decoded theme outside −18 ±0.5 LUFS / −2 dBTP limits')
    return stats


def master(source, work, duration, start, crossfade):
    n, fade = round(duration * RATE), round(crossfade * RATE)
    # Play the middle first. Its tail blends back into the head, so the join
    # across consecutive buffer sources falls on contiguous source samples.
    graph = (f'[0:a]aresample={RATE},aformat=channel_layouts=stereo,atrim=end_sample={n + fade},'
             'asplit=3[head][mid][tail];'
             f'[head]atrim=end_sample={fade},asetpts=PTS-STARTPTS[h];'
             f'[mid]atrim=start_sample={fade}:end_sample={n},asetpts=PTS-STARTPTS[m];'
             f'[tail]atrim=start_sample={n},asetpts=PTS-STARTPTS[t];'
             f'[t][h]acrossfade=ns={fade}:c1=qsin:c2=qsin[seam];[m][seam]concat=n=2:v=0:a=1[out]')
    pcm, encoded = work / 'loop.wav', work / 'theme.mp3'
    ffmpeg('-ss', start, '-i', source, '-filter_complex', graph, '-map', '[out]', '-c:a', 'pcm_f32le', pcm)
    stats = measure(pcm)
    norm = ('loudnorm=I=-18:TP=-2.3:LRA=11:linear=true:measured_I={input_i}:measured_TP={input_tp}:'
            'measured_LRA={input_lra}:measured_thresh={input_thresh}:offset={target_offset}').format(**stats)
    ffmpeg('-i', pcm, '-af', norm, '-ar', RATE, '-ac', 2, '-map_metadata', '-1',
           '-c:a', 'libmp3lame', '-b:a', '192k', '-write_xing', '1', encoded)
    verify_audio(encoded, n)
    return encoded.read_bytes()


def prepare(args):
    require(15 <= args.duration <= MAX_DURATION and 0.05 <= args.crossfade <= 5
            and args.start_sec >= 0 and math.isfinite(args.start_sec), 'invalid duration, crossfade or start')
    seconds = args.duration + args.crossfade
    plan_path = getattr(args, 'composition_plan', None)
    if args.source is not None:
        require(args.model is None, '--model applies only to ElevenLabs generation')
        require(args.source.is_file(), 'source file missing')
        request = None
    elif plan_path is not None:
        require(args.start_sec == 0, '--start-sec applies only to --source')
        require(plan_path.is_file(), 'composition plan file missing')
        plan = json.loads(plan_path.read_text(encoding='utf-8'))
        request = generation_request(args.kind, None, seconds, args.model, composition_plan=plan)
    else:
        require(args.start_sec == 0, '--start-sec applies only to --source')
        request = generation_request(args.kind, args.elevenlabs_prompt, seconds, args.model)
    if args.dry_run:
        print(json.dumps(dict(seconds=seconds, request=request, loop_seconds=args.duration), ensure_ascii=False))
        return None
    with tempfile.TemporaryDirectory(prefix='spectre-spotlight-') as folder:
        work = Path(folder)
        source = args.source
        if request:
            source = work / 'original.mp3'
            raw_bytes = generate(*request)
            source.write_bytes(raw_bytes)
            save_raw = getattr(args, 'save_raw', None)
            if save_raw is not None:
                save_raw.parent.mkdir(parents=True, exist_ok=True)
                save_raw.write_bytes(raw_bytes)
        data = master(source.resolve(), work, args.duration, args.start_sec, args.crossfade)
    name = 'theme.' + hashlib.sha256(data).hexdigest()[:16] + '.mp3'
    require(THEME.fullmatch(name) and len(data) <= MAX_AUDIO, 'invalid encoded theme')
    return data, dict(src=name, origin='elevenlabs' if request else 'source', gain=.25,
                      loop_samples=round(args.duration * RATE), sample_rate=RATE)
