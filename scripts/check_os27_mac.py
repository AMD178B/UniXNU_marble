#!/usr/bin/env python3
"""Check the Apple host shader compiler and iOS bundle link without a runtime or phone."""
import argparse
import json
import os
from pathlib import Path
import platform
import subprocess as sp
import sys

from build_marble_mesa import OPTIONS, PATCH, REV, verify_mesa_source
from build_os27_air import build, smoke
from check_os27 import MESA_PATCH, NATIVE_METAL, revision
from marble_native_metal import (AIR_SOURCES, MESA_INCLUDE_SRC, MESA_LIBS, NM_REPO, PM4_SOURCES,
                                 build_rust_ffi, link_plugin_binary)
from target import BUILD, IOS_TARGET, ROOT, digest, save
from verify_os27_mesa import MESA_BLD, ios_archive, ios_bundle, ios_object, verify


def check_link():
    # The compiler stage has already checked each target against the iPhoneOS SDK.
    # Recheck the exact set and hashes so no stale object can be silently included.
    report = json.loads((ROOT / 'reports/metal-objects.json').read_text())
    obj_dir = BUILD / 'metal-objects/obj'
    names = ['RustPacBoundary.o', *['pm4_' + Path(s).stem + '.o' for s in PM4_SOURCES],
             *['air_' + Path(s).stem + '.o' for s in AIR_SOURCES], 'NativeAdrenoMetalV2.o']
    objs = [obj_dir / n for n in names]
    if (report['driver'] != NATIVE_METAL or report['target'] != IOS_TARGET or
            report['sha256'] != {p.name: digest(p) for p in objs}):
        raise ValueError('Wrong driver or stale compile outputs')
    for p in objs:
        ios_object(p.read_bytes())
    verify('ios', MESA_BLD)
    folder = BUILD / 'metal-link'
    folder.mkdir(parents=True, exist_ok=False)
    rust = build_rust_ffi(folder)
    members = ios_archive(rust.read_bytes())
    sdk = sp.check_output(['xcrun', '--sdk', 'iphoneos', '--show-sdk-path'], text=True).strip()
    exe = folder / 'NativeAdrenoMetal'
    link_map = folder / 'NativeAdrenoMetal.map'
    link_plugin_binary(exe, link_map, sdk, objs, rust)
    ios_bundle(exe.read_bytes())
    linked = sp.check_output(['xcrun', 'otool', '-L', exe], text=True)
    deps = [row.strip().split(' (')[0] for row in linked.splitlines()[1:]]
    if not deps or any(not d.startswith(('/usr/lib/', '/System/Library/Frameworks/')) for d in deps):
        raise ValueError('Unexpected runtime dependency')
    if any(s in linked.lower() for s in ('vulkan', 'freedreno', 'llvm', 'metal2vulkan', 'iogpu')):
        raise ValueError('Unexpected graphics or compiler dependency')
    if not link_map.is_file() or not link_map.stat().st_size:
        raise ValueError('No link map')
    save(ROOT / 'reports/metal-link.json',
         dict(driver=NATIVE_METAL, target=IOS_TARGET, kind='MH_BUNDLE', linked=True, executed=False,
              runtime_packaged=False, plugin_sha256=digest(exe), dependencies=deps,
              rust_members=members, input_objects=len(objs), mesa_libraries=len(MESA_LIBS)))
    print('Verified arm64e iOS plugin link with', members, 'Rust objects and', len(deps), 'libraries')


def host_air():
    # Same patched sources. The compiler and every library consumed by it must run on the host.
    folder = BUILD / 'mac-host-mesa'
    if folder.exists():
        raise FileExistsError('Use an empty host output path')
    folder.parent.mkdir(parents=True, exist_ok=True)
    os.environ['SDKROOT'] = sp.check_output(['xcrun', '--sdk', 'macosx', '--show-sdk-path'], text=True).strip()
    sp.run([sys.executable, '-m', 'mesonbuild.mesonmain', 'setup', folder, MESA_INCLUDE_SRC,
            '--wrap-mode=nofallback', *['-D' + opt for opt in OPTIONS]], check=True)
    sp.run(['ninja', '-C', folder, '-j4', *MESA_LIBS], check=True)
    out = BUILD / 'mac-host-air'
    build(NM_REPO, MESA_INCLUDE_SRC, folder, out, 4, worker_only=True)
    worker = out / 'nm_air_precompile'
    sp.run(['xcrun', 'lipo', worker, '-verify_arch', platform.machine()], check=True)
    smoke(NM_REPO, out)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('step', choices=('link', 'air'))
    args = parser.parse_args()
    if sys.platform != 'darwin' or platform.machine() != 'arm64':
        parser.error('Requires an Apple silicon runner')
    if (not ROOT.is_absolute() or 'MARBLE_OUTPUT' not in os.environ or
            ROOT.resolve().is_relative_to(Path(__file__).resolve().parents[1])):
        parser.error('Set MARBLE_OUTPUT outside the source checkout')
    if (revision(NM_REPO) != NATIVE_METAL or digest(PATCH) != MESA_PATCH or
            REV != '85fda3b36405bcaea8bffc64aa4f2651dc90770d' or
            sp.check_output(['git', '-C', NM_REPO, 'status', '--porcelain'])):
        raise ValueError('Recheck driver and compiler pins')
    verify_mesa_source(MESA_INCLUDE_SRC)
    if args.step == 'link':
        check_link()
    else:
        host_air()
