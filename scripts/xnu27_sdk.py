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


def release_rule(text, lto=False):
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
    if lto:
        # Reuse the pinned XNU bitcode partition and relocatable link, stopping
        # before the final kernel link which requires all external libraries.
        partition = text[text.index('\t$(_v)$(RM) ltolink.filelist', text.index(full)):]
        ld, = [s for s in partition.splitlines() if '-r nonlto.o -filelist ltolink.filelist' in s]
        prefix = partition[:partition.index('\t@$(LOG_LD)')].rstrip()
        if not ld.strip().endswith('&& ' + chr(92)):
            raise ValueError('Unexpected PRE_LTO link command')
        first = rule.index('ifeq ($(PRE_LTO),1)') + 1
        last = rule.index('else', first)
        make = make[:2] + [prefix, '\t$(_v)test -s ltolink.filelist',
                           '\t$(_v)' + ld.strip()[:-4].rstrip(), *rule[first:last], *make[-2:]]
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


def verify_members(archive, inputs):
    """Compare ar payloads by content, accounting for BSD extended names and padding."""
    from collections import Counter
    import hashlib
    remaining = Counter((p.stat().st_size, digest(p)) for p in inputs)
    count = 0
    with archive.open('rb') as stream:
        if stream.read(8) != b'!<arch>\n':
            raise ValueError('Expected a thin Mach-O archive')
        while header := stream.read(60):
            if len(header) != 60 or header[58:] != b'\x60\n':
                raise ValueError('Bad ar member header')
            size = int(header[48:58])
            name = header[:16].rstrip()
            data = stream.read(size)
            if len(data) != size:
                raise ValueError('Short ar member')
            if size & 1:
                stream.read(1)
            if name.startswith(b'#1/'):
                n = int(name[3:])
                name, data = data[:n].rstrip(b'\0'), data[n:]
            if name in (b'__.SYMDEF', b'__.SYMDEF SORTED', b'__.SYMDEF_64', b'__.SYMDEF_64 SORTED', b'/', b'//'):
                continue
            for pad in range(8):
                if pad and data[-pad:] not in (b'\n' * pad, b'\0' * pad):
                    continue
                body = data[:len(data)-pad]
                key = (len(body), hashlib.sha256(body).hexdigest())
                if remaining[key]:
                    remaining[key] -= 1
                    count += 1
                    break
            else:
                raise ValueError(f'Unexpected archive payload {name!r} size={len(data)}')
    if count != len(inputs):
        missing = [p.name for p in inputs if remaining[p.stat().st_size, digest(p)]]
        raise ValueError(f'Missing {len(inputs)-count} objects: {missing[:16]}')
    return count


def compile_release(lto=False):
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
            'BUILD_LTO=' + str(int(lto)),
            f'LDFLAGS_KERNEL_LTO=-miphoneos-version-min={version} -Wl,-mllvm,-inline-threshold=100', 'BUILD_STATIC_LINK=1', 'BUILD_DSYM=0', 'XNU_KERNEL_CHAINED_FIXUPS=1',
            'BOUND_CHECKS=0', 'BUILD_WERROR=0', 'MAKEJOBS=-j3', 'CFLAGS_EXTRA=' + flags,
            'copyio.o_CFLAGS_ADD=-march=armv8.1-a', 'pcb.o_CFLAGS_ADD=-march=armv8.1-a',
            'OBJROOT=' + str(OBJ), 'SYMROOT=' + str(OBJ.with_name('ios-release-sym')),
            'DSTROOT=' + str(OBJ.with_name('ios-release-dst'))]
    save(REPORTS / 'release-command.json', args)
    rules = SRC / 'makedefs/MakeInc.kernel'
    original = rules.read_text()
    rules.write_text(release_rule(original, lto))
    try:
        run(*args, cwd=TREE, env=env)
    finally:
        rules.write_text(original)
    paths = [BASE / '.LDFLAGS', BASE / 'link.filelist', BASE / 'compile_commands.json',
             LINK / (MACH + '.a'), LINK / (MACH + '.linkarguments'), LINK / (MACH + '.linkarchives')]
    if lto:
        paths[1] = BASE / 'ltolink.filelist'
        paths.extend([BASE / 'nonltolink.filelist', BASE / 'nonlto.o.json'])
    for path in paths:
        if not path.stat().st_size:
            raise ValueError('Empty SDK file: ' + str(path))
    cmds = list(BASE.glob('*/RELEASE/*.o.json')) + list(BASE.glob('*/RELEASE/*.cpo.json'))
    if not cmds or not all((BASE / name).is_file() for name in paths[1].read_text().splitlines()):
        raise ValueError('Missing RELEASE compilation records or objects')
    run('xcrun', 'lipo', '-info', paths[3])
    if lto:
        import sys
        sys.path.insert(0, str(SHARED))
        from kernel_target import check_object
        generated = BASE / 'justlto.o'
        objects = sorted(generated.glob('*.o')) if generated.is_dir() else [generated]
        if not objects:
            raise ValueError('No LTO output')
        for obj in objects:
            check_object(obj.read_bytes(), obj.name)
        bitcode, native = [[BASE / n for n in p.read_text().splitlines() if n] for p in (paths[1], paths[6])]
        if not bitcode or not native or set(bitcode) & set(native):
            raise ValueError('Invalid LTO partition')
        count = verify_members(paths[3], objects + native)
        core = SDK.parent / 'kernel/core.a'
        core.parent.mkdir(exist_ok=True)
        if core.exists():
            raise FileExistsError(core)
        shutil.copyfile(paths[3], core)
        save(REPORTS / 'lto.json', dict(bitcode=len(bitcode), native=len(native),
             generated=len(objects), members=count, core_sha256=digest(core)))
        print('LTO inputs:', len(bitcode), 'archive members:', count)
    save(REPORTS / 'release.json', dict(xnu=OS['xnu_revision'], config=BASE.name, lto=lto,
         records=len(cmds), files={p.relative_to(SDK).as_posix(): digest(p) for p in paths}))
    print('RELEASE commands:', len(cmds))


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('stage', choices=('prepare', 'compile', 'lto'))
    {'prepare': prepare, 'compile': compile_release, 'lto': lambda: compile_release(True)}[cli.parse_args().stage]()
