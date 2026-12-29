"""Build board objects from actual XNU RELEASE invocations, with no old SDK."""
from pathlib import Path
import json
import subprocess as sp
import sys

from check_os27 import valid_recipe
from marble_gpu_sources import gpu_sources
from marble_panel_commands import generate
from target import BUILD, DEVICE, INPUTS, SDK, digest, save
from xnu27_sdk import BASE, OS, REPORTS, SHARED, TREE, pins, run

PKG = DEVICE / 'package'
DRIVERS = DEVICE / 'shared/sources'
OUT = BUILD / 'kernel'
sys.path.insert(0, str(SHARED))


def units():
    for name in ('MarbleCpu.cpp', 'MarbleDisplay.cpp', 'MarbleMetal.c',
                 'MarbleRtc.cpp', 'MarbleCpuSleep.c', 'MarbleSystemOS.c',
                 'runtime/MarbleExecutableDirectory27.c'):
        yield 'boot', PKG / name
    yield 'storage', PKG / 'MarbleRootDisk.cpp'
    yield 'storage', PKG / 'MarbleUfs.cpp'
    yield 'storage', SDK / 'marble-storage/generated/IOBlockStorageDevice.cpp'
    for src in gpu_sources(PKG, DRIVERS, DRIVERS, DRIVERS / 'Adreno740/NativeAdrenoAccelerator.cpp'):
        yield 'gpu', src
    yield 'platform', DRIVERS / 'ArmDTPlatform/ArmDTPlatform.cpp'
    yield 'platform', PKG / 'runtime/ArmCpu27.cpp'


def configure():
    from kernel_target import check_object, TRIPLE
    if TRIPLE != 'arm64e-apple-ios' + OS['ios_version']:
        raise ValueError(TRIPLE)
    OUT.mkdir(parents=True, exist_ok=True)
    generate(OUT)
    storage = next(r for r in pins() if r['name'] == 'IOStorageFamily')
    run(sys.executable, TREE / 'scripts/prepare-storage-headers.py', '--revision', storage['commit'])
    records = {}
    for suffix, rel in [('.cpp', 'iokit/RELEASE/IOPlatformExpert.cpo'), ('.c', 'osfmk/RELEASE/startup.o'),
                        ('bsd', 'bsd/RELEASE/kern_exec.o')]:
        path = BASE / (rel + '.json')
        data = (BASE / rel).read_bytes()
        if data[:4] != bytes.fromhex('dec0170b'):
            check_object(data, rel)
        record = json.loads(path.read_text().strip().rstrip(','))
        if Path(record['directory']).resolve() != path.parent.resolve():
            raise ValueError('Unexpected working directory: ' + record['directory'])
        records[suffix] = record, digest(path)
    return records


def component(source):
    # BSD clients require its sys/types.h and private VFS headers. The Mach
    # startup template would pick osfmk/libsa/types.h and a different dev_t.
    if source.name in ('MarbleMetal.c', 'MarbleExecutableDirectory27.c', 'MarbleSystemOS.c'):
        return 'bsd'
    return source.suffix


def command(template, source, obj):
    record, sha = template
    includes = [OUT, PKG, PKG / 'MarblePkg/Include', PKG / 'runtime', TREE / 'build/storage-abi/include']
    includes += [DRIVERS / name for name in ('ShengUfs', 'RamBlock', 'ArmSmmu4K', 'Adreno740',
                                             'AdrenoMetal', 'AdrenoPM4', 'AdrenoFirmware',
                                             'GopFramebuffer', 'QcomGeniSpi')]
    args = record['arguments']
    flags = [args[0], *['-I' + str(p) for p in includes]]
    it = iter(args[1:])
    for flag in it:
        if flag == record['file']:
            flags.append(str(source))
        elif flag in ('-o', '-MF', '-MT', '-MQ', '-MJ'):
            next(it)
        elif flag.startswith(('-flto', '-fsplit-lto-unit')):
            # Board archives contain native objects, even with a bitcode template.
            continue
        elif flag not in ('-MD', '-MP', '-MMD') and not flag.startswith('-Werror'):
            flags.append(flag)
    flags.extend(['-mgeneral-regs-only', '-DMARBLE_IOS27=1', '-o', str(obj)])
    if source.name in ('MarbleUfs.cpp', 'MarbleMetal.c', 'MarbleExecutableDirectory27.c', 'MarbleSystemOS.c'):
        # Resolve private headers such as kern/ast.h only after exported headers.
        flags.extend(['-idirafter', str(SDK / 'xnu/osfmk')])
    result = dict(source=str(source), arguments=flags, directory=record['directory'],
                  template_sha256=sha, source_sha256=digest(source))
    if not valid_recipe(result, True) or flags.count(str(source)) != 1 or flags.count('-o') != 1:
        raise ValueError('Invalid RELEASE recipe for ' + source.name)
    return result


def main():
    from kernel_target import check_object
    records = configure()
    stats = {'compiled': {}, 'deferred': {}, 'failed': {}}
    names = set()
    groups = {'boot': [], 'gpu': [], 'storage': []}
    for group, source in units():
        if source.stem in names or not source.is_file():
            raise ValueError(source)
        names.add(source.stem)
        obj = SDK / ('marble-' + group) / 'obj' / (source.stem + '.o')
        record = obj.with_suffix('.command.json')
        recipe = command(records[component(source)], source, obj)
        save(record, recipe)
        if source.stem == 'MarbleExecutableDirectory27' and not (OUT / 'MarblePosterProviders.inc').is_file():
            # build_device.poster_provider_table derives this from the real runtime.gpuaddon.
            stats['deferred'][source.name] = 'Needs runtime.gpuaddon / MarblePosterProviders.inc'
            continue
        p = sp.run(recipe['arguments'], cwd=recipe['directory'], text=True, stdout=sp.PIPE, stderr=sp.STDOUT)
        if p.returncode:
            stats['failed'][source.name] = p.returncode
            errors = [line for line in p.stdout.splitlines() if 'error:' in line]
            print(source.name, 'failed', p.returncode, *errors[:12], p.stdout[:10000], sep='\n', flush=True)
            continue
        check_object(obj.read_bytes(), source.name)
        stats['compiled'][source.name] = dict(object=digest(obj), recipe=digest(record))
        if group in groups and source.stem != 'MarbleSystemOS':
            groups[group].append(obj)
        if group == 'platform':
            lib = INPUTS / 'kernel' / ('libArmCpu.a' if source.stem == 'ArmCpu27' else 'libArmDTPlatform.a')
            lib.parent.mkdir(exist_ok=True)
            run('xcrun', 'libtool', '-static', '-o', lib, obj)
    save(REPORTS / 'board.json', stats)
    print({key: len(value) for key, value in stats.items()})
    expected = {s.name for _, s in units()}
    permitted = {'MarbleExecutableDirectory27.c'}
    if (stats['failed'] or not set(stats['deferred']) <= permitted or
            set(stats['compiled']) | set(stats['deferred']) != expected):
        raise SystemExit('Board compilation failed')
    if (REPORTS / 'posters.json').is_file():
        from xnu27_sdk import verify_members
        if stats['deferred']:
            raise ValueError('Poster build did not compile all sources')
        archives = {}
        # Keep these separate from the installed device libraries until link validation.
        for group, members in groups.items():
            lib = INPUTS / 'kernel' / 'board-objects' / ('libMarble' + group.title() + '.a')
            lib.parent.mkdir(exist_ok=True)
            run('xcrun', 'libtool', '-static', '-o', lib, *members)
            archives[lib.name] = dict(members=verify_members(lib, members), sha256=digest(lib))
        save(REPORTS / 'board-archives.json', archives)


if __name__ == '__main__':
    main()
