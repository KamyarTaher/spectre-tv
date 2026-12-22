#!/usr/bin/env python3
"""Author and publish bespoke Spectre TV premieres. Nothing here activates a draft."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlencode
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ROOT / 'web/tv/spotlights'
sys.path.insert(0, str(ROOT))
from server.config import REGION
from server.tv_spotlights import (MAX_REGISTRY, check_slug, read_json, require, validate_manifest, validate_registry)
import spotlight_audio
from spotlight_validate import SECRET, manifest_for, package

STUB = """// SPOTLIGHT_DRAFT — replace this marker when the original scene is ready.
export function mount(ctx) {
  return { pause() {}, resume() {}, setMuted(muted) {}, dispose };
}

export function dispose() {}
"""


def atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            tmp.chmod(0o644)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def encode(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode()


def folders(root):
    require(root.is_dir() and not root.is_symlink(), 'missing package root')
    for path in sorted(root.iterdir()):
        require(not path.is_symlink(), 'linked package')
        if path.is_dir():
            check_slug(path.name)
            yield path
        else:
            require(path.name in ('runtime.js', 'worker.js', 'registry.json'), 'unexpected spotlight file')


def new(args):
    slug = check_slug(args.slug)
    manifest = dict(schema_version=1, slug=slug, enabled=False, media_type=args.type, tmdb_id=args.id,
                    starts_at=args.start, ends_at=args.end, priority=100, kicker=args.kicker,
                    countdown_to=args.countdown, placement='home-hero', entry='scene.js', style='scene.css',
                    fallback_palette=dict(base='#0c0d10', ambient='#16181f', highlight='#ffffff'), audio=None)
    validate_manifest(manifest, slug)
    require(not SECRET.search(encode(manifest)), 'possible credential in draft')
    folder = PACKAGES / slug
    require(not PACKAGES.is_symlink() and not folder.exists() and not folder.is_symlink(), 'slug already exists')
    folder.mkdir()
    atomic(folder / 'manifest.json', encode(manifest))
    atomic(folder / 'scene.js', STUB.encode())
    atomic(folder / 'scene.css', b'/* Original scene styles */\n')
    print(f'Created disabled draft {slug}')


def audio(args):
    require(not PACKAGES.is_symlink(), 'linked package root')
    folder = PACKAGES / check_slug(args.slug)
    m = manifest_for(folder)
    if args.elevenlabs_prompt:
        require(not SECRET.search(args.elevenlabs_prompt.encode()), 'possible credential in prompt')
    if getattr(args, 'composition_plan', None) is not None:
        require(args.composition_plan.is_file(), 'composition plan file missing')
        require(not SECRET.search(args.composition_plan.read_bytes()), 'possible credential in composition plan')
    if getattr(args, 'save_raw', None) is not None:
        raw_resolved = args.save_raw.resolve()
        require(PACKAGES.resolve() not in (raw_resolved, *raw_resolved.parents),
                '--save-raw must point outside web/tv/spotlights')
    result = spotlight_audio.prepare(args)
    if not result:
        return
    data, descriptor = result
    old = m.get('audio')
    m['audio'] = descriptor
    validate_manifest(m, folder.name)
    atomic(folder / descriptor['src'], data)
    atomic(folder / 'manifest.json', encode(m))
    print(f"{descriptor['src']} ({len(data)} bytes)")
    if old and old['src'] != descriptor['src']:
        print(f"Move superseded {old['src']} outside the package before validation.")


def radar(args):
    require(1 <= args.days <= 365 and 1 <= args.limit <= 100 and re.fullmatch('[A-Z]{2}', args.region),
            'invalid radar filters')
    require(re.fullmatch(r'https?://[a-zA-Z0-9.-]+(:[0-9]+)?/?', args.url), 'expected Spectre base URL')
    query = urlencode(dict(days=args.days, limit=args.limit, region=args.region))
    with urlopen(args.url.rstrip('/') + '/api/tv/spotlights/radar?' + query, timeout=15) as response:
        data = json.load(response)
    require(data.get('ok') and isinstance(data.get('candidates'), list), 'invalid radar reply')
    campaigns = {}
    for folder in folders(PACKAGES):
        m = manifest_for(folder)
        campaigns.setdefault((m['media_type'], m['tmdb_id']), []).append(
            m['slug'] + (' (enabled)' if m['enabled'] else ' (draft)'))
    for entry in data['candidates']:
        entry['campaigns'] = campaigns.get((entry['media_type'], entry['tmdb_id']), [])
        if not args.json:
            print('{date} {territory} {event} {media_type}/{tmdb_id} {title} ({original_title}) '
                  'art={artwork} {rationale} {campaigns}'.format(**entry))
    if args.json:
        print(json.dumps(data['candidates'], ensure_ascii=False))
    elif not data['candidates']:
        print('No upcoming releases in the cached catalog.')


def validate(args):
    root = PACKAGES
    require(not root.is_symlink(), 'linked package root')
    registry = root / 'registry.json'
    build = args.command == 'build-registry'
    slug = getattr(args, 'slug', None)
    require(not (slug and args.published), '--published requires checking all packages')
    selected = [root / check_slug(slug)] if slug else list(folders(root))
    seen, published = {}, []
    for folder in selected:
        entry = package(folder, seen)
        if entry['enabled']:
            published.append(entry)
    result = dict(version=1, spotlights=published)
    validate_registry(result)
    if build:
        data = encode(result) if published else b'{"version": 1, "spotlights": []}\n'
        require(len(data) <= MAX_REGISTRY, 'oversized registry')
        atomic(registry, data)
    elif not slug:
        current = read_json(registry, MAX_REGISTRY)
        validate_registry(current)
        require(all((root / m['slug']).is_dir() for m in current['spotlights']), 'orphaned registry entry')
        if args.published:
            require(current == result, 'stale registry, run build-registry')
    print(f'OK: {len(selected)} package(s) checked, {len(published)} enabled' +
          (', registry written' if build else ''))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    scan = sub.add_parser('radar')
    scan.add_argument('--url', default='http://127.0.0.1:8092')
    scan.add_argument('--days', type=int, default=45)
    scan.add_argument('--region', default=REGION)
    scan.add_argument('--limit', type=int, default=20)
    scan.add_argument('--json', action='store_true')
    create = sub.add_parser('new')
    create.add_argument('slug')
    create.add_argument('--type', '--media-type', choices=['movie', 'tv'], required=True)
    create.add_argument('--id', '--tmdb-id', type=int, required=True)
    create.add_argument('--start', required=True)
    create.add_argument('--end', required=True)
    create.add_argument('--kicker', default='Premiere')
    create.add_argument('--countdown')
    sound = sub.add_parser('audio')
    sound.add_argument('slug')
    sources = sound.add_mutually_exclusive_group(required=True)
    sources.add_argument('--source', type=Path)
    sources.add_argument('--elevenlabs-prompt')
    sources.add_argument('--composition-plan', type=Path)
    sound.add_argument('--duration', type=float, default=24)
    sound.add_argument('--start-sec', '--start', type=float, default=0)
    sound.add_argument('--crossfade', type=float, default=1)
    sound.add_argument('--kind', choices=['music', 'sound'], default='music')
    sound.add_argument('--model', choices=(*spotlight_audio.MUSIC_MODELS, spotlight_audio.SOUND_MODEL),
                       help='defaults to music_v2_5 for music and eleven_text_to_sound_v2 for sound')
    sound.add_argument('--save-raw', type=Path, help='optional path outside web/tv/spotlights to archive raw ElevenLabs audio')
    sound.add_argument('--dry-run', action='store_true')
    check = sub.add_parser('validate')
    check.add_argument('slug', nargs='?')
    check.add_argument('--published', action='store_true', help='require registry to match enabled packages')
    sub.add_parser('build-registry')
    args = parser.parse_args(argv)
    try:
        {'radar': radar, 'new': new, 'audio': audio, 'validate': validate, 'build-registry': validate}[args.command](args)
    except (ValueError, OSError, ImportError, subprocess.SubprocessError, KeyError, TypeError,
            AttributeError, OverflowError, RecursionError) as exc:
        print(f'spotlight: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
