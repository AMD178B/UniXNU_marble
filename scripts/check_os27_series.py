"""Check the board and shared patch series against the pinned Apple sources in private indexes."""
from pathlib import Path
import os
import subprocess as sp
import sys
import tempfile
import tomllib
from types import SimpleNamespace

from target import DEVICE, KERNEL, PROFILE, ROOT, save, digest

sys.path.insert(0, str(DEVICE / 'shared/source/scripts'))
from unixnu import patches, profiles


def inventory():
    device = tomllib.loads((DEVICE / 'board.toml').read_text())
    roots = dict(arch=DEVICE / 'shared/source/profiles/arch' / KERNEL['os']['arch'],
                 soc=DEVICE / 'socs' / device['board']['soc_source'], os=PROFILE, device=DEVICE)
    inherited = tomllib.loads((roots['arch'] / 'profile.toml').read_text())
    soc = tomllib.loads((roots['soc'] / 'soc.toml').read_text())
    full = profiles.merge(profiles.merge(profiles.merge(inherited, soc), KERNEL), device)
    def plan(settings):
        context = SimpleNamespace(board=settings, profile_roots=roots, device=DEVICE)
        return patches.plan(context, {})
    # The SoC template also includes the device series, which repeats one arch patch.
    # Check the common series in isolation, then the actual board selection.
    baseline = dict(kernel=dict(patch_series=[r for r in soc['kernel']['patch_series']
                                             if not r.startswith('device:')]))
    shared = plan(baseline)
    prior = DEVICE / 'shared/source/patches/xnu/sheng-platform-power.patch'
    offset = next(i for i, p in enumerate(shared) if p.name == 'zzz-boot-progress.patch')
    trial = shared[:offset] + [prior] + shared[offset:]
    board = plan(full)
    return dict(board=board, shared=shared, diagnostic=trial, combined=trial + [p for p in board if p not in trial])


def check(mirror):
    rev = KERNEL['os']['xnu_revision']
    group = inventory()
    output = ROOT / 'reports'
    output.mkdir(parents=True, exist_ok=True)
    git = ['git', '--git-dir', str(mirror.resolve())]
    commit = sp.check_output([*git, 'rev-parse', rev + '^{commit}'], text=True).strip()
    if commit != rev:
        raise ValueError('XNU revision mismatch')
    results = {}
    for name, files in group.items():
        result = dict(selected=len(files), applied=0, series=[
            {'path': f.relative_to(DEVICE).as_posix(), 'sha256': digest(f)} for f in files])
        results[name] = result
        with tempfile.TemporaryDirectory(dir=output) as tmp:
            temp = Path(tmp)
            objects = temp / 'objects'
            objects.mkdir()
            env = dict(os.environ, GIT_INDEX_FILE=str(temp / 'index'),
                       GIT_OBJECT_DIRECTORY=str(objects),
                       GIT_ALTERNATE_OBJECT_DIRECTORIES=str(mirror.resolve() / 'objects'))
            sp.run([*git, 'read-tree', rev], cwd=temp, env=env, check=True)
            for path in files:
                p = sp.run([*git, 'apply', '--cached', '--whitespace=nowarn', str(path)],
                           cwd=temp, env=env, capture_output=True, text=True)
                if p.returncode:
                    result['first_failure'] = path.name
                    result['diagnostics'] = p.stderr.splitlines()[:4]
                    break
                result['applied'] += 1
        print(name, result['applied'], '/', result['selected'], result.get('diagnostics', []))
    save(output / 'xnu-series.json', dict(revision=rev, tests=results))
    return int(any(x['selected'] != x['applied'] for x in results.values()))


if __name__ == '__main__':
    raise SystemExit(check(Path(sys.argv[1])))
