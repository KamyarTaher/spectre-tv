#!/usr/bin/env python3
"""Every page asks for its files as name?v=N. A changed file must ask under a new N, or a device keeps the old one.

Run it after editing a file in web/: it raises N wherever it is written and records the new content in
tests/versions.json. With --check it only reports what was forgotten, and exits 1."""
import hashlib
import json
from pathlib import Path
import re
import sys

ASKED = re.compile(r'''(?<=["'(])(/[\w./-]+)\?v=([a-z]*)(\d+)(?=["')])''')


def scan(root):
    """{asset: (prefix, number, [files that ask for it])}, for the assets that exist under web/."""
    found = {}
    for source in sorted((root / 'web').rglob('*')):
        if source.suffix not in ('.html', '.js', '.css') or 'vendor' in source.parts or not source.is_file():
            continue
        for asset, prefix, number in ASKED.findall(source.read_text(encoding='utf-8')):
            if (root / 'web' / asset[1:]).is_file():
                known = found.setdefault(asset, (prefix, int(number), []))
                if known[:2] != (prefix, int(number)):
                    raise SystemExit(f'{asset} is asked for under two versions')
                known[2].append(source)
    if not found:
        raise SystemExit('no versioned asset found')
    return found


def digest(root, asset):
    return hashlib.sha256((root / 'web' / asset[1:]).read_bytes()).hexdigest()[:16]


def main(root, check):
    record = root / 'tests' / 'versions.json'
    known = json.loads(record.read_text()) if record.is_file() else {}
    forgotten = []
    # An asset may itself name another one: raising a number changes that file too.
    for _ in range(10):
        found = scan(root)
        stale = [(asset, *found[asset]) for asset in sorted(found)
                 if known.get(asset, {}).get('sha') != digest(root, asset)]
        if check:
            forgotten = [asset for asset, prefix, number, _ in stale]
            forgotten += [a for a in found if a not in forgotten and known[a]['v'] != f'{found[a][0]}{found[a][1]}']
            break
        if not stale:
            break
        for asset, prefix, number, sources in stale:
            version = f'{prefix}{number}'
            if known.get(asset, {}).get('v') == version:
                version = f'{prefix}{number + 1}'
                for source in sources:
                    text = source.read_text(encoding='utf-8')
                    source.write_text(text.replace(f'{asset}?v={prefix}{number}', f'{asset}?v={version}'), encoding='utf-8')
                print(f'{asset} is now v={version}')
            known[asset] = {'v': version, 'sha': digest(root, asset)}
    if check:
        for asset in forgotten:
            print(f'{asset} changed: run scripts/asset-versions.py', file=sys.stderr)
        return bool(forgotten)
    record.write_text(json.dumps({a: known[a] for a in sorted(found)}, indent=1) + '\n')
    return 0


if __name__ == '__main__':
    args = [a for a in sys.argv[1:] if a != '--check']
    sys.exit(main(Path(args[0]) if args else Path(__file__).resolve().parents[1], '--check' in sys.argv))
