"""Fail-closed package checks shared by authoring, CI and publication."""
import hashlib
import json
from pathlib import Path
import re
import subprocess

from server.tv_spotlights import THEME, read_json, require, validate_manifest
from spotlight_audio import MAX_AUDIO, verify_audio

JS_MAX, CSS_MAX, ART_MAX = 48 * 1024, 16 * 1024, 1536 * 1024
SECRET = re.compile(rb'(?i)(?:\b(?:sk[-_]|gh[pousr]_)[\w-]{14,}|-----BEGIN [\w ]*PRIVATE KEY|'
                    rb'\b(?:xi-api-key|api[_-]?key|access[_-]?token|authorization|password|secret)\b["\x27 ]*[:=]|'
                    rb'\bbearer\s+[\w.-]{10,}|ELEVENLABS_API_KEY)')


def css_check(text, assets):
    try:
        import tinycss2 as css
    except ImportError:
        raise ValueError('install tinycss2 >= 1.4 for scene validation') from None
    # Ubuntu's older tinycss2 rejects nested style blocks. It must fail closed.
    parse_block = getattr(css, 'parse_blocks_contents', css.parse_declaration_list)
    safe = {'opacity', 'transform', '-webkit-transform'}

    def tokens(items):
        for token in items:
            require(token.type != 'error', 'invalid CSS token')
            if token.type == 'url':
                require(token.value in assets, 'unknown CSS asset')
            if token.type == 'function':
                name = token.lower_name
                require(name not in ('has', 'image-set', '-webkit-image-set', 'image', 'paint'), 'unsafe CSS function')
                if name == 'url':
                    args = [arg for arg in token.arguments if arg.type not in ('whitespace', 'comment')]
                    require(len(args) == 1 and args[0].type == 'string' and args[0].value in assets, 'unknown CSS URL')
                tokens(token.arguments)
            if hasattr(token, 'content'):
                tokens(token.content)

    def declarations(nodes, frames=False):
        props = {re.sub('^-(?:webkit|moz|ms|o)-', '', n.lower_name) for n in nodes if n.type == 'declaration'}
        require('transition-duration' not in props or props.intersection({'transition', 'transition-property'}),
                'transition-duration defaults to all properties without a property list')
        for node in nodes:
            require(node.type in ('qualified-rule', 'at-rule', 'declaration'), 'invalid CSS')
            if node.type == 'declaration':
                prop = re.sub('^-(?:webkit|moz|ms|o)-', '', node.lower_name)
                require(prop != 'backdrop-filter', 'backdrop-filter is forbidden')
                if prop == 'pointer-events':
                    require(css.serialize(node.value).strip().lower() == 'none', 'decorative layers cannot receive input')
                require(not (node.important and prop.startswith(('animation', 'transition'))),
                        'host owns the animation timeline')
                require(not frames or prop in safe, 'non-compositor keyframe')
                tokens(node.value)
                if prop in ('transition', 'transition-property'):
                    groups = [[]]
                    for tok in node.value:
                        if tok.type == 'literal' and tok.value == ',':
                            groups.append([])
                        elif tok.type not in ('whitespace', 'comment'):
                            groups[-1].append(tok)
                    for group in groups:
                        require(group and group[0].type == 'ident' and group[0].lower_value in safe | {'none'},
                                'non-compositor transition')
                        for tok in group[1:]:
                            require(prop == 'transition' and (
                                (tok.type == 'dimension' and tok.lower_unit in ('s', 'ms'))
                                or (tok.type == 'function' and tok.lower_name in ('cubic-bezier', 'steps', 'linear'))
                                or (tok.type == 'ident' and tok.lower_value in
                                    ('linear', 'ease', 'ease-in', 'ease-out', 'ease-in-out', 'step-start', 'step-end'))),
                                    'invalid transition shorthand')
                continue
            tokens(node.prelude)
            prelude = css.serialize(node.prelude).lower()
            require(':host' not in prelude and '::slotted' not in prelude, 'style only decorative layers')
            if node.type == 'at-rule':
                rule = node.lower_at_keyword
                require(rule in ('media', 'supports', 'layer', 'keyframes', '-webkit-keyframes') and node.content is not None,
                        'forbidden CSS at-rule')
                children = css.parse_rule_list(node.content, skip_whitespace=True, skip_comments=True)
                declarations(children, frames or rule.endswith('keyframes'))
            else:
                declarations(parse_block(node.content, skip_whitespace=True, skip_comments=True), frames)

    rules = css.parse_stylesheet(text, skip_whitespace=True, skip_comments=True)
    require(all(node.type in ('qualified-rule', 'at-rule') for node in rules), 'invalid stylesheet')
    declarations(rules)
    return bool(rules)


def js_check(source, manifest, assets):
    require(not re.search(r'\b(?:import|requestAnimationFrame|setTimeout|setInterval|AudioContext|XMLHttpRequest|'
                          r'WebSocket|Worker|postMessage|eval|globalThis|self|window|document)\b|://|\.\./', source),
            'use only the isolated scene API and package assets')
    require(not re.search(r'\bfetch\s*\((?!\s*ctx\.asset\()', source), 'fetch only ctx.asset() paths')
    check = subprocess.run(['node', '--check', '--input-type=module'], input=source, capture_output=True,
                           text=True, timeout=5)
    require(check.returncode == 0, 'scene.js syntax error')
    result = subprocess.run(['node', '--experimental-vm-modules', '--max-old-space-size=64',
                             str(Path(__file__).with_name('spotlight-check.cjs'))],
                            input=json.dumps(dict(source=source, manifest=manifest, assets=assets)),
                            capture_output=True, text=True, timeout=5)
    require(result.returncode == 0, 'scene lifecycle failed (mount, pause, resume, dispose or asset)')


def manifest_for(folder):
    require(folder.is_dir() and not folder.is_symlink(), 'missing or linked campaign')
    path = folder / 'manifest.json'
    manifest = read_json(path)
    require(not SECRET.search(path.read_bytes()), 'possible credential in manifest')
    validate_manifest(manifest, folder.name)
    return manifest


def package(folder, seen):
    m = manifest_for(folder)
    audio = (m.get('audio') or {}).get('src')
    files = {}
    assets = []
    size = decoded = 0
    for path in sorted(folder.rglob('*')):
        name = path.relative_to(folder).as_posix()
        require(not path.is_symlink(), 'linked files forbidden')
        if path.is_dir():
            require(name == 'assets', 'unexpected directory')
            continue
        require(path.is_file(), 'expected regular file')
        limit = {'manifest.json': 16384, 'scene.js': JS_MAX, 'scene.css': CSS_MAX, audio: MAX_AUDIO}.get(name)
        if limit is None:
            require(re.fullmatch(r'assets/[a-z0-9][a-z0-9_-]*\.[a-f0-9]{8,64}\.(?:png|webp|jpg|jpeg)', name),
                    'unexpected file or unhashed artwork')
            assets.append(name)
            size += path.stat().st_size
            limit = ART_MAX
            require(size <= limit, 'combined art >1536 KiB')
        require(path.stat().st_size <= limit, 'oversized ' + name)
        data = path.read_bytes()
        require(not SECRET.search(data), 'possible credential in package')
        digest = hashlib.sha256(data).hexdigest()
        files[name] = digest
        if name == audio or name in assets:
            require(digest.startswith(name.split('.')[-2]), 'content hash mismatch')
        if name == audio:
            require(THEME.fullmatch(name), 'unexpected theme filename')
            verify_audio(path, m['audio']['loop_samples'])
        if name in assets:
            from PIL import Image
            with Image.open(path) as im:
                require(im.format in ('JPEG', 'PNG', 'WEBP') and not getattr(im, 'is_animated', False)
                        and max(im.size) <= 3840, 'oversized or animated texture')
                decoded += im.width * im.height * 4
                require(decoded <= 36 * 1024 ** 2, 'decoded textures exceed 36 MiB')
                im.load()
    require(not audio or audio in files, 'missing theme')
    require({'scene.js', 'scene.css'} <= files.keys(), 'missing scene files')
    source = (folder / 'scene.js').read_text(encoding='utf-8')
    styled = css_check((folder / 'scene.css').read_text(encoding='utf-8'), assets)
    js_check(source, m, assets)
    if m['enabled']:
        require('SPOTLIGHT_DRAFT' not in source, 'unfinished creative work')
    for name, digest in files.items():
        if name == 'manifest.json' or (name == 'scene.css' and not styled) or (
                name == 'scene.js' and 'SPOTLIGHT_DRAFT' in source):
            continue
        require(seen.setdefault(digest, folder.name) == folder.name, 'duplicate creative content')
    revision = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()[:12]
    return dict(m, revision=revision)
