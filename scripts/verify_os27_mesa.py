#!/usr/bin/env python3
"""Verify host thin archives or iOS static libraries. Never export host archives as device inputs."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess as sp

from build_marble_mesa import MESA_BLD, MESA_LIBS, PATCH, REV
from target import BUILD, DEPLOYMENT_TARGET, IOS_TARGET, ROOT, digest, save

HOST_BUILD = Path(os.getenv('MARBLE_HOST_BUILD', BUILD)).resolve()
if not HOST_BUILD.is_relative_to(ROOT.resolve()):
    raise ValueError('MARBLE_HOST_BUILD must stay in the output tree')

HEADERS = (
    'src/compiler/builtin_types.h', 'src/compiler/ir_expression_operation.h',
    'src/compiler/nir/nir_builder_opcodes.h', 'src/compiler/nir/nir_intrinsics.h',
    'src/compiler/nir/nir_intrinsics_indices.h', 'src/compiler/nir/nir_opcodes.h',
    'src/freedreno/common/freedreno_devices.h', 'src/freedreno/ir3/ir3_parser.h',
    'src/freedreno/isa/encode.h', 'src/freedreno/isa/ir3-isa.h',
    'src/freedreno/registers/adreno/adreno-pm4-pack.xml.h',
    'src/freedreno/registers/adreno/adreno_pm4.xml.h', 'src/git_sha1.h',
    'src/util/format/u_format_gen.h', 'src/util/format/u_format_pack.h', 'src/util/shader_stats.h',
)


def ios_object(data):
    check_macho(data, 1, 'MH_OBJECT')


def ios_bundle(data):
    check_macho(data, 8, 'MH_BUNDLE')


def check_macho(data, expected, description):
    if len(data) < 32:
        raise ValueError('Truncated object')
    magic, cpu, sub, kind, commands, size = struct.unpack_from('<6I', data)
    if (magic, cpu, sub & 0xffffff, kind) != (0xfeedfacf, 0x100000c, 2, expected):
        raise ValueError('Expected arm64e Mach-O ' + description)
    major, minor = map(int, DEPLOYMENT_TARGET.split('.'))
    pos, end = 32, 32 + size
    if end > len(data):
        raise ValueError('Truncated load commands')
    versions = []
    for _ in range(commands):
        if pos + 8 > end:
            raise ValueError('Missing load command')
        cmd, length = struct.unpack_from('<II', data, pos)
        if length < 8 or length % 8 or pos + length > end:
            raise ValueError('Invalid load command')
        if cmd == 0x32:
            if length < 24:
                raise ValueError('Truncated LC_BUILD_VERSION')
            versions.append(struct.unpack_from('<II', data, pos + 8))
        pos += length
    if pos != end or versions != [(2, major << 16 | minor << 8)]:
        raise ValueError(f'Expected LC_BUILD_VERSION for {IOS_TARGET}, got {versions}')


def ios_archive(archive):
    if not archive.startswith(b'!<arch>\n'):
        raise ValueError('Expected a regular archive')
    pos, count = 8, 0
    while pos < len(archive):
        hdr = archive[pos:pos+60]
        if hdr[58:] != b'\x60\n' or not hdr[48:58].strip().isdigit():
            raise ValueError('Invalid archive header')
        length = int(hdr[48:58])
        body = archive[pos+60:pos+60+length]
        pos += 60 + length + length % 2
        if len(body) != length or pos > len(archive):
            raise ValueError('Truncated archive member')
        name = hdr[:16].rstrip()
        if name.startswith(b'#1/'):
            size = int(name[3:])
            if not 0 < size < length:
                raise ValueError('Invalid extended member name')
            name, body = body[:size].rstrip(b'\0'), body[size:]
        if name.startswith(b'__.SYMDEF') or name in (b'/', b'//', b'/SYM64/'):
            continue
        ios_object(body)
        count += 1
    if count == 0:
        raise ValueError('No Mach-O objects in archive')
    return count


def host_archive(path, root, hashes):
    if not path.read_bytes().startswith(b'!<thin>\n'):
        raise ValueError(f'Expected a thin Linux archive: {path}')
    members = sp.check_output(['ar', 't', path], text=True).splitlines()
    if not members:
        raise ValueError(f'Empty archive: {path}')
    for member in members:
        obj = (path.parent / member).resolve(strict=True)
        rel = obj.relative_to(root).as_posix()
        data = obj.read_bytes()
        if (data[:6] != b'\x7fELF\x02\x01' or struct.unpack_from('<HH', data, 16) != (1, 62)):
            raise ValueError(f'Expected x86_64 ELF relocatable object: {rel}')
        hashes[rel] = hashlib.sha256(data).hexdigest()
    return len(members)


def verify(mode, root, dest=None):
    if len(set(MESA_LIBS)) != 11:
        raise ValueError('Recheck archive list')
    hashes, counts = {}, {}
    root = root.resolve()
    for rel in (*MESA_LIBS, *HEADERS):
        path = root / rel
        if path.is_symlink() or path.resolve() != path or not path.is_file() or not path.stat().st_size:
            raise ValueError(f'Invalid input: {rel}')
        hashes[rel] = digest(path)
        if rel in MESA_LIBS:
            counts[rel] = (ios_archive(path.read_bytes()) if mode == 'ios'
                           else host_archive(path, root, hashes))
    info = dict(target=IOS_TARGET if mode == 'ios' else 'x86_64-linux-gnu', mesa=REV,
                patch=digest(PATCH), headers=len(HEADERS), members=counts, objects=sum(counts.values()))
    save(ROOT / 'reports' / f'mesa-{mode}.json', dict(info, sha256=hashes))
    if dest:
        if mode != 'ios':
            raise ValueError('Refusing to publish host files')
        dest.mkdir(parents=True, exist_ok=False)
        for rel, sha in hashes.items():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / rel, dest / rel)
            if digest(dest / rel) != sha:
                raise ValueError(f'Copy mismatch for {rel}')
        save(dest / 'manifest.json', info)
        hashes['manifest.json'] = digest(dest / 'manifest.json')
        (dest / 'SHA256SUMS').write_text(''.join(f'{sha}  {name}\n' for name, sha in sorted(hashes.items())))
    print(info['target'], len(counts), 'libraries,', info['objects'], 'objects,', len(HEADERS), 'headers')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('host', 'ios'))
    parser.add_argument('--export', type=Path)
    args = parser.parse_args()
    verify(args.mode, MESA_BLD if args.mode == 'ios' else HOST_BUILD / 'host-mesa', args.export)
