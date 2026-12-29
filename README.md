# marble 开发指南

设备为 Redmi Note 12 Turbo 或 POCO F5，平台 SM7475，GPU Adreno 725。设备仓与 [NativeMetal](https://github.com/FoXLinne/NativeMetal) 使用 `os27` 分支。开发版采用 RootStage 常驻 USB，固件占用亲和编号 `0x100` 的核心，XNU 使用七核。

设备上游为 [UniXNU-fuxi](https://github.com/UniXNU/UniXNU-fuxi)。对照 Xiaomi 13 的 iOS 驱动时使用 `fuxi/main`，本地源码位于 `work/upstream/UniXNU-fuxi`。Adreno 740 的图形与显示实现可供对照，marble 使用 SM7475 的硬件配置。上游版本记录见 [upstream_revisions.json](upstream_revisions.json)。

在设备仓配置 Git 远程时执行以下命令。

```sh
git remote add fuxi https://github.com/UniXNU/UniXNU-fuxi.git
git fetch --no-tags fuxi
```

## os27 component builds on WSL2 and GitHub Actions

The board targets **iOS 27.3.1 (24C101)** with a separate **27.2 (24B119)** kernel ABI and XNU **12377.121.6**. Keep all three pins. Device builds still require the matching board SDK, iPhoneOS toolchain and local runtime inputs. This branch uses `origin` for the fork, `upstream/os27` for FoXLinne's board, and `fuxi/main` for Xiaomi 13 reference code.

### Rebuild the RELEASE SDK

The [XNU workflow](.github/workflows/marble27-xnu.yml) runs separately on the public fork's
`port/os27-marble` branch. Use Xcode 27.2 (27B52) and Python 3.12. Start with a checkout at
`$MARBLE_WORKSPACE/work/UniXNU-marble` and an empty output directory. In a Python 3.12
virtual environment, run these commands from that checkout on macOS with Homebrew,
Bison, Flex and CMake installed. Use the exact output layout so the command records
can be relocated by `kernel_toolchain.py`.

```bash
set -euo pipefail
export MARBLE_WORKSPACE="$(cd ../.. && pwd -P)"
export MARBLE_OUTPUT="$MARBLE_WORKSPACE/outputs/UniXNU_marble"
export DEVELOPER_DIR=/Applications/Xcode_27.2.app/Contents/Developer
export PATH="$(brew --prefix bison)/bin:$(brew --prefix flex)/bin:$PATH"
export UNIXNU_XNU_ARCH=arm64e UNIXNU_IOS_VERSION=27.2
export PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0
test "$(xcodebuild -version | awk '/Build version/ {print $3}')" = 27B52
python -m pip install ninja==1.13.0
mkdir -p "$MARBLE_OUTPUT"/{logs,tmp,reports}
python scripts/check_os27_references.py --fetch --stage
python scripts/check_os27_series.py "$MARBLE_WORKSPACE/references/xnu"
python scripts/xnu27_sdk.py prepare
python scripts/xnu27_sdk.py lto
python scripts/xnu27_deps.py
brew install blacktop/tap/ipsw
python scripts/check_marble_seed.py --posters
python scripts/xnu27_board.py
```

For the earlier non-LTO run, replace `lto` with `compile` and omit the dependency and poster steps.
[52125770401/2](https://github.com/AMD178B/UniXNU_marble/actions/runs/52125770401/attempts/2)
compiled 45 of 46 units. [52521970976/2](https://github.com/AMD178B/UniXNU_marble/actions/runs/52521970976/attempts/2)
recorded 999 RELEASE commands, combined 962 bitcode and 41 native inputs into a 42-member core
and compiled all 46 board units. The poster table uses verified system metadata and staged apps.
[52539734554/5](https://github.com/AMD178B/UniXNU_marble/actions/runs/52539734554/attempts/5)
also built pthread and both provider variants against seven verified arm64 external KPI targets.
Only the namespaced variant is intended for integration. Runtime registration and self-tests
are still unverified. Keep the three board object archives
separate from complete driver libraries. Neither the SDK nor the disposable Data test volume
provides an installed Data identity, a runtime GPU add-on or a linked fileset.

The packaging step requires the repository secret `ARTIFACT_PASSPHRASE`. It streams the archive
through OpenSSL, reads the ciphertext back and checks each file before upload. To verify downloads
on Windows or WSL2, get both ZIP hashes from GitHub's artifact metadata for the same run and attempt.
Use SHA-256 hex without the prefix. The checker compares the ZIPs, ciphertext and readback manifest.
It does not require a key or authenticate the HMAC locally.

```bash
python3 -B scripts/verify_xnu27_sdk.py "$SDK_ZIP" "$SDK_SHA256" "$REPORT_ZIP" "$REPORT_SHA256"
```

### 重建 RELEASE SDK

上述命令在 macOS 上生成 XNU 12377 的 RELEASE 静态归档、链接参数和板级编译记录。
WSL2 可复核补丁和下载结果。请下载同一次尝试的 SDK 与报告两个 ZIP，并从 GitHub 分别取得 SHA-256。
在本地执行上面的校验命令即可检查密文和编译清单，无需向脚本传递仓库密钥。
`board.json` 中的 `deferred` 表示已生成命令但仍缺编译所需的输入。
LTO 基线已编译 46 个板级单元。海报表由系统卷元数据和暂存应用生成。
pthread 和两个提供库版本已编译，注册与运行时自检尚未验证。板级对象归档、测试 Data 卷均不能作为设备安装记录或可启动镜像。

### Build the public components

Use Ubuntu 26.04 x86-64 under WSL2 with a workspace on D: outside the checkout. On a fresh machine, use the packages from the Linux job in [marble27.yml](.github/workflows/marble27.yml). Install them in the distro or supply them through a local prefix. The following layout matches CI. Existing clean Git checkouts can be pointed to with `MARBLE_NATIVE_METAL`, `MARBLE_XIGUA` and `MARBLE_QCOM_BASEBAND`.

```bash
# In the board checkout. Use a new directory for a clean build.
export MARBLE_WORKSPACE=/mnt/d/UniXNU/os27
export MARBLE_OUTPUT="$MARBLE_WORKSPACE/outputs/UniXNU_marble"
export MARBLE_NATIVE_METAL="$MARBLE_WORKSPACE/work/upstream/NativeMetal"
export MARBLE_XIGUA="$MARBLE_WORKSPACE/work/upstream/unixnu-xigua"
export MARBLE_QCOM_BASEBAND="$MARBLE_WORKSPACE/work/upstream/QcomBaseband-marble"
# Only if the corresponding checkout is missing
git clone -b os27 https://github.com/AMD178B/NativeMetal.git "$MARBLE_NATIVE_METAL"
git -C "$MARBLE_NATIVE_METAL" remote add upstream https://github.com/FoXLinne/NativeMetal.git
git -C "$MARBLE_NATIVE_METAL" switch --detach c3115441c989448d3baae773109016e10b47c716
git clone https://github.com/breezeczz/unixnu-xigua.git "$MARBLE_XIGUA"
git -C "$MARBLE_XIGUA" switch --detach cba129f3219ab6786309a7ac3ab7e198966a869e
git clone https://github.com/UniXNU/QcomBaseband.git "$MARBLE_QCOM_BASEBAND"
git -C "$MARBLE_QCOM_BASEBAND" switch --detach dd0199cf3300764ed52b23f4a47761f91fab21a2

bash scripts/os27.sh python-tools
bash scripts/os27.sh rust-tools
bash scripts/os27.sh sources
bash scripts/os27.sh references --fetch --stage
bash scripts/os27.sh rust
bash scripts/os27.sh mesa
bash scripts/os27.sh air
bash scripts/os27.sh uefi build --stage
bash scripts/os27.sh inventory
```

Use `uefi verify --stage` on an existing build. The UEFI build reads tracked sources from HEAD. Keep the referenced subtrees clean. `MARBLE_MESA_MIRROR` can point to an existing Git mirror. `MARBLE_HOST_BUILD` may select a fresh build folder below `MARBLE_OUTPUT`. The Linux libraries contain x86-64 ELF objects. Only the separate macOS CI job produces the arm64e iOS Mesa archives. Both require Mesa `85fda3b3` and the current patch. A passing A725 fixture covers one cold compile and warm cache hit. Run `bash scripts/os27.sh air --reuse --regression` separately for the broader upstream AIR suite.

### Verify a cloud Mesa build locally

Download both ZIPs from the [verified public build](https://github.com/AMD178B/UniXNU_marble/actions/runs/52108403324) to D: or use your own successful run. Use the original Actions ZIP without unpacking or repacking. For any other run, replace both the file name and digest using the GitHub artifact metadata. Run after the Linux Mesa build above. No credentials or device files are needed by the importer.

```bash
artifact="$MARBLE_OUTPUT/actions/52108403324/mesa-85fda3b3-arm64e-ios27.2-1.zip"
sha=244dab2125c577ecdf278c54dbcb5ba59989d778cce877ccfb5e8587f227b138
export MARBLE_MESA_SOURCE="${MARBLE_HOST_BUILD:-$MARBLE_OUTPUT/build}/host-mesa-src"
python3 -B scripts/import_marble_mesa.py "$artifact" "$sha" --stage
bash scripts/os27.sh inventory
```

省略 `--stage` 仅校验。导入器比对 ZIP 摘要、条目、内部校验清单、Mesa 提交和补丁，逐个检查 arm64e 对象的 iOS 部署版本。它拒绝覆盖已有差异，重复导入相同内容可安全通过。`MARBLE_MESA_SOURCE` 只读复用 Linux 构建时已打过补丁的源码头文件。Linux 静态库继续留在主机构建目录。此操作仍需另行提供设备 SDK、系统卷及运行时资源。

### What the macOS checks cover

The macOS job compiles 15 NativeMetal translation units against the **exported** headers. It builds Rust with the pinned toolchain, verifies a raw arm64e iOS 27.2 bundle link and runs the A725 fixture with a separate macOS host compiler. The iOS binary is never run. Only checksums and reports from those checks are exported. The system shader cache still requires the actual mounted 24C101 OS, the matching host executable and its hash. The fixture never enters the system inputs.

### 本机输入与验收

`scripts/os27.sh` 把工具、缓存、临时目录和编译产物放在指定输出树。引用源码和语音包位于工作区的 `references/`、`cache/`。WSL2 下两处根目录均须位于 D 盘。只读引用已有上游仓，不要把旧版输出目录设成新版本输入。以下命令仅供本机核验，无需连接手机。

| 步骤 | 所需输入与结果 |
| --- | --- |
| `lzfse`，再依次执行 `ipsw kernel --stage`、`ipsw system --stage`、`ipsw d37 --stage` | 使用固定 Apple URL 的分段读取，限制下载量，核对内核、设备树及信任缓存。系统卷只查归档目录，不下载或挂载整卷。 |
| `trees`、`ioaudio`、`closure` | 校验两棵设备树、IOAudio 槽位和原版内核集合的依赖关系。符号匹配仍需本地链接的内核。 |
| `dsp`、`gpu-reuse` | 通过 `MARBLE_MODEM` 和 `MARBLE_STOCK_MANIFEST` 读取匹配的 NON-HLOS 和清单。通过 `MARBLE_GPU_ZIP` 检验原始 GMU、SQE、ZAP，不装入 SDK。 |
| `sensors`、`voice` | 提供 `MARBLE_SENSORS`、`MARBLE_VENDOR` 和 `MARBLE_AUDIOREACH`。后者使用 [AudioReach](https://github.com/AudioReach/audioreach-graphservices) 的 `49cabef6adee2939530591220537d563519866dc`。 |
| `series "$MARBLE_WORKSPACE/references/xnu"` | 在临时 Git 索引按组重放补丁。退出 1 时看 `reports/xnu-series.json`。诊断组只验证补丁次序，不能作正式构建依据。 |
| `inventory`、`strict` | 查看 `reports/inputs.json`。前者只生成清单，后者缺必需项时退出 2。文件存在与内容哈希通过分别记为 `present` 和 `verified`。 |

例如，执行 `bash scripts/os27.sh trees`。完整入口首先读取 `inputs/sdk/marble-boot/obj/MarbleCpu.command.json`，还依赖原始编译记录、链接参数、种子库、系统卷、运行资源和本机板级信息。请先核实这些输入的版本、出处和适用设备。旧版存储配置不能用于推断当前设备的分区。普通组件 CI 仅检查公开组件，上传白名单内的报告、Mesa 库与头文件，不需要设备身份、固件或仓库密钥。

## 构建

在工作区根目录执行以下命令。

```sh
./marble build
./marble
```

| 路径 | 用途 |
| --- | --- |
| `work/UniXNU-marble` | 设备代码、板级配置、固件及补丁 |
| `work/upstream/NativeMetal` | Metal、AIR、IR3、PM4 与 XNU 提交代码 |
| `outputs/UniXNU_marble/inputs` | 本机内核 SDK、系统卷、固件、设备身份和运行资源 |
| `outputs/UniXNU_marble/build` | 编译中间文件、着色器缓存、打包目录 |
| `outputs/UniXNU_marble/development/marble.img` | Fastboot 启动与刷写镜像 |
| `outputs/UniXNU_marble/development/kernel.macho` | 同版内核，供符号解析与故障定位 |
| `outputs/UniXNU_marble/development/image.json` | 镜像、启动参数、系统卷和硬件信息 |

### 本机输入

构建主机使用 macOS、Xcode 与 iPhoneOS SDK、Python 3.11 或以上、Homebrew LLVM、LLD、dtc、mtools、Rust 1.98.0 和 rust-src。USB 工具使用工作区 `tools/marble-build/venv`、libusb 与 Android Platform Tools。构建依赖设备配套输入，克隆两个代码仓后需配置下列本机资源。

| inputs 下的路径 | 内容 |
| --- | --- |
| `sdk/` | XNU 源码与发布构建树、导出表、内核集合、板级编译记录、传感器注册表 |
| `kernel/` | XNU 的 `core.a` 与板级初始静态库 |
| `system/ipsw/` | 系统磁盘、设备树与系统信任缓存 |
| `system/os`、`system/cryptex` | 指向挂载卷根目录的链接 |
| `system/libraries.json`、`system/dyld-pins.json` | 系统 Metal 库索引与动态链接缓存数据 |
| `runtime/` | 配套的 `runtime.gpuaddon`、`owner.trustcache`、`report.json` |
| `mesa-source`、`mesa-build`、`nm_air_precompile` | Mesa 源码、编译库与主机着色器编译器 |
| `firmware/` | `uefi/` 内的引导程序、`adsp2.mbn` 和 `slpi2.mbn` |
| `board.json`、`identity.adt` | 安装数据与本机身份 |

蜂窝组件使用 `work/upstream/QcomBaseband-marble` 与 `work/upstream/unixnu-xigua`。语音校准来自 `cache/marble-voice-local/packs`，界面设备树来自 `cache/device-identity/d37`。设备专属输入、签名材料与调试日志存放在本机。

## 启动与刷写

`./marble bootloader` 通过 RootStage2 协议发送 `reboot-bootloader`，识别匹配的引导加载器 Fastboot 后输出序列号。设备处于引导加载器 Fastboot 时可执行 `./marble boot` 临时启动。

持久启动使用 B 槽。以下命令覆盖 `boot_b` 并激活 B 槽，要求设备已安装配套系统卷与 Data 卷。请在工作区根目录执行，使用引导加载器显示的硬件序列号。

```sh
./marble bootloader
serial=$(fastboot devices | awk '$2 == "fastboot" {print $1}')
fastboot -s "$serial" flash boot_b outputs/UniXNU_marble/development/marble.img &&
fastboot -s "$serial" set_active b &&
fastboot -s "$serial" reboot
```

## 设备配置

[board.toml](board.toml) 定义设备树、启动参数和分区容量。[系统清单](profiles/system.json) 定义运行系统版本及磁盘资源，[内核配置](profiles/os/kernel/profile.toml) 定义内核 ABI、工具链部署目标及预链接输入。[存储配置](profiles/storage.json) 记录已安装 Data 卷的身份与容量。

[构建入口](scripts/build_device.py) 编译板级驱动、音频和基带绑定、IOKit 服务、NativeMetal 及界面库，组装系统服务与壁纸。打包器写入 RootStage、内核、设备树、ADSP、SLPI、运行资源和系统卷映射。内核 SDK 与运行系统分别按各自的配置读取。

| 子系统 | 开发版配置 |
| --- | --- |
| 显示与图形 | 1080 × 2400 面板、120 Hz、DPU、BGRA、UBWC、NativeMetal、系统 AIR 预编译缓存 |
| 音频与触感 | AudioReach、AW88263 扬声器、麦克风、通话链路和触感服务 |
| 网络 | WCN6855 Wi-Fi、认证服务、基带、IPA、蜂窝数据及语音 |
| 传感器与电源 | SLPI、传感器注册表、HID、自动亮度、充电和休眠 |
| 系统界面 | 屏幕几何、灵动岛、横屏合成、壁纸扩展、动态模板与本地化资源 |
| 蓝牙 | 源码留作开发，启动参数为 `bluetooth=0`，运行包停用蓝牙服务 |

### 图形驱动

[fuxi](https://github.com/UniXNU/UniXNU-fuxi/tree/e328da9) 的设备依赖为 Adreno740 `7bc4d61`、GopFramebuffer `06b3fbf`、QcomDsiDcsDisplay `8e6c3ca` 与 NativeMetal `349bfcf`。marble 使用 SM7475 的 VIG0 至 VIG3、LM0、视频模式 VBlank 和 32 MiB 映射槽。四层合成支持 BGRA、UBWC4 BGRA、l10r 与 RGhA。视频 YUV 转换交给 Metal。

显示驱动按图层处理局部提交，使用双队列完成信号和十二个映射槽管理帧生命周期。横屏继续沿用 QuartzCore 的着色器旋转路径（`MarblePhoneUI.m`）。AIR 预编译包命中时跳过可写目录探测，运行时缓存使用 backboardd 或应用容器目录。

## 维护

系统升级时替换系统清单、对应磁盘与挂载卷、系统库索引、动态链接缓存数据和运行资源。内核 ABI 变化时同步设备 SDK、预链接符号、补丁与音频绑定。共享源码位于 `shared/source` 与 `shared/sources`。板级适配位于 `package`、`hal`、`dts` 和 `patches`。组件来源见 [source_origins.json](source_origins.json)，蜂窝代码来源见 [UPSTREAM.json](package/xigua/UPSTREAM.json)。

开发记录采用 Git 主线。本版配套 [NativeMetal c311544](https://github.com/FoXLinne/NativeMetal/commit/c311544)，镜像中的 `gpu-build.json` 记录驱动版本。

```sh
git -C work/UniXNU-marble log --first-parent --oneline
```
