"""Archive only the generated SDK and the platform library. No credentials or checkouts."""
import hashlib
import hmac
import os
import subprocess as sp
import tarfile

from target import INPUTS, ROOT, SDK, digest
from xnu27_sdk import BASE, LINK, MACH, REPORTS


def members():
    for directory in (SDK, INPUTS / 'kernel'):
        for p in sorted(directory.rglob('*')):
            parts = p.relative_to(INPUTS).parts
            if ('.git' in parts or 'refer' in parts or 'libdispatch-work' in parts or
                    parts[:3] == ('sdk', 'tree', 'build') and parts[3] in ('firehose', 'availability') or p.is_symlink() or not p.is_file()):
                continue
            if p.is_relative_to(SDK / 'tree/scripts') and p.name not in ('build-boot-runtime.py', 'mesa_patch_identity.py'):
                continue
            yield p


def main():
    dest = ROOT / 'deliver'
    dest.mkdir()
    files = list(members())
    if not all(p in files for p in (LINK / (MACH + '.a'), BASE / '.LDFLAGS',
                                     INPUTS / 'kernel/libArmDTPlatform.a',
                                     SDK / 'marble-boot/obj/MarbleCpu.command.json')):
        raise ValueError('Incomplete release SDK')
    sums = REPORTS / 'SDK-SHA256SUMS'
    sums.write_text(''.join(f'{digest(p)}  {p.relative_to(INPUTS)}\n' for p in files))
    path = dest / 'release-sdk.tar.gz.enc'
    key = os.environ['ARTIFACT_PASSPHRASE'].encode()
    if not key:
        raise ValueError('Missing encryption secret')
    with sp.Popen(['openssl', 'enc', '-aes-256-cbc', '-salt', '-pbkdf2', '-iter', '200000',
                   '-md', 'sha256', '-pass', 'env:ARTIFACT_PASSPHRASE', '-out', path],
                  stdin=sp.PIPE) as encrypt:
        with encrypt.stdin as stream, tarfile.open(fileobj=stream, mode='w|gz', compresslevel=3) as tar:
            tar.dereference = True
            for p in files:
                tar.add(p, arcname=str(p.relative_to(INPUTS)), recursive=False)
            tar.add(sums, arcname='SDK-SHA256SUMS')
        if encrypt.wait():
            raise RuntimeError('Encryption failed')
    with path.open('rb') as f:
        mac = hashlib.file_digest(f, lambda: hmac.new(key, digestmod='sha256')).hexdigest()
    (dest / 'HMAC-SHA256').write_text(f'{mac}  {path.name}\n')
    (dest / 'SHA256SUMS').write_text(f'{digest(path)}  {path.name}\n')
    print('SDK members:', len(files), 'encrypted bytes:', path.stat().st_size)


if __name__ == '__main__':
    main()
