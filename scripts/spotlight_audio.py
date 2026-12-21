"""Prepare and verify a seamless loop from a local audio file."""
import array
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from tv_spotlights import THEME, require

RATE = 48000
MAX_DURATION = 150
MAX_AUDIO = 4000000


def run(*args):
    result = subprocess.run(list(map(str, args)), stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    require(result.returncode == 0, f'{args[0]} failed. Check source format, duration and installed codecs.')
    return result


def ffmpeg(path, *args, start=None):
    seek = [] if start is None else ['-ss', start]
    return run(os.getenv('FFMPEG', 'ffmpeg'), '-hide_banner', '-nostdin', '-y',
               *seek, '-protocol_whitelist', 'file', '-i', f'file:{path}', *args)


def measure(path):
    result = ffmpeg(path, '-af', 'loudnorm=I=-18:TP=-2.3:LRA=11:print_format=json', '-f', 'null', '-')
    report = result.stderr.decode(errors='replace')
    stats = json.loads(report[report.rindex('{'):report.rindex('}') + 1])
    keys = ('input_i', 'input_tp', 'input_lra', 'input_thresh', 'target_offset')
    require(all(math.isfinite(float(stats[k])) for k in keys), 'unmeasurable loudness')
    return stats


def verify_audio(path, samples):
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= MAX_AUDIO, 'missing or oversized theme')
    result = run(os.getenv('FFPROBE', 'ffprobe'), '-v', 'error', '-protocol_whitelist', 'file',
                 '-show_streams', '-of', 'json', f'file:{path}')
    info = json.loads(result.stdout)['streams']
    require(len(info) == 1 and info[0].get('codec_name') == ('mp3' if path.suffix == '.mp3' else 'aac')
            and info[0].get('channels') == 2 and int(info[0]['sample_rate']) == RATE, 'expected 48 kHz stereo theme')
    pcm = array.array('f', ffmpeg(path, '-v', 'error', '-t', str(MAX_DURATION + 5), '-f', 'f32le', '-').stdout)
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
    # FFmpeg 7.1 can drop the entire seam when acrossfade gets the head first.
    # Fade each side explicitly and mix exactly the overlapping samples.
    graph = (f'[0:a]aresample={RATE},aformat=channel_layouts=stereo,atrim=end_sample={n + fade},'
             'asplit=3[head][mid][tail];'
             f'[head]atrim=end_sample={fade},asetpts=PTS-STARTPTS,afade=t=in:ns={fade}:curve=qsin[h];'
             f'[mid]atrim=start_sample={fade}:end_sample={n},asetpts=PTS-STARTPTS[m];'
             f'[tail]atrim=start_sample={n},asetpts=PTS-STARTPTS,afade=t=out:ns={fade}:curve=qsin[t];'
             '[t][h]amix=inputs=2:duration=shortest:normalize=0[seam];[m][seam]concat=n=2:v=0:a=1[out]')
    pcm, encoded = work / 'loop.wav', work / 'theme.mp3'
    ffmpeg(source, '-filter_complex', graph, '-map', '[out]', '-c:a', 'pcm_f32le', pcm, start=start)
    stats = measure(pcm)
    norm = ('loudnorm=I=-18:TP=-2.3:LRA=11:linear=true:measured_I={input_i}:measured_TP={input_tp}:'
            'measured_LRA={input_lra}:measured_thresh={input_thresh}:offset={target_offset}').format(**stats)
    ffmpeg(pcm, '-af', norm, '-ar', RATE, '-ac', 2, '-map_metadata', '-1',
           '-c:a', 'libmp3lame', '-b:a', '192k', '-write_xing', '1', encoded)
    verify_audio(encoded, n)
    return encoded.read_bytes()


def prepare(args):
    require(15 <= args.duration <= MAX_DURATION and 0.05 <= args.crossfade <= 5
            and args.start_sec >= 0 and math.isfinite(args.start_sec), 'invalid duration, crossfade or start')
    require(args.source.is_file(), 'source file missing')
    with tempfile.TemporaryDirectory(prefix='spectre-spotlight-') as folder:
        work = Path(folder)
        source = args.source
        data = master(source.resolve(), work, args.duration, args.start_sec, args.crossfade)
    name = 'theme.' + hashlib.sha256(data).hexdigest()[:16] + '.mp3'
    require(THEME.fullmatch(name) and len(data) <= MAX_AUDIO, 'invalid encoded theme')
    return data, dict(src=name, origin='source', gain=.25,
                      loop_samples=round(args.duration * RATE), sample_rate=RATE)
