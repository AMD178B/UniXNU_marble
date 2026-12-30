"""Persist an offline APFS candidate without adopting any installed device profile."""
import hashlib
import hmac
import json
import os
import struct
import subprocess as sp
import tarfile
import uuid

from check_marble_seed import ROOT, SYSTEM, digest, packed_ramdisk, save


def inspect(seed):
    size, extents = packed_ramdisk.regions(seed.read_bytes())
    if not extents or extents[0][0] or size != 3 * 1024**3:
        raise ValueError('Unexpected candidate size')
    if struct.unpack_from('<4sIQ', extents[0][1], 32) != (b'NXSB', 4096, size // 4096):
        raise ValueError('Invalid APFS geometry')
    ids = {uuid.UUID(bytes=bytes(buf[i + 240:i + 256])) for _, buf in extents
           for i in range(0, len(buf), 4096) if bytes(buf[i + 32:i + 36]) == b'APSB'}
    if len(ids) != 1 or not next(iter(ids)).int:
        raise ValueError('Expected one APFS volume')
    return size, str(ids.pop()).upper(), packed_ramdisk.seed_identity(size, extents)


def main():
    report = ROOT / 'reports/first-install.json'
    result = json.loads(report.read_bytes())
    seed = ROOT / 'seed-test/test.dbr'
    if (result['build'] != SYSTEM['build'] or result['images'] !=
            {k: SYSTEM['images'][k]['sha256'] for k in ('OS', 'Cryptex1,SystemOS')}
            or result['test_seed']['sha256'] != digest(seed)):
        raise ValueError('Stale seed or images')
    size, volume, identity = inspect(seed)
    spec = seed.with_name('storage.candidate.json')
    record = seed.with_name('board.candidate.json')
    save(spec, dict(build=SYSTEM['build'], data_volume_uuid=volume, data_logical_bytes=size,
                    installed=False, userdata_tail_reserve_bytes=None))
    save(record, dict(data_uuid=volume, data_logical_bytes=size, storage_profile_sha256=digest(spec),
                      seed_sha256=digest(seed), seed_identity=identity, installed=False))
    out = ROOT / 'sealed'
    out.mkdir()
    path = out / 'first-install.tar.enc'
    key = os.environ['ARTIFACT_PASSPHRASE'].encode()
    if not key:
        raise ValueError('Missing secret')
    args = ['openssl', 'enc', '-aes-256-cbc', '-salt', '-pbkdf2', '-iter', '200000',
            '-md', 'sha256', '-pass', 'env:ARTIFACT_PASSPHRASE']
    files = {p.name: digest(p) for p in (seed, spec, record)}
    with sp.Popen(args + ['-out', path], stdin=sp.PIPE) as proc:
        with proc.stdin as stream, tarfile.open(fileobj=stream, mode='w|') as tar:
            for name in files:
                tar.add(seed.parent / name, arcname=name)
        if proc.wait():
            raise ValueError('Encryption failed')
    with sp.Popen(args + ['-d', '-in', path], stdout=sp.PIPE) as proc:
        with tarfile.open(fileobj=proc.stdout, mode='r|') as tar:
            for entry in tar:
                if not entry.isfile() or hashlib.sha256(tar.extractfile(entry).read()).hexdigest() != files.pop(entry.name):
                    raise ValueError('Readback mismatch')
        proc.stdout.read()
        if proc.wait() or files:
            raise ValueError('Incomplete readback')
    with path.open('rb') as f:
        mac = hashlib.file_digest(f, lambda: hmac.new(key, digestmod='sha256')).hexdigest()
    (out / 'HMAC-SHA256').write_text(mac + '  ' + path.name + '\n')
    result['sealed'] = dict(sha256=digest(path), verified=3, installed=False)
    save(report, result)
    print('APFS UUID and geometry checked, three encrypted entries verified')


if __name__ == '__main__':
    main()
