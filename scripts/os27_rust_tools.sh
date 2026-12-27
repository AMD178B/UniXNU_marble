#!/usr/bin/env bash
set -euo pipefail
O="${1:?Use bash scripts/os27.sh rust-tools}"
# Official Linux distribution, Rust 1.98.0. Extract payloads into a local sysroot.
mkdir -p "$O/tools/rust-dist"
cd "$O/tools/rust-dist"
rust="$O/tools/rust-1.98.0"
# Recheck the committed package hashes, even when the sysroot already exists.
ready=0
if [[ -f "$rust/.ready" ]]; then ready=1; fi
while read -r sha base subdir; do
    file="$base.tar.xz"
    if [ ! -f "$file" ]; then
        curl --proto '=https' --proto-redir '=https' -fLsS --retry 2 --max-time 600 \
            "https://static.rust-lang.org/dist/2026-08-20/$file" -o "$file.part"
        printf '%s  %s\n' "$sha" "$file.part" | sha256sum -c -
        mv -n "$file.part" "$file"
    fi
    printf '%s  %s\n' "$sha" "$file" | sha256sum -c -
    if ((ready)); then continue; fi
    mkdir -p "$rust"
    tar -xJf "$file" --no-same-owner --exclude='*/manifest.in' --strip-components=2 -C "$rust" "$base/$subdir"
done <<'EOF'
0e37cb339f447fc44d6d781073bacacebfdc5612f2600e4c7e84c266f5f3aced rustc-1.98.0-x86_64-unknown-linux-gnu rustc
2f512d170d3dd23e16ababcda32ee2e6d5172d861a7af1f504e0b1e270cafab9 cargo-1.98.0-x86_64-unknown-linux-gnu cargo
f5022e6c95a5ad23cca2513dc8281200f585fa188de6370aa37b128a43f876a3 rust-std-1.98.0-x86_64-unknown-linux-gnu rust-std-x86_64-unknown-linux-gnu
0e977492aed5ff137815bf9b4b796e8a85b80fb2367ed64e82d5c5839870f2bf rust-src-1.98.0 rust-src
EOF
"$rust/bin/rustc" --version | grep -F 'rustc 1.98.0 (88d9e12ae'
"$rust/bin/cargo" --version | grep -F 'cargo 1.98.0'
test -f "$rust/lib/rustlib/src/rust/library/Cargo.toml"
"$rust/bin/rustc" --print target-list | grep -Fx arm64e-apple-ios
if ((!ready)); then
    sha256sum ./*.tar.xz > "$rust/.ready"
fi
