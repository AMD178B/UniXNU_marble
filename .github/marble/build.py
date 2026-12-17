"""Run from workspace root on a fresh macOS runner. No device or storage installer."""
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import struct
import subprocess as sp
import sys
import tarfile
import tomllib
import zipfile

dev = Path('work/UniXNU-marble').resolve()
scripts = dev / 'scripts'
root = Path('outputs/UniXNU_marble').resolve()
metal = root / 'ios18-port/native-metal'
base = metal.parent / 'power-v62-ios18/build'
delivery = Path('deliver')
pins = json.loads((dev / 'profiles/apple-usb-v1.json').read_text())
profile = tomllib.loads((dev / 'profiles/ios-18.7.11-22H384.toml').read_text())
usb = json.loads((dev / 'profiles/usb-xdci-22G100.json').read_text())
sys.path[:0] = [str(scripts), str(dev / 'ios18/source/scripts')]
mesa_sha = 'd709d8e315291c2486e557f16a4cd55b16e435c336fc93f0d9a3e9654bf23d08'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(p):
    with p.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def run(*args):
    sp.run(args, check=True)


def unpack(z, name, dest):
    info = z.getinfo(name)
    require(0 < info.file_size <= 1024**3, name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with z.open(info) as src, dest.open('xb') as dst:
        shutil.copyfileobj(src, dst)


def bundle():
    url = os.environ.pop('INPUT_URL', '')
    digest = os.environ.pop('INPUT_SHA', '')
    require(re.fullmatch(r'https://[^\s"]+', url) and re.fullmatch('[a-f0-9]{64}', digest),
            'Set private input HTTPS URL and SHA256 secrets')
    p = Path(os.environ['RUNNER_TEMP']) / 'inputs.zip'
    key = os.environ.pop('INPUT_KEY', '')
    token = os.environ.pop('RELEASE_TOKEN', '')
    encrypted_sha = os.environ.pop('INPUT_ENC_SHA', '')
    temporary = os.environ.pop('INPUT_TEMP_URL', '')
    config = f'url = "{url}"\n'
    target = p
    if key or encrypted_sha:
        require(key and token and re.fullmatch('[a-f0-9]{64}', encrypted_sha)
                and re.fullmatch(r'https://api\.github\.com/repos/AMD178B/UniXNU_marble/releases/assets/[0-9]+', url),
                'Invalid draft release inputs')
        target = p.with_suffix('.zip.enc')
        config += f'header = "Authorization: Bearer {token}"\nheader = "Accept: application/octet-stream"\n'
    with target.open('xb') as dst:
        result = sp.run(['curl', '-q', '--proto', '=https', '-fsL', '--max-time', '1200',
                         '--config', '-'], input=config.encode(), stdout=dst)
    if result.returncode and key and temporary:
        require(re.fullmatch(r'https://release-assets\.githubusercontent\.com/[^\s"\\]+', temporary),
                'Expected GitHub release download')
        with target.open('wb') as dst:
            result = sp.run(['curl','-q','--proto','=https','-fs','--max-time','300','--config','-'],
                            input=f'url = "{temporary}"\n'.encode(), stdout=dst)
    require(not result.returncode, 'Input archive download failure')
    if key:
        require(sha(target) == encrypted_sha, 'Encrypted ZIP hash failure')
        sp.run(['openssl', 'enc', '-d', '-aes-256-cbc', '-salt', '-pbkdf2', '-iter', '200000',
                '-md', 'sha256', '-pass', 'env:INPUT_KEY', '-in', target, '-out', p],
               env=dict(os.environ, INPUT_KEY=key), check=True)
    require(sha(p) == digest, 'Input archive hash failure')
    z = zipfile.ZipFile(p)
    require(len(z.namelist()) == len(set(z.namelist())), 'Duplicate paths')
    return z


def prepare():
    series = dev / profile['kernel']['series']
    paths = [(series.parent / x).resolve().relative_to(dev).as_posix()
             for x in series.read_text().splitlines() if x]
    require(len(paths) == 22 and set(paths) == set(pins['xnu']), 'XNU patch set')
    for name in paths:
        require(sha(dev / name) == pins['xnu'][name], name)
    firmware = {
        'adsp2.mbn': 'ab04630abcbca6cc4759b078c13193e9c5d64278cf4384515ce451201cc42afc',
        'gmu_gen70000.bin': 'b2d3f0e2a98fd6259ab9ffef16df63265542e6cc9a970d53d476e823d432042a',
        'a730_sqe.fw': 'e67d1829f57fc8326d806234b932dc3b78e28a9940df34c70752f17d5f38b7aa',
        'a730_zap.mbn': 'f03e732d07046c01250998d7f1ee2a2fae3e3ae28872320cdd38334e60e9a10e',
    }
    mapping = root / 'ios18_arm64e/kernel.fileset.map.json'
    donor = Path(usb['source'])
    with bundle() as z:
        for name, digest in firmware.items():
            p = Path('work/UniXNU/.cache/firmware/marble') / name
            unpack(z, name, p)
            require(sha(p) == digest, name)
        ref = 'usb-22G100/kernelcache.decompressed'
        if not donor.exists() and ref in z.namelist():
            unpack(z, ref, donor)
        if not mapping.exists() and mapping.name in z.namelist():
            unpack(z, mapping.name, mapping)
        if not mapping.exists() and 'kernel.native.macho' in z.namelist():
            unpack(z, 'kernel.native.macho', metal/'seed/kernel.native.macho')
        # User-space only. Do not link Mesa archives into the kernel.
        mesa = Path('mesa-49556024481.zip')
        if mesa.name in z.namelist():
            unpack(z, mesa.name, mesa)
            require(sha(mesa) == mesa_sha, 'Mesa ZIP')
            from build_marble_mesa import MESA_BLD, MESA_LIBS
            with zipfile.ZipFile(mesa) as libs:
                entries = libs.read('SHA256SUMS').decode().splitlines()
                require(len(entries) == 27, 'Mesa member count')
                for entry in entries:
                    h, name = entry.split('  ', 1)
                    require(name.startswith('src/') and '..' not in name, name)
                    unpack(libs, name, MESA_BLD / name)
                    require(sha(MESA_BLD / name) == h, name)
                for lib in MESA_LIBS:
                    run('xcrun', 'lipo', MESA_BLD / lib, '-verify_arch', 'arm64e')
    ref_url = os.environ.pop('REF_URL', '')
    if not donor.is_file():
        require(ref_url, 'Need verified 22G100 donor in ZIP, assets, ref_22g100_ipsw_url or MARBLE_22G100_URL')
        reference(ref_url, donor)
    require(sha(donor) == usb['kernelcache_sha256'], 'USB reference')
    sys.path.insert(0, str(dev/'ios18/sources/XnuPrelink'))
    from kc_image import Image
    require(usb['bundle'] in Image(donor.read_bytes()).entries, 'Missing AppleUSBXDCI')
    tools = os.environ['MARBLE_LLVM_BIN']
    for name in ('arm64e', 'native_metal_kernel', 'gpu', 'storage'):
        p = scripts / f'build_ios18_{name}.py'
        p.write_text(p.read_text().replace('/opt/homebrew/opt/llvm/bin', tools))
    wifi = scripts/'build_marble_wifi.py'
    lookup = "Path(subprocess.run(['brew', '--prefix', 'llvm'], check=True, capture_output=True, text=True).stdout.strip()) / 'bin'"
    wifi.write_text(once(wifi.read_text(), lookup, "Path(os.environ['MARBLE_LLVM_BIN'])"))
    require((Path(tools)/'llvm-nm').is_file(), 'Missing llvm-nm')
    # Xcode 16.4 predates some warning groups. Keep -Werror and remove
    # only unsupported suppressions from the pinned kernel builders.
    for flag in ('-Wno-unnecessary-virtual-specifier', '-Wno-nrvo',
                 '-Wno-pre-c11-compat', '-Wno-missing-designated-field-initializers',
                 '-Wno-suggest-destructor-override', '-Wno-ms-bitfield-padding'):
        check = sp.run(['xcrun','--sdk','iphoneos','clang++','-x','c++','-fsyntax-only',
                        '-Werror=unknown-warning-option',flag,'-'], input=b'', capture_output=True)
        if not check.returncode:
            continue
        require(b'unknown warning option' in check.stderr and flag.encode() in check.stderr, flag)
        print('Unsupported Apple Clang warning group:', flag)
        for p in (dev/'ios18/source/scripts/build-arm-driver.py',
                  scripts/'build_ios18_arm64e.py', scripts/'build_ios18_storage.py'):
            text = p.read_text()
            if flag in text:
                text = text.replace(f"'{flag}', ", '').replace(f", '{flag}'", '').replace(flag+' ', '')
                require(flag not in text, 'Unexpected flag syntax')
                compile(text, str(p), 'exec')
                p.write_text(text)
    with open('toolchain.txt', 'a') as log:
        for cmd in (['xcodebuild', '-version'], ['xcrun','--sdk','iphoneos','--show-sdk-version'],
                    ['brew','list','--versions','bison'], ['git','-C',dev,'rev-parse','HEAD']):
            sp.run(cmd, stdout=log, check=True)
        print(sha(mapping) if mapping.exists() else "seed", file=log)



def once(text, old, new):
    require(text.count(old) == 1, 'Pinned source changed: ' + old[:60])
    return text.replace(old, new)


def seed_sources(read):
    """Generate separate seed-only sources; never edit the full-stage driver files."""
    arm = read('scripts/build_ios18_arm64e.py')
    main = read('scripts/build_ios18_native_metal_kernel.py')
    battery = read('package/MarbleBattery.cpp')
    resident = read('package/NativeResident.cpp')
    runtime = read('package/MarbleRuntime18.cpp')
    # Keep the non-USB reboot routine from RuntimeUsb, excluding both transports.
    transport = read('package/RuntimeUsb.cpp')
    start = transport.index('#ifndef MARBLE_IOS18')
    ns = transport.index('namespace {', transport.index('extern "C" bool native_marble_usb_configured(void);'))
    end = transport.index('extern "C" void native_runtime_usb_start(void){', ns)
    reboot = transport[transport.index('extern "C" void native_marble_reboot_bootloader(void){', end):]
    transport = transport[:start] + once(transport[ns:end], 'native_runtime_usb_stop();', '') + reboot.split('#endif')[0]
    resident = once(once(resident, '  native_marble_usb_quiesce();', ''),
                    '  native_runtime_usb_stop();', '')
    battery = once(battery, 'native_runtime_usb_configured() || ', '')
    battery, count = re.subn(r'(?m)^[ \t]*if[^\n;]*native_marble_usb_vbus\([^;\n]*\);[ \t]*$', '', battery)
    require(count == 3, 'Unexpected VBUS call sites')
    runtime = once(runtime, '    native_runtime_usb_start();', '')
    require(runtime.count('native_runtime_usb_report(status, sizeof(status));') == 2, 'USB report sites')
    runtime = runtime.replace('native_runtime_usb_report(status, sizeof(status));', 'status[0] = 0;')
    arm = once(arm, '    generate_usb(out)\n', '')
    arm = once(arm, "'RuntimeUsb.cpp', 'MarbleUsb.cpp',", "'RuntimeUsb.cpp',")
    arm = once(arm, "    usb_functions, usb_data, usb_aliases = usb_bindings(out / 'MarbleUsb.o')\n"
               "    bindings.update(usb_functions)\n", '')
    arm = once(arm, '    native_aliases.update(usb_aliases)\n', '')
    arm = arm[:arm.index('    for name, address in usb_data.items():')] + arm[arm.index('    for name, source in (('):]
    arm = once(arm, "DEVICE / 'package/NativeResident.cpp'", "DEVICE / 'seed-src/NativeResident.cpp'")
    arm = once(arm, '            filename = source.name\n',
               "            filename = source.name\n"
               "            if filename in ('MarbleBattery.cpp', 'MarbleRuntime18.cpp', 'RuntimeUsb.cpp'):\n"
               "                source = DEVICE / 'seed-src' / filename\n")
    main = once(main, 'from build_ios18_arm64e import', 'from marble_seed_arm import')
    main = once(main, "        DEVICE / 'package/MarbleUsb.cpp',\n", '')
    main = main[:main.index("    subprocess.run([sys.executable, DEVICE / 'scripts/build_ios18_arm64e.py'")] + (
        "\n\nif __name__ == '__main__':\n    main()\n")
    def isolate(s):
        return s.replace('ios-release-', 'ios-seed-').replace('build/marble-boot', 'build/marble-seed-boot')
    return {'scripts/marble_seed_arm.py': isolate(arm),
            'scripts/marble_seed_main.py': isolate(main),
            'seed-src/MarbleBattery.cpp': battery, 'seed-src/NativeResident.cpp': resident,
            'seed-src/MarbleRuntime18.cpp': runtime, 'seed-src/RuntimeUsb.cpp': transport}


def validate_mapping(data):
    from fileset_match import MATCHER_VERSION, matcher_signature
    inputs = data['inputs']
    require(inputs['entry'] == 'com.apple.kernel'
            and inputs['kernelcache_sha256'] == usb['target_kernelcache_sha256']
            and re.fullmatch('[a-f0-9]{64}', inputs['native_sha256'])
            and data['matcher_version'] == MATCHER_VERSION
            and data['matcher_signature'] == matcher_signature()
            and data['functions'] and data['stats']['functions_matched'] == len(data['functions']),
            'Need an original 22H384 map from the pinned matcher, not the USB composite')


def bootstrap(cache, mapping, out):
    sys.path.insert(0, str(dev/'ios18/sources/XnuPrelink'))
    if mapping.exists():
        validate_mapping(json.loads(mapping.read_text()))
        print('Using verified original map', flush=True)
        return
    seed = metal/'seed'
    native = next((p for p in (seed/'kernel.native.macho', out/'kernel.native.macho')
                   if p.is_file()), None)
    if native is None:
        print('Stage 1: RELEASE seed without XDCI or USB prelink', flush=True)
        for name, text in seed_sources(lambda n: (dev/n).read_text()).items():
            path = dev/name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('x') as f:
                f.write(text)
        run(sys.executable, scripts/'marble_seed_main.py', '--output', seed)
        native = seed/'kernel.native.macho'
        members = sp.check_output(['xcrun','ar','-t',base/'tree/build/marble-seed-boot/libMarbleBoot.a'])
        require(b'MarbleUsb.' not in members, 'Unexpected seed driver')
    from fileset_match import match_images
    raw = cache/'kernelcache.decompressed'
    require(sha(raw) == usb['target_kernelcache_sha256'], 'Unexpected original kernelcache')
    with native.open('rb') as f:
        magic, cpu, subtype, kind = struct.unpack('<4I', f.read(16))
    require((magic,cpu,subtype & 0xffffff,kind) == (0xfeedfacf,0x100000c,2,2), 'Expected arm64e MH_EXECUTE')
    print('Stage 2: match original kernel to native symbols', flush=True)
    data = match_images(raw.read_bytes(), native.read_bytes())
    validate_mapping(data)
    require(data['inputs']['native_sha256'] == sha(native), 'Native digest mismatch')
    mapping.parent.mkdir(parents=True, exist_ok=True)
    with mapping.open('x') as f:
        json.dump(data, f)


def records_script(source):
    # MakeInc.kernel builds libmach.*.a and emits link.filelist in library mode.
    return once(source, 'MACHINE_CONFIGS=BCM2837 KERNEL_CONFIGS=DEVELOPMENT ' + '\\' + '\n  ARCH_STRING_FOR_CURRENT_MACHINE_CONFIG="$XNU_ARCH_STRING"',
                'MACHINE_CONFIGS=BCM2837 KERNEL_CONFIGS=DEVELOPMENT '
                'BUILD_XNU_LIBRARY=1 BUILD_STATIC_LINK=1 BUILD_DSYM=0 ' + '\\' +
                '\n  ARCH_STRING_FOR_CURRENT_MACHINE_CONFIG="$XNU_ARCH_STRING"')


def stage_zero():
    from build_ios18_arm64e import prepare as prepare_tree
    print('Stage 0: DEVELOPMENT static library and compile records', flush=True)
    tree, env = prepare_tree(base, dev/'ios18/source', base/'stack', profile)
    source = tree/'scripts/build-xnu-4k-baseline.sh'
    script = source.with_name('marble-records.sh')
    script.write_text(records_script(source.read_text()))
    run('bash', '-n', script)
    logs = metal/'records'
    logs.mkdir(parents=True, exist_ok=True)
    # The pinned component rules emit .filelist, not .libfilelist. Use the
    # normal per-component inputs for the records-only target and restore
    # MakeInc.kernel before preparing either RELEASE tree.
    mk = tree/'.cache/xnu-work/makedefs/MakeInc.kernel'
    original = mk.read_bytes()
    text = original.decode()
    entry = '$(TARGET)/lib$(KERNEL_FILE_NAME).a: '
    rule = next(line for line in text.splitlines() if line.startswith(entry))
    require(rule.count('$(component).libfilelist') == 1, 'Unexpected XNU library inputs')
    changed = once(text, rule, rule.replace('.libfilelist', '.filelist'))
    changed = once(changed, '$(filter %.libfilelist,$+) < /dev/null > link.filelist',
                   '$(filter %.filelist,$+) < /dev/null > link.filelist')
    try:
        mk.write_text(changed)
        with (logs/'development.log').open('w') as log:
            sp.run(['bash', script], cwd=tree, env=env, stdout=log, stderr=sp.STDOUT, check=True)
    finally:
        mk.write_bytes(original)
    require(mk.read_bytes() == original, 'MakeInc.kernel restore failed')
    obj = tree/'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837'
    for name in ('bsd/DEVELOPMENT/kern_exec.o.json', 'osfmk/DEVELOPMENT/cpu.o.json',
                 'iokit/DEVELOPMENT/IOPlatformExpert.cpo.json'):
        rec = json.loads((obj/name).read_text().strip().rstrip(','))
        require(rec['arguments'] and rec['file'] and Path(rec['directory']).is_dir(), name)
    require((obj/'link.filelist').read_text().strip(), 'Missing DEVELOPMENT object list')
    archive = obj/'libmach.development.bcm2837.a'
    require(sp.check_output(['xcrun','ar','-t',archive]).strip(), 'Empty DEVELOPMENT library')
    print('Stage 0 complete: verified records, link.filelist and archive', flush=True)


def diagnostics():
    dest = Path('failure-logs')
    dest.mkdir(exist_ok=True)
    for folder in ('seed','kernel'):
        for name in ('kernel.native.macho','kernel.layout.json','kernel.fileset.json',
                     'kernel.usb-base.map.json','kernel.fileset.map.json','initial-pairing.json'):
            path = metal/folder/name
            if path.is_file() and not path.is_symlink():
                (dest/folder).mkdir(exist_ok=True)
                shutil.copyfile(path, dest/folder/name)
                print(folder, name, sha(path))
                if name in ('kernel.fileset.json','initial-pairing.json'):
                    report = json.loads(path.read_text())
                    print('Pairing:', report.get('collection_slide'), report.get('missing'))
    files = [base/'wifi-build.log', *base.glob('tree/build/marble-*/compile.log')]
    for folder in ('records', 'seed', 'kernel'):
        files.extend((metal/folder).rglob('*.log'))
    for path in sorted(files):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(root)
        target = dest/rel
        target.parent.mkdir(parents=True, exist_ok=True)
        with path.open(errors='replace') as src, target.open('w') as dst:
            for line in src:
                if re.search(r'(?i)authorization|passphrase|token=|secret=|https?://\S+\?', line):
                    line = '[redacted]\n'
                dst.write(line)
        print(f'::group::{rel}')
        lines = target.read_text().splitlines()
        unresolved = False
        for i, line in enumerate(lines):
            if 'Undefined symbols' in line:
                unresolved = True
            if unresolved or i >= len(lines)-80 or re.search(r'error:|fatal:|undefined symbol|No such file|No rule to make|not found|failed', line, re.I):
                print('log | ' + line[:2000])
            if 'symbol(s) not found' in line:
                unresolved = False
        print('::endgroup::')


def wifi_sources():
    from marble_sources import stage_ios18
    module = stage_ios18('Ath12kWifi', base/'wifi/Ath12kWifi')
    lock = json.loads((module/'tools/source-lock.json').read_text())['freebsd']
    dest = module/'deps/freebsd'
    require(lock['url'] == 'https://github.com/freebsd/freebsd-src.git'
            and lock['commit'] == '95719d8a895bf8170851e9844d9b4092b1d2b6fe', 'FreeBSD pin changed')
    if not dest.exists():
        run('git','init','-q',dest)
        git = ['git','-C',dest]
        run(*git,'remote','add','origin',lock['url'])
        run(*git,'config','remote.origin.promisor','true')
        run(*git,'config','remote.origin.partialclonefilter','blob:none')
        run(*git,'fetch','--depth=1','--filter=blob:none','origin',lock['commit'])
        run(*git,'sparse-checkout','set','--no-cone',*lock['paths'])
        run(*git,'checkout','--detach','FETCH_HEAD')
    require(sp.check_output(['git','-C',dest,'rev-parse','HEAD'],text=True).strip()
            == lock['commit'], 'FreeBSD revision mismatch')
    run('bash',module/'tools/fetch-sources.sh')
    run('bash',module/'tools/fetch-sources.sh','--check')


def kernel():
    from build_ios18_arm64e import checkout, validate_prelink
    out = metal / 'kernel'
    run(sys.executable, scripts / 'prepare_sources.py', '--output', base)
    for name, folder, tag, commit in (
        ('IOHIDFamily', 'IOHIDFamily', 'IOHIDFamily-2238.120.5', 'e31e90a24c27ad6cbe981650d12a1a4124065b03'),
        ('IOStorageFamily', 'IOStorageFamily-323', 'IOStorageFamily-323', '1b96f8f04b9dff4dc0277ac43625bf694e62c5aa')):
        checkout(base / folder, f'https://github.com/apple-oss-distributions/{name}.git', commit, tag)
        require(sp.check_output(['git','-C',base / folder,'rev-parse','HEAD'], text=True).strip() == commit, name)
    checkout(base / 'xnu', 'https://github.com/apple-oss-distributions/xnu.git',
             profile['os']['xnu_revision'], 'xnu-' + profile['os']['xnu_version'])
    require(sp.check_output(['git','-C',base / 'xnu','rev-parse','HEAD'], text=True).strip()
            == profile['os']['xnu_revision'], 'Unexpected XNU revision')
    cache = base / 'ipsw/22H384'
    if not (cache / 'kernelcache.decompressed').is_file():
        run(sys.executable, scripts / 'build_ios18_arm64e.py', 'fetch', '--output', base)
    for name, digest in profile['ipsw']['sha256'].items():
        require(sha(cache / name) == digest, name)
    require(sha(cache / 'kernelcache.decompressed') == usb['target_kernelcache_sha256'], '22H384')
    mapping = root / 'ios18_arm64e/kernel.fileset.map.json'
    mapping.parent.mkdir(parents=True, exist_ok=True)
    (root / 'ios18_arm64e/ipsw').symlink_to(base / 'ipsw', target_is_directory=True)
    wifi_sources()
    stage_zero()
    bootstrap(cache, mapping, out)
    delivery.mkdir()
    shutil.copyfile(mapping, delivery/mapping.name)
    require(sha(Path(usb['source'])) == usb['kernelcache_sha256'], '22G100 changed')
    print('Full RELEASE with original board sources, then USB prelink', flush=True)
    try:
        run(sys.executable, scripts / 'build_ios18_native_metal_kernel.py', '--output', out)
    except sp.CalledProcessError:
        path = out/'kernel.fileset.json'
        reference = metal/'seed/kernel.native.macho'
        if not path.is_file() or not reference.is_file():
            raise
        report = json.loads(path.read_text())
        if not report.get('missing') or report.get('candidate_written'):
            raise
        print('Initial missing:', report['missing'], flush=True)
        shutil.copyfile(path, out/'initial-pairing.json')
        from fileset_match import match_images
        original = cache/'kernelcache.decompressed'
        native = out/'kernel.native.macho'
        require(sha(reference) == json.loads(mapping.read_text())['inputs']['native_sha256'],
                'Seed reference changed')
        pairing = match_images(original.read_bytes(), native.read_bytes(),
                               reference_data=reference.read_bytes())
        validate_mapping(pairing)
        require(pairing['reference_sha256'] == sha(reference) and
                pairing['inputs']['native_sha256'] == sha(native), 'Reference input mismatch')
        (out/'kernel.usb-base.map.json').write_text(json.dumps(pairing))
        run(sys.executable, scripts/'build_ios18_arm64e.py','prelink','--output',out)
        fileset = out/'kernel.fileset.macho'
        (out/'kernel-manifest.json').write_text(json.dumps(dict(
            kernel=str(fileset), kernel_sha256=sha(fileset), native_sha256=sha(native),
            reference_sha256=sha(reference)), indent=2))
    report = validate_prelink(out)
    final_map = json.loads((out/'kernel.usb-base.map.json').read_text())
    validate_mapping(final_map)
    require(final_map['inputs']['native_sha256'] == report['inputs']['native_sha256'], 'Final map identity')
    members = sp.check_output(['xcrun','ar','-t',base/'tree/build/marble-boot/libMarbleBoot.a'])
    require(b'MarbleUsb.late.o' in members, 'Full driver missing')
    with (out / 'kernel.fileset.macho').open('rb') as f:
        magic,cpu,sub,kind = struct.unpack('<4I', f.read(16))
    require((magic,cpu,sub & 0xffffff,kind) == (0xfeedfacf,0x100000c,2,12), 'arm64e MH_FILESET')
    shutil.copyfile(out/'kernel.fileset.map.json', delivery/'kernel.usb-combined.map.json')
    for name in ('kernel.fileset.macho','kernel.native.macho','kernel.fileset.json',
                 'kernel.layout.json','kernel-manifest.json','kernel.usb-base.map.json'):
        shutil.copyfile(out / name, delivery / name)
    shutil.copyfile('toolchain.txt', delivery / 'toolchain.txt')
    shutil.copyfile(base / 'xnu-patches.list', delivery / 'xnu-patches.list')


def seeds():
    with bundle() as z:
        unpack(z, 'base.gpuaddon', Path('base.gpuaddon'))
        count = 0
        for name in z.namelist():
            if re.fullmatch(r'shaders/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_.-]+\.nmir3', name):
                unpack(z, name, Path(name))
                count += 1
        require(count, 'Missing historical shader blobs')
    from prepare_phone_resources import unpack_addon
    entries = unpack_addon(Path('base.gpuaddon'))
    for name in ('QuartzCore.metallib', 'CIKernelMetalLib.h'):
        require('addons/NativeAdrenoMetal.bundle/' + name in entries, name)



def public_ref(url):
    return re.fullmatch(r'https://(?:updates\.cdn-apple\.com|updates-http\.cdn-apple\.com|'
                        r'appldnld\.apple\.com|secure-appldnld\.apple\.com)/'
                        r'[A-Za-z0-9_.,%/~-]+\.ipsw', url) and '..' not in url


def reference(url, destination=None):
    import urllib.request as http
    from unixnu.ipsw import RangeFile, kernelcache
    from unixnu.util import Error as ImageError
    from types import SimpleNamespace

    class PublicRedirect(http.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            require(public_ref(newurl), 'Unexpected CDN redirect')
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    require(public_ref(url), 'Expected a public Apple CDN IPSW')
    previous = http._opener
    http.install_opener(http.build_opener(PublicRedirect))
    try:
        with RangeFile(url) as stream, zipfile.ZipFile(stream) as z:
            manifest = plistlib.loads(z.read('BuildManifest.plist'))
            require((manifest['ProductVersion'], manifest['ProductBuildVersion']) == ('18.6.2','22G100'),
                    'Wrong USB donor build')
            members = {i['Manifest']['KernelCache']['Info']['Path']
                       for i in manifest['BuildIdentities'] if 'KernelCache' in i['Manifest']}
            destination = destination or delivery/'usb-22G100/kernelcache.decompressed'
            destination.parent.mkdir(parents=True, exist_ok=True)
            # The profile pins the decompressed slice, not a donor board.
            ctx = SimpleNamespace(board={'kernel': {'prelink': {}}})
            for index, member in enumerate(sorted(members)):
                cache = Path(os.environ['RUNNER_TEMP'])/f'donor-{index}'
                source = SimpleNamespace(cache=cache, read=lambda key: z.read(member))
                try:
                    candidate = kernelcache(ctx, source)
                except (ImageError, ValueError, IndexError, struct.error, sp.CalledProcessError):
                    print(f'Skipping undecodable donor member {index}', flush=True)
                    continue
                if sha(candidate) == usb['kernelcache_sha256']:
                    shutil.copyfile(candidate, destination)
                    return
            raise ValueError('No matching 22G100 USB kernelcache')
    finally:
        http.install_opener(previous)


def prerequisites(ctx, src):
    from unixnu.ipsw import kernelcache
    target = delivery/'ipsw/22H384'
    target.mkdir(parents=True)
    for key in profile['ipsw']['fetch']:
        p = src.extract(key)
        require(sha(p) == profile['ipsw']['sha256'][p.name], key)
        shutil.copyfile(p, target/p.name)
    kc = kernelcache(ctx, src)
    require(sha(kc) == usb['target_kernelcache_sha256'], 'Target kernelcache')
    shutil.copyfile(kc, target/kc.name)
    if os.getenv('INPUT_URL') or os.getenv('INPUT_SHA'):
        native = Path(os.environ['RUNNER_TEMP'])/'kernel.native.macho'
        with bundle() as z:
            unpack(z, native.name, native)
        sys.path.insert(0, str(dev/'ios18/sources/XnuPrelink'))
        from fileset_match import match_images
        result = match_images(kc.read_bytes(), native.read_bytes())
        require(result['functions'] and result['inputs']['native_sha256'] == sha(native)
                and result['inputs']['kernelcache_sha256'] == sha(kc), 'Map identity')
        (delivery/'kernel.fileset.map.json').write_text(json.dumps(result))
    else:
        print('::warning::No native input; XNU can bootstrap the map.')
    url = os.environ.pop('REF_URL', '')
    if url:
        reference(url)


def cleanup():
    marker = Path(os.environ['RUNNER_TEMP'])/'marble-attach.plist'
    if not marker.exists():
        return
    image = (root/'ios18_arm64e/ipsw/22H384/094-31934-044.dmg').resolve()
    def devices():
        info = plistlib.loads(sp.check_output(['hdiutil','info','-plist']))
        for item in info['images']:
            if Path(item.get('image-path','')).resolve() == image:
                yield next(e['dev-entry'] for e in item['system-entities'] if 'dev-entry' in e)
    for device in list(devices()):
        run('hdiutil','detach','-force',device)
    require(not list(devices()), 'Image still attached')


def mac(path, password):
    import hmac
    with path.open('rb') as f:
        key = hashlib.pbkdf2_hmac('sha256', password.encode(), b'Marble-v1'+f.read(16), 200000)
        f.seek(0)
        return hashlib.file_digest(f, lambda: hmac.new(key, digestmod='sha256')).hexdigest()


def cipher(src, dst, decrypt=False):
    args = ['openssl','enc','-aes-256-cbc','-salt','-pbkdf2','-iter','200000',
            '-md','sha256','-pass','env:ARTIFACT_PASSPHRASE']
    if decrypt:
        run(*args,'-d','-in',src,'-out',dst)
    else:
        with sp.Popen(['tar','-czf','-','-C',src,'.'], stdout=sp.PIPE,
                      env={k:v for k,v in os.environ.items() if k != 'ARTIFACT_PASSPHRASE'}) as tar:
            sp.run([*args,'-out',dst], stdin=tar.stdout, check=True)
            require(tar.wait() == 0, 'Archive creation failed')


def publish():
    password = os.getenv('ARTIFACT_PASSPHRASE')
    require(not password or not any(c in password for c in '\r\n'), 'Use a single-line passphrase')
    require(password or os.environ['VISIBILITY'] == 'private', 'Encryption required')
    out = Path('upload')
    if not password:
        shutil.copytree(delivery, out)
        return
    out.mkdir()
    for name in ('SHA256SUMS','REPORT.md'):
        shutil.copyfile(delivery/name, out/name)
    enc = out/'deliver.tar.gz.enc'
    cipher(delivery, enc)
    (out/'HMAC-SHA256').write_text(mac(enc, password)+'\n')
    (out/'ENCRYPTED.sha256').write_text(f'{sha(enc)}  {enc.name}\n')


def import_assets():
    import hmac
    rid = os.environ['RUN']
    require(re.fullmatch('[0-9]+', rid), 'Invalid run ID')
    folders = list(Path('incoming').glob(f'marble-22H384-assets-{rid}-*'))
    require(len(folders) == 1, 'Select one assets run with one artifact')
    folder = folders[0]
    enc = folder/'deliver.tar.gz.enc'
    if enc.exists():
        require(hmac.compare_digest(mac(enc, os.environ['ARTIFACT_PASSPHRASE']),
                                    (folder/'HMAC-SHA256').read_text().strip()), 'Invalid artifact MAC')
        archive = Path(os.environ['RUNNER_TEMP'])/'assets.tar.gz'
        cipher(enc, archive, True)
        folder = Path('imported')
        with tarfile.open(archive) as t:
            for member in t:
                if member.isfile() and Path(member.name).as_posix() in (
                        'kernel.fileset.map.json','usb-22G100/kernelcache.decompressed',
                        'SHA256SUMS', 'ipsw/22H384/kernelcache.decompressed',
                        *('ipsw/22H384/'+n for n in profile['ipsw']['sha256'])):
                    t.extract(member, folder, filter='data')
    else:
        require(os.environ['VISIBILITY'] == 'private', 'Plain public assets forbidden')
    checks = {n:h for h,n in (row.split('  ',1) for row in (folder/'SHA256SUMS').read_text().splitlines())}
    def take(name, dest, digest=None):
        p = folder/name
        require(sha(p) == checks[name] and (not digest or digest == checks[name]), name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with p.open('rb') as src, dest.open('xb') as dst:
            shutil.copyfileobj(src, dst)
    for name, digest in {**profile['ipsw']['sha256'],
                         'kernelcache.decompressed': usb['target_kernelcache_sha256']}.items():
        take('ipsw/22H384/'+name, base/'ipsw/22H384'/name, digest)
    for name, dest in [('kernel.fileset.map.json', root/'ios18_arm64e/kernel.fileset.map.json'),
                       ('usb-22G100/kernelcache.decompressed', Path(usb['source']))]:
        if name in checks:
            take(name, dest)


def assets():
    from unixnu.ipsw import Ipsw
    from types import SimpleNamespace
    url = profile['ipsw']['url']
    require(os.getenv('IPSW_URL', '') in ('',url), 'Use the pinned public Apple URL')
    ctx = SimpleNamespace(board=profile, out_root=root / 'ios18_arm64e')
    src = Ipsw(ctx, spec=url)
    delivery.mkdir()
    prerequisites(ctx, src)
    if os.getenv('EXTRACT_ONLY') != 'true':
        air = delivery / 'air-cache.nmpack'
        run(sys.executable, 'work/upstream/NativeMetal/cpp/air-to-nir/tools/pack_air_cache.py',
            '--stage-dir','shaders','--out',air)
        require(sha(air) == pins['resources'][air.name], 'Shader corpus differs from baseline')
    records = {}
    for component in ('OS','Cryptex1,SystemOS'):
        name = Path(src.member(component)).name
        require(name == {'OS':'094-31934-044.dmg.aea',
                         'Cryptex1,SystemOS':'094-32062-044.dmg.aea'}[component], component)
        require(name + '.trustcache' in profile['ipsw']['sha256'], 'Unrecognized DMG')
        trust = src.extract({'OS':'StaticTrustCache',
                             'Cryptex1,SystemOS':'Cryptex1,SystemTrustCache'}[component])
        require(sha(trust) == profile['ipsw']['sha256'][name+'.trustcache'], 'TrustCache mismatch')
        image = src.disk_image(component)
        records[component] = dict(member=name, sha256=sha(image), size=image.stat().st_size)
        if component == 'OS':
            system = image
            require(image.name == '094-31934-044.dmg', 'OS profile mismatch')
    (delivery/'volumes.json').write_text(json.dumps(records,indent=2))
    # Keep Cryptex separate. No synthetic union or writes to either volume.
    mounts = Path(os.environ['RUNNER_TEMP']) / 'n841'
    mounts.mkdir()
    marker = mounts.parent/'marble-attach.plist'
    marker.touch()
    plist = sp.check_output(['hdiutil','attach','-readonly','-nobrowse','-plist',
                             '-mountroot',mounts,system])
    marker.write_bytes(plist)
    entities = plistlib.loads(plist)['system-entities']
    device = next(e['dev-entry'] for e in entities if 'dev-entry' in e)
    try:
        roots = [Path(e['mount-point']) for e in entities if 'mount-point' in e
                 and (Path(e['mount-point'])/'usr/sbin/BlueTool').is_file()]
        require(len(roots)==1, 'N841OS mount not unique')
        volume = roots[0].resolve()
        require(volume.is_relative_to(mounts.resolve()), 'Unexpected mount')
        version = 'System/Library/CoreServices/SystemVersion.plist'
        info = plistlib.loads((volume/version).read_bytes())
        require((info['ProductVersion'],info['ProductBuildVersion'])==('18.7.11','22H384'),version)
        if os.getenv('EXTRACT_ONLY') != 'true':
            addon = delivery / 'inputs/resources.gpuaddon'
            addon.parent.mkdir()
            run(sys.executable, scripts/'prepare_phone_resources.py','--ios-root',volume,
                '--addon','base.gpuaddon','--output',addon)
            require(sha(addon)==pins['resources']['inputs/resources.gpuaddon'], 'Resource baseline mismatch')
        with tarfile.open(delivery/'N841OS-min.tar.gz','w:gz',dereference=False) as archive:
            for name in (version,'usr/sbin/BlueTool','usr/sbin/bluetoothd',
                         'System/Library/Audio/Plug-Ins/HAL','Library/Audio/Tunings/N841'):
                p = volume/name
                require(p.exists() and p.resolve().is_relative_to(volume),name)
                archive.add(p,arcname='N841OS/'+name)
    finally:
        if sp.run(['hdiutil','detach',device]).returncode:
            cleanup()


if __name__ == '__main__':
    mode = sys.argv[1]
    {'diagnostics':diagnostics,'publish':publish, 'cleanup':cleanup, 'import-assets':import_assets,
     'prepare':prepare,'kernel':kernel,'seeds':seeds,'assets':assets}[mode]()
    if mode in ('kernel','assets'):
        summary = [f'Marble 22H384 {mode} | run {os.getenv("GITHUB_RUN_ID", "local")}']
        for name in ('kernel.fileset.map.json','usb-22G100/kernelcache.decompressed',
                     'ipsw/22H384/kernelcache.decompressed','kernel.fileset.macho','N841OS-min.tar.gz'):
            if (delivery/name).is_file():
                summary.append(f'- {name} verified')
        (delivery/'REPORT.md').write_text('\n'.join(summary)+'\n')
        files = sorted(p for p in delivery.rglob('*') if p.is_file())
        (delivery/'SHA256SUMS').write_text(''.join(f'{sha(p)}  {p.relative_to(delivery)}\n' for p in files))
        sp.run(['shasum','-a','256','-c','SHA256SUMS'],cwd=delivery,check=True)
