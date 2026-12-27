#!/usr/bin/env python3
"""Check the earlier marble GPU firmware against os27 driver layouts, without staging it."""
import hashlib
import os
from pathlib import Path
import re
import struct
import subprocess as sp
import tempfile
import zipfile

from target import DEVICE, IOS_TARGET, ROOT, digest, save
from verify_os27_mesa import ios_object

# FoXLinne/UniXNU_marble 609784c, scripts/build_ios18_gpu.py.
PINS = {
    'gmu': ('gmu_gen70000.bin', 57272, 'b2d3f0e2a98fd6259ab9ffef16df63265542e6cc9a970d53d476e823d432042a'),
    'sqe': ('a730_sqe.fw', 74676, 'e67d1829f57fc8326d806234b932dc3b78e28a9940df34c70752f17d5f38b7aa'),
    'zap': ('a730_zap.mbn', 12088, 'f03e732d07046c01250998d7f1ee2a2fae3e3ae28872320cdd38334e60e9a10e'),
}
ADRENO = DEVICE / 'shared/sources/Adreno740'


def sqe(data):
    header = (ADRENO / 'NativeAdrenoGpuContext.h').read_text()
    limit = int(re.search(r'GpuSqeBytes\s*=\s*(0x[0-9a-f]+)', header)[1], 16)
    context = (ADRENO / 'NativeAdrenoGpuContext.cpp').read_text().replace(' ', '')
    if ('kBytes[GpuBufferCount]={GpuSqeBytes,' not in context or len(data) < 8 or
            len(data) % 4 or len(data) - 4 > limit):
        raise ValueError('Unexpected SQE length or buffer')
    return dict(bytes_after_header=len(data)-4, buffer=limit)


def zap(data):
    # Match the image size, segment and relocation checks in MarbleZap.cpp. No I/O or SCM.
    source = (DEVICE / 'package/MarbleZap.cpp').read_text()
    region, capacity = (int(x, 16) for x in re.search(
        r'zapPhysical = (0x[0-9a-f]+), zapBytes = (0x[0-9a-f]+)', source).groups())
    off, = struct.unpack_from('<I', data, 28)
    size, count = struct.unpack_from('<HH', data, 42)
    if data[:6] != b'\x7fELF\x01\x01' or size != 32 or count < 2 or off + count * size > len(data):
        raise ValueError('Invalid ZAP ELF')
    rows = [struct.unpack_from('<8I', data, off+i*size) for i in range(count)]
    hashes = [r for r in rows[1:] if r[6] & 0x7000000 == 0x2000000]
    loads = [r for r in rows[1:] if r[0] == 1 and r[5] and r not in hashes]
    if (rows[0][0] == 1 or rows[0][4] > len(data) or len(hashes) != 1 or not loads or
            hashes[0][1] + hashes[0][4] > len(data)):
        raise ValueError('Invalid ZAP metadata')
    low = min(r[3] for r in loads)
    high = (max(r[3]+r[5] for r in loads) + 4095) & ~4095
    relocatable = any(r[6] & 0x08000000 for r in loads)
    base = low if relocatable else region
    if high - low > capacity or any(r[3] < base or r[3]-base+r[5] > capacity or r[4] > r[5]
                                     or r[1]+r[4] > len(data) for r in loads):
        raise ValueError('ZAP image does not fit')
    return dict(segments=len(loads), span=high-low, buffer=capacity, relocatable=relocatable)


def gmu(folder):
    src = DEVICE / 'shared/sources/AdrenoFirmware'
    pattern = r'const AdrenoFirmwareRegion regions\[\] = (\{\{[0-9a-fx, {}]+\}\});'
    regions = re.search(pattern, (DEVICE / 'package/MarbleGmu.cpp').read_text())[1]
    test = '''#include "AdrenoFirmware.h"
#include <stdio.h>
int main(void) {
    const AdrenoFirmwareRegion regions[] = REGIONS;
    AdrenoFirmwareBlock blocks[32];
    size_t count = 0, bytes = 0, payloads = 0;
    uint8_t data[65536];
    size_t n = fread(data, 1, sizeof data, stdin);
    if (n == sizeof data || ferror(stdin) || AdrenoFirmwarePlanGmu(data, n, regions,
        sizeof regions / sizeof regions[0], blocks, 32, &count)) return 1;
    for (size_t i = 0; i < count; ++i) {
        bytes += blocks[i].bytes;
        payloads += blocks[i].bytes != 0;
    }
    printf("%zu %zu %zu", count, payloads, bytes);
    return !bytes;
}
'''.replace('REGIONS', regions)
    sp.run(['clang', '-std=c11', '-Wall', '-Wextra', '-Werror', '-fsanitize=address,undefined',
            '-fno-sanitize-recover=all', '-I', src, src/'AdrenoFirmware.c', '-x', 'c', '-',
            '-o', folder/'check'], input=test.encode(), check=True)
    result = sp.check_output([folder/'check'], input=(folder/PINS['gmu'][0]).read_bytes())
    return dict(zip(('blocks', 'payloads', 'bytes'), map(int, result.split()), strict=True))


def main():
    archive = Path(os.environ['MARBLE_GPU_ZIP'])
    report = dict(archive=digest(archive), staged=False, hardware_tested=False, linked=False)
    with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp, zipfile.ZipFile(archive) as z:
        folder = Path(tmp)
        assembly = ['.section __DATA_CONST,__const']
        expected = set()
        for kind, (name, length, pin) in PINS.items():
            if z.namelist().count(name) != 1 or z.getinfo(name).file_size != length:
                raise ValueError('Unexpected archive member: ' + name)
            data = z.read(name)
            if hashlib.sha256(data).hexdigest() != pin:
                raise ValueError('Unexpected firmware: ' + name)
            (folder/name).write_bytes(data)
            label = f'_marble_{kind}_firmware'
            end = f'L{kind}_end'
            expected.update([label, label + '_size'])
            assembly.extend(['.p2align 12', '.globl ' + label, label + ':', f'.incbin "{name}"',
                             end + ':', '.p2align 3', '.globl ' + label + '_size', label + '_size:',
                             f'.quad {end}-{label}'])
            report[kind] = dict(sha256=pin, **(gmu(folder) if kind == 'gmu' else
                                              sqe(data) if kind == 'sqe' else zap(data)))
        sp.run(['clang', '-target', IOS_TARGET, '-c', '-x', 'assembler', '-', '-o', 'check.o'],
               cwd=folder, check=True, input=('\n'.join(assembly)+'\n').encode())
        obj = folder / 'check.o'
        ios_object(obj.read_bytes())
        found = set(sp.check_output(['llvm-nm', '-j', '-g', '--defined-only', obj], text=True).split())
        if expected != found:
            raise ValueError('Unexpected external symbols')
        report.update(target=IOS_TARGET, object_sha256=digest(obj), symbols=sorted(found))
        print('Verified GMU, SQE, ZAP layouts and', len(found), IOS_TARGET, 'symbols in temporary object')
    save(ROOT/'reports/gpu-reuse.json', report)


if __name__ == '__main__':
    main()
