# 构建与验收

本文面向维护者。下载和安装说明见 [README](README.md)。参与开发前请阅读[发行仓协作约定](AGENTS.md)。

## 按日期发布

安装包先在各自的构建环境制作并验收。推送到主分支时，[发布工作流](.github/workflows/package-release.yml)只运行测试。推送日期标签时，工作流读取同一提交中的清单，下载草稿附件，逐件核对原始字节，再生成校验文件和 `release.json`，发布为 GitHub 预发布版。它不会在 GitHub 上重新编译已验收的安装器。

1. 为新日期建立 `.github/release/YYYY.MM.DD.json` 和同名的 Markdown 说明。参考 [2026.12.26 清单](.github/release/2026.12.26.json)和[发行说明](.github/release/2026.12.26.md)。用原始回执核对来源、修订、文件长度和 SHA-256。提交并推送发行仓的主分支。
2. 在干净的发行提交上运行以下命令。先在本地准备交付文件，再用已登录的 GitHub CLI 将原始安装器上传到同名草稿。若当期不提供 macOS，清单和命令均省去 ZIP。

```sh
tag=2026.12.26
out=".build/release-$tag"
uv run --no-project --offline --python 3.15.2 python -B scripts/release.py "$tag" --out "$out"
gh release create "$tag" --draft --prerelease --target "$(git rev-parse HEAD)" \
  --title "九夏 ghrah $tag" --notes-file ".github/release/$tag.md" \
  "$out/ghrah-desktop.run" "$out/ghrah-desktop-windows-x86_64.exe" \
  "$out/ghrah-observer-macos-universal.zip"
```

3. 确认草稿的目标提交和附件无误后，签名并推送日期标签。下列命令将触发对外发布。

```sh
git tag -s "$tag" -m "九夏 ghrah $tag"
git push origin "refs/tags/$tag"
```

工作流只接受真实日历日期。标签、提交、来源、附件集合或摘要不匹配时停止发布。若上传中断，补齐同一草稿后重试失败的作业。工作流不会覆盖已公开的版本，也不会移动标签。

## 本地构建

在发行仓根目录执行。三个仓库参数指定本地 Git 对象来源，脚本按[来源锁](locks/linux-x86_64.toml)独立检出并验签。提供方工作树中的改动不会进入构建。输出目录必须尚不存在。

准备 uv 管理的独立 CPython 3.15.2、支持 `clone --revision` 的 Git、签名公钥、Bash、jq、Node 26、pnpm 12、Rust、C 编译器、pkg-config、GTK 3、WebKitGTK 4.1 和 libsoup 3。构建使用本机预热的 uv、pnpm、Cargo 离线缓存。另需提供[运行依赖清单](locks/linux-x86_64.sha256)列出的 48 个 Linux wheel，名称与摘要必须匹配。

```sh
out=dist/ghrah-0.3.0-alpha.1-r8
uv run --no-project --offline --python 3.15.2 python scripts/build.py \
  --monorepo "$MONOREPO" --mei "$MEI" --toolchain "$TOOLCHAIN" \
  --wheels "$WHEELS" --out "$out"
```

将四个变量设为对应仓库和 wheel 目录的路径。在使用独立 Arch 开发库的环境中，另设 `PKG_CONFIG_PATH`、`LIBRARY_PATH`、`LD_LIBRARY_PATH` 和 `CARGO_HOME`，并传入 `--arch-usr "$ARCH_USR"` 将 WebKitGTK 库随包交付。该模式下桌面启动器需要 Bubblewrap。系统提供 WebKitGTK 时可省略此参数。

输出中，`runtime/index` 含主版组合和运行成员，`admin` 单独存放两个管理包。`tools` 和 `wheels` 分别提供引导工具和运行依赖。`candidate.json` 记录来源、工具和交付文件摘要。`linux-x86_64/` 下有安装器、校验文件和便携目录。

## 校验和安装

只执行来源可信的本地构建。下列命令核对安装器，从空目录复装两个索引，并比较候选与整包内的运行计划。

```sh
(cd "$out/linux-x86_64" && sha256sum -c ghrah-desktop.run.sha256)
"$out/linux-x86_64/portable/bin/python" -I -B tests/verify_candidate.py "$out"
uv run --no-project --offline --python 3.15.2 python -m unittest discover -s tests
```

运行 `"$out/linux-x86_64/ghrah-desktop.run"` 安装并打开桌面。加 `--install-only` 只安装。升级前请保存工作并停止已有实例。

## Windows x64 整包

先完成上面的本地构建和校验。Windows 复用同批次的主版声明、通用组件文件和引导工具，在原生环境中用 mei 重新制包并解析 Windows 依赖。Linux 端负责交叉编译 Tauri 宿主并用 NSIS 制作安装器。

- Linux 端准备 Rust 的 `x86_64-pc-windows-gnu` 目标、MinGW-w64、NSIS 和离线 Cargo 缓存。将 `WINDOWS_DEPS` 指向含 `wheels/` 和 `tool-deps/` 的目录，内容见 [Windows 依赖清单](locks/windows-x86_64.sha256)。
- 将 SSH 别名 `windows` 指向可信的 Windows x64 构建机。需要非交互 SSH、SFTP、PowerShell 默认命令行、tar.exe、uv 和已安装的独立 CPython 3.15.2。SSH 和 SFTP 从同一用户目录开始。
- 每次使用全新的工作目录和输出目录，放在同一文件系统上。构建会打印远端临时目录名，保留输入、输出和中间文件供复核。核对回执后可清理该临时目录。

```sh
uv run --offline --no-project --python 3.15.2 python -B scripts/windows.py \
  --candidate "$out" --monorepo "$MONOREPO" --dependencies "$WINDOWS_DEPS" \
  --work .build/windows-r8 --out "$out/windows-x86_64" --ssh windows
uv run --offline --no-project --python 3.15.2 python -I -B tests/verify_windows.py "$out"
(cd "$out/windows-x86_64" && sha256sum -c ghrah-desktop-windows-x86_64.exe.sha256)
```

交付文件为 `windows-x86_64/ghrah-desktop-windows-x86_64.exe`。本地构建未做 Windows 代码签名。升级前保存工作、关闭桌面窗口，安装时选择原目录。验证脚本会比较两端的组件文件、版本和启动服务，单独检查 Windows 运行依赖及安装器摘要。

### 在 Windows 上复验修订 7 到 8

使用已有 WebView2、已登录桌面且端口 4112 空闲的测试机。将可信的两版安装器命名为 `r7.exe` 和 `r8.exe`，与 [启动脚本](tests/run_windows_upgrade.ps1) 和 [升级测试](tests/windows_upgrade.py) 放进同一个全新的短路径目录。在该目录的 PowerShell 中运行以下命令，两个参数分别使用旧版和新版原始回执中的 SHA-256。

```powershell
.\run_windows_upgrade.ps1 -PreviousSha $PreviousSha -CurrentSha $CurrentSha
```

脚本注册一次性任务，以当前用户普通权限在交互桌面运行，结束后注销任务。测试在脚本目录内安装程序、建立实例并生成 `result.log`，末行为 `PASS` 表示通过。请保留日志，每次复验换新目录。

## macOS 双架构独立宿主

试装包 `ghrah-observer-macos-universal.zip` 包含一份同时支持 Apple Silicon 和 Intel 的 `ghrah Observer.app`，最低系统版本为 macOS 12.0。它只包含桌面窗口和本机连接功能，未附带 ghrah 运行环境。试装包使用临时签名，未经 Developer ID 签名或 Apple 公证，系统可能阻止打开。尚未在 Mac 上运行。

试用时核对 ZIP 的 SHA-256，解压并将应用拖入「应用程序」。首次打开可检查「桌面宿主已就绪」页面、架构、图标和窗口缩放。若系统拦截，记录原始提示。完整桌面需要已有的本机实例，通过「桌面」菜单的「连接本机实例」连接。

### 在 Linux 上构建与校验

构建仅取[来源锁](locks/linux-x86_64.toml)中的 monorepo 提交，可以独立于 Linux 和 Windows 整包运行。准备同版本的 Rust、Cargo 离线缓存、Clang、LLD、llvm-ar、llvm-lipo、llvm-objdump 和 rcodesign。将这些命令所在目录加入 `PATH`。设置以下三个路径。

- `MONOREPO` 指向含锁定提交的 Git 仓库。本地需有对应的 GPG 验签公钥。
- `MAC_SDK` 指向包含 `SDKSettings.json` 和系统链接接口的 macOS SDK 根目录。
- `DARWIN_SYSROOT` 指向 Rust 标准库根目录，`lib/rustlib/` 下须有 `aarch64-apple-darwin` 和 `x86_64-apple-darwin`。

工作目录和输出目录应在同一文件系统上，且均未创建。下列命令使用 uv 管理的 CPython 3.15.2。最后一步用安装了 pytest 的 Python 环境，从固定提交的测试代码逐页核对两个架构的临时签名。

```sh
work=.build/mac-host
out=dist/ghrah-observer-0.3.0-alpha.1-80264c45/macos-universal
uv run --offline --no-project --python 3.15.2 python -B scripts/macos.py \
  --monorepo "$MONOREPO" --sdk "$MAC_SDK" --sysroot "$DARWIN_SYSROOT" \
  --work "$work" --out "$out"
(cd "$out" && sha256sum -c ghrah-observer-macos-universal.zip.sha256)
uv run --offline --no-project --python 3.15.2 python -I -B tests/verify_macos.py "$out"
GHRAH_DESKTOP_CLIENTS="$(realpath "$out/..")" python -I -B -m pytest -q \
  --noconftest -o addopts='' "$work/product/ghrah-observer-tauri/tests/test_clients.py::test_macos_client"
```

向试用者提供 ZIP 和对应的 `.sha256` 文件。保留 `candidate.json` 和 `host.json` 以核对构建脚本、工具版本、来源提交和应用文件。

## 本地候选的限制

本批次使用固定的服务管理器导出工具，在临时检出中同步 mei 的运行代核验规则，并核对工具链中对应 wheel 的新摘要。相关差异记入 `tools/toolchain.json`。对字节或精确依赖发生变化的包，单独分配本地修订。正式发布前需由相应源码仓接管这些变更并重新验收。
