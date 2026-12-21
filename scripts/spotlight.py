#!/usr/bin/env python3
"""Author and publish bespoke Spectre TV premieres. Nothing here activates a draft."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ROOT / 'web/tv/spotlights'
sys.path.insert(0, str(ROOT / 'server'))
from tv_spotlights import (MAX_REGISTRY, check_slug, read_json, require, validate_manifest, validate_registry)
import spotlight_audio
from spotlight_validate import SECRET, manifest_for, package

STUB = """// SPOTLIGHT_DRAFT. replace this marker when the original scene is ready.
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
    result = spotlight_audio.prepare(args)
    data, descriptor = result
    old = m.get('audio')
    m['audio'] = descriptor
    validate_manifest(m, folder.name)
    atomic(folder / descriptor['src'], data)
    atomic(folder / 'manifest.json', encode(m))
    print(f"{descriptor['src']} ({len(data)} bytes)")
    if old and old['src'] != descriptor['src']:
        print(f"Move superseded {old['src']} outside the package before validation.")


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
        data = encode(result) if published else b'{"version":1,"spotlights":[]}\n'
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
    create = sub.add_parser('new')
    create.add_argument('slug')
    create.add_argument('--type', '--media-type', choices=['movie', 'tv'], required=True)
    create.add_argument('--id', '--tmdb-id', type=int, required=True)
    create.add_argument('--start', required=True)
    create.add_argument('--end', required=True)
    create.add_argument('--kicker', default='Spotlight')
    create.add_argument('--countdown')
    sound = sub.add_parser('audio')
    sound.add_argument('slug')
    sound.add_argument('--source', type=Path, required=True)
    sound.add_argument('--duration', type=float, default=24)
    sound.add_argument('--start-sec', '--start', type=float, default=0)
    sound.add_argument('--crossfade', type=float, default=1)
    check = sub.add_parser('validate')
    check.add_argument('slug', nargs='?')
    check.add_argument('--published', action='store_true', help='require registry to match enabled packages')
    sub.add_parser('build-registry')
    args = parser.parse_args(argv)
    try:
        {'new': new, 'audio': audio, 'validate': validate, 'build-registry': validate}[args.command](args)
    except (ValueError, OSError, ImportError, subprocess.SubprocessError, KeyError, TypeError,
            AttributeError, OverflowError, RecursionError) as exc:
        print(f'spotlight: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
