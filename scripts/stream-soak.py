#!/usr/bin/env python3
"""Check restart alignment and repeat playback against a local test library."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import tv_stream_media as media
from server import core, tv_library

HOST = f'http://127.0.0.1:{core.settings.port}'
BASE = HOST + '/api/tv/stream/'


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def bounds(path):
    raw = subprocess.check_output([media.FFPROBE, '-loglevel', 'error', '-select_streams', 'v:0',
                                   '-show_entries', 'stream=start_pts,duration_ts', '-of', 'json', str(path)])
    s = json.loads(raw)['streams'][0]
    return s['start_pts'], s['duration_ts']


def grid():
    print(subprocess.check_output([media.FFMPEG, '-version'], text=True).splitlines()[0])
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        name = str(root / 'variable.mkv')
        subprocess.run([media.FFMPEG, '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=25',
                        '-f', 'lavfi', '-i', 'sine=frequency=1000:sample_rate=48000', '-t', '95', '-c:a', 'aac',
                        '-c:v', 'libx264', '-threads', '2', '-preset', 'veryfast', '-g', '350', '-sc_threshold', '0',
                        '-force_key_frames', '2,6.4,11,15,23,29,37,40,47,54,61,70,78,87', name], check=True)
        m = media.Media(root, 'grid', True)
        play = m.probe(name, '.mkv', None, 0, 'B')
        require(play['mode'] == 'B' and len(m.times) > 9, 'insufficient grid')
        require(len(set(round(b-a, 2) for a, b in zip(m.times, m.times[1:]))) > 1, 'fixed GOP fixture')
        runs = []
        for start in (0, 7):
            folder = root / str(start)
            folder.mkdir()
            cmd = media.command(name, folder, 'B', m.times, start, m.audio[0], True, m.video)
            subprocess.run(cmd, check=True, timeout=40)
            results = [bounds(p) for p in sorted(folder.glob('*.ts'))]
            require(len(results) == len(m.times)-start, f'bad segment count {results} {m.times}')
            runs.append(results)
        require(runs[0][7:] == runs[1], f'grid shifted {runs}')
        for (pts, ticks), stamp in zip(runs[0], m.times):
            require(abs((pts-runs[0][0][0])/90000 - stamp + m.times[0]) < .002 and ticks > 0, 'cut missed')
        print('Grid PASS', len(m.times), 'cuts, matching restart PTS and duration', runs[1])


def api(route, payload=None, base=BASE):
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(base + route, data=data, headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(request, timeout=40) as r:
        return json.load(r)


def soak(n, lanes):
    require(n > 0 and not api('health')['active'], 'use an idle test server')
    catalog = api('home?tab=movies', base=HOST + '/api/tv/')
    movies = next((r['items'] for r in catalog['rows'] if r['id']=='spectre-library'), [])
    movie = next((row for row in movies if row.get('status')=='available'), None)
    require(movie, 'add an indexed H.264 MKV or MP4 with AAC audio to the test folder')
    key = ('movie', movie['id'], 0, 0)
    before = tv_library.progress(key)
    for i in range(n):
        mode = lanes[i % len(lanes)]
        require(not api('health')['active'], 'foreign playback detected')
        result = api('open', dict(media_type='movie', tmdb_id=movie['id'], lane=mode, start=0,
                                  caps={'webos': mode != 'C'}, client='spectre-soak', only_if_idle=True))
        sid = result['sid']
        try:
            deadline = time.monotonic() + 20
            while result['phase'] not in ('ready', 'error') and time.monotonic() < deadline:
                result = api('status?sid=' + sid)
            require(result['phase'] == 'ready', 'the test film did not become ready')
            play = result['play']
            require(play['mode'] == mode, f'wrong lane {play["mode"]}')
            url = HOST + play['url']
            if mode != 'A':
                with urllib.request.urlopen(url, timeout=15) as r:
                    require(b'#EXT-X-ENDLIST' in r.read(), 'not VOD')
                url = url.replace('index.m3u8', 's00000.ts')
            req = urllib.request.Request(url, headers={'Range': 'bytes=0-65535'})
            with urllib.request.urlopen(req, timeout=35) as r:
                data = r.read(65536)
                direct = data.startswith(b'\x1aE\xdf\xa3') or data[4:8] == b'ftyp'
                require(len(data) > 188 and (direct if mode == 'A' else data[0] == data[188] == 71),
                        'invalid media')
        finally:
            # No synthetic position: verification must not overwrite the viewer's history.
            api('stop', {'sid': sid})
        time.sleep(.12)
        health = api('health')
        require(not health['active'] and not health['pids'] and not health['cache_bytes'], 'stream not closed')
        print(i+1, mode, flush=True)
    require(before == tv_library.progress(key), 'progress changed')
    print('Soak PASS', n, 'cycles')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--grid-only', action='store_true')
    parser.add_argument('--soak-only', action='store_true')
    parser.add_argument('--cycles', type=int, default=20)
    parser.add_argument('--lanes', default='ABC')
    args = parser.parse_args()
    require(not (args.grid_only and args.soak_only), 'choose a check')
    if not args.soak_only:
        grid()
    if not args.grid_only:
        soak(args.cycles, args.lanes)
