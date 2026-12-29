"""Verify the os27 SDK and report ZIPs without extracting or decrypting the SDK."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import zipfile


def check(ok, message):
    if not ok:
        raise ValueError(message)


def sha(handle):
    return hashlib.file_digest(handle, 'sha256').hexdigest()


def archive(path, expected):
    with path.open('rb') as f:
        check(sha(f) == expected, 'Archive hash mismatch: ' + path.name)
    z = zipfile.ZipFile(path)
    if len(z.infolist()) != len(set(z.namelist())) or len(z.infolist()) > 48:
        z.close()
        raise ValueError('Duplicate or excessive ZIP entries')
    return z


def verify(sdk, sdk_hash, reports, report_hash):
    enc = 'release-sdk.tar.gz.enc'
    with archive(sdk, sdk_hash) as z:
        check(set(z.namelist()) == {enc, 'SHA256SUMS', 'HMAC-SHA256'}, 'Unexpected SDK ZIP contents')
        check(z.getinfo(enc).file_size < 6 << 30, 'SDK exceeds the supported size')
        with z.open(enc) as f:
            encrypted = sha(f)
        for name in ('SHA256SUMS', 'HMAC-SHA256'):
            check(z.getinfo(name).file_size < 256, 'Unexpected checksum length')
            line = z.read(name).decode().split()
            check(len(line) == 2 and line[1] == enc and re.fullmatch('[a-f0-9]{64}', line[0]), name)
            if name == 'SHA256SUMS':
                check(encrypted == line[0], 'Wrong encrypted SDK digest')
    with archive(reports, report_hash) as z:
        check(sum(i.file_size for i in z.infolist()) < 400 << 20, 'Oversized reports')
        check(z.testzip() is None, 'Report CRC mismatch')
        def report(name):
            return json.loads(z.read('reports/' + name + '.json'))
        raw = z.read('reports/SDK-SHA256SUMS')
        rt = report('roundtrip')
        check(encrypted == rt['encrypted_sha256'], 'SDK and reports are from different builds')
        check(hashlib.sha256(raw).hexdigest() == rt['sums_sha256'], 'Manifest hash mismatch')
        sums = {}
        for line in raw.decode().splitlines():
            h, name = line.split('  ', 1)
            check(re.fullmatch('[a-f0-9]{64}', h) and name not in sums, 'Malformed manifest')
            check(name.startswith(('sdk/', 'kernel/')) and '..' not in name.split('/'), 'Unexpected path')
            sums[name] = h
        check(len(sums) == rt['verified'], 'Incomplete readback')
        release, board = report('release'), report('board')
        check(release['config'] == 'RELEASE_ARM64_BCM2837' and
              release['xnu'] == 'ac9718fb1af618d5ce8678d0dc6e8a58f252216f', 'Unexpected XNU')
        base = 'tree/build/xnu/ios-release-obj/' + release['config'] + '/'
        mach = 'mach.release.bcm2837'
        lto = release['lto']
        check(type(lto) is bool, 'Missing LTO mode')
        lists = ('ltolink.filelist', 'nonltolink.filelist', 'nonlto.o.json') if lto else ('link.filelist',)
        required = {base + n for n in ('.LDFLAGS', 'compile_commands.json', *lists)}
        required.update(base + mach + '.link/' + mach + ext for ext in ('.a', '.linkarguments', '.linkarchives'))
        check(required <= release['files'].keys(), 'Missing RELEASE inputs')
        if lto:
            info = report('lto')
            check(min(info['bitcode'], info['native'], info['generated']) > 0, 'Empty LTO stage')
            check(info['members'] == info['native'] + info['generated'], 'Incorrect archive count')
            core = release['files'][base + mach + '.link/' + mach + '.a']
            check(sums['kernel/core.a'] == info['core_sha256'] == core, 'Wrong core archive')
            outputs = [n for n in sums if n == 'sdk/' + base + 'justlto.o' or
                       (n.startswith('sdk/' + base + 'justlto.o/') and n.endswith('.o'))]
            check(len(outputs) == info['generated'], 'Missing native LTO output')
        records = [n for n in sums if re.fullmatch(re.escape('sdk/' + base) + r'[^/]+/RELEASE/[^/]+\.(?:cpo|o)\.json', n)]
        check(len(records) == release['records'] > 0, 'Incorrect RELEASE record count')
        check(all(n.removesuffix('.json') in sums for n in records), 'Missing RELEASE object')
        check('sdk/tree/.cache/fakeroot/usr/local/lib/kernel/libfirehose_kernel.a' in sums, 'Missing firehose')
        for name, digest in release['files'].items():
            check(sums['sdk/' + name] == digest, name)
        refs = report('references')
        check(refs['revisions']['xnu']['commit'] == release['xnu'] and refs['staged'], 'Unstaged reference')
        for name, h in refs['files'].items():
            check(sums['sdk/' + name] == h, name)
        for name, h in report('headers')['restored'].items():
            check(sums['sdk/xnu/' + name] == h, name)
        series = report('xnu-series')
        check(series['revision'] == release['xnu'], 'Wrong patch base')
        for group in ('shared', 'board'):
            test = series['tests'][group]
            check(len(test['series']) == test['selected'] == test['applied'] > 0, 'Incomplete ' + group + ' patches')
        shared, device = (series['tests'][g]['series'] for g in ('shared', 'board'))
        applied = report('patches')
        check(device[:len(shared)] == shared and len(shared) < len(device), 'Incorrect patch order')
        check([(p['path'], p['sha256']) for p in device] == list(applied.items()), 'Patch digest mismatch')
        check(not board['failed'] and bool(board['compiled']), 'Board compilation errors')
        check(set(board['deferred']) <= {'MarbleExecutableDirectory27.c'}, 'Unexpected deferred source')
        if 'reports/board-archives.json' in z.namelist() or any(n.startswith('kernel/board-objects/') for n in sums):
            archives = report('board-archives')
            expected = {'libMarbleBoot.a': 6, 'libMarbleGpu.a': 34, 'libMarbleStorage.a': 3}
            check(not board['deferred'] and set(archives) == set(expected), 'Incomplete board archives')
            for name, count in expected.items():
                entry = archives[name]
                check(entry['members'] == count and sums['kernel/board-objects/' + name] == entry['sha256'], name)
        products = {'pthread': 'libpthread-kernel/libpthread_kernel.a',
                    'crypto': 'corecrypto-2023/libcorecrypto_kernel_noasm.a',
                    'namespace': 'corecrypto-2023/libcorecrypto_kernel_noasm-namespaced.a'}
        prefix = 'sdk/tree/build/'
        if 'reports/dependencies.json' in z.namelist() or any(prefix + f in sums for f in products.values()):
            deps = report('dependencies')
            check(set(deps) == set(products), 'Incomplete kernel dependencies')
            for name, path in products.items():
                check(deps[name]['exit'] == 0 and deps[name]['sha256'] == sums[prefix + path], name)
            names = ('kalloc_type_impl', 'kfree_type_impl', 'mach_vm_allocate', 'mach_vm_deallocate',
                     'mach_vm_map', 'vm_fault', 'IOMallocData')
            check(report('external-kpi') == {'_' + n: '_' + n + '_external' for n in names}, 'KPI mismatch')
        recipes = {n for n in sums if n.startswith('sdk/marble-') and n.endswith('.command.json')}
        groups = {'boot': ('MarbleCpu', 'MarbleDisplay', 'MarbleMetal', 'MarbleExecutableDirectory27',
                           'MarbleCpuSleep', 'MarbleRtc', 'MarbleSystemOS'),
                  'storage': ('MarbleUfs', 'MarbleRootDisk', 'IOBlockStorageDevice'),
                  'gpu': ('MarbleGpu', 'MarbleGmu', 'MarbleAdreno', 'MarbleZap', 'NativeAdrenoAccelerator'),
                  'platform': ('ArmCpu27', 'ArmDTPlatform')}
        for group, names in groups.items():
            for name in names:
                check(f'sdk/marble-{group}/obj/{name}.command.json' in recipes, 'Missing ' + name)
        for name in [*board['compiled'], *board['deferred']]:
            recipe, = [n for n in recipes if n.endswith('/' + Path(name).stem + '.command.json')]
            obj = recipe.removesuffix('.command.json') + '.o'
            if name in board['deferred']:
                check(obj not in sums, 'Stale object for deferred source: ' + name)
            else:
                unit = board['compiled'][name]
                check(sums[recipe] == unit['recipe'] and sums[obj] == unit['object'], name)
        check(len(recipes) == len(board['compiled']) + len(board['deferred']), 'Record count mismatch')
        for name in ('libArmDTPlatform.a', 'libArmCpu.a'):
            check('kernel/' + name in sums, 'Missing ' + name)
    return dict(lto=lto, encrypted_sha256=encrypted, readback_entries=len(sums), release_records=release['records'],
                board_records=len(recipes), compiled=len(board['compiled']), deferred=board['deferred'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sdk', type=Path)
    parser.add_argument('sdk_hash')
    parser.add_argument('reports', type=Path)
    parser.add_argument('report_hash')
    print(json.dumps(verify(**vars(parser.parse_args())), indent=2))
