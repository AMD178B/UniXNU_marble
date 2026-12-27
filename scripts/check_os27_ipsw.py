#!/usr/bin/env python3
"""Check Apple ZIP metadata and pinned small members only. Never download disk images."""
import argparse
import hashlib
import io
from pathlib import Path
import plistlib
import shutil
import sys
import tempfile
from types import SimpleNamespace
import urllib.request as http
from urllib.parse import urlsplit
import zipfile

from target import DEVICE, INPUTS, KERNEL, ROOT, SYSTEM, WORKSPACE, digest, save

sys.path.insert(0, str(DEVICE / 'shared/source/scripts'))
from unixnu.ipsw import Ipsw, RangeFile, kernelcache

SYSTEM_URL = ('https://updates.cdn-apple.com/2026FallFCS/74b43a75-663b-44cc-824d-f98cb5b36867/'
              'iPhone12,1_27.3.1_24C101_Restore.ipsw')


D37_URL = ('https://updates.cdn-apple.com/2026FallFCS/70fb28d9-6aa1-4349-9756-6423adbda326/'
           'iPhone15,4_27.2_24B119_Restore.ipsw')


def d37_identity(cfg, manifest):
    if (manifest['ProductVersion'] != cfg['version'] or manifest['ProductBuildVersion'] != cfg['build']
            or cfg['product'] not in manifest['SupportedProductTypes']):
        raise ValueError('Unexpected D37 reference build')
    items = [i for i in manifest['BuildIdentities']
             if i['Info']['DeviceClass'].lower() == 'd37ap' and i['Info']['RestoreBehavior'] == 'Erase']
    if not items or len({i['Manifest']['DeviceTree']['Info']['Path'] for i in items}) != 1:
        raise ValueError('D37 device tree is missing or ambiguous')
    return items[0]


class BoundedIPSW(RangeFile):
    """Enforce both the Content-Range and a hard limit even if a server ignores Range."""
    def __init__(self, url):
        io.RawIOBase.__init__(self)
        if urlsplit(url).hostname != 'updates.cdn-apple.com' or urlsplit(url).scheme != 'https':
            raise ValueError('Expected a public Apple update URL')
        self.url, self.block, self.position, self.transferred = url, 1 << 20, 0, 0
        self.cache = {}
        with http.urlopen(http.Request(url, method='HEAD'), timeout=45) as resp:
            self.size = int(resp.headers['Content-Length'])

    def _block(self, index):
        if index not in self.cache:
            start = self.block * index
            end = min(start + self.block, self.size) - 1
            size = end - start + 1
            if start < 0 or size <= 0 or self.transferred + size > 128 << 20:
                raise ValueError('IPSW read outside the allowed range')
            req = http.Request(self.url, headers={'Range': f'bytes={start}-{end}', 'Accept-Encoding': 'identity'})
            with http.urlopen(req, timeout=60) as resp:
                if resp.status != 206 or resp.headers.get('Content-Range') != f'bytes {start}-{end}/{self.size}':
                    raise ValueError('Server did not honor byte range')
                data = resp.read(size + 1)
                if len(data) != size:
                    raise ValueError('Bad byte count')
            self.transferred += size
            self.cache[index] = data
        return self.cache[index]


def stage(src, dest, expected):
    if digest(src) != expected or dest.is_symlink():
        raise ValueError(f'Unexpected source or destination for {dest.name}')
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        with src.open('rb') as fi, dest.open('xb') as fo:
            shutil.copyfileobj(fi, fo)
    if digest(dest) != expected:
        raise ValueError(f'Conflicting local file, kept untouched: {dest.name}')


def inspect(role, apply):
    is_kernel = role == 'kernel'
    cfg = dict(KERNEL['ipsw'])
    keys = cfg['fetch'] if is_kernel else ['DeviceTree', 'StaticTrustCache', 'Cryptex1,SystemTrustCache']
    if role == 'd37':
        tree = KERNEL['ui_identity']
        cfg.update(url=D37_URL, product=tree['device_tree_product'],
                   sha256={'DeviceTree.d37ap.im4p': tree['device_tree_sha256']})
        keys = ['DeviceTree']
    elif role == 'system':
        cfg.update(url=SYSTEM_URL, version=SYSTEM['version'], build=SYSTEM['build'], sha256=SYSTEM['sha256'])
    build = cfg['build']
    out = ROOT / 'references' / build
    out.mkdir(parents=True, exist_ok=True)
    report = dict(url=cfg['url'], build=build, version=cfg['version'], target=cfg['product'],
                  role=role, members={}, images_metadata_only={})
    with BoundedIPSW(cfg['url']) as stream, zipfile.ZipFile(stream) as archive:
        report['ipsw_bytes'] = stream.size
        if archive.getinfo('BuildManifest.plist').file_size > 32 << 20:
            raise ValueError('Unexpected manifest size')
        manifest = plistlib.loads(archive.read('BuildManifest.plist'))
        source = SimpleNamespace(config=cfg, manifest=manifest)
        identity = d37_identity(cfg, manifest) if role == 'd37' else Ipsw._identity(source)
        def member(name):
            rel = identity['Manifest'][name]['Info']['Path']
            return archive.getinfo(rel)
        if role == 'system':
            for name, item in SYSTEM['images'].items():
                entry = member(name)
                if Path(entry.filename).name != Path(item['path']).name + '.aea':
                    raise ValueError('Unexpected system image name')
                report['images_metadata_only'][name] = dict(member=entry.filename, stored_bytes=entry.file_size,
                                                            expected_plain_bytes=item['bytes'], verified_plain=False)
        for key in keys:
            entry = member(key)
            name = Path(entry.filename).name
            expected = cfg['sha256'][name]
            if entry.file_size > 96 << 20 or name in ('', '.', '..') or name.endswith(('.dmg', '.aea')):
                raise ValueError('Refusing a large or unlisted member')
            data = archive.read(entry)
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError('Pin mismatch for ' + name)
            report['members'][key] = dict(file=name, sha256=expected, bytes=len(data))
            dest = out / name
            if dest.is_symlink():
                raise ValueError('Symlink at reference destination')
            if not dest.exists():
                with dest.open('xb') as f:
                    f.write(data)
            if digest(dest) != expected:
                raise ValueError('Conflicting reference: ' + name)
        report['range_bytes'] = stream.transferred
    if is_kernel:
        pin = KERNEL['kernel']['prelink']['kernelcache_sha256']
        source_file = out / report['members']['KernelCache']['file']
        with tempfile.TemporaryDirectory(dir=out) as tmp:
            src = SimpleNamespace(cache=Path(tmp), read=lambda key: source_file.read_bytes())
            result = kernelcache(SimpleNamespace(board=KERNEL), src)
            stage(result, out / result.name, pin)
            report['kernelcache'] = dict(sha256=pin, bytes=result.stat().st_size)
            if apply:
                stage(result, INPUTS / 'sdk/kernelcache.decompressed', pin)
    elif apply and role == 'd37':
        stage(out / 'DeviceTree.d37ap.im4p', WORKSPACE / tree['device_tree'], tree['device_tree_sha256'])
    elif apply:
        for name, sha in cfg['sha256'].items():
            stage(out / name, INPUTS / 'system/ipsw' / name, sha)
    report['staged'] = apply
    key = f'd37-{build}' if role == 'd37' else build
    save(ROOT / 'reports' / f'ipsw-{key}.json', report)
    print(build, report['range_bytes'], 'bytes transferred, verified', *report['members'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('role', choices=('kernel', 'system', 'd37'))
    parser.add_argument('--stage', action='store_true', help='Stage only hash-matched files for the relevant profile')
    args = parser.parse_args()
    inspect(args.role, args.stage)
