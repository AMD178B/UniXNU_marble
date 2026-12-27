#!/usr/bin/env python3
"""Reassemble a known marble factory image on the host. Never access a device."""
import json
import os
from pathlib import Path
import struct
import subprocess as sp
import sys
import tempfile

from check_os27_ipsw import stage
from prepare_slpi_firmware import join
from target import DEVICE, INPUTS, ROOT, digest, save

ROM = 'OS3.0.5.0.VMRCNXM'
MODEM = '784ce043e8e1f8153af468878ce0fde1f5fd4655e170b9ca9832925426c5e9ec'
OUTPUTS = {
    'adsp2': 'ab04630abcbca6cc4759b078c13193e9c5d64278cf4384515ce451201cc42afc',
    'slpi2': '62fd982015bee29d4914c183bb6aa1bcb03a174192513e057497792fc4554ef0',
}


def check_pieces(folder, name, image):
    mdt = (folder / f'{name}.mdt').read_bytes()
    data = image.read_bytes()
    off, = struct.unpack_from('<I', mdt, 28)
    stride, count = struct.unpack_from('<HH', mdt, 42)
    if stride != 32 or count not in (24, 27) or off + stride * count > len(mdt):
        raise ValueError('Bad MDT geometry')
    hashes, pieces = [], {}
    for i in range(count):
        _, start, _, _, n, _, flags, _ = struct.unpack_from('<8I', mdt, off + i * stride)
        if not n:
            continue
        piece = folder / f'{name}.b{i:02d}'
        blob = piece.read_bytes()
        if len(blob) != n or data[start:start+n] != blob:
            raise ValueError(f'Bad placement: {piece.name}')
        pieces[piece.name] = digest(piece)
        if flags & 0x07000000 == 0x02000000:
            hashes.append(blob)
    if len(hashes) != 1 or (folder / f'{name}.b00').read_bytes() + hashes[0] != mdt:
        raise ValueError(f'{name}: metadata mismatch')
    return dict(sha256=digest(image), size=len(data), headers=count, pieces=pieces,
                metadata=digest(folder / f'{name}.mdt'))


def main():
    modem = Path(os.environ['MARBLE_MODEM'])
    if not modem.is_file() or modem.stat().st_size != 275271680 or digest(modem) != MODEM:
        raise ValueError(f'Expected the unmodified {ROM} NON-HLOS.bin')
    manifest = os.environ.get('MARBLE_STOCK_MANIFEST')
    if manifest:
        rows = json.loads(Path(manifest).read_bytes())['partitions']
        matches = [(r['size'], r['sha256']) for r in rows if r['name'] == 'modem']
        if matches != [(modem.stat().st_size, MODEM)]:
            raise ValueError('Modem image does not match the stock manifest')
    report = dict(rom=ROM, modem=MODEM, checked_manifest=bool(manifest), firmware={})
    scripts = DEVICE / 'scripts'
    pkg = DEVICE / 'package'
    with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as temp:
        folder = Path(temp)
        for name in OUTPUTS:
            sp.run(['mcopy', '-i', modem, f'::/image/{name}.*', folder], check=True)
        sp.run([sys.executable, scripts / 'prepare_adsp_firmware.py', '--directory', folder,
                '--output', folder / 'adsp2.mbn'], check=True)
        (folder / 'slpi2.mbn').write_bytes(join(folder)[0])
        for name, expected in OUTPUTS.items():
            image = folder / f'{name}.mbn'
            if digest(image) != expected:
                raise ValueError(f'{name} does not match the recorded stock image')
            report['firmware'][name] = check_pieces(folder, name, image)
        sp.run([sys.executable, scripts / 'tests/check_marble_slpi_firmware.py', folder],
               check=True)
        sp.run(['clang', '-std=c11', '-Wall', '-Wextra', '-Werror', '-fsanitize=address,undefined',
                '-fno-sanitize-recover=all', '-I', pkg, pkg / 'tests/slpi_firmware.c',
                pkg / 'QcomMdt.c', '-o', folder / 'mdt-test'], check=True)
        sp.run([folder / 'mdt-test', folder / 'adsp2.mbn', folder / 'adsp2.mdt', 'adsp'],
               check=True)
        for name, expected in OUTPUTS.items():
            dest = INPUTS / 'firmware' / f'{name}.mbn'
            if dest.is_symlink() or (dest.exists() and digest(dest) != expected):
                raise ValueError(f'Refusing to replace {dest.name}')
        for name, expected in OUTPUTS.items():
            stage(folder / f'{name}.mbn', INPUTS / 'firmware' / f'{name}.mbn', expected)
            print(name, expected)
    save(ROOT / 'reports/dsp.json', report)


if __name__ == '__main__':
    main()
