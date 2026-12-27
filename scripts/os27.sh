#!/usr/bin/env bash
# Linux/WSL driver. The working volume, cache and tool prefix are explicit.
set -euo pipefail
cd "$(dirname "$0")/.."
: "${MARBLE_OUTPUT:?Set MARBLE_OUTPUT to an absolute path outside the checkout}"
[[ "$MARBLE_OUTPUT" = /* ]] || { echo 'Use an absolute Linux path for MARBLE_OUTPUT' >&2; exit 2; }
O=$(realpath -m "$MARBLE_OUTPUT")
if [[ "$O" == / || "$O/" == "$(pwd -P)/"* || "$O" =~ [[:space:]] ]]; then
    echo 'Choose a separate output tree with no spaces (EDK2)' >&2; exit 2
fi
if grep -qi microsoft /proc/sys/kernel/osrelease && [[ "$O" != /mnt/d/* ]]; then
    echo 'WSL builds require a D: output directory under /mnt/d' >&2; exit 2
fi
if [[ -n "${MARBLE_HOST_BUILD:-}" ]]; then
    MARBLE_HOST_BUILD=$(realpath -m "$MARBLE_HOST_BUILD")
    [[ "$MARBLE_HOST_BUILD" == "$O/"* ]] || { echo 'Host path must be within MARBLE_OUTPUT' >&2; exit 2; }
    export MARBLE_HOST_BUILD
fi
export MARBLE_WORKSPACE="${MARBLE_WORKSPACE:-$(dirname "$(dirname "$O")")}"
if grep -qi microsoft /proc/sys/kernel/osrelease && [[ "$(realpath -m "$MARBLE_WORKSPACE")" != /mnt/d/* ]]; then
    echo 'WSL requires a D: workspace under /mnt/d' >&2; exit 2
fi
export MARBLE_OUTPUT="$O" PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 GIT_OPTIONAL_LOCKS=0
export TMPDIR="$O/tmp" XDG_CACHE_HOME="$O/cache" PIP_CACHE_DIR="$O/cache/pip"
export CARGO_HOME="$O/cache/cargo" CARGO_TARGET_DIR="$O/build/cargo"
export PATH="$O/tools/python/bin:$O/tools/ubuntu/usr/bin:$O/tools/rust-1.98.0/bin:$PATH"
export PYTHONPATH="$PWD/scripts:$O/tools/python"
export LD_LIBRARY_PATH="$O/tools/ubuntu/usr/lib/x86_64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export UNIXNU_TOOLCHAIN="$O/tools/lzfse"
export MARBLE_FIRMWARE="${MARBLE_FIRMWARE:-$O/build/uefi-os27/platform}"
export MARBLE_LLVM_BIN="${MARBLE_LLVM_BIN:-/usr/bin}"
export MARBLE_NATIVE_METAL="${MARBLE_NATIVE_METAL:-$PWD/../upstream/NativeMetal}"
export MARBLE_QCOM_BASEBAND="${MARBLE_QCOM_BASEBAND:-$PWD/../upstream/QcomBaseband-marble}"
export MARBLE_XIGUA="${MARBLE_XIGUA:-$PWD/../upstream/unixnu-xigua}"
NM=$(realpath -m "$MARBLE_NATIVE_METAL")
mkdir -p "$TMPDIR" "$O/logs" "$O/reports" "$O/tools"
job="${1:-inventory}"
if (($#)); then shift; fi
case "$job" in
  python-tools)
    python3 -m pip install --disable-pip-version-check --target "$O/tools/python" --no-compile \
        -r scripts/os27-requirements.txt
    ;;
  rust-tools) bash scripts/os27_rust_tools.sh "$O" ;;
  lzfse) bash scripts/os27_lzfse.sh "$O" ;;
  inventory|strict) python3 -B scripts/check_os27.py "$job" ;;
  sources)
    python3 -B scripts/test_os27.py
    python3 -B scripts/test_marble_mesa_import.py
    python3 -B scripts/check_os27.py sources
    python3 -B "$NM/tools/verify_mesa_pin.py"
    CARGO_NET_OFFLINE=true python3 -B "$NM/tools/verify_schemas.py"
    python3 -B scripts/test_scanout_kernel_mmio.py
    python3 -B scripts/tests/check_marble_display_features.py
    python3 -B - "$NM" <<'PY'
import runpy, sys
from pathlib import Path
nm = Path(sys.argv[1])
runpy.run_path(str(nm / 'tools/run_cpp_tests.py'))['run_compiler_shim_tests'](nm)
PY
    pm="$NM/cpp/pm4-a740"
    target="$O/build/tests"
    mkdir -p "$target"
    clang++ -std=c++20 -O1 -Wall -Wextra -Werror package/tests/marble_gpu_dcvs.cpp -o "$target/dcvs"
    "$target/dcvs"
    clang++ -std=c++20 -O1 -fsanitize=address,undefined -I"$NM/schema/include" -I"$pm/include" \
        -I"$pm/third_party/mesa-registers/generated" "$pm/src/ubwc_a740.cpp" package/tests/marble_ubwc.cpp -o "$target/ubwc"
    "$target/ubwc"
    for unit in button_report_queue marble_motion26 marble_sensor_hid marble_sensor_listener marble_sensor_rpc marble_stock_als; do
        clang++ -std=c++20 -O1 -Wall -Wextra -Werror -fsanitize=address,undefined -fno-sanitize-recover=all \
            -Ipackage -I"$O/build/checks" "package/tests/$unit.cpp" -o "$target/$unit"
        "$target/$unit"
    done
    clang -std=c11 -O1 -Wall -Wextra -Werror -fsanitize=address,undefined -fno-sanitize-recover=all \
        -Ipackage package/tests/charging_battery.c package/MarbleBattmgr.c -o "$target/battery"
    "$target/battery"
    flags=(-O1 -std=c11 -Wall -Wextra -Werror -fsanitize=address,undefined -fno-sanitize-recover=all -Ipackage)
    clang "${flags[@]}" package/tests/charging_qrtr.c package/QcomQrtr.c -o "$target/qrtr"
    "$target/qrtr"
    clang "${flags[@]}" package/tests/charging_transport.c package/Qcom{Glink,Mdt,Qmp,Rpmh,Smem,Smp2p}.c -o "$target/transport"
    "$target/transport"
    clang "${flags[@]}" -Ipackage/audio scripts/tests/marble_audio_graph.c package/audio/Sheng{AudioReach,Gpr}.c -o "$target/audio"
    "$target/audio"
    for unit in charge_source cpu_dvfs_policy gpu_idle_policy display_power ssc_protocol ssc_link ufs; do
        python3 -B "scripts/tests/check_marble_$unit.py"
    done
    MARBLE_ALS_BRIDGE=1 python3 -B scripts/tests/check_marble_ssc_link.py
    ;;
  gpu-reuse) python3 -B scripts/check_os27_gpu_reuse.py ;;
  dsp) python3 -B scripts/build_os27_dsp.py ;;
  sensors|voice) python3 -B scripts/build_os27_vendor.py "$job" ;;
  references) python3 -B scripts/check_os27_references.py "$@" ;;
  series) python3 -B scripts/check_os27_series.py "$@" ;;
  uefi) python3 -B scripts/build_os27_uefi.py "$@" ;;
  mesa) python3 -B scripts/build_os27_host_mesa.py "$@" ;;
  rust) python3 -B scripts/build_os27_rust.py ;;
  air) python3 -B scripts/build_os27_air.py "$@" ;;
  ipsw) python3 -B scripts/check_os27_ipsw.py "$@" ;;
  trees)
    python3 -B - <<'PY'
from pack_device import original_apple_adt, ui_identity_adt
from target import BUILD, INPUTS, ROOT, SYSTEM, KERNEL, save
scratch = BUILD / 'checks'
scratch.mkdir(exist_ok=True, parents=True)
profile = dict(ipsw=dict(KERNEL['ipsw'], sha256=SYSTEM['sha256']))
trees = {'system': original_apple_adt(INPUTS / 'system', profile),
         'ui': ui_identity_adt(KERNEL['ui_identity'], scratch)}
info = {key: dict(model=t[0]['model'].rstrip(b'\0').decode(), children=len(t[1])) for key,t in trees.items()}
save(ROOT / 'reports/trees.json', info)
print('Decoded and validated reference device trees', info)
PY
    ;;
  closure) python3 -B scripts/check_os27_closure.py ;;
  ioaudio)
    python3 -B - <<'PY'
from target import ROOT,save
import build_ioaudio as audio, audio_abi as abi
c=abi.Collection(abi.DEFAULT_KERNELCACHE)
slots=audio.stock(c, abi.derive_class)
print('Verified IOAudio pinned cache',c.sha256,'slots',len(slots))
save(ROOT/'reports/ioaudio.json',dict(sha256=c.sha256,bindings=len(slots)))
PY
    ;;
  *) echo "Unknown job $job" >&2; exit 2 ;;
esac
