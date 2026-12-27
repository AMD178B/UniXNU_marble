#!/usr/bin/env python3
"""Use offline vendor inputs for local board services. No device or network operations."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess as sp
import tempfile

from prepare_marble_sensor_registry import pack
from prepare_marble_voice import build, ROUTES, REVISION
from target import DEVICE, WORKSPACE, ROOT, SDK, save, digest


def voice():
    vendor = Path(os.environ['MARBLE_VENDOR']).resolve(strict=True)
    repo = Path(os.environ['MARBLE_AUDIOREACH']).resolve(strict=True)
    if (sp.check_output(['git', '-C', repo, 'rev-parse', 'HEAD'], text=True).strip() != REVISION
            or sp.check_output(['git', '-C', repo, 'status', '--porcelain', '--untracked-files=normal'])):
        raise ValueError('Use the pinned unmodified AudioReach source')
    dest = Path(os.getenv('MARBLE_VOICE_DIR', WORKSPACE / 'cache/marble-voice-local/packs')).resolve()
    if not dest.is_relative_to(WORKSPACE):
        raise ValueError('Voice output must stay under MARBLE_WORKSPACE')
    dest.mkdir(parents=True, exist_ok=True)
    info = {}
    with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as tmp:
        for key, (_, size, sha) in ROUTES.items():
            name = key + '.pack'
            path = dest / name
            if path.is_symlink():
                raise ValueError('Unexpected symbolic link')
            if not path.exists():
                candidate = Path(tmp) / name
                build(vendor, repo, candidate, key)
                if digest(candidate) != sha or candidate.stat().st_size != size:
                    raise ValueError('Voice calibration mismatch: ' + key)
                with path.open('xb') as f:
                    f.write(candidate.read_bytes())
            if digest(path) != sha or path.stat().st_size != size:
                raise ValueError('Conflicting voice pack preserved: ' + key)
            info[key] = dict(bytes=size, sha256=sha)
            print('Verified', name, size, sha, flush=True)
    save(ROOT / 'reports/voice.json', dict(graphservices=REVISION, packs=info))


def sensors():
    source = Path(os.environ['MARBLE_SENSORS']).resolve(strict=True)
    data, files = pack(source)
    sha = hashlib.sha256(data).hexdigest()
    dst = SDK / 'sensor-work/registry/vendor.bin'
    if dst.is_symlink() or not dst.resolve().is_relative_to(ROOT.resolve()) or (dst.exists() and digest(dst) != sha):
        raise ValueError('Refusing to replace the existing registry or write outside MARBLE_OUTPUT')
    checks = ROOT / 'build/checks'
    if not (checks / 'xigua/XiguaFastrpcWire.h').is_file():
        raise FileNotFoundError('Run sources before testing the registry')
    tests = ['marble_sensor_registry', 'marble_sensor_files', 'marble_sensor_service']
    with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as tmp:
        folder = Path(tmp)
        flat = folder / 'reference'
        flat.mkdir()
        candidate = folder / 'vendor.bin'
        candidate.write_bytes(data)
        for entry in files:
            rel = Path(entry['name'])
            src = source / (rel.name if (source / '_etc_sensors_config.lst').is_file() else rel)
            shutil.copyfile(src, flat / rel.name)
            if digest(flat / rel.name) != entry['sha256']:
                raise ValueError('Source changed during registry build')
        for name in tests:
            binary = folder / name
            sp.run(['clang++', '-std=c++20', '-O1', '-Wall', '-Wextra', '-Werror',
                    '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
                    '-I', checks, '-I', DEVICE / 'package',
                    DEVICE / 'package/tests' / (name + '.cpp'), '-o', binary], check=True)
            sp.run([binary, candidate, *([flat] if name == tests[0] else [])], cwd=folder, check=True)
        if digest(candidate) != sha:
            raise ValueError('Registry changed during tests')
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        with dst.open('xb') as stream:
            stream.write(data)
    if digest(dst) != sha:
        raise ValueError('Registry verification failed')
    save(ROOT / 'reports/sensors.json', dict(files=files, sha256=sha, bytes=len(data), tests=tests))
    print('Verified stock sensor registry', len(files), len(data), sha)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('voice', 'sensors'))
    args = parser.parse_args()
    if not ROOT.is_absolute() or 'MARBLE_OUTPUT' not in os.environ or ROOT.resolve().is_relative_to(DEVICE):
        parser.error('Set an absolute MARBLE_OUTPUT outside the checkout')
    (ROOT / 'tmp').mkdir(parents=True, exist_ok=True)
    (voice if args.mode == 'voice' else sensors)()
