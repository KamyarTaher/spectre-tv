#!/usr/bin/env python3
"""Package the launcher and bundled icons as an LG webOS IPK."""
import io
import json
import os
from pathlib import Path
import tarfile
import time

ROOT = Path(__file__).resolve().parent
APP_DIR = ROOT
OUT_IPK = Path(os.getenv('OUT_DIR', ROOT / 'build')) / 'spectre-tv.ipk'


def _tar_gz_bytes(entries):
    bio = io.BytesIO()
    with tarfile.open(fileobj=bio, mode='w:gz', format=tarfile.GNU_FORMAT) as tf:
        now = int(time.time())
        for arcname, payload, mode in entries:
            ti = tarfile.TarInfo(name=arcname)
            ti.size = len(payload)
            ti.mode = mode
            ti.uid = 0
            ti.gid = 0
            ti.uname = 'root'
            ti.gname = 'root'
            ti.mtime = now
            tf.addfile(ti, io.BytesIO(payload))
    return bio.getvalue()


def _ar_archive(members):
    out = bytearray(b'!<arch>\n')
    now = str(int(time.time())).encode('ascii')
    for name, data in members:
        header = (
            f'{name:<16}'.encode('ascii') +
            f'{now.decode():<12}'.encode('ascii') +
            b'0     ' +
            b'0     ' +
            b'100644  ' +
            f'{len(data):<10}'.encode('ascii') +
            b'`\n'
        )
        assert len(header) == 60
        out.extend(header)
        out.extend(data)
        if len(data) % 2 == 1:
            out.append(ord('\n'))
    return bytes(out)


def build():
    info = json.loads((APP_DIR / 'appinfo.json').read_text(encoding='utf-8'))
    app_id = info['id']
    version = info['version']

    app_files = ['appinfo.json', 'index.html', 'launcher.js', 'icon.png', 'largeIcon.png', 'splash.png']
    data_entries = []
    total_size = 0
    prefix = f'./usr/palm/applications/{app_id}'
    for fname in app_files:
        raw = (APP_DIR / fname).read_bytes()
        total_size += len(raw)
        data_entries.append((f'{prefix}/{fname}', raw, 0o644))
    license_path = ROOT.parent / 'LICENSE'
    if license_path.is_file():
        lic_raw = license_path.read_bytes()
        total_size += len(lic_raw)
        data_entries.append((f'{prefix}/LICENSE', lic_raw, 0o644))

    data_tar = _tar_gz_bytes(data_entries)
    control_text = (
        f'Package: {app_id}\n'
        f'Version: {version}\n'
        f'Section: misc\n'
        f'Priority: optional\n'
        f'Architecture: all\n'
        f'Installed-Size: {total_size}\n'
        'Maintainer: Spectre TV Contributors\n'
        'Description: Spectre TV for LG webOS\n'
        f'webOS-Package-Format-Version: 2\n'
        f'webOS-Packager-Version: 1.0.0\n'
    ).encode('utf-8')
    control_tar = _tar_gz_bytes([('./control', control_text, 0o644)])
    ipk_bytes = _ar_archive([
        ('debian-binary', b'2.0\n'),
        ('control.tar.gz', control_tar),
        ('data.tar.gz', data_tar),
    ])

    OUT_IPK.parent.mkdir(parents=True, exist_ok=True)
    OUT_IPK.write_bytes(ipk_bytes)
    print(f'Built {OUT_IPK} ({len(ipk_bytes)} bytes) for {app_id} v{version}')


if __name__ == '__main__':
    build()
