"""Build the two additional source archives needed for the fileset reference."""
import json
import os
import shutil
import sys
import subprocess as sp
from target import DEVICE, INPUTS, digest, save
from xnu27_sdk import TREE, SHARED, REPORTS, checked, environment, pins, run

CORE = INPUTS / 'kernel/core.a'
CRYPT = '11fba65b12d8830630e248dfa8344caf8b065f26'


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
        save(REPORTS / 'dependencies.json', status)
    if len(status) != 3 or any(s['exit'] for s in status.values()):
        raise SystemExit('Dependency build failed')


if __name__ == '__main__':
    main()
