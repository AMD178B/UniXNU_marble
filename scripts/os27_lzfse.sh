#!/usr/bin/env bash
set -euo pipefail
O="${1:?Use bash scripts/os27.sh lzfse}"
export UNIXNU_TOOLCHAIN="$O/tools/lzfse"
ref=$(sed -n "s/^LZFSE_COMMIT = '\([0-9a-f]*\)'/\1/p" shared/source/scripts/linux/setup-toolchain.py)
test "$ref" = e634ca58b4821d9f3d560cdc6df5dec02ffc93fd
src="$O/build/lzfse"
if [[ ! -d "$src/.git" ]]; then
    git init -q "$src"
    git -C "$src" fetch --depth=1 --no-tags https://github.com/lzfse/lzfse "$ref"
    git -C "$src" checkout --detach "$ref"
fi
test "$(git -C "$src" rev-parse HEAD)" = "$ref"
git -C "$src" diff --exit-code HEAD -- src Makefile
make -C "$src" install "INSTALL_PREFIX=$UNIXNU_TOOLCHAIN" CC=cc >"$O/logs/lzfse.log" 2>&1 || { tail -12 "$O/logs/lzfse.log";exit 1; }
sha256sum "$UNIXNU_TOOLCHAIN/bin/lzfse"
