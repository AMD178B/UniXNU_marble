#!/usr/bin/env python3
"""Build the NativeMetal host compiler and its upstream AIR regression suite on Linux."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import struct
import sys
import tempfile
from pathlib import Path
import subprocess as sp
from marble_native_metal import AIR_SOURCES, MESA_LIBS
from target import DEVICE, ROOT, digest, save
from marble_native_metal import NM_REPO
from verify_os27_mesa import HOST_BUILD, verify


def build(nm, src, obj, out, jobs, *, worker_only=False):
    air = nm / 'cpp/air-to-nir'
    out.mkdir(parents=True, exist_ok=True)
    common = [os.environ.get('CXX', 'clang++'), '-std=c++20', '-O2', '-DNDEBUG',
              '-Wall', '-Wextra', '-Werror', '-DHAVE_FUNC_ATTRIBUTE_PACKED=1',
              '-DNM_AIR_HAS_MESA=1', '-DUTIL_ARCH_LITTLE_ENDIAN=1', '-DUTIL_ARCH_BIG_ENDIAN=0',
              '-DHAVE_PTHREAD=1', '-DHAVE_TIMESPEC_GET=1', '-DHAVE_STRUCT_TIMESPEC=1',
              '-I', air / 'include', '-I', air / 'src']
    for root, names in [(src, ['include', 'src', 'src/compiler', 'src/compiler/nir', 'src/freedreno',
                               'src/freedreno/common', 'src/freedreno/ir3']),
                        (obj, ['src', 'src/compiler', 'src/compiler/nir', 'src/freedreno/ir3', 'src/freedreno/isa'])]:
        for name in names:
            common.extend(['-isystem', root / name])
    archives = [obj / x for x in MESA_LIBS]
    if sys.platform == 'darwin':
        libraries = [*archives, '-lpthread', '-lm', '-lz']
    else:
        libraries = ['-Wl,--start-group', *archives, '-Wl,--end-group', '-lpthread', '-lm', '-ldl', '-lz']
    def compile_source(name):
        target = out / (name + '.o')
        sp.run([*common, '-c', air / 'src' / name, '-o', target], check=True)
        return target
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        objects = list(pool.map(compile_source, AIR_SOURCES))
    tools = [('tools', 'nm_air_precompile')]
    if not worker_only:
        tools.append(('tests', 'test_air_v6_unit'))
    for folder, name in tools:
        sp.run([*common, air / folder / (name + '.cpp'), *objects, *libraries, '-o', out / name], check=True)


def smoke(nm, out):
    air = nm / 'cpp/air-to-nir'
    worker = out / 'nm_air_precompile'
    usage = sp.run([worker], capture_output=True)
    if usage.returncode != 2 or b'a725' not in usage.stderr:
        raise ValueError('Unexpected AIR worker CLI')
    # This source builds a test input using the project's upstream unit-test data.
    sp.run([os.environ.get('CXX', 'clang++'), '-std=c++20', '-Wall', '-Wextra', '-Werror',
            '-I', air / 'tests', '-I', air / 'include', DEVICE / 'scripts/tests/os27_air_fixture.cpp',
            out / 'mtlb_parser.cpp.o', '-o', out / 'fixture'], check=True)
    evidence = {'target': 'a725', 'host_sha256': digest(worker), 'test_data_only': True}
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        stage = Path(tmp)
        metallib = stage / 'sample.metallib'
        sp.run([out / 'fixture', metallib], check=True)
        for phase, hits in [('cold', 0), ('warm', 1)]:
            result = sp.check_output([worker, metallib, '--cache-dir', stage, '--chip', 'a725',
                                      '--fs-desc-set-1', '--with-binning'],
                                     env=dict(os.environ, NATIVE_METAL_SINGLE_SAMPLE='1'))
            stats = json.loads(result)
            if (stats['entries'], stats['pass'], stats['fail'], stats['cache_hits'], stats['cache_stores'],
                    stats['ir3_bytes']) != (1, 1, 0, hits, 1 - hits, 128):
                raise ValueError(f'{phase} A725 smoke failed: {stats}')
            evidence[phase] = stats
        pack = stage / 'sample.nmpack'
        sp.run([sys.executable, air / 'tools/pack_air_cache.py',
                '--stage-dir', stage, '--out', pack], check=True)
        data = pack.read_bytes()
        header = struct.unpack_from('<8sII', data)
        offset, length = struct.unpack_from('<QQ', data, 48)
        if (header != (b'NMAIRPK1', 1, 0) or offset != 64 or length + offset != len(data)
                or data[16:48] != data[offset+64:offset+96]):
            raise ValueError('Bad AIR test pack')
        evidence['pack_sha256'] = digest(pack)
    save(ROOT / 'reports/air-a725.json', evidence)
    print('A725 smoke: cold compile, warm cache hit and one NMAIRPK1 entry passed')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reuse', action='store_true', help='Test the existing local Linux binaries')
    parser.add_argument('--regression', action='store_true', help='Also run the full upstream test_air_v6_unit')
    parser.add_argument('-j', type=int, default=4)
    args = parser.parse_args()
    if args.j < 1:
        parser.error('Use a positive job count')
    out, obj = HOST_BUILD / 'air', HOST_BUILD / 'host-mesa'
    verify('host', obj)
    if not args.reuse:
        build(NM_REPO, HOST_BUILD / 'host-mesa-src', obj, out, args.j)
    smoke(NM_REPO, out)
    if args.regression:
        sp.run([out / 'test_air_v6_unit'], cwd=out, check=True)


if __name__ == '__main__':
    main()
