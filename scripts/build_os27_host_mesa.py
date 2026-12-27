#!/usr/bin/env python3
"""Create a separate Linux x86_64 Mesa tree. Use a local Git mirror when possible."""
import argparse
import os
from pathlib import Path
import subprocess as sp
import sys

from build_marble_mesa import OPTIONS, PATCH, REV, URL, MESA_LIBS
from check_os27 import MESA_PATCH
from target import digest
from verify_os27_mesa import HOST_BUILD, verify


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mirror', default=os.getenv('MARBLE_MESA_MIRROR', URL))
    parser.add_argument('-j', type=int, default=4)
    args = parser.parse_args()
    if args.j < 1:
        parser.error('Use a positive job count')
    if digest(PATCH) != MESA_PATCH or len(MESA_LIBS) != 11:
        raise ValueError('Review new Mesa patch set')
    src, obj = HOST_BUILD / 'host-mesa-src', HOST_BUILD / 'host-mesa'
    if not src.exists():
        src.mkdir(parents=True)
        sp.run(['git', 'init', '-q', src], check=True)
    if not (src / '.git').is_dir():
        raise ValueError(f'Use a fresh MARBLE_HOST_BUILD for a new source checkout: {src}')
    git = ['git', '-C', src, '-c', 'core.filemode=false', '-c', 'core.autocrlf=false']
    if sp.run([*git, 'rev-parse', '--verify', '-q', 'HEAD'], stdout=sp.DEVNULL).returncode:
        sp.run([*git, 'fetch', '--depth=1', '--no-tags', args.mirror, REV], check=True)
        sp.run([*git, 'checkout', '--detach', REV], check=True)
    if sp.check_output([*git, 'rev-parse', 'HEAD'], text=True).strip() != REV:
        raise ValueError('Wrong Mesa checkout')
    diff = [*git, 'diff', '--no-ext-diff', '--full-index', 'HEAD']
    if not sp.check_output(diff):
        sp.run([*git, 'apply', PATCH], check=True)
    if sp.check_output(diff) != PATCH.read_bytes():
        raise ValueError('Patched source differs from board patch')
    options = ['-Dplatforms=' if v.startswith('platforms=') else '-D' + v for v in OPTIONS]
    os.environ['PYTHONHASHSEED'] = '0'
    sp.run([sys.executable, '-m', 'mesonbuild.mesonmain', 'setup', obj, src,
            '--wrap-mode=nofallback', *options, *(['--reconfigure'] if (obj / 'build.ninja').exists() else [])],
           check=True)
    sp.run(['ninja', '-C', obj, '-j', str(args.j), *MESA_LIBS], check=True)
    verify('host', obj)


if __name__ == '__main__':
    main()
