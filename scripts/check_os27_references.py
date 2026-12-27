#!/usr/bin/env python3
"""Pin the os27 open-source references outside the board repository."""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import re
import runpy
import subprocess as sp
import tempfile

from check_os27_ipsw import stage
from target import DEVICE, KERNEL, ROOT, SDK, WORKSPACE, digest, save

SHARED = DEVICE / 'shared/source/scripts'
CACHE = WORKSPACE / 'references'


def pins():
    records = list(KERNEL['source'])
    os = KERNEL['os']
    records.append(dict(name='xnu', ref='xnu-' + os['xnu_version'], commit=os['xnu_revision'],
                        git='https://github.com/apple-oss-distributions/xnu.git'))
    if len(records) != 7 or len({r['name'] for r in records}) != 7:
        raise ValueError('Review changed os27 reference list')
    for r in records:
        name = r['name']
        if (not re.fullmatch('[a-zA-Z0-9]+', name) or not re.fullmatch('[a-f0-9]{40}', r['commit'])
                or not re.fullmatch(re.escape(name) + r'-[0-9.]+', r['ref'])
                or r['git'] != f'https://github.com/apple-oss-distributions/{name}.git'):
            raise ValueError('Unknown reference: ' + name)
    return records


def reference(row, fetch):
    path = CACHE / row['name']
    tag = 'refs/tags/' + row['ref']
    if path.is_symlink():
        raise ValueError('Reference path must not be a symlink')
    git = ['git', '--git-dir', str(path)]
    if not path.exists() and fetch:
        sp.run(['git', 'init', '--bare', '-q', path], check=True)
        sp.run([*git, 'remote', 'add', 'origin', row['git']], check=True)
    if not path.is_dir() or sp.check_output([*git, 'rev-parse', '--is-bare-repository']).strip() != b'true':
        raise ValueError('Expected a bare Git repository: ' + str(path))
    if sp.check_output([*git, 'remote', 'get-url', 'origin'], text=True).strip() != row['git']:
        raise ValueError('Unexpected remote: ' + row['name'])
    if fetch and sp.run([*git, 'show-ref', '--verify', '--quiet', tag]).returncode:
        sp.run([*git, 'fetch', '--depth=1', '--no-tags', 'origin', tag + ':' + tag], check=True)
    commit = sp.check_output([*git, 'rev-parse', '--verify', tag + '^{commit}'], text=True).strip()
    if commit != row['commit']:
        raise ValueError(f'Unexpected tag target for {tag}')
    print(row['name'], row['ref'], commit)
    return git


def registration():
    # Read only the two literal strings used in the shared builder. Never execute its
    # storage preparation or substitute a sample compilation command for a board recipe.
    tree = ast.parse((SHARED / 'build-sheng-source-storage.py').read_bytes())
    macro, = [node.value.value for node in ast.walk(tree) if isinstance(node, ast.Assign)
              and any(isinstance(x, ast.Name) and x.id == 'macro' for x in node.targets)
              and isinstance(node.value, ast.Constant)]
    code, = [node.args[1].value for node in ast.walk(tree) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Attribute) and node.func.attr == 'replace'
             and isinstance(node.func.value, ast.Name) and node.func.value.id == 'original'
             and len(node.args) == 2 and isinstance(node.args[0], ast.Name)
             and node.args[0].id == 'macro' and isinstance(node.args[1], ast.Constant)]
    if ('native_source_storage_parent()' not in code or
            'native_source_storage_parent(void)' not in (DEVICE / 'package/MarbleRootDisk.cpp').read_text()):
        raise ValueError('Storage parent contract changed')
    return macro, code


def generate(git, commit, apply):
    source = sp.check_output([*git, 'show', commit + ':IOBlockStorageDevice.cpp'])
    macro, code = registration()
    if source.count(macro.encode()) != 1:
        raise ValueError('IOBlockStorageDevice registration point has changed')
    generated = source.decode().replace(macro, code).encode()
    report = {'storage_source_sha256': hashlib.sha256(source).hexdigest(),
              'storage_generator': digest(SHARED / 'build-sheng-source-storage.py'),
              'compiled_with_sdk': False, 'staged': apply, 'files': {}}
    with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as tmp:
        files = Path(tmp)
        (files / 'IOBlockStorageDevice.cpp').write_bytes(generated)
        sources = {'marble-storage/generated/IOBlockStorageDevice.cpp': files / 'IOBlockStorageDevice.cpp'}
        for name in ['build-boot-runtime.py', 'mesa_patch_identity.py']:
            src = SHARED / name
            compile(src.read_bytes(), name, 'exec')
            sources['tree/scripts/' + name] = src
        # Exercise imports only. Signing runs later on the macOS builder.
        module = runpy.run_path(str(SHARED / 'build-boot-runtime.py'))
        if not callable(module.get('sign_launchd_cache')):
            raise ValueError('Missing runtime entry point')
        for rel, src in sources.items():
            sha = digest(src)
            report['files'][rel] = sha
            dest = SDK / rel
            if apply and (dest.is_symlink() or (dest.exists() and digest(dest) != sha)):
                raise ValueError('Refusing to change an existing SDK input: ' + rel)
        if apply:
            for rel, src in sources.items():
                stage(src, SDK / rel, report['files'][rel])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fetch', action='store_true', help='Fetch only missing pinned tags')
    parser.add_argument('--stage', action='store_true', help='Place three source files in the local SDK')
    args = parser.parse_args()
    legacy = json.loads((DEVICE / 'profiles/references.json').read_bytes())
    checked = {}
    for row in pins():
        git = reference(row, args.fetch)
        checked[row['name']] = {**row, 'legacy_pin': legacy.get(row['name'], [None, None])[1]}
        if row['name'] == 'IOStorageFamily':
            storage = git, row['commit']
    report = generate(*storage, args.stage)
    save(ROOT / 'reports/references.json', dict(revisions=checked, **report))
    print(len(checked), 'tags verified and', len(report['files']), 'SDK source files checked')


if __name__ == '__main__':
    main()
