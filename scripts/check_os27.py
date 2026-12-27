#!/usr/bin/env python3
"""Check os27 source pins and local input requirements without importing the board SDK."""
import argparse
import json
import os
from pathlib import Path
import platform
import re
import sys
import shutil
import subprocess as sp
import tomllib

from build_marble_mesa import REV, PATCH, verify_mesa_source
from marble_gpu_sources import gpu_sources
from marble_native_metal import MESA_INCLUDE_SRC, MESA_LIBS, NM_REPO
from prepare_marble_voice import ROUTES
from target import DEVICE, ROOT, INPUTS, WORKSPACE, SYSTEM, KERNEL, IOS_TARGET, digest, save, storage

NATIVE_METAL = 'c3115441c989448d3baae773109016e10b47c716'
MESA_PATCH = 'e7933039f99bd86efdcd855bd13c35ec5ad60dabd31f36598b0291f84a3aff84'
SOC = tomllib.loads((DEVICE / 'board.toml').read_text())
XIGUA = json.loads((DEVICE / 'package/xigua/UPSTREAM.json').read_text())
BASE = 'sdk/tree/build/xnu/ios-release-obj/RELEASE_ARM64_BCM2837'
MACH = 'mach.release.bcm2837'


def revision(repo):
    return sp.check_output(['git', '-C', repo, 'rev-parse', 'HEAD'], text=True).strip()


def check_sources():
    from build_ioaudio import STOCK_SHA256
    from marble_board_sources import prepare_board_sources
    from marble_panel_commands import generate
    from marble_xigua import qcom_source, prepare_bridge
    import build_ioaudio

    qcom = qcom_source()
    xigua = Path(os.environ.get('MARBLE_XIGUA', WORKSPACE / 'work/upstream/unixnu-xigua'))
    versions = {'board': revision(DEVICE), 'mesa': REV, 'mesa_patch': digest(PATCH)}
    for name, repo, expected in [
            ('NativeMetal', NM_REPO, NATIVE_METAL),
            ('unixnu-xigua', xigua, XIGUA['revision']),
            ('QcomBaseband', qcom, XIGUA['files']['LICENSE.coachz']['revision'])]:
        versions[name] = revision(repo)
        if versions[name] != expected or sp.check_output(['git', '-C', repo, 'status', '--porcelain', '--untracked-files=normal']):
            raise ValueError('Wrong revision or modified dependency: ' + name)
    if REV != '85fda3b36405bcaea8bffc64aa4f2651dc90770d' or digest(PATCH) != MESA_PATCH:
        raise ValueError('Mesa source or patch changed')
    if (SYSTEM['build'], KERNEL['ipsw']['build'], IOS_TARGET) != ('24C101', '24B119', 'arm64e-apple-ios27.2'):
        raise ValueError('Review new system and ABI targets separately')
    if KERNEL['kernel']['prelink']['kernelcache_sha256'] != STOCK_SHA256:
        raise ValueError('IOAudio and prelink kernelcache disagree')
    for script in ['test_marble_sources.py', 'test_marble_metal_link.py']:
        sp.run([sys.executable, '-B', DEVICE / 'scripts' / script], check=True)
    scratch = ROOT / 'build/checks'
    scratch.mkdir(exist_ok=True, parents=True)
    prepare_board_sources(scratch)
    generate(scratch)
    modem = prepare_bridge(qcom, scratch)
    build_ioaudio.prepare(scratch)
    versions['staged_modem_sha256'] = digest(modem)
    versions['xigua_input_count'] = len(XIGUA['files'])
    spec = SOC['device_tree']
    roots = {'device': DEVICE, 'soc': DEVICE / 'socs' / SOC['board']['soc_source']}
    def resolve(value):
        key, _, path = value.partition(':')
        return roots[key] / path
    dtb = scratch / 'marble-hardware.dtb'
    cmd = ['dtc', '-I', 'dts', '-O', 'dtb', '-o', dtb]
    for inc in spec['include_dirs']:
        cmd.extend(['-i', resolve(inc)])
    sp.run([*cmd, resolve(spec['source'])], check=True)
    compatible = sp.check_output(['fdtget', dtb, '/', 'compatible'], text=True).split()
    if compatible != ['xiaomi,marble', 'qcom,sm7475']:
        raise ValueError('Unexpected device tree')
    versions.update(hardware_dtb_sha256=digest(dtb), compatible=compatible)
    save(ROOT / 'reports/sources.json', versions)
    print('Source checks passed', versions)


def inspect_file(path, sha=None, size=None):
    if not path.is_file():
        return 'missing'
    if not path.stat().st_size or (size is not None and path.stat().st_size != size):
        return 'size-mismatch'
    if sha is not None:
        return 'verified' if digest(path) == sha else 'hash-mismatch'
    return 'present'


def valid_recipe(data, root=False):
    """Verify only the fields used by kernel_toolchain.compile_source and relocate."""
    if not isinstance(data, dict):
        return False
    cwd, src, args = (data.get(k) for k in ('directory', 'source', 'arguments'))
    if (not isinstance(cwd, str) or not cwd or not isinstance(src, str) or not src
            or not isinstance(args, list) or not all(isinstance(v, str) for v in args)
            or src not in args or '-o' not in args[:-1]):
        return False
    if root:
        prefix, marker, _ = cwd.partition('/tree/build/')
        return bool(marker and prefix and prefix.startswith('/') and '/outputs/' in prefix)
    return True


def inspect_inputs():
    """Inventory only. A present file has not been authenticated or boot-tested."""
    results = {}
    def check(group, name, sha=None, size=None, path=None):
        results.setdefault(group, {})[name] = inspect_file(path or INPUTS / name, sha, size)
    def directory(group, name):
        folder = INPUTS / name
        results.setdefault(group, {})[name] = 'present' if folder.is_dir() and any(folder.iterdir()) else 'missing'
    def recipe(group, name):
        check(group, name)
        if results[group][name] == 'present':
            try:
                data = json.loads((INPUTS / name).read_text())
                if not valid_recipe(data, name.endswith('/MarbleCpu.command.json')):
                    raise ValueError()
            except (ValueError, TypeError, KeyError):
                results[group][name] = 'invalid-recipe'
    for name in ['MarbleCpu', 'MarbleMetal', 'MarbleDisplay', 'MarbleExecutableDirectory27']:
        recipe('boot', 'sdk/marble-boot/obj/' + name + '.command.json')
    for name in ['MarbleRootDisk', 'MarbleUfs', 'IOBlockStorageDevice']:
        recipe('storage', 'sdk/marble-storage/obj/' + name + '.command.json')
    shared = DEVICE / 'shared/sources'
    for src in gpu_sources(DEVICE / 'package', shared, shared, Path('NativeAdrenoAccelerator.cpp')):
        recipe('gpu', 'sdk/marble-gpu/obj/' + src.stem + '.command.json')
    for name in [BASE + '/.LDFLAGS', f'{BASE}/{MACH}.link/{MACH}.linkarchives',
                 f'sdk/tree/build/xnu/fileset-reference/{MACH}.unstripped.noctf',
                 'sdk/marble-storage/generated/IOBlockStorageDevice.cpp',
                 'sdk/sensor-work/registry/vendor.bin', 'sdk/tree/scripts/build-boot-runtime.py',
                 'kernel/core.a', 'kernel/libArmDTPlatform.a']:
        check('kernel', name)
    directory('kernel', 'sdk/xnu')
    check('kernel', 'sdk/kernelcache.decompressed', KERNEL['kernel']['prelink']['kernelcache_sha256'])
    # Existing archives are copied before archive_replace. The SDK link list determines the full set.
    for name in ['libMarbleBoot.a', 'libMarbleStorage.a', 'libMarbleGpu.a', 'libArmCpu.a']:
        check('seed-archives', 'kernel/' + name)
    for name in [BASE + '/ltolink.filelist', BASE + '/nonlto.o.json', f'{BASE}/{MACH}.link/{MACH}.a']:
        check('core-rebuild-only', name)
    for item in SYSTEM['images'].values():
        check('system', 'system/' + item['path'], item['sha256'], item['bytes'])
    for name, sha in SYSTEM['sha256'].items():
        check('system', 'system/ipsw/' + name, sha)
    check('optional', 'system/libraries.json')
    for name in ['system/dyld-pins.json', 'system/os/System/Library/Frameworks/QuartzCore.framework/default.metallib']:
        check('system', name)
    for name in ['system/cryptex/System/Library/Caches/com.apple.dyld',
                 'system/os/System/Library/Posters/DownloadablePosterAppMetadata',
                 'system/os/private/var/staged_system_apps', 'system/os/Library/Wallpaper',
                 'system/os/System/Library/Audio/Plug-Ins/HAL']:
        directory('system', name)
    for name in ['report.json', 'owner.trustcache', 'runtime.gpuaddon']:
        check('runtime', 'runtime/' + name)
    report = INPUTS / 'runtime/report.json'
    if results['runtime']['runtime/report.json'] == 'present':
        try:
            data = json.loads(report.read_text())
            if data['build'] != SYSTEM['build'] or data['abi'] != 'submit-manifest':
                raise ValueError()
            for name, key in [('runtime.gpuaddon', 'addon_sha256'), ('owner.trustcache', 'trust_cache_sha256')]:
                if not isinstance(data[key], str) or not re.fullmatch('[0-9a-f]{64}', data[key]):
                    raise ValueError()
                check('runtime', 'runtime/' + name, data[key])
        except (ValueError, TypeError, KeyError):
            results['runtime']['runtime/report.json'] = 'check-build-abi-or-digest'
    from verify_os27_mesa import HEADERS, ios_archive
    check('metal', 'nm_air_precompile')
    name = 'mesa-source/meson.build'
    check('metal', name, path=MESA_INCLUDE_SRC / 'meson.build')
    if results['metal'][name] == 'present' and 'MARBLE_MESA_SOURCE' in os.environ:
        try:
            verify_mesa_source(MESA_INCLUDE_SRC)
            results['metal'][name] = 'verified'
        except (ValueError, OSError, sp.CalledProcessError):
            results['metal'][name] = 'check-mesa-source'
    for lib in MESA_LIBS:
        name = 'mesa-build/' + lib
        check('metal', name)
        if results['metal'][name] == 'present':
            try:
                ios_archive((INPUTS / name).read_bytes())
                results['metal'][name] = 'abi-checked'
            except ValueError:
                results['metal'][name] = 'invalid-ios-archive'
    # The libraries alone cannot supply the generated headers used by the C++ plugin.
    for header in HEADERS:
        check('mesa-headers', 'mesa-build/' + header)
    for name in ['adsp2.mbn', 'slpi2.mbn', 'uefi/MarbleBootstrap.efi', 'uefi/UniXNU.efi', 'uefi/DarwinBoot.efi']:
        check('firmware', 'firmware/' + name)
    platform_root = Path(os.environ.get('MARBLE_FIRMWARE', DEVICE / 'firmware'))
    for name in ['Mu-Silicium/' + SOC['firmware']['fd'].format(target='RELEASE'),
                 'marble_live.dtb', 'bin/clang', 'bin/llvm-objcopy']:
        check('platform', name, path=platform_root / name)
    for name in ['identity.adt', 'board.json']:
        check('local', name)
    if results['local']['board.json'] == 'present':
        try:
            storage()
            results['local']['board.json'] = 'profile-matched'
        except (TypeError, KeyError, AttributeError, ValueError):
            results['local']['board.json'] = 'profile-mismatch'
    tree = KERNEL['ui_identity']
    check('local', tree['device_tree'], tree['device_tree_sha256'], path=WORKSPACE / tree['device_tree'])
    voice = Path(os.environ.get('MARBLE_VOICE_DIR', WORKSPACE / 'cache/marble-voice-local/packs'))
    for route, (_, size, sha) in ROUTES.items():
        check('local', 'voice/' + route + '.pack', sha, size, voice / (route + '.pack'))
    tools = ['xcrun', 'xcodebuild', 'compression_tool', 'plutil', 'mformat', 'mcopy', 'dtc',
             'llvm-mc', 'llvm-nm', 'llvm-objcopy', 'ld.lld', 'rustc', 'cargo', 'sips']
    results['tools'] = {name: 'present' if shutil.which(name) else 'missing' for name in tools}
    results['tools']['macOS'] = 'present' if platform.system() == 'Darwin' else 'missing'
    return results


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode', choices=['sources', 'inventory', 'strict'])
    args = p.parse_args()
    if args.mode == 'sources':
        check_sources()
        return 0
    results = inspect_inputs()
    bad = 0
    for group, entries in results.items():
        missing = sum(state not in ('verified', 'present', 'profile-matched', 'abi-checked') for state in entries.values())
        print(f'{group}: {missing}/{len(entries)} missing or invalid')
        if group not in ('optional', 'core-rebuild-only'):
            bad += missing
    save(ROOT / 'reports/inputs.json', dict(system=SYSTEM['build'], abi=KERNEL['ipsw']['build'],
         target=IOS_TARGET, xnu=KERNEL['os']['xnu_version'], issues=bad, checks=results))
    return 2 if args.mode == 'strict' and bad else 0


if __name__ == '__main__':
    raise SystemExit(main())
