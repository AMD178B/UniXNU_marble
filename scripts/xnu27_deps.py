"""Build the two additional source archives needed for the fileset reference."""
import json
import os
import shutil
import sys
import subprocess as sp
from target import DEVICE, INPUTS, digest, save
from xnu27_sdk import TREE, SRC, SHARED, REPORTS, checked, environment, pins, run

CORE = INPUTS / 'kernel/core.a'
CRYPT = '11fba65b12d8830630e248dfa8344caf8b065f26'


def external_flags():
    # External Kernel.framework clients use the arm64 KPI aliases, while the
    # in-tree bootstrap uses the XNU-private ABI directly.
    wanted = {'_kalloc_type_impl', '_kfree_type_impl', '_mach_vm_allocate',
              '_mach_vm_deallocate', '_mach_vm_map', '_vm_fault', '_IOMallocData'}
    aliases = {}
    for name in ('Private', 'Private.arm64', 'IOKit'):
        for line in (SRC / 'config' / (name + '.exports')).read_text().splitlines():
            key, sep, value = line.partition(':')
            if sep and key.strip() in wanted:
                key, value = key.strip(), value.strip()
                if value != key + '_external' or key in aliases:
                    raise ValueError(line)
                aliases[key] = value
    exports = set(sp.check_output(['xcrun', 'nm', '-gjU', CORE], text=True).splitlines())
    missing = sorted(set(aliases.values()) - exports)
    if aliases.keys() != wanted or missing:
        raise ValueError(('Incomplete arm64 KPI', sorted(wanted - aliases.keys()), missing))
    save(REPORTS / 'external-kpi.json', aliases)
    return aliases


def main():
    if digest(CORE) != json.loads((REPORTS / 'lto.json').read_text())['core_sha256']:
        raise ValueError('Unverified core archive')
    scripts = TREE / 'scripts'
    symbols = scripts / 'xnu_symbols.py'
    text = symbols.read_text()
    symbols.write_text(text[:text.index('    root = Path(root)')] +
                       "    return defined_names([Path(root).parents[1] / 'kernel/core.a'], global_only)\n")
    # Build only from the pinned, immutable upstream snapshot.
    ref = TREE / 'refer/corecrypto-2023'
    run('git', 'clone', '--quiet', '--depth=1', 'https://github.com/ONLYA/corecrypto-2023.git', ref)
    if sp.check_output(['git', '-C', ref, 'rev-parse', 'HEAD'], text=True).strip() != CRYPT:
        raise ValueError('corecrypto revision changed')
    env = environment()
    env['UNIXNU_LIBPTHREAD_COMMIT'] = next(p['commit'] for p in pins() if p['name'] == 'libpthread')
    shutil.copytree(SHARED.parent / 'patches/libpthread', TREE / 'patches/libpthread')
    pthread = scripts / 'build-libpthread-kernel.py'
    text = checked(pthread.read_text(), 'ios-obj/DEVELOPMENT_ARM64_BCM2837/osfmk/DEVELOPMENT/',
                   'ios-release-obj/RELEASE_ARM64_BCM2837/osfmk/RELEASE/')
    text = checked(text, "            elif value == '-o':", """            elif value in ('-MF', '-MJ', '-MT', '-MQ'):
                index += 1
            elif value.startswith(('-flto', '-fsplit-lto-unit')) or value in ('-MD', '-MMD', '-MP'):
                pass
            elif value == '-o':""")
    # Keep C declarations (including MIG macros) intact. Rename only the
    # assembler symbols used by the external clients, never XNU's bootstrap.
    aliases = external_flags()
    header = scripts / 'arm64-kpi.h'
    header.write_text(''.join(f'#pragma redefine_extname {k[1:]} {v[1:]}\n'
                              for k, v in sorted(aliases.items())))
    text = checked(text, "'-DMACH_ASSERT=1', '-DDEBUG=1',", "'-DMACH_ASSERT=0', '-DDEBUG=0',")
    text = checked(text, '    if namespace:', "        command.extend(['-include', " + repr(str(header)) +
                   "])\n    if namespace:")
    text = checked(text, 'raise SystemExit(result.stdout[-4500:])',
                   "print('\\n'.join(line for line in result.stdout.splitlines() if 'error:' in line)[:6000])\n"
                   "        raise SystemExit(result.stdout[-4500:])")
    crypto = scripts / 'build-corecrypto-14.py'
    crypto.write_text(checked(crypto.read_text(), "'-DBUILDKERNEL=1',",
                              "'-DBUILDKERNEL=1', '-include', " + repr(str(header)) + ","))
    pthread.write_text(text.replace('ARM64/iOS 17 audit', 'RELEASE ABI audit'))
    status = {}
    for name, args, product in [
            ('pthread', [pthread], 'libpthread-kernel/libpthread_kernel.a'),
            ('crypto', [scripts / 'build-corecrypto-14.py'], 'corecrypto-2023/libcorecrypto_kernel_noasm.a'),
            ('namespace', [scripts / 'build-corecrypto-14.py', '--namespace'],
             'corecrypto-2023/libcorecrypto_kernel_noasm-namespaced.a')]:
        if name == 'namespace' and status['crypto']['exit']:
            continue
        print('Building', name, flush=True)
        rc = sp.run([sys.executable, '-u', *args], cwd=TREE, env=env).returncode
        status[name] = {'exit': rc}
        if not rc:
            archive = TREE / 'build' / product
            run('xcrun', 'lipo', '-info', archive)
            status[name]['sha256'] = digest(archive)
            if name == 'namespace':
                survey = json.loads((archive.parent / 'link-survey-namespaced.json').read_text())
                if survey['missing_kernel_names'] or survey['duplicate_kernel_names']:
                    raise ValueError('Unresolved namespaced provider imports or collisions')
        save(REPORTS / 'dependencies.json', status)
    if len(status) != 3 or any(s['exit'] for s in status.values()):
        raise SystemExit('Dependency build failed')


if __name__ == '__main__':
    main()
