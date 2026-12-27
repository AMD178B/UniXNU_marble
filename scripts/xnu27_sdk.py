"""Rebuild the os27 RELEASE compile SDK on macOS without a pre-existing kernel."""
from pathlib import Path
import argparse
import os
import platform
import shutil
import subprocess as sp

from target import DEVICE, KERNEL, ROOT, SDK, WORKSPACE, digest, save
from check_os27_references import CACHE, pins, reference
from check_os27_series import inventory

OS = KERNEL['os']
TREE = SDK / 'tree'
SRC = SDK / 'xnu'
FAKE = TREE / '.cache/fakeroot'
OBJ = TREE / 'build/xnu/ios-release-obj'
BASE = OBJ / 'RELEASE_ARM64_BCM2837'
MACH = 'mach.release.bcm2837'
LINK = BASE / (MACH + '.link')
REPORTS = ROOT / 'reports'
SHARED = DEVICE / 'shared/source/scripts'
TRUST = 'aca3beaa3dfbd42498b42c5e5ce20a938e6554e5'


def checked(text, old, new):
    if text.count(old) != 1:
        raise ValueError('XNU rule changed: ' + old)
    return text.replace(old, new)


def release_rule(text):
    """Keep production C/C++ flags and .filelist. Stop before resolving external archives."""
    target = '$(TARGET)/$(KERNEL_FILE_NAME)'
    link = target + '.link/$(KERNEL_FILE_NAME).a'
    text = checked(text, 'do_build_kernel: ' + target + ' ' + target +
                   '.unstripped $(KERNEL_STATIC_LINK_TARGETS)', 'do_build_kernel: ' + link)
    full = next(line for line in text.splitlines() if line.startswith(
        target + '.unstripped.noctf: $(addprefix') and '$(component).filelist' in line)
    # Derive the same prerequisites and non-LTO archive recipe as Apple's static link.
    prereqs = full.split(': ', 1)[1]
    start = text.index(link + ':')
    end = text.index('\n\n', start)
    rule = text[start:end].splitlines()
    make = [link + ': ' + prereqs, '\t$(_v)$(MKDIR) $(dir $@)',
            '\t$(_v)$(CAT) $(filter %.filelist,$+) < /dev/null > link.filelist']
    for fragment in ('-ca -filelist link.filelist', 'echo "$(LD_KERNEL_ARCHIVES)"',
                     'echo "$(LDFLAGS_KERNEL) $(LD_KERNEL_LIBS) $(EXTRA_KC_LINKARGS)"'):
        command, = [line for line in rule if fragment in line]
        make.append(command)
    return text[:start] + '\n'.join(make) + text[end:]


def header_script(text):
    """Reuse just the common header/bootstrap portion, without a DEVELOPMENT build."""
    prefix = text[:text.index('# Format 2 prepares')]
    headers = text[text.index('if [ ! -d refer/libplatform/.git ];'):text.index(
        '# The baseline builds the kernel;')]
    prefix += 'export XNU_AVAILABILITY_PL=$ROOT/.cache/fakeroot/usr/local/libexec/availability.pl\n'
    prefix += 'XNU_HOST_MAKE_ARGS=()\n'
    return prefix + checked(headers, 'KERNEL_CONFIGS=DEVELOPMENT', 'KERNEL_CONFIGS=RELEASE')


def run(*args, **kw):
    sp.run(args, check=True, **kw)


def environment():
    return dict(os.environ, JOBS='3', UNIXNU_XNU_ARCH=OS['arch'], UNIXNU_IOS_VERSION=OS['ios_version'],
                UNIXNU_XNU_TAG='xnu-' + OS['xnu_version'], UNIXNU_XNU_VERSION=OS['xnu_version'],
                UNIXNU_XNU_DARWIN=OS['darwin'], UNIXNU_XNU_COMMIT=OS['xnu_revision'],
                KERNEL_SDKROOT=str(FAKE), XNU_AVAILABILITY_PL=str(FAKE / 'usr/local/libexec/availability.pl'))


def prepare():
    if platform.system() != 'Darwin' or SRC.exists() or SRC.is_symlink():
        raise ValueError('A fresh macOS output directory is required')
    if OS['xnu_version'] != '12377.121.6' or OS['driverkit_tag'] != 'xnu-' + OS['xnu_version']:
        raise ValueError('Review DriverKit tag')
    if OS['trustcache_tag'] != 'xnu-8796.101.5' or OS['arch'] != 'arm64e':
        raise ValueError('Review supplemental header revision and ABI')
    (TREE / 'refer').mkdir(parents=True)
    (TREE / '.cache').mkdir()
    shutil.copytree(SHARED, TREE / 'scripts', dirs_exist_ok=True)
    for row in pins():
        reference(row, False)
        dest = TREE / 'refer' / row['name']
        # A local shallow clone shares its original hardlinked objects, not a second download.
        run('git', '-c', 'advice.detachedHead=false', 'clone', '-q', '--branch', row['ref'],
            CACHE / row['name'], dest)
        if sp.check_output(['git', '-C', dest, 'rev-parse', 'HEAD'], text=True).strip() != row['commit']:
            raise ValueError(row['name'])
    run('git', 'clone', '-q', TREE / 'refer/xnu', SRC)
    (TREE / '.cache/xnu-work').symlink_to('../../xnu', target_is_directory=True)
    if not (SRC / 'iokit/DriverKit/crypto/sha2.h').is_file():
        raise ValueError('Incomplete pinned DriverKit checkout')
    series = inventory()['board']
    for i, patch in enumerate(series, 1):
        print(i, patch.name, flush=True)
        run('git', '-C', SRC, 'apply', '--whitespace=nowarn', patch)
    save(REPORTS / 'patches.json', {p.relative_to(DEVICE).as_posix(): digest(p) for p in series})
    # Only restore missing public headers. Never replace a 12377 header with the older one.
    url = next(r['git'] for r in pins() if r['name'] == 'xnu')
    run('git', '-C', SRC, 'fetch', '--depth=1', '--no-tags', url, 'refs/tags/' + OS['trustcache_tag'])
    def show(*args):
        return sp.check_output(['git', '-C', SRC, *args])
    if show('rev-parse', 'FETCH_HEAD^{commit}').decode().strip() != TRUST:
        raise ValueError('Unexpected TrustCache source')
    restored = {}
    for name in show('ls-tree', '-r', '--name-only', TRUST, 'EXTERNAL_HEADERS/TrustCache').decode().splitlines():
        path = SRC / name
        if path.suffix == '.h' and not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(show('show', TRUST + ':' + name))
            restored[name] = digest(path)
    if not list((SRC / 'EXTERNAL_HEADERS/TrustCache').glob('*.h')):
        raise ValueError('Missing TrustCache headers')
    save(REPORTS / 'headers.json', dict(revision=TRUST, restored=restored))
    script = TREE / 'scripts/headers-release.sh'
    script.write_text(header_script((SHARED / 'build-xnu-4k-baseline.sh').read_text()))
    run('bash', script, cwd=TREE, env=environment())


def compile_release():
    env = environment()
    version = OS['ios_version']
    flags = ('-Wno-reserved-identifier -Wno-pre-c11-compat -Wno-missing-designated-field-initializers '
             '-Wno-suggest-override -Wno-unnecessary-virtual-specifier -Wno-suggest-destructor-override '
             '-Wno-ms-bitfield-padding -DXNU_NATIVE_PAN=1 -DXNU_SOURCE_CORECRYPTO14=1 '
             '-DXNU_BOOT_PROGRESS=0 -DXNU_ARM_DT_PLATFORM=1 -DXNU_ARMCPU=1')
    args = ['make', '-C', str(SRC), 'build', 'SDKROOT=iphoneos', 'ARCH_CONFIGS=ARM64',
            'MACHINE_CONFIGS=BCM2837', 'KERNEL_CONFIGS=RELEASE',
            'ARCH_STRING_FOR_CURRENT_MACHINE_CONFIG=arm64e', 'LARGE_MEMORY_DEFINE=-UARM_LARGE_MEMORY',
            'ARM64_LINK_ADDR=0xfffffff007004000', 'ARM64_PLKSEG_ADDR=0xfffffff004004000',
            f'DEPLOYMENT_TARGET_FLAGS=-miphoneos-version-min={version} -DXNU_TARGET_OS_IOS',
            f'DEPLOYMENT_LINKER_FLAGS=-Wl,-ios_version_min,{version}',
            'RC_DARWIN_KERNEL_VERSION=' + OS['darwin'], 'RC_ProjectSourceVersion=' + OS['xnu_version'],
            'BUILD_LTO=0', 'BUILD_STATIC_LINK=1', 'BUILD_DSYM=0', 'XNU_KERNEL_CHAINED_FIXUPS=1',
            'BOUND_CHECKS=0', 'BUILD_WERROR=0', 'MAKEJOBS=-j3', 'CFLAGS_EXTRA=' + flags,
            'copyio.o_CFLAGS_ADD=-march=armv8.1-a', 'pcb.o_CFLAGS_ADD=-march=armv8.1-a',
            'OBJROOT=' + str(OBJ), 'SYMROOT=' + str(OBJ.with_name('ios-release-sym')),
            'DSTROOT=' + str(OBJ.with_name('ios-release-dst'))]
    save(REPORTS / 'release-command.json', args)
    rules = SRC / 'makedefs/MakeInc.kernel'
    original = rules.read_text()
    rules.write_text(release_rule(original))
    try:
        run(*args, cwd=TREE, env=env)
    finally:
        rules.write_text(original)
    paths = [BASE / '.LDFLAGS', BASE / 'link.filelist', BASE / 'compile_commands.json',
             LINK / (MACH + '.a'), LINK / (MACH + '.linkarguments'), LINK / (MACH + '.linkarchives')]
    for path in paths:
        if not path.stat().st_size:
            raise ValueError('Empty SDK file: ' + str(path))
    cmds = list(BASE.glob('*/RELEASE/*.o.json')) + list(BASE.glob('*/RELEASE/*.cpo.json'))
    if not cmds or not all((BASE / name).is_file() for name in (BASE / 'link.filelist').read_text().splitlines()):
        raise ValueError('Missing RELEASE compilation records or objects')
    run('xcrun', 'lipo', '-info', paths[3])
    save(REPORTS / 'release.json', dict(xnu=OS['xnu_revision'], config=BASE.name, lto=False,
         records=len(cmds), files={p.relative_to(SDK).as_posix(): digest(p) for p in paths}))
    print('RELEASE commands:', len(cmds))


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('stage', choices=('prepare', 'compile'))
    {'prepare': prepare, 'compile': compile_release}[cli.parse_args().stage]()
