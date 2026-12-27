#!/usr/bin/env python3
"""Validate an Actions Mesa ZIP against a trusted archive digest and the local os27 ABI."""
import argparse
import hashlib
import json
from pathlib import Path
import os
import re
import stat
import tempfile
import zipfile

from build_marble_mesa import MESA_LIBS, PATCH, REV
from check_os27 import MESA_PATCH
from target import IOS_TARGET, ROOT, digest, save
from verify_os27_mesa import HEADERS, MESA_BLD, ios_archive


FILES = frozenset((*MESA_LIBS, *HEADERS))
META = {'manifest.json', 'SHA256SUMS'}


def verify_table(text):
    table = {}
    for line in text.splitlines():
        m = re.fullmatch(r'([0-9a-f]{64})  ([A-Za-z0-9_./-]+)', line)
        if not m or m[2] in table:
            raise ValueError('Invalid or duplicate digest entry')
        table[m[2]] = m[1]
    if set(table) != FILES | {'manifest.json'}:
        raise ValueError('Missing or unrecognized digest entries')
    return table


def read_zip(path, expected):
    if not re.fullmatch('[0-9a-f]{64}', expected) or digest(path) != expected:
        raise ValueError('Actions artifact SHA-256 mismatch')
    if digest(PATCH) != MESA_PATCH:
        raise ValueError('Recheck the local Mesa patch')
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if len(names) != len(set(names)) or set(names) != FILES | META:
            raise ValueError('Expected the exact os27 Mesa artifact file list')
        if sum(i.file_size for i in z.infolist()) > 256 << 20:
            raise ValueError('Unexpected archive size')
        for i in z.infolist():
            file_type = stat.S_IFMT(i.external_attr >> 16)
            if (file_type not in (0, stat.S_IFREG) or i.flag_bits & 1 or not i.file_size
                    or (i.filename in META and i.file_size > 65536)):
                raise ValueError('Unexpected entry type or size')
        table = verify_table(z.read('SHA256SUMS').decode('ascii'))
        blobs = {}
        counts = {}
        for name, sha in table.items():
            data = z.read(name)
            if hashlib.sha256(data).hexdigest() != sha:
                raise ValueError('Digest mismatch for ' + name)
            if name in MESA_LIBS:
                counts[name] = ios_archive(data)
            blobs[name] = data
    manifest = json.loads(blobs.pop('manifest.json'))
    info = dict(target=IOS_TARGET, mesa=REV, patch=MESA_PATCH, headers=len(HEADERS),
                members=counts, objects=sum(counts.values()))
    if manifest != info:
        raise ValueError('Artifact profile or archive member count mismatch')
    return blobs, dict(info, artifact_sha256=expected, sha256=table)


def stage(blobs, folder):
    if set(blobs) != FILES:
        raise ValueError('Incomplete payload')
    # Only an empty destination or a verified identical previous import is accepted.
    if folder.is_symlink() or folder.resolve() != folder:
        raise ValueError('Unexpected SDK destination')
    if folder.exists():
        if not folder.is_dir():
            raise ValueError('Not a directory')
        found = set()
        for p in folder.rglob('*'):
            if p.is_symlink():
                raise ValueError('Unexpected link in existing Mesa tree')
            if not p.is_dir():
                name = p.relative_to(folder).as_posix()
                if name not in FILES or not p.is_file() or digest(p) != hashlib.sha256(blobs[name]).hexdigest():
                    raise ValueError('Existing SDK Mesa tree differs')
                found.add(name)
        if found != FILES:
            raise ValueError('Refusing to mix outputs with an existing Mesa tree')
        return
    folder.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=folder.parent) as td:
        work = Path(td) / 'mesa-build'
        for name, data in blobs.items():
            p = work / name
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open('xb') as out:
                out.write(data)
            if digest(p) != hashlib.sha256(data).hexdigest():
                raise ValueError('Readback failed for ' + name)
        if folder.exists() or folder.is_symlink():
            raise ValueError('Another Mesa tree appeared during import')
        work.rename(folder)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('zip', type=Path)
    parser.add_argument('sha256', help='Use the sha256 digest returned by the Actions API')
    parser.add_argument('--stage', action='store_true')
    args = parser.parse_args()
    if 'MARBLE_OUTPUT' not in os.environ or not ROOT.is_absolute() or ROOT.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        parser.error('Set an absolute MARBLE_OUTPUT outside the checkout')
    if Path('/proc/sys/kernel/osrelease').exists() and 'microsoft' in Path('/proc/sys/kernel/osrelease').read_text().lower():
        if not ROOT.resolve().is_relative_to('/mnt/d'):
            parser.error('Use a D: output directory under /mnt/d on WSL')
    expected = args.sha256.removeprefix('sha256:')
    blobs, report = read_zip(args.zip, expected)
    if args.stage:
        stage(blobs, MESA_BLD)
    save(ROOT / 'reports/mesa-import.json', dict(report, staged=args.stage))
    print(IOS_TARGET, len(MESA_LIBS), 'libraries,', report['objects'], 'members,',
          len(HEADERS), 'headers, staged =', args.stage)


if __name__ == '__main__':
    main()
