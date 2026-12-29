"""Check the pinned OS and build a disposable offline Data seed on macOS."""
from pathlib import Path
import os
import plistlib
import shutil
import subprocess as sp
import sys
from types import SimpleNamespace
from check_os27_ipsw import SYSTEM_URL, Ipsw
from target import DEVICE, KERNEL, ROOT, SYSTEM, digest, save

SHARED = DEVICE / 'shared/source/scripts'
DBR = DEVICE / 'shared/sources/DarwinBoot/Test'
sys.path.insert(0, str(DBR))
import packed_ramdisk


def image(source, key):
    spec = SYSTEM['images'][key]
    name = Path(spec['path']).name
    if source.member(key) != name + '.aea':
        raise ValueError('Wrong image member')
    print('Fetching', key, name, flush=True)
    try:
        path = source.disk_image(key)
    except Exception as exc:
        # Upstream errors can include stderr from key lookup.
        raise RuntimeError('Unable to prepare ' + key + ' (' + type(exc).__name__ + ')') from None
    if path.stat().st_size != spec['bytes'] or digest(path) != spec['sha256']:
        raise ValueError('Unverified system image')
    return path


def main(posters=False):
    if sys.platform != 'darwin':
        raise SystemExit('macOS is required')
    root = ROOT / 'seed-test'
    root.mkdir(parents=True)
    cfg = dict(KERNEL['ipsw'], url=SYSTEM_URL, version=SYSTEM['version'],
               build=SYSTEM['build'], sha256=SYSTEM['sha256'])
    source = Ipsw(SimpleNamespace(board={'ipsw': cfg}, out_root=root), SYSTEM_URL)
    report = ROOT / 'reports/first-install.json'
    result = {'build': SYSTEM['build'], 'images': {}, 'test_only': True}
    for key in ('OS', 'Cryptex1,SystemOS'):
        path = image(source, key)
        result['images'][key] = SYSTEM['images'][key]['sha256']
        save(report, result)
        if key == 'OS':
            mount = root / 'os'
            mount.mkdir()
            raw = sp.check_output(['hdiutil', 'attach', '-readonly', '-nobrowse',
                                   '-mountpoint', mount, '-plist', path])
            try:
                tree = plistlib.loads(raw)['system-entities']
                if not any(x.get('mount-point') == str(mount) for x in tree):
                    raise ValueError('Wrong OS mount')
                if posters:
                    from target import BUILD
                    from marble_posters import write_providers
                    work = BUILD / 'kernel'
                    work.mkdir(parents=True, exist_ok=True)
                    cache = plistlib.loads((mount / 'System/Library/xpc/launchd.plist').read_bytes())
                    write_providers(mount, cache, work)
                    include = work / 'MarblePosterProviders.inc'
                    save(ROOT / 'reports/posters.json', dict(source='OS launchd.plist', build=SYSTEM['build'],
                         sha256=digest(include), records=len(include.read_text().splitlines())))
                    return
                # Both upstream tools resolve DarwinBoot relative to a different layout.
                scratch = root / 'tools'
                (scratch / 'scripts').mkdir(parents=True)
                (scratch / 'build').mkdir()
                for script in ('make-data-seed.py', 'seed-data-grow.py'):
                    shutil.copyfile(SHARED / script, scratch / 'scripts' / script)
                seed = root / 'test.dbr'
                sp.run([sys.executable, scratch / 'scripts/make-data-seed.py', mount, seed,
                        '--gib', '3', '--build', SYSTEM['build']], check=True,
                       env=dict(os.environ, PYTHONPATH=str(DBR)))
                size, extents = packed_ramdisk.regions(seed.read_bytes())
                if size != 3 * 1024**3 or not extents or extents[0][0] or bytes(extents[0][1][32:36]) != b'NXSB':
                    raise ValueError('Incorrect APFS test seed')
                result['test_seed'] = dict(bytes=size, sha256=digest(seed))
                save(report, result)
            finally:
                sp.run(['hdiutil', 'detach', mount], check=True)
        # Only release freshly downloaded runner scratch after verification.
        for p in (path, path.with_suffix('.dmg.aea')):
            if p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(root.resolve()):
                p.unlink()
    print('Both image pins and 3 GiB test seed verified')


if __name__ == '__main__':
    main(sys.argv[1:] == ['--posters'])
