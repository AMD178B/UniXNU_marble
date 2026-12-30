"""Use the signed-off LTO SDK for a strict offline native link and fileset."""
import hashlib
import hmac
import json
import os
import shlex
import struct
import subprocess as sp
import sys
import tarfile

from target import ROOT, INPUTS, digest, save
from xnu27_sdk import BASE, TREE, MACH, LINK, REPORTS

K = INPUTS / 'kernel'
OUT = ROOT / 'linked'
ENC = '256dc19b57e080f415f5ca3c61644896f948787a91c21436f6712d084a0504aa'
SUM = '172b2f1d49b4847ca7ec4624ebf2dc944356009e184590651d02e8b52c46b333'


def mac(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, lambda: hmac.new(os.environ['ARTIFACT_PASSPHRASE'].encode(),
                                                       digestmod='sha256')).hexdigest()


def crypt():
    if not os.environ.get('ARTIFACT_PASSPHRASE'):
        raise ValueError('Missing passphrase')
    return ['openssl', 'enc', '-aes-256-cbc', '-pbkdf2', '-iter', '200000', '-md', 'sha256',
            '-salt', '-pass', 'env:ARTIFACT_PASSPHRASE']


def restore():
    path = ROOT / 'source/release-sdk.tar.gz.enc'
    if digest(path) != ENC or not hmac.compare_digest(mac(path), path.with_name('HMAC-SHA256').read_text().split()[0]):
        raise ValueError('SDK authentication failed')
    INPUTS.mkdir()
    with sp.Popen(crypt() + ['-d', '-in', path], stdout=sp.PIPE) as p:
        with tarfile.open(fileobj=p.stdout, mode='r|gz') as tar:
            tar.extractall(INPUTS, filter='data')
        p.stdout.read()
        if p.wait():
            raise ValueError('SDK readback failed')
    sums = INPUTS / 'SDK-SHA256SUMS'
    if digest(sums) != SUM:
        raise ValueError('Manifest mismatch')
    names = set()
    for line in sums.read_text().splitlines():
        sha, name = line.split('  ', 1)
        if name in names or digest(INPUTS / name) != sha:
            raise ValueError(name)
        names.add(name)
    if len(names) != 18313:
        raise ValueError('Incomplete SDK')
    print('Verified SDK', len(names))


def check(path, kind):
    with path.open('rb') as f:
        magic, cpu, subtype, filetype, count, size = struct.unpack('<6I', f.read(24))
        f.seek(32)
        buf = f.read(size)
    if (magic, cpu, subtype & 255, filetype) != (0xfeedfacf, 0x100000c, 2, kind):
        raise ValueError(('Wrong Mach-O', magic, cpu, subtype, filetype))
    pos = entries = 0
    for _ in range(count):
        cmd, length = struct.unpack_from('<II', buf, pos)
        if length < 8 or length % 8:
            raise ValueError('Bad load command')
        entries += cmd == 0x80000035
        pos += length
    if pos != size or len(buf) != size or (kind == 12 and not entries):
        raise ValueError('Bad command table')
    return dict(sha256=digest(path), entries=entries, kind=kind)


def verify_profiles(cache):
    from target import DEVICE, KERNEL
    from audio_abi import import_xnuprelink
    pin = KERNEL['kernel']['prelink']['kernelcache_sha256']
    if digest(cache) != pin:
        raise ValueError('Unexpected kernelcache')
    kit, _ = import_xnuprelink()
    image = kit.Image(cache.read_bytes())
    fx = image.fixups()
    root = DEVICE / 'profiles/abi/kernel'
    constructors = json.loads((root / 'constructor-bindings.json').read_bytes())
    if constructors['kernelcache_sha256'] != pin:
        raise ValueError('Wrong constructor records')
    records = {}
    for name, ctor in constructors['classes'].items():
        d = json.loads((root / (name.lower() + '.json')).read_bytes())
        raw = bytes.fromhex(ctor['bytes'])
        if (d['kernelcache_sha256'] != pin or d['class'] != name or
                d['vtable'] != ctor['vtable'] or d['instance_size'] != ctor['instance_size'] or
                not raw or image.read(int(ctor['address'], 16), len(raw)) != raw or
                hashlib.sha256(raw).hexdigest() != ctor['sha256']):
            raise ValueError(name)
        for i, (target, div, key, ad) in enumerate(d['slots']):
            if fx.get(int(d['vtable'], 16) + 16 + i * 8) != (int(target, 16), 1, key, int(div, 16), ad):
                raise ValueError((name, i))
        records[name] = len(d['slots'])
    return records


def stage_rpc(work):
    from target import DEVICE, WORKSPACE
    meta = json.loads((DEVICE / 'package/xigua/UPSTREAM.json').read_text())
    source = WORKSPACE / 'work/upstream/unixnu-xigua'
    dest = work / 'xigua'
    dest.mkdir()
    for item in ('Queue', 'Wire', 'Channel'):
        name = 'XiguaFastrpc' + item + '.h'
        row = meta['files'][name]
        src = source / row['path']
        if digest(src) != row['sha256']:
            raise ValueError(name)
        (dest / name).write_bytes(src.read_bytes())


def drivers():
    from xnu27_board import command, PKG, DRIVERS
    path = BASE / 'iokit/RELEASE/IOPlatformExpert.cpo.json'
    template = json.loads(path.read_text().strip().rstrip(',')), digest(path)
    cpath = BASE / 'osfmk/RELEASE/startup.o.json'
    ctemplate = json.loads(cpath.read_text().strip().rstrip(',')), digest(cpath)
    work = ROOT / 'build/kernel'
    work.mkdir(parents=True)
    from marble_panel_commands import generate
    generate(work)
    stage_rpc(work)
    from marble_board_sources import prepare_board_sources
    generated = {p.name: p for p in prepare_board_sources(work)}
    vendor = INPUTS / 'sdk/sensor-work/registry/vendor.bin'
    if vendor.exists():
        if digest(vendor) != '3215bde97f35160ec03e262447a924461eb81fbb369cf0f953f7cd1953d43a1b':
            raise ValueError('Sensor registry mismatch')
        data = vendor.read_bytes()
        lines = [f'static const uint8_t vendorBytes[{len(data)}] = {{']
        for i in range(0, len(data), 16):
            lines.append('    ' + ','.join(f'0x{b:02x}' for b in data[i:i+16]) + ',')
        (work / 'MarbleVendorData.inc').write_text('\n'.join(lines + ['};', '']))
    bpath = BASE / 'bsd/RELEASE/kern_exec.o.json'
    btemplate = json.loads(bpath.read_text().strip().rstrip(',')), digest(bpath)
    cache = INPUTS / 'sdk/kernelcache.decompressed'
    counts = verify_profiles(cache)
    save(REPORTS / 'abi-verified.json', dict(cache=digest(cache), slots=counts))
    print('Validated original ABI slots:', counts)
    objects = [INPUTS / 'sdk/marble-boot/obj/MarbleSystemOS.o']
    failures = []
    for source in [PKG / name for name in ('MarbleBacklight.cpp', 'MarbleTouch.cpp',
                   'MarbleScanout.cpp', 'NativeResident.cpp', 'MarbleBootWatchdog.cpp',
                   'MarbleRuntime18.cpp', 'MarbleButtons.cpp', 'MarbleNativePanel.cpp',
                   'MarbleCharging.cpp', 'RuntimeUsb.cpp', 'MarblePanel.cpp', 'MarbleBattery.cpp',
                   'MarbleAdsp.cpp', 'MarbleSsc.c', 'MarbleQrtr.c', 'MarbleBattmgr.c',
                   'MarbleAppsSmmu.c', 'MarbleHaptics.cpp', 'MarbleHapticsRuntime.cpp',
                   'MarbleWifi.cpp', 'MarbleBatteryProbe.cpp', 'MarbleWifiRuntime.cpp', 'MarbleWifiFirmware.c', 'GeniI2c.c',
                   'QcomGlink.c', 'QcomMdt.c', 'QcomQmp.c', 'QcomQrtr.c', 'QcomRpmh.c',
                   'QcomSmem.c', 'QcomSmp2p.c')] + [DRIVERS / 'GopFramebuffer/NativeLegacyDisplay.cpp']:
        source = generated.get(source.name, source)
        obj = work / (source.stem + '.o')
        record = command(ctemplate if source.suffix == '.c' else template, source, obj)
        record['arguments'].extend(['-I' + str(DRIVERS / 'Ath12kWifi/include'), '-I' + str(work)])
        if source.stem in ('MarbleBacklight', 'MarbleQrtr', 'MarbleAdsp', 'MarbleSsc'):
            record['arguments'].append('-DMARBLE_ALS_BRIDGE=1')
        if source.name == 'MarbleWifiFirmware.c':
            record = command(btemplate, source, obj)
            record['arguments'].extend(['-idirafter', str(INPUTS / 'sdk/xnu/osfmk')])
        if source.stem == 'MarbleBootWatchdog':
            record['arguments'].append('-Dmarble_original_watchdog_start=marble_original_watchdog_initialize')
        r = sp.run(record['arguments'], cwd=record['directory'], text=True, stdout=sp.PIPE, stderr=sp.STDOUT)
        if r.returncode:
            failures.append(source.name)
            print(source.name, *[l for l in r.stdout.splitlines() if 'error:' in l and 'vendorBytes' not in l][:10], sep='\n')
        else:
            objects.append(obj)
    from audio_abi import RECORDS, emit_bindings
    constructors = json.loads((RECORDS / 'constructor-bindings.json').read_bytes())['classes']
    symbols = {}
    for name in ('IOAcceleratorES', 'IOWatchdog'):
        profile = json.loads((RECORDS / (name.lower() + '.json')).read_bytes())
        ctor = constructors[name]
        symbols[ctor['symbol']] = int(ctor['address'], 16)
        symbols[f'__ZN{len(name)}{name}10gMetaClassE'] = int(profile['metaclass'], 16)
    for source in emit_bindings(symbols, work, 'original-classes'):
        obj = source.with_suffix('.o')
        from target import IOS_TARGET
        sp.run(['xcrun', '--sdk', 'iphoneos', 'clang', '-target', IOS_TARGET,
                '-mkernel', '-c', source, '-o', obj], check=True)
        objects.append(obj)
    save(REPORTS / 'client-objects.json', dict(compiled={p.name: digest(p) for p in objects}, failed=failures))
    return objects, failures


def kpi_flags(libs):
    # Clang's redefine_extname emitted raw assembler names in the archived
    # clients. Bind only those exact imports to real arm64 XNU exports.
    def nm(opt, paths):
        return set(sp.check_output(['xcrun', 'nm', opt, *paths], text=True).splitlines())
    imports = nm('-uj', libs[-2:])
    exports = nm('-gjU', libs[:1])
    flags = []
    for name in ('IOMallocData', 'kalloc_type_impl', 'kfree_type_impl', 'vm_fault',
                 'mach_vm_map', 'mach_vm_allocate', 'mach_vm_deallocate'):
        raw = name + '_external'
        if raw in imports:
            if '_' + raw not in exports:
                raise ValueError(raw)
            flags.append('-Wl,-alias,_' + raw + ',' + raw)
    print('Verified external aliases:', len(flags))
    return flags


def link():
    OUT.mkdir()
    flags = shlex.split((BASE / '.LDFLAGS').read_text().strip('\0\n'))[1:]
    archives = shlex.split((LINK / (MACH + '.linkarchives')).read_text())
    libs = [K / name for name in ('core.a', 'libArmCpu.a', 'libArmDTPlatform.a')]
    libs += sorted((K / 'board-objects').glob('libMarble*.a'))
    libs += [TREE / 'build/libpthread-kernel/libpthread_kernel.a',
             TREE / 'build/corecrypto-2023/libcorecrypto_kernel_noasm-namespaced.a']
    if len(libs) != 8 or not all(f.is_file() for f in libs):
        raise ValueError('Incomplete archives')
    clang = ['xcrun', '--sdk', 'iphoneos', 'clang']
    sp.run(clang + ['-arch', 'arm64e', '-mkernel', '-xc', '-c', '/dev/null', '-o', OUT / 'abi.o'], check=True)
    native = OUT / 'kernel.unstripped'
    objects, failures = drivers()
    cmd = [*clang, *flags, *kpi_flags(libs), *objects, OUT / 'abi.o', *['-Wl,-force_load,' + str(p) for p in libs],
           *archives, '-o', native]
    save(REPORTS / 'link-command.json', list(map(str, cmd)))
    print('Recorded kernel libraries:', archives, flush=True)
    result = sp.run(cmd, cwd=TREE, text=True, stdout=sp.PIPE, stderr=sp.STDOUT)
    print(result.stdout, flush=True)
    lines = result.stdout.splitlines()
    refs, initial = [], []
    for i, line in enumerate(lines[:-1]):
        if '", referenced from:' in line:
            (initial if '<initial-undefines>' in lines[i + 1] else refs).append(line.split('"')[1])
    save(REPORTS / 'missing.json', dict(references=refs, initial=initial, failed_sources=failures))
    result.check_returncode()
    if failures:
        raise ValueError(failures)
    save(REPORTS / 'native.json', check(native, 2))
    sp.run(['xcrun', 'strip', '-S', native, '-o', OUT / 'kernel.native.macho'], check=True)


def fileset():
    path = OUT / 'kernel.fileset.macho'
    sp.run([sys.executable, 'scripts/prelink.py', '--native', OUT / 'kernel.native.macho',
            '--reference', OUT / 'kernel.unstripped', '--work', ROOT / 'prelink', '--out', path], check=True)
    status = json.loads((ROOT / 'prelink/records/prelink-mapping.json').read_text())['status']
    if status != 'candidate-complete':
        raise ValueError(status)
    save(REPORTS / 'fileset.json', check(path, 12))


def seal():
    folder = ROOT / 'sealed'
    folder.mkdir()
    path = folder / 'kernel.tar.enc'
    products = [OUT / n for n in ('kernel.unstripped', 'kernel.native.macho', 'kernel.fileset.macho')]
    sums = folder / 'SHA256SUMS'
    sums.write_text(''.join(f'{digest(p)}  {p.name}\n' for p in products))
    with sp.Popen(crypt() + ['-out', path], stdin=sp.PIPE) as proc:
        with proc.stdin as stream, tarfile.open(fileobj=stream, mode='w|') as tar:
            for p in products + [sums]:
                tar.add(p, arcname=p.name)
        if proc.wait():
            raise ValueError('Encryption failed')
    (folder / 'HMAC-SHA256').write_text(mac(path) + '  ' + path.name + '\n')
    save(REPORTS / 'encrypted.json', dict(sha256=digest(path)))


if __name__ == '__main__':
    {'restore': restore, 'link': link, 'fileset': fileset, 'seal': seal}[sys.argv[1]]()
