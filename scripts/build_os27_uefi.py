#!/usr/bin/env python3
"""Build and verify the board firmware in a separate Linux tree, without an SDK or a phone."""
import argparse
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess as sp
import tomllib

from build_pac_uefi import build_applications
from target import BUILD, DEVICE, INPUTS, ROOT, digest, save

BASE = BUILD / 'uefi-os27'
PLATFORM = BASE / 'platform'
MU = PLATFORM / 'Mu-Silicium'
STACK = BASE / 'stack'
OUT = BASE / 'out'
LOGS = ROOT / 'logs'
BOARD = tomllib.loads((DEVICE / 'board.toml').read_text())['firmware']
PATCHES = ('UniXNU/apple-boot-splash.patch', 'DarwinBoot/board.patch',
           'DarwinBoot/apple-boot-splash.patch')
STAGE = ('DarwinBoot', 'MarbleBootstrap', 'UniXNU')
EXPECTED = {*STAGE, 'HelloPayload', 'MarbleKernelProbe', 'MarblePanicReader',
            'MarbleResidentSelftest', 'MarbleWatchdogProbe'}


def git(*args):
    return sp.check_output(['git', '-C', DEVICE, *args], text=True).strip()


def archive(source, dest, *paths):
    dest.mkdir(parents=True, exist_ok=False)
    with sp.Popen(['git', '-C', DEVICE, 'archive', 'HEAD:' + source, *paths], stdout=sp.PIPE) as proc:
        sp.run(['tar', '-x', '-C', dest], check=True, stdin=proc.stdout)
        if proc.wait():
            raise RuntimeError('git archive failed for ' + source)


def inputs():
    names = ['firmware/source', 'shared/source/package', 'shared/sources/DarwinBoot', 'package/MarblePkg']
    # The app recipe consumes MarblePkg directly. The other trees come from git archive HEAD.
    if git('status', '--porcelain', '--untracked-files=normal', '--', *names):
        raise ValueError('Commit board firmware inputs before building or verifying them')
    return dict(trees={key: git('rev-parse', 'HEAD:' + key) for key in names},
                patches={name: digest(DEVICE / 'patches' / name) for name in PATCHES},
                config=digest(DEVICE / 'board.toml'), dtb=digest(DEVICE / 'firmware/inputs/marble_live.dtb'))


def build(jobs):
    if BASE.exists():
        raise FileExistsError(f'Use verify for existing outputs or choose a fresh MARBLE_OUTPUT: {BASE}')
    before = inputs()
    bins = PLATFORM / 'bin'
    tools = MU / 'Mu_Basecore/BaseTools'
    bins.mkdir(parents=True)
    for name in ('clang', 'llvm-lib', 'llvm-rc', 'lld-link', 'llvm-objcopy'):
        exe = shutil.which(name)
        if not exe:
            raise FileNotFoundError(name)
        (bins / name).symlink_to(exe)
    archive('firmware/source', MU)
    archive('shared/source', STACK, 'package')
    loader = STACK / 'drivers/DarwinBoot'
    archive('shared/sources/DarwinBoot', loader)
    # Same order as build_firmware.py. Git archives also restore POSIX modes on DrvFS.
    for name, cwd in zip(PATCHES, (STACK, loader, loader), strict=True):
        patch = DEVICE / 'patches' / name
        if name == 'DarwinBoot/board.patch':
            sp.run(['git', 'apply', patch], cwd=cwd, check=True)
        else:
            sp.run(['patch', '--batch', '--fuzz=0', '-s', '-p1', '-i', patch], cwd=cwd, check=True)
    shutil.copyfile(DEVICE / 'firmware/inputs/marble_live.dtb', PLATFORM / 'marble_live.dtb')
    os.environ.update(PYTHON_COMMAND='python3', EDK_TOOLS_PATH=str(tools),
                      SOURCE_DATE_EPOCH=git('log', '-1', '--format=%ct', '--', 'firmware/source'))
    LOGS.mkdir(parents=True, exist_ok=True)
    print('Building BaseTools', flush=True)
    with (LOGS / 'os27-basetools.log').open('w') as log:
        sp.run(['make', '-C', tools / 'Source/C', '-j' + str(jobs)], stdout=log, stderr=sp.STDOUT, check=True)
    print('Building patched EFI targets', flush=True)
    build_applications(OUT, PLATFORM, STACK)
    print('Building FD', flush=True)
    build_fd(BASE, jobs)
    if before != inputs():
        raise ValueError('Firmware sources changed while building')
    save(BASE / 'sources.json', before)


def build_fd(efi, jobs):
    uefi = efi / 'platform/Mu-Silicium'
    edk = uefi / 'Mu_Basecore'
    tools = edk / 'BaseTools'
    fw = tomllib.loads((DEVICE / 'board.toml').read_text())['firmware']
    config = tomllib.loads((uefi / 'Resources/Configs' / (fw['config']+'.toml')).read_text())['uefi_fd']
    if any(fw.get(k) for k in ['patches', 'preflight', 'submodules']):
        raise ValueError('New UEFI preparation steps require review')
    size = config['size']
    defines = dict(FD_BASE=hex(config['base']), FD_SIZE=hex(size), FD_BLOCKS=str(size // 0x1000))
    # build_uefi.py passes int(ctx.enable_secureboot) even for the default profile.
    defines['ENABLE_SECUREBOOT'] = '0'
    defines.update(fw['defines'])
    packages = ':'.join(p.format(uefi=uefi, edk2=edk, tree=efi/'stack') for p in fw['packages'])
    env = dict(os.environ, WORKSPACE=str(uefi), EDK_TOOLS_PATH=str(tools), CONF_PATH=str(efi/'out/Conf'),
               PACKAGES_PATH=packages, PYTHON_COMMAND='python3', CLANG_BIN=str(efi/'platform/bin')+'/',
               PATH=os.pathsep.join([str(tools / 'BinWrappers/PosixLike'), str(tools / 'Source/C/bin'), os.environ['PATH']]))
    command = ['build', '-p', fw['dsc'], '-a', 'AARCH64', '-b', 'RELEASE', '-t', 'CLANGPDB', '-n', str(jobs)]
    for key, value in defines.items():
        command += ['-D', f'{key}={value}']
    with (LOGS / 'os27-firmware-release.log').open('w') as log:
        sp.run(command, cwd=uefi, env=env, stdout=log, stderr=sp.STDOUT, check=True)
    fd = uefi / fw['fd'].format(target='RELEASE')
    if fd.stat().st_size != size or fd.read_bytes()[40:44] != b'_FVH':
        raise ValueError('Unexpected UEFI volume size or signature')
    print(fd.name, size, digest(fd))
    return fd


def verify_pe(path):
    data = path.read_bytes()
    pos, = struct.unpack_from('<I', data, 60)
    if (data[:2] != b'MZ' or data[pos:pos+4] != b'PE\0\0' or
            struct.unpack_from('<H', data, pos + 4)[0] != 0xaa64 or
            struct.unpack_from('<H', data, pos + 24)[0] != 0x20b or
            struct.unpack_from('<H', data, pos + 24 + 68)[0] != (11 if path.stem == 'DarwinBoot' else 10)):
        raise ValueError(f'Unexpected AArch64 PE32+ type: {path}')


def verify_fd(path, size):
    data = path.read_bytes()
    length, = struct.unpack_from('<H', data, 48)
    if (len(data) != size or struct.unpack_from('<Q', data, 32)[0] != size or
            data[40:44] != b'_FVH' or length < 56 or length % 2 or length > size or
            sum(x[0] for x in struct.iter_unpack('<H', data[:length])) & 0xffff):
        raise ValueError('Invalid UEFI firmware volume or checksum')


def verify(stage, record=False):
    if json.loads((BASE / 'sources.json').read_text()) != inputs():
        raise ValueError('Firmware inputs have changed')
    apps = OUT / 'Build/MarbleBoot/RELEASE_CLANGPDB/AARCH64'
    binaries = sorted(apps.glob('*.efi'))
    if {p.stem for p in binaries} != EXPECTED:
        raise ValueError('Unexpected EFI set')
    for binary in binaries:
        verify_pe(binary)
    fd = MU / BOARD['fd'].format(target='RELEASE')
    config = MU / 'Resources/Configs' / (BOARD['config'] + '.toml')
    verify_fd(fd, tomllib.loads(config.read_text())['uefi_fd']['size'])
    dtb = PLATFORM / 'marble_live.dtb'
    if digest(dtb) != inputs()['dtb']:
        raise ValueError('Mismatched live DTB')
    items = {str(p.relative_to(ROOT)): digest(p) for p in [fd, dtb, *binaries]}
    manifest = BASE / 'built.json'
    if record:
        save(manifest, items)
    if manifest.exists():
        if json.loads(manifest.read_text()) != items:
            raise ValueError('Firmware has changed since build')
    else:
        raise FileNotFoundError(manifest)
    if stage:
        target = INPUTS / 'firmware/uefi'
        target.mkdir(exist_ok=True, parents=True)
        expected = [(apps / (n + '.efi'), target / (n + '.efi')) for n in STAGE]
        for src, dest in expected:
            if dest.is_symlink() or (dest.exists() and digest(src) != digest(dest)):
                raise FileExistsError(f'Refusing to overwrite {dest}')
        for src, dest in expected:
            if not dest.exists():
                with src.open('rb') as fi, dest.open('xb') as fo:
                    shutil.copyfileobj(fi, fo)
            if digest(src) != digest(dest):
                raise ValueError('Staged file changed')
    save(ROOT / 'reports/uefi.json', dict(sha256=items, staged=list(STAGE) if stage else []))
    print(f'Verified {len(binaries)} AArch64 EFI files and {fd.stat().st_size} byte FD, SHA256 {digest(fd)}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('build', 'verify'))
    parser.add_argument('--stage', action='store_true', help='Install three verified EFI inputs without replacing files')
    parser.add_argument('-j', type=int, default=8)
    args = parser.parse_args()
    if not ROOT.is_absolute() or 'MARBLE_OUTPUT' not in os.environ or ROOT.resolve().is_relative_to(DEVICE):
        parser.error('Set an absolute MARBLE_OUTPUT outside the checkout')
    if args.mode == 'build':
        if args.j < 1:
            parser.error('Use a positive job count')
        build(args.j)
    verify(args.stage, args.mode == 'build')


if __name__ == '__main__':
    main()
