"""Build one timeline preview every ten seconds, grouped in 10 by 10 sheets."""
import logging
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess

from . import core, tv_stream_media

ROOT = core.STATE / 'thumbs'
EVERY, COLS, ROWS, WIDTH = 10, 10, 10, 320
_known = {}
_stopping = threading.Event()
_running = None


def _ident(st):
    """The same for a download and for its copy in the library, which are one file with two names."""
    return f'{st.st_dev:x}-{st.st_ino:x}-{st.st_size:x}-{st.st_mtime_ns:x}'


def info(path):
    """What the player needs to show the pictures of this file, or None while there are none."""
    try:
        name = _ident(os.stat(path))
        if name not in _known:
            found = json.loads((ROOT / name / 'info.json').read_text())
            if len(_known) > 200:
                _known.clear()
            _known[name] = found
    except (OSError, ValueError):
        return None
    return dict(_known[name], url=f'/tv/thumbs/{name}/') if _known[name].get('count') else None


def _run(args, timeout):
    """One tool at a time, which stop() can end. A film can take twenty minutes on a slow computer."""
    global _running
    with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as proc:
        _running = proc
        try:
            if _stopping.is_set():
                proc.kill()
            out, _ = proc.communicate(timeout=timeout)
        except BaseException:
            proc.kill()
            raise
        finally:
            _running = None
    if _stopping.is_set():
        raise InterruptedError
    if proc.returncode:
        raise subprocess.CalledProcessError(proc.returncode, args[0])
    return out


def stop():
    _stopping.set()
    _pool.shutdown(wait=False, cancel_futures=True)
    if proc := _running:
        proc.kill()


def _probe(path):
    out = _run([tv_stream_media.FFPROBE, '-v', 'error', '-protocol_whitelist', 'file', '-select_streams', 'V:0', '-show_entries',
                          'stream=color_transfer,width,height:stream_side_data=dv_profile:format=duration', '-of', 'json', str(path)], 60)
    data = json.loads(out)
    stream = (data.get('streams') or [{}])[0]
    dolby = next((s['dv_profile'] for s in stream.get('side_data_list') or () if s.get('dv_profile') is not None), None)
    return float(data['format']['duration']), str(stream.get('color_transfer') or ''), dolby


def _filters(transfer):
    steps = [f'fps=1/{EVERY}:start_time=0:eof_action=pass', f'scale={WIDTH}:-2']
    if transfer in ('smpte2084', 'arib-std-b67'):
        # Shrunk first, so mapping the colours costs next to nothing.
        steps[1] = tv_stream_media.resize(core.settings, {'color_transfer': transfer}, WIDTH, -2) or steps[1]
    return ','.join([*steps, f'tile={COLS}x{ROWS}'])


def build(path):
    """Write the sheets of one file. A file that cannot be read is noted, so that it is tried only once."""
    name = _ident(os.stat(path))
    ROOT.mkdir(parents=True, exist_ok=True)
    if (ROOT / name / 'info.json').exists():
        return json.loads((ROOT / name / 'info.json').read_text())['count']
    draft = Path(tempfile.mkdtemp(prefix='sheet-', dir=ROOT))
    note = {'count': 0}
    try:
        duration, transfer, dolby = _probe(path)
        # Dolby Vision profile 5 has no ordinary picture underneath: its colours come out green and purple.
        if dolby != 5 and duration >= 2 * EVERY:
            _run([tv_stream_media.FFMPEG, '-y', '-hide_banner', '-loglevel', 'error', '-nostdin', '-skip_frame', 'nokey',
                            '-threads', '1', '-protocol_whitelist', 'file', '-i', str(path), '-map', '0:V:0', '-an', '-sn', '-dn', '-vf', _filters(transfer),
                            '-threads', '1', '-q:v', '5', str(draft / '%03d.jpg')], 1200)
            sheets = len(list(draft.glob('*.jpg')))
            size = _run([tv_stream_media.FFPROBE, '-v', 'error', '-show_entries', 'stream=width,height', '-of', 'csv=p=0',
                                   str(draft / '001.jpg')], 30).split(',')
            note = dict(count=min(int(duration // EVERY) + 1, sheets * COLS * ROWS), every=EVERY, cols=COLS, rows=ROWS,
                        width=int(size[0]) // COLS, height=int(size[1]) // ROWS)
    except InterruptedError:    # Stopped, which says nothing about the film.
        shutil.rmtree(draft, ignore_errors=True)
        raise
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, IndexError) as exc:
        logging.getLogger(__name__).debug('No preview pictures (%s)', type(exc).__name__)
        for sheet in draft.glob('*.jpg'):
            sheet.unlink()
    (draft / 'info.json').write_text(json.dumps(note))
    os.replace(draft, ROOT / name)
    return note['count']



_pending = set()
_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='thumbnails')


def schedule(path):
    """Never start another FFmpeg for the same title or wait for sheets on the player thread."""
    try:
        identity = _ident(path.stat())
    except OSError:
        return
    with _lock:
        if _stopping.is_set() or identity in _pending or (ROOT / identity / 'info.json').exists():
            return
        _pending.add(identity)

    def run():
        try:
            if path == path.resolve(strict=True) and _ident(path.stat()) == identity:
                build(path)
        except InterruptedError:
            pass
        except (OSError, ValueError):
            logging.getLogger(__name__).warning('Could not generate timeline previews')
        finally:
            with _lock:
                _pending.discard(identity)

    _pool.submit(run)
