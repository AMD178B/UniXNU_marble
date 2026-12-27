#!/usr/bin/env python3
"""Compile the board's C, C++ and Objective-C++ sources against the imported Mesa set."""
from pathlib import Path
import subprocess as sp

from build_marble_mesa import REV, PATCH, verify_mesa_source
from check_os27 import MESA_PATCH, NATIVE_METAL, revision
from marble_native_metal import (NM_REPO, AIR_SOURCES, PM4_SOURCES, MESA_INCLUDE_SRC,
                                 compile_cpp_objects)
from target import BUILD, DEPLOYMENT_TARGET, IOS_TARGET, ROOT, digest, save
from verify_os27_mesa import MESA_BLD, ios_object, verify


def main():
    if (revision(NM_REPO) != NATIVE_METAL or
            sp.check_output(['git', '-C', NM_REPO, 'status', '--porcelain']) or
            digest(PATCH) != MESA_PATCH):
        raise ValueError('Modified or unpinned compiler sources')
    sdk = ['xcrun', '--sdk', 'iphoneos']
    if sp.check_output([*sdk, '--show-sdk-version'], text=True).strip() != DEPLOYMENT_TARGET:
        raise ValueError('Wrong iPhoneOS SDK')
    sdk_dir = sp.check_output([*sdk, '--show-sdk-path'], text=True).strip()
    verify_mesa_source(MESA_INCLUDE_SRC)
    verify('ios', MESA_BLD)
    folder = BUILD / 'metal-objects'
    folder.mkdir(parents=True, exist_ok=False)
    paths = compile_cpp_objects(folder, sdk_dir)
    expected = {'RustPacBoundary.o', 'NativeAdrenoMetalV2.o'}
    expected.update('air_' + Path(s).stem + '.o' for s in AIR_SOURCES)
    expected.update('pm4_' + Path(s).stem + '.o' for s in PM4_SOURCES)
    if len(paths) != len(expected) or {p.name for p in paths} != expected:
        raise ValueError('Unexpected NativeMetal object set')
    hashes = {}
    for p in sorted(paths):
        ios_object(p.read_bytes())
        hashes[p.name] = digest(p)
    save(ROOT / 'reports/metal-objects.json',
         dict(target=IOS_TARGET, driver=NATIVE_METAL, mesa=REV, patch=MESA_PATCH,
              objects=len(paths), linked=False, sha256=hashes))
    print('Verified', len(paths), IOS_TARGET, 'NativeMetal objects using only exported generated headers')


if __name__ == '__main__':
    main()
