#!/usr/bin/env python3
"""Cross-compile and check the upstream Rust FFI library using the pinned Linux toolchain."""
import os
import subprocess as sp

from marble_native_metal import NM_REPO, PAC_RENAMES
from target import BUILD, DEPLOYMENT_TARGET, ROOT, digest, save
from verify_os27_mesa import ios_archive


def undefined(path):
    # Rust embeds newer LLVM bitcode alongside the native Mach-O symbol table.
    return set(sp.check_output(['llvm-nm', '--no-llvm-bc', '-j', '-u', path], text=True).splitlines())


def main():
    toolchain = ROOT / 'tools/rust-1.98.0'
    tools = toolchain / 'bin'
    if not sp.check_output([tools / 'rustc', '--version'], text=True).startswith('rustc 1.98.0 (88d9e12ae'):
        raise ValueError('Wrong Rust distribution')
    vendor = toolchain / 'lib/rustlib/src/rust/library/vendor'
    if not vendor.is_dir():
        raise FileNotFoundError('Install rust-src with vendored crates')
    manifest = NM_REPO / 'Cargo.toml'
    target = BUILD / 'cargo'
    env = dict(os.environ, CARGO_TARGET_DIR=str(target), CARGO_HOME=str(ROOT / 'cache/cargo'),
               RUSTC=str(tools / 'rustc'), RUSTDOC=str(tools / 'rustdoc'),
               PATH=str(tools) + os.pathsep + os.environ['PATH'])
    args = ['--offline', '--locked', '--manifest-path', manifest]
    sp.run([tools / 'cargo', 'test', *args, '--workspace'], env=env, check=True)
    env.update(RUSTC_BOOTSTRAP='1', IPHONEOS_DEPLOYMENT_TARGET=DEPLOYMENT_TARGET)
    sp.run([tools / 'cargo', '-Z', 'build-std=std,panic_unwind', 'build', '--release', *args,
            '--config', 'source.crates-io.replace-with="rust-std-vendor"',
            '--config', f'source.rust-std-vendor.directory="{vendor}"',
            '--target', 'arm64e-apple-ios', '-p', 'native-metal-v2-ffi'], check=True, env=env)
    folder = target / 'arm64e-apple-ios/release'
    before = folder / 'libnative_metal_v2_ffi.a'
    after = folder / 'libnative_metal_v2_ffi_pac.a'
    count = ios_archive(before.read_bytes())
    sp.run(['llvm-objcopy', *[f'--redefine-sym={a}={b}' for a, b in PAC_RENAMES.items()],
            before, after], check=True)
    symbols = undefined(before)
    changed = sorted(symbols.intersection(PAC_RENAMES))
    if (not changed or ios_archive(after.read_bytes()) != count or
            undefined(after) != {PAC_RENAMES.get(s, s) for s in symbols}):
        raise ValueError('Unexpected arm64e symbol or member change')
    save(ROOT / 'reports/rust.json', dict(members=count, redirected=changed,
         sha256={p.name: digest(p) for p in (before, after)}))
    print('Verified', count, 'arm64e Mach-O members and', len(changed), 'symbol renames')


if __name__ == '__main__':
    main()
