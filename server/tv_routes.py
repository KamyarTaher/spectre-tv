"""Flask blueprint for Spectre TV (/api/tv/*)."""
import base64
import json
import hashlib
import secrets
import subprocess
import re
import threading
import time
from flask import Blueprint, Response, abort, current_app, jsonify, request

from . import core, tv_catalog, tv_db, tv_fillers, tv_library
from .config import REGION
from .sources.base import Refused

tv_bp = Blueprint('spectre_tv', __name__, url_prefix='/api/tv')
_frames = threading.BoundedSemaphore(2)
_SID_RE = re.compile(r'[a-f0-9]{32}')


def _safe_error(exc, fallback='Service temporarily unavailable'):
    return fallback


def _parse_media_target(body, *, default_type=None):
    media_type = body.get('media_type', default_type) if default_type is not None else body.get('media_type')
    if media_type not in ('movie', 'tv'):
        return None, None, (jsonify(ok=False, error='Invalid media type'), 400)
    raw_tid = body.get('tmdb_id')
    if isinstance(raw_tid, bool):
        return None, None, (jsonify(ok=False, error='Invalid title ID'), 400)
    try:
        tmdb_id = int(raw_tid)
    except (TypeError, ValueError):
        return None, None, (jsonify(ok=False, error='Invalid title ID'), 400)
    if not 0 < tmdb_id < 2**53:
        return None, None, (jsonify(ok=False, error='Invalid title ID'), 400)
    return media_type, tmdb_id, None


def _home_card(card):
    return {k: v for k, v in card.items() if k != 'play'}


def _parse_home_slice():
    offset_raw = request.args.get('offset')
    limit_raw = request.args.get('limit')
    if (offset_raw is None or offset_raw == '') and (limit_raw is None or limit_raw == ''):
        return None, None
    offset = 0
    if offset_raw is not None and offset_raw != '':
        try:
            offset = max(0, int(offset_raw))
        except ValueError:
            offset = 0
    limit = None
    if limit_raw is not None and limit_raw != '':
        try:
            limit = max(1, min(50, int(limit_raw)))
        except ValueError:
            limit = None
    return offset, limit


@tv_bp.get('/bootstrap')
def tv_bootstrap():
    cfg = tv_db.config_summary()
    active_dl = tv_catalog._get_live_downloads()[1]
    return jsonify(
        ok=True,
        config=cfg,
        active_downloads=active_dl,
        library_count=tv_library.count_titles(),
        time=int(time.time()),
    )


@tv_bp.get('/home')
def tv_home():
    tab = request.args.get('tab', 'home')
    if tab not in ('home', 'movies', 'series', 'mylist'):
        tab = 'home'
    offset, limit = _parse_home_slice()
    try:
        if offset is None and limit is None:
            data = tv_catalog.get_home(tab=tab)
        else:
            data = tv_catalog.get_home(tab=tab, offset=offset, limit=limit)
            if 'total_rows' not in data:
                data = tv_catalog.slice_home(data, offset=offset, limit=limit)
        hero = [] if (offset and offset > 0) else [_home_card(c) for c in (data.get('hero') or [])]
        compact = dict(data, hero=hero,
                       rows=[dict(r, items=[_home_card(c) for c in r['items']]) for r in data['rows']])
        if tab != 'home' or offset:
            compact.pop('spotlight', None)
            compact.pop('spotlight_clock', None)
        elif 'spotlight' in compact:
            event = compact['spotlight']
            compact['spotlight'] = dict(event, item=_home_card(event['item']))
        return jsonify(ok=True, **compact)
    except PermissionError as exc:
        return jsonify(ok=False, error=_safe_error(exc)), 401
    except Exception as exc:
        return jsonify(ok=False, error=_safe_error(exc, 'Catalog temporarily unavailable.')), 502


@tv_bp.get('/row/<row_id>')
def tv_row_page(row_id):
    if not re.fullmatch(r'[a-z0-9-]{2,40}', row_id):
        return jsonify(ok=False, error='Invalid category'), 400
    try:
        page = max(1, min(15, int(request.args.get('page', 2))))
    except ValueError:
        page = 2
    try:
        data = tv_catalog.get_row_page(row_id, page=page)
        return jsonify(
            ok=True,
            row_id=data['row_id'],
            items=[_home_card(c) for c in data['items']],
            page=data['page'],
            next_page=data['next_page'],
            has_more=data['has_more'],
        )
    except KeyError:
        return jsonify(ok=False, error='Category not found'), 404
    except PermissionError as exc:
        return jsonify(ok=False, error=_safe_error(exc)), 401
    except Exception as exc:
        return jsonify(ok=False, error=_safe_error(exc, 'Could not load more titles.')), 502


@tv_bp.get('/preview/<media_type>/<int:tmdb_id>')
def tv_preview(media_type, tmdb_id):
    if media_type not in ('movie', 'tv'):
        return jsonify(ok=False, error='Invalid media type'), 400
    try:
        return jsonify(ok=True, item=tv_catalog.get_preview(media_type, tmdb_id))
    except Exception:
        # The focused card remains usable without supplementary metadata.
        return jsonify(ok=True, item={})


@tv_bp.get('/detail/<media_type>/<int:tmdb_id>')
def tv_detail(media_type, tmdb_id):
    if media_type not in ('movie', 'tv'):
        return jsonify(ok=False, error='Invalid media type'), 400
    try:
        tmdb_id = tv_library.current_id(media_type, tmdb_id)
        data = tv_catalog.get_details(media_type, tmdb_id)
        if media_type == 'movie':
            data['cuts'] = tv_library.film_cuts(tmdb_id)
            data['bonus'] = bool(tv_library.film_extras(tmdb_id))
        try:
            event = tv_catalog.detail_spotlight(media_type, tmdb_id, item=data)
            return jsonify(ok=True, item=data, **event)
        except Exception:
            # Optional campaign metadata must never prevent opening a title.
            return jsonify(ok=True, item=data)
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    except PermissionError as exc:
        return jsonify(ok=False, error=_safe_error(exc)), 401
    except Exception as exc:
        return jsonify(ok=False, error=_safe_error(exc, 'Title temporarily unavailable.')), 502


@tv_bp.get('/bonus/<int:tmdb_id>')
def tv_bonus(tmdb_id):
    """The videos that come with a film, each one played on its own."""
    return jsonify(ok=True, items=tv_library.film_extras(tv_library.current_id('movie', tmdb_id)))


@tv_bp.get('/season/<int:tmdb_id>/<int:season_num>')
def tv_season(tmdb_id, season_num):
    try:
        data = tv_catalog.get_season_episodes(tmdb_id, season_num)
        return jsonify(ok=True, season=data)
    except Exception as exc:
        return jsonify(ok=False, error=_safe_error(exc, 'Season temporarily unavailable.')), 502


@tv_bp.get('/fillers/<int:tmdb_id>')
def tv_filler_labels(tmdb_id):
    """Read only the cached labels. An empty map is a finished lookup, null is still pending."""
    known = tv_fillers.cached(tmdb_id)
    return jsonify(ok=True, kinds=known.get('kinds', {}) if known is not None else None)


@tv_bp.get('/search')
def tv_search():
    q = request.args.get('q', '')
    if len(q) > 200:
        abort(400)
    mtype = request.args.get('type', 'all')
    genre_raw = request.args.get('genre', '').strip()
    genre_id = int(genre_raw) if genre_raw.isdigit() else None
    try:
        page = max(1, min(15, int(request.args.get('page', 1))))
    except ValueError:
        page = 1
    try:
        data = tv_catalog.search_catalog(query=q, media_type=mtype, genre_id=genre_id, page=page)
        return jsonify(ok=True, **data)
    except Exception as exc:
        return jsonify(ok=False, error=_safe_error(exc, 'Search temporarily unavailable.')), 502


@tv_bp.post('/progress')
def tv_progress_update():
    body = request.get_json(silent=True) or {}
    try:
        res = tv_library.mark_progress(body)
        tv_catalog.invalidate_home_cache()
        return jsonify(ok=True, **res)
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400


@tv_bp.post('/watchlist')
def tv_watchlist():
    body = request.get_json(silent=True) or {}
    media_type, tmdb_id, err = _parse_media_target(body, default_type='movie')
    if err:
        return err
    with tv_db.tv_db() as c:
        c.execute('BEGIN IMMEDIATE')
        existing = c.execute('SELECT 1 FROM watchlist WHERE media_type=? AND tmdb_id=?', (media_type, tmdb_id)).fetchone()
        if existing:
            c.execute('DELETE FROM watchlist WHERE media_type=? AND tmdb_id=?', (media_type, tmdb_id))
            added = False
        else:
            c.execute('''
                INSERT OR REPLACE INTO watchlist (media_type, tmdb_id, title, poster_path, backdrop_path, added_at)
                VALUES (?,?,?,?,?,?)
            ''', (
                media_type, tmdb_id,
                str(body.get('title', ''))[:200],
                str(body.get('poster', ''))[:400],
                str(body.get('backdrop', ''))[:400],
                time.time(),
            ))
            added = True
    tv_catalog.invalidate_home_cache()
    return jsonify(ok=True, in_watchlist=added)


@tv_bp.post('/react')
def tv_react():
    body = request.get_json(silent=True) or {}
    media_type, tmdb_id, err = _parse_media_target(body, default_type='movie')
    if err:
        return err
    reaction = body.get('reaction', 'none')
    if reaction not in ('like', 'love', 'dislike', 'none'):
        return jsonify(ok=False, error='Invalid reaction'), 400
    genres = body.get('genre_ids') if isinstance(body.get('genre_ids'), list) else []
    title = str(body.get('title', ''))[:200]
    with tv_db.tv_db() as c:
        if reaction == 'none':
            c.execute('DELETE FROM reactions WHERE media_type=? AND tmdb_id=?', (media_type, tmdb_id))
        else:
            c.execute('''
                INSERT OR REPLACE INTO reactions (media_type, tmdb_id, reaction, genres_json, title, updated_at)
                VALUES (?,?,?,?,?,?)
            ''', (media_type, tmdb_id, reaction, json.dumps(genres), title, time.time()))
    tv_catalog.invalidate_home_cache()
    return jsonify(ok=True, reaction=None if reaction == 'none' else reaction)


@tv_bp.get('/downloads')
def tv_downloads():
    active_dl = tv_library.downloads()
    return jsonify(
        ok=True,
        active=active_dl,
        library_count=tv_library.count_titles(),
        time=int(time.time()),
    )


@tv_bp.post('/sessions/<sid>/stop')
def tv_session_stop(sid):
    if not _SID_RE.fullmatch(sid or ''):
        return jsonify(ok=False, error='Invalid session ID'), 400
    manager = current_app.extensions.get('streams')
    if manager is None:
        abort(404)
    return jsonify(ok=True, **manager.request('stop', {'sid': sid}))


@tv_bp.get('/config')
def tv_config_get():
    cfg = tv_db.config_summary()
    return jsonify(ok=True, config=cfg)


@tv_bp.post('/config')
def tv_config_post():
    body = request.get_json(silent=True) or {}
    if 'prefs' in body:
        if not isinstance(body['prefs'], dict):
            abort(400)
        tv_db.set_prefs(body['prefs'])
    tests = {}
    if 'tmdb_api_key' in body:
        key = body['tmdb_api_key']
        if not isinstance(key, str) or len(key) > 2048 or (key and not key.isprintable()):
            abort(400)
        tv_db.set_secrets({'tmdb_api_key': key})
        tv_library.changed.set()
    if body.get('test', True) and (body.get('tmdb_api_key') or body.get('test_tmdb')):
        tests['tmdb'] = tv_catalog.test_tmdb_connection()
    tv_catalog.invalidate_home_cache()
    return jsonify(ok=True, config=tv_db.config_summary(), tests=tests)


@tv_bp.post('/scan')
def tv_scan():
    count = tv_library.scan(lookup=False)
    tv_library.changed.set()
    return jsonify(ok=True, files=count, library_count=tv_library.count_titles())


def _torrent_source():
    return core.torrents() or abort(404)


def _added(source):
    """What came from Settings, with its titles in the library."""
    known = tv_library.titles(source)
    added = [dict(id=row['id'], name=row['name'], problem=row['problem'],
                  titles=[known[key] for key in sorted(row['keys']) if key in known]) for row in source.added()]
    return dict(added=added, downloader=source.downloader)    # In this order: the list may wait for a scan that finds nobody.


@tv_bp.get('/torrents')
def tv_torrents():
    source = _torrent_source()
    return jsonify(ok=True, **_added(source))


@tv_bp.post('/torrents')
def tv_torrents_give():
    """Look into a magnet link or a .torrent file (Base64), and keep it when asked to."""
    source = _torrent_source()
    body = request.get_json(silent=True) or {}
    magnet, encoded = body.get('magnet') or '', body.get('torrent') or ''
    if not isinstance(magnet, str) or not isinstance(encoded, str) or bool(magnet := magnet.strip()) == bool(encoded):
        abort(400)
    try:
        try:
            given = dict(magnet=magnet) if magnet else dict(torrent=base64.b64decode(encoded, validate=True))
        except ValueError:
            given = dict(torrent=b'')
        if body.get('add') is not True:
            found = source.check(**given)
            titles = found['titles'] and [dict(media_type=entry.media_type, title=entry.title, year=entry.year,
                                               season=entry.season, episode=entry.episode) for entry in found['titles']]
            return jsonify(ok=True, name=found['name'], size=found['size'], here=found['here'], titles=titles)
        ident = source.add(**given)
    except Refused as exc:
        return jsonify(ok=False, error=str(exc)), 400
    tv_library.scan(lookup=False, only_transfers=True)
    tv_library.changed.set()
    return jsonify(ok=True, id=ident, **_added(source))


@tv_bp.post('/torrents/<ident>/remove')
def tv_torrents_remove(ident):
    try:
        return jsonify(ok=True, removed=_torrent_source().forget(ident))
    except Refused as exc:
        return jsonify(ok=False, error=str(exc)), 400


@tv_bp.get('/frame/<key>')
def tv_frame(key):
    match = re.fullmatch(r'(movie|tv)-([0-9]{1,16})-([0-9]{1,6})-([0-9]{1,6})', key)
    if not match:
        abort(404)
    path = tv_library.lookup((match[1], int(match[2]), int(match[3]), int(match[4])))
    if not path:
        abort(404)
    st = path.stat()
    token = hashlib.sha256(repr(('v2', st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)).encode()).hexdigest()
    kept = core.STATE / 'frames' / (token + '.jpg')
    if not kept.exists():
        if not _frames.acquire(timeout=2):
            abort(503)
        try:
            jpeg = b''
            # Films open on black or on a logo. A fifth of the way in, the most typical of a few frames.
            probe = subprocess.run([
                core.settings.ffprobe, '-v', 'error', '-protocol_whitelist', 'file', '-show_entries', 'format=duration',
                '-of', 'csv=p=0', f'file:{path}',
            ], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=8).stdout.strip()
            fifth = [f'{float(probe) / 5:.2f}'] if re.fullmatch(r'[0-9]{1,6}(\.[0-9]+)?', probe) else []
            for second in (*fifth, '2', '0'):
                proc = subprocess.run([
                    core.settings.ffmpeg, '-nostdin', '-v', 'error', '-threads', '1', '-protocol_whitelist',
                    'file', '-ss', second, '-i', f'file:{path}', '-map', '0:V:0', '-frames:v', '1',
                    '-vf', 'scale=1280:720:force_original_aspect_ratio=decrease,thumbnail=24', '-threads', '1',
                    '-q:v', '5', '-f', 'image2pipe', '-vcodec', 'mjpeg', '-',
                ], stdin=subprocess.DEVNULL, capture_output=True, timeout=8)
                if proc.returncode == 0 and proc.stdout:
                    jpeg = proc.stdout
                    break
            kept.parent.mkdir(exist_ok=True)
            partial = kept.with_suffix('.' + secrets.token_hex(4))
            partial.write_bytes(jpeg)
            partial.replace(kept)
        finally:
            _frames.release()
    jpeg = kept.read_bytes()
    if not jpeg:
        abort(404)
    return Response(jpeg, mimetype='image/jpeg')


@tv_bp.get('/spotlights/radar')
def tv_spotlight_radar():
    region = request.args.get('region', REGION)
    days = request.args.get('days', 45, type=int)
    limit = request.args.get('limit', 20, type=int)
    if not re.fullmatch('[A-Z]{2}', region) or not 1 <= days <= 365 or not 1 <= limit <= 100:
        return jsonify(ok=False, error='Invalid filters'), 400
    return jsonify(ok=True, candidates=tv_catalog.spotlight_radar(days, region, limit))
