# 构建与验收

本文面向维护者。下载和安装说明见 [README](README.md)。参与开发前请阅读[发行仓协作约定](AGENTS.md)。

## Nightly 复建与拆仓核对

[Linux 和 Windows Nightly](.github/workflows/nightly.yml) 每次新运行从八个独立仓解析 `main`，在执行组件代码前按完整提交检出并验签。任何一仓无法取源或验签即停止。批次日期按北京时间记录。分支在构建途中前进时，下次新运行才会取到新提交。

[修订 31 的固定输入](locks/nightly/r31.toml)保留给历史复建。发行仓持有[来源与配方映射](.github/nightly.toml)、[组合声明](locks/nightly/packages.toml)、[成员锁](locks/nightly/distribution-lock.json)、[运行依赖](locks/nightly/runtime-requirements.txt)、[Linux 依赖摘要](locks/linux-x86_64.sha256)和 [Windows 依赖摘要](locks/windows-x86_64.sha256)。升级或重跑不得用本次输出自动更新这些基准。

| 来源 | 本次交付 |
| --- | --- |
| mei、ghrah-toolchain | 用 uv 从源码制作两个引导 wheel，核对工具链依赖锁和管理器契约，用同批 wheel 制作两个管理包及主线的 `ghrah-dev.pyz` |
| ghrah-kernel、ghrah-service-manager | Python 内核、服务管理器 |
| ghrah-core、ghrah-agent、ghrah-agentconf-client | 各提供一个服务包和一个界面包 |
| ghrah-observer | Observer 后端、Web 壳、Tauri 宿主源码，以及装配、导出和安装验收入口 |

### 本地演练

在已签名提交的发行仓根目录执行。使用支持 `git clone --revision` 的 Git、GnuPG、uv、独立 CPython 3.15.2、Node 26、pnpm 12、Bubblewrap、Rust、C 编译器、pkg-config、GTK 3、WebKitGTK 4.1 和 libsoup 3。封装还需要 dpkg-deb、rpmbuild、bsdtar、makepkg、pacman、fakeroot 和 zstd。使用普通用户构建，先确认 pacman 本地数据库已初始化。预热各仓构建约束、工具链依赖、pytest 9.2.0、四个 Web 目录的 pnpm 缓存和 Observer 的 Cargo 缓存。非系统安装的开发库需设置 `PKG_CONFIG_PATH`、`LIBRARY_PATH`、`LD_LIBRARY_PATH` 和 `CARGO_HOME`。

```sh
bash scripts/simulate-nightly.sh "$REPOS" "$WHEELS" "$OUT"
```

- `REPOS` 下按上表的八个仓库名放置本地 Git 仓库或指向它们的链接。命令只从本地读取 Git 对象，不包含任何未提交的改动。无需原源码仓、旧整包、已组装的组件包或远端凭证。
- `WHEELS` 是通过上述摘要核对的第三方 wheel 目录。`OUT` 必须尚不存在。演练从发行仓当前 HEAD 另建干净检出，每次使用新目录。运行期间须能使用本机回环和桌面端口 4112。具备 Linux 用户命名空间时可在仅启用回环的网络环境中执行。
- 本地和托管均调用[同一作业脚本](.github/actions/nightly/run.sh)。本地使用已有工具和缓存，跳过托管机器的安装、联网预热和附件上传。检查 `$OUT/run.log`、`$OUT/summary.md` 和 `$OUT/checkout/.build/nightly/nightly.json`。同目录的 `candidate/` 保留原始制包回执、索引、运行计划和 Linux 的 DEB、RPM、Arch 三种系统包，仅供受控验收。

若要在本机模拟公开主线，先在一个独立的新目录中准备八个只含 `main` 的 Git 镜像，再将它作为 `REPOS`。下列步骤只在准备镜像时联网。要单独复建修订 31，在能取回历史提交的本地仓集合上给演练命令加 `NIGHTLY_MODE=r31`。

```sh
mkdir "$MIRRORS"
for repo in mei ghrah-toolchain ghrah-kernel ghrah-service-manager ghrah-core ghrah-observer ghrah-agent ghrah-agentconf-client
do
  git clone --bare --single-branch --no-tags --depth=1 --branch main \
    "https://github.com/ghrah-org/$repo.git" "$MIRRORS/$repo" || exit 1
done
bash scripts/simulate-nightly.sh "$MIRRORS" "$WHEELS" "$REMOTE_OUT"
```

[构建脚本](scripts/split_build.py)逐仓验签，对十个成员逐个调用所属仓的 mei 配方，检查制包回执中的源码和配方提交，再与修订 31 及已验收批次的包身份、归档摘要核对。新修订按本批实际交付生成组合锁，额外工作区资源须在发行仓允许的清单中。只要有一个提供方缺失、重复、同号异包或依赖无法共同安装，就停止本批。通过后从空根重放索引，编译宿主，在本批工作目录下分配临时空间，验证冷安装、启动、重复安装、重启、桌面更新中断恢复以及[回环模型首聊](tests/verify_nightly_chat.py)。不使用真实模型密钥。

### 在 Windows 或 Linux 本机复建十个组件包

在发行仓根目录运行 [原生制包入口](scripts/native_recipes.py)。它只生成本机的组件归档和回执，不建源、不安装、不发布。正式 Nightly 仍按下一节装配 Windows 整包。

准备独立的 Python 3.15.2 环境，安装同批已核验的 mei wheel 和工具依赖。先验签来源提交，再将[配方映射](.github/nightly.toml)中的六仓按仓名放在同一目录下。每个检出须干净且已声明双目标。将六个仓名到完整提交哈希的 JSON 映射保存为 `commits.json`，例如其中一项为 `"ghrah-core": "<40 位提交哈希>"`。脚本检查固定提交和工作树，签名验证由取源方负责。

Windows 使用普通权限交互会话、本地短路径和可用临时盘符。检出时用 `git -c core.autocrlf=false clone …` 保留提交换行。将独立工具目录放在 PATH 前面，目录中需有带运行库的 `python3.15.exe`、`uv.exe`、`node.exe` 和 `pnpm.exe`。已验证的版本分别为 3.15.2、0.13.9、26.13.1 和 12.21.0。使用 MXC 1.3.0 官方 x64 执行器。以下 PowerShell 示例中 `$python` 指向装有 mei 的解释器，`$work` 指向本次工作目录。

```powershell
& $python -B -m scripts.native_recipes --target windows-x86_64 `
    --sources "$work\src" --commits "$work\commits.json" `
    --executor "$work\wxc-exec.exe" --cache "$work\cache" --prepare --out "$work\result"
if ($LASTEXITCODE -ne 0) { throw "原生制包失败" }
```

Linux x64 使用支持用户命名空间的 Bubblewrap 环境、独立的 `python3.15`、uv、Node 26、pnpm 12 及官方 `lxc-exec`。在装有 mei 的虚拟环境中执行。

```sh
python -B -m scripts.native_recipes --target linux-x86_64 \
    --sources "$work/src" --commits "$work/commits.json" \
    --executor "$work/lxc-exec" --cache "$work/cache" --prepare --out "$work/result"
```

首次指定 `--prepare`，用新缓存联网预热六份 Python 构建约束和四份前端锁。后续离线复建去掉该选项，复用相同平台的缓存。每次都选源码外的新输出目录。两轮均从提交经 MXC 离线制包并调用 `mei verify`，分别保留在 `first/<包名>/` 和 `repeat/<包名>/`。两轮回执及逐包原始摘要一致才写入 `verified.json`。每份 `build.json` 含工具版本、摘要和本机路径。不同平台的原生文件可能不同，同一身份下不能覆盖已发布归档。

### 同批构建 Windows x64

Linux 验收完成后，在刚生成的干净检出内运行[独立仓 Windows 构建](scripts/nightly_windows.py)。本地需要[Windows 构建环境](#windows-x64-整包)，其中 `WINDOWS_DEPS` 是绝对路径。Windows 主机只接收核对过的配方、可移植成员、工具和依赖。装配完成后在 Linux 交叉编译并制作 NSIS 安装器。

```sh
cd "$OUT/checkout"
py=$(uv python find --offline --system 3.15.2)
"$py" -B -m scripts.nightly_windows local --cache "$WINDOWS_DEPS" --ssh windows
```

检查 `.build/nightly/windows/windows.json` 中的两平台摘要和 `.build/nightly/candidate/windows-x86_64/` 中的整包。Windows 使用本批独立 Observer 的安装脚本、运行时和宿主。核对十个成员、启动顺序、索引、依赖和宿主来源后才生成双平台回执。原地升级和中文错误提示另用实机验证。

### 启用托管调度前

先确认 mei 和工具链的签名主线支持[开发引导包](#维护者制作和验收引导包)所需的命令。每次主线 Linux 验收还会生成 `devkit/ghrah-dev.pyz` 和 `devkit/SHA256SUMS`，作为独立 Actions 制品保留 14 天。请按开发工具的公开范围审核这两个文件，即使本次不分发桌面安装器。

默认关闭托管作业。所有锁定提交和允许公开的元数据需先完成合规核对，并能从 `ghrah-org` 各公开仓按 SHA 取回。将工作流合入发行仓默认分支且把仓库变量 `GHRAH_NIGHTLY_ENABLED` 设为 `true` 后，才在主线接受手动运行及每天 UTC 19:39（北京时间次日 03:39）的调度。运行号和尝试次数共同标识一批。Linux 作业上传 `nightly.json`，Windows 封装作业上传 `windows.json`，两份回执均保留 14 天。两平台都通过才计作成功。草稿和公开分发默认都关闭，未请求分发时不上传安装器。Nightly 不更新软件源和产品站。

托管的三个作业通过 Actions 临时传递 `inputs.zip` 和 `result.zip`，各作业按运行号、尝试次数和 SHA-256 校验交接。独立清理作业无源码检出，只删除当前运行的两类临时附件并检查结果。临时附件包含组件、依赖和原生运行时，清理前有下载权限的用户可取得。清理未完成时保留期为 1 天。重跑请选全部作业，按首次快照重新生成交接文件。

[批次记录](scripts/nightly_history.py)保留已验收的包名、版本、修订与摘要。相同组合复用修订，新组合按距 2026 年元旦 UTC 的秒数分配递增修订，托管取偶数，本地取奇数。Nightly Linux 包单独使用本批递增序号 `serial`，记为 `linux_revision`。即使同一天只有宿主发生变化，也能区分两个安装包。发行仓同一检出的本地作业通过 `flock` 串行，共用 `.build/nightly-history/latest.json`。不同机器的本地记录互不共享，不要把本地候选直接并入发布源。

托管作业读取上一次成功运行的累计记录，首次选源后立即按运行号和发行提交单独缓存冻结回执，回读比对后再制包。重跑全部作业时只接受精确命中的首次快照，独立于可能被清除的运行附件。缓存可能被逐出，缺失时请发起新运行。无法取得已有记录、首次快照不完整或来源不符时停止。附件留存期内应归档成功回执，超过留存期后需要先恢复验收记录。要取最新主线请发起新运行。

日期标签发布仍使用原三平台构建流程。历史修订 9 可继续用 `python -m scripts.compare_delivery "$out" ghrah-agent "$DELIVERY" "$RECEIPT_SHA256"` 核对独立交付。

### Nightly 草稿与公开预发布

[发布工作流](.github/workflows/nightly-publish.yml)由同仓 `main` 的 [Nightly](.github/workflows/nightly.yml) 清理作业在三项验收通过后显式调度。下游等待上游成功结束，按 GitHub 运行记录核对工作流、提交、运行号和尝试次数，再按两份回执核对分发模式。构建、公开和日期版本是三个独立决定。操作前先确认本批安装器、许可材料和[发行说明模板](.github/release/nightly.md)适合公开。公开仓的 Actions 临时附件在清理前可由具备下载权限的用户获取，包括仅草稿演练时。

| 仓库变量和手动选项 | 结果 |
| --- | --- |
| `GHRAH_NIGHTLY_ENABLED` 未设为 `true` | 不构建 |
| 只启用构建 | 保留两份验收回执，不交接安装器 |
| `GHRAH_NIGHTLY_DRAFT_ENABLED=true` 且手动勾选 `draft_only` | 只创建草稿，回读八件并确认未创建标签。定时任务忽略草稿开关 |
| `GHRAH_NIGHTLY_PUBLISH_ENABLED=true` 且定时触发或手动勾选 `publish` | 全批通过时公开预发布 |
| 手动未勾选任何模式 | 只构建，即使两个开关均已开启 |

手动同时勾选两项或所选开关未启用时停止。只演练草稿时保持公开开关关闭，运行 `gh workflow run nightly.yml --ref main -f draft_only=true`。下游重新检查所选开关，交接参数无法扩大冻结范围。

预发布标签是 `nightly-YYYY.MM.DD.运行序号`，日期取冻结的北京时间，序号取上游 `run_number`，标签指向上游发行提交。用 `gh workflow run nightly.yml --ref main` 发起新批次。暂停分发时关闭对应开关，同时检查并按需取消已开始的发布作业。不要把已公开标签移到其他提交。

[交接校验](scripts/nightly_release.py)检查两份回执和四件原始文件，验证来源、尝试次数、文件名、大小、SHA-256 及运行计划身份，生成并复核四份同名摘要。[发布程序](scripts/nightly_publish.py)按上一份公开 Nightly 的记录生成变化说明，先上传草稿并核对八件。草稿模式下载比对后结束。仅公开模式可以转公开并复核下载。发布作业只运行默认分支代码。发布完成后清理本轮安装器交接件。发布失败保留交接件最多 1 天，原有构建回执仍保留 14 天。

- 上传中断或公开后复核失败时，优先重跑发布工作流的失败作业。同名草稿只补齐缺件，已完成的同批可用两份回执和远端附件重新核验。遇到冲突、较新批次已经公开、原件已丢失或草稿内容不符时停止，检查原件并按需发起新批次。
- 构建环节失败时重跑全部构建作业。重试沿用首次冻结的来源、日期、序号和标签，不得从关闭或仅草稿升级到公开。有新组件或要从草稿转到正式 Nightly 时发起新运行。
- 核对目标状态为草稿或同名 Pre-release，并检查四个安装器和四份校验文件、可读正文及可复核摘要。检查上游只剩两份回执，日期版本和 Latest 未改变。GitHub 自动提供的源码下载不计入项目上传件。

## 按日期发布

[构建工作流](.github/workflows/package-release.yml) 在 `main` 上从源码构建和验收。[发布工作流](.github/workflows/publish.yml) 只在新建日期标签时运行。标签必须指向已经通过构建的同一提交。两次工作流之间通过 GitHub Actions 中的 `release` 制品传递原始文件，保留 14 天。

1. 更新[来源锁](locks/linux-x86_64.toml)、两平台的 wheel 清单和日期清单，同步构建工作流中的 `RELEASE_DATE`。参考 [2026.12.28 清单](.github/release/2026.12.28.json)和[发行说明](.github/release/2026.12.28.md)。每个成员按版本、修订的顺序列出。
2. 签名提交并推送到 `main`。工作流检出来源锁中的三个提交，用[受信公钥](.github/release/sources.asc)验签，按上游锁下载并核对依赖。上游工作树保持干净。组件修订由发行仓单独记录。
3. 检查三个平台的构建和验收结果。Linux 验证冷安装、启动和重复安装。Windows 机器离线装配运行环境，Linux 机器交叉编译宿主并生成 NSIS 安装器。macOS 机器构建双架构宿主并校验系统库及临时签名。汇总作业核对来源、成员和文件摘要，将三种 Linux 包、Windows 安装器、macOS ZIP、五个校验文件和 `release.json` 作为一批交付。
4. 确认所需的实机验收已经完成，在通过构建的提交上签名并推送日期标签。下列命令将触发公开预发布。

```sh
tag=2026.12.28
git tag -s "$tag" -m "九夏 ghrah $tag"
git push origin "refs/tags/$tag"
```

发布作业再次核对日期、提交、清单和文件摘要，创建同名草稿并上传文件。GitHub 返回的十一个附件摘要全部匹配后才公开。上传中断时可重试失败的作业，只补充缺失的文件。已有附件不匹配、版本已公开或标签移动时停止发布。

## 本地构建

在发行仓根目录执行。三个仓库参数指定本地 Git 对象来源，脚本按[来源锁](locks/linux-x86_64.toml)独立检出并验签。提供方工作树中的改动不会进入构建。输出目录必须尚不存在。

准备 uv 管理的独立 CPython 3.15.2、支持 `clone --revision` 的 Git、签名公钥、Bash、Bubblewrap、jq、Node 26、pnpm 12、Rust、C 编译器、pkg-config、GTK 3、WebKitGTK 4.1 和 libsoup 3。构建使用本机预热的 uv、pnpm、Cargo 离线缓存。另需提供[运行依赖清单](locks/linux-x86_64.sha256)列出的 48 个 Linux wheel，名称与摘要必须匹配。

```sh
out=dist/ghrah-0.3.0-alpha.1-r9
uv run --no-project --offline --python 3.15.2 python scripts/build.py \
  --monorepo "$MONOREPO" --mei "$MEI" --toolchain "$TOOLCHAIN" \
  --wheels "$WHEELS" --out "$out"
```

将四个变量设为对应仓库和 wheel 目录的路径。以普通用户执行打包。Ubuntu 24.04 的构建工具包括 `dpkg-dev rpm libarchive-tools makepkg pacman-package-manager fakeroot file debugedit zstd`，在新建的 Ubuntu 构建机上首次通过系统的 pacman 初始化本地数据库，见[工作流](.github/actions/linux/action.yml)。不需要导入 Arch 软件源。打包与运行均使用系统的 WebKitGTK 4.1，禁止携带浏览器引擎、辅助进程和配套私有库。

[封装工具](scripts/linux_packages.py)读取 Observer 的 `portable/` 和 `checksums.json`。也可在刚导出的目录上单独运行 `python3 scripts/linux_packages.py 路径 --version 2026.12.28`。日期来自常规构建的 `RELEASE_DATE` 或 Nightly 冻结的北京时间，日期构建和单独封装使用运行计划的主版修订，Nightly 使用本批 Linux 包修订。DEB 和 RPM 共用文件树，Arch 使用同一份 DEB 的数据区。三种包解开后逐文件比较内容、权限和相对链接。发布前须在各目标系统实装、启动、验证升级和卸载重装。正式构建仍需完成许可、签名和来源核对，不能把 Nightly 试验件直接改名发布。

输出中，`runtime/index` 含主版组合和运行成员，`admin` 单独存放两个管理包。`tools` 和 `wheels` 分别提供引导工具和运行依赖。`candidate.json` 记录来源、工具和交付文件摘要。`linux-x86_64/` 下有三种原生包、校验文件、[本地 Arch 配方](packaging/arch/README.md)和供验收使用的程序目录。

## 第一次安装 Linux 开发桌面

从[主线 Nightly](https://github.com/ghrah-org/ghrah/actions/workflows/nightly.yml)的成功运行中查找 `nightly-devkit-linux-运行号-尝试次数`。支持此项的批次会在 Actions 的 Artifacts 下保留 14 天，登录后下载并解压。历史批次没有此项时请使用维护者交付的受信引导包。开发制品与桌面安装器分开保存，公开 Nightly 和日期版的安装器清单不变。

使用受信的开发者引导包 `ghrah-dev.pyz`。宿主需要 Linux x86_64 GNU、Python 3.11 或更新版本、Git、GnuPG、curl 和可用的用户命名空间。当前公开基线的 mei 还需要 Bubblewrap。无需预装 ghrah、mei、Python 3.15、Node、pnpm 或 MXC。首次使用要能访问 GitHub、PyPI、Node 和 npm 的下载服务。以普通用户操作。

把引导包和从可信渠道取得的 `SHA256SUMS` 放在同一目录。以下命令安装默认环境并打开开发桌面。

```sh
sha256sum -c SHA256SUMS
python3 -IS ghrah-dev.pyz
export PATH="$HOME/.local/bin:$PATH"
ghrah-dev start
```

如果用户命令目录已经在 PATH 中，可以省略 export。引导器不改写 shell 启动文件，也不替换已有的其他 `ghrah-dev`。桌面安装后初始为停机状态。打开 start 给出的回环地址。首次安装会下载较大的官方 MXC 多平台归档，工具校验后仅解出所需的 Linux 执行器。

例如检出模型与 MCP 设置仓，编辑页面或服务后执行部署。

```sh
git clone https://github.com/ghrah-org/ghrah-agentconf-client.git
cd ghrah-agentconf-client
# 保存源码修改后
ghrah-dev deploy
```

这条命令自动识别两个输出，仅发布有变化的成员。运行中的开发桌面会短暂停机再启动，请使用新地址。停机时部署会保持停机。可用 `ghrah-dev status` 查询，用 `ghrah-dev stop` 停机。没有实际改动时重复部署不会分配新修订。

### 目录与恢复

- [引导器](scripts/dev_bootstrap.py)按引导包摘要把独立的工具、Python 和受信发行脚本安装到用户数据目录的 `ghrah/devkits` 下。下载缓存单独放在用户缓存目录的 `ghrah/devkit`。同一个包可重试，已完成的环境不会被重建。更换不同版本引导包时不自动接管旧入口。
- 工具链调用 `env init --from-github`，使用随包公钥验签发行仓和八个来源仓的主线提交。运行源、管理索引、构建报告、锁定的运行 wheel、独立 mei 和 trial 实例保存在 `ghrah/dev/default`。工具链自身和通过公开主线建出的管理包可以处于不同版本。
- 联网预热与离线制包分开。按已验签的依赖锁下载并校验 wheel，将 uv 和 pnpm 构建缓存写入 `ghrah/dev-cache/<环境 ID>`，与后续 deploy 共用。新增依赖或清空构建缓存后需重新预热相应依赖。源码部署不要求日用实例或用户的原有缓存。

### 维护者制作和验收引导包

主线构建由 [Nightly 入口](.github/actions/nightly/run.sh)在制包后使用同批的管理工具环境跑测试。[开发包构建程序](scripts/nightly_devkit.py)核对候选回执、发行仓和工具提交，检查 `env init --from-github`、`env deploy` 和开发修订能力。复用 `candidate/tools` 的两个 wheel 和带哈希的依赖清单，避免重复构建。历史 r31 演练保留原有工具，不产出引导包。启用前应先让受信主线包含兼容的 mei 和 ghrah-toolchain，缺少开发命令会中止本次主线验收。

同一尝试的 `nightly-linux-运行号-尝试次数` 中，`nightly.json` 的 `devkit` 字段记录文件名、大小、SHA-256 和三项输入摘要。上传前核对包内原件及外层摘要，在解压目录运行 `jq -er '.devkit.sha256 + "  ghrah-dev.pyz"' nightly.json | sha256sum -c -` 可再核。即使不分发桌面安装器也保留开发制品。安装引导包时会重新验签当前主线，初装基线以环境中的 `sources/project/build-report.json` 为准。

在受信发行仓下使用工具链开发环境中的 Python 3.15.2、platformdirs 4.14.5 和 uv。显式传入包含开发修订与开发环境命令的两个源码根。使用新的输出目录。制包会带入当前工作树，分发前应从审核过的干净检出复建并公布可信摘要。

```sh
python -IB scripts/make_devkit.py --toolchain "$TOOLCHAIN" --mei "$MEI" --out dist/devkit/ghrah-dev.pyz
(cd dist/devkit && sha256sum ghrah-dev.pyz > SHA256SUMS)
python3 -IS tests/verify_dev_bootstrap.py dist/devkit/ghrah-dev.pyz
```

[验收器](tests/verify_dev_bootstrap.py)使用新的临时 HOME、干净 PATH 和独立的 GitHub 设置仓检出。只有临时源码会被写入测试标记。验证首装、双包换代、接口回读及重复部署，最后停止测试桌面。

## 维护本地累计软件源

在发行仓根目录使用 Python 3.15.2，环境中预装 `mei==0.1.0a4` 和 `ghrah-toolchain==0.3.0a7`。以下命令用同一个解释器运行。本地源接收受信文件，只提供主版运行包。工具、解释器、原生依赖和宿主另行准备。用独立目录分别保存已验收的基线和项目开发源。不要写入旧 ZIP 源或直接修改已发布文件。

### 从 Windows 原生十包建立离线开发源

在 Windows x64 普通用户的 PowerShell 中，使用 Python 3.15.2、uv 和同批已验签工具。工具链须含 `repo create --from-native`。先按[本机复建](#在-windows-或-linux-本机复建十个组件包)生成两轮提交包，将其输出目录设为 `$inputs\native`。保留六仓干净检出、原有缓存和执行器。不要把开发包登记成正式修订。

| 输入 | 约定 |
| --- | --- |
| `$inputs\native` | 复建入口的 `verified.json` 和 `first\包名\` 下的提交回执及原始归档 |
| `$inputs\tools` | 与当前环境相同的 mei 和 ghrah-toolchain wheel，每种各一份 |
| `$inputs\mei\ghrah\recipe.toml`、`$inputs\ghrah-toolchain\ghrah\recipe.toml` | 与工具 wheel 同源的两份管理包声明 |
| `$work\sources.json` | 在受信取源端验签后记录的仓名到完整提交哈希的映射。含 `ghrah`、六个组件仓、`mei` 和 `ghrah-toolchain` |
| `$deps` | 按 [Windows 依赖锁](locks/windows-x86_64.sha256)保存的 `wheels\` 和 `tool-deps\`，与制包缓存分开 |

在发行仓根目录执行。将 `$revision` 设为已选择的组合基线修订，`$adminRevision` 设为本次两个管理包独立分配的未用修订。下例创建独立客户端，所有制包和求解均使用已备齐的本机输入。冻结只记录本批已核对的输入。若跨机移交，在取源端生成清单，接收端使用独立取得的摘要，不能从待验目录重新生成摘要作为信任依据。

```powershell
$env:MEI_HOME = "$work\client"
$env:UV_OFFLINE = "1"
python -B -m scripts.native_source develop --inputs $inputs --sources "$work\src" `
    --executor "$work\wxc-exec.exe" --cache "$work\cache"
if ($LASTEXITCODE) { throw "开发快照复核失败" }
$pin = python -B -m scripts.native_source freeze --inputs $inputs --commits "$work\sources.json" `
    --revision $revision --admin-revision $adminRevision
if ($LASTEXITCODE) { throw "冻结失败" }
ghrah repo create w2 --builder $PWD --from-native $inputs --input-sha256 $pin `
    --wheels $deps --at "$work\source"
if ($LASTEXITCODE) { throw "建源失败" }
mei sync w2 --select ghrah
if ($LASTEXITCODE) { throw "同步失败" }
python -B -m scripts.native_source replay --source "$work\source"
if ($LASTEXITCODE) { throw "空根重放失败" }
```

`develop` 将开发快照写到新的 `dev\`，逐包比对提交、选区、构建动作、工具摘要和完整包记录，仅排除开发序号。建源时从七个成员 wheel（含 Observer 客户端）重新求解 Windows 依赖。运行源含十个开发包和一个精确组合，均为 `dev.1`。管理工具在 `admin\` 下单独建索引。包和执行目标为 `windows-x86_64`，运行计划目标为 `windows-amd64`。新目录通过空根重放和管理包核验后才登记。比较 `build-report.json` 中的 `verified.plan_sha256` 与首次独立重放的 `plan_sha256`。

Windows 的目录源读写按同一目录标识互斥。活动 `index.json` 最后切换，文件被占用时应先解除占用再重试。保留历史和按摘要存放的原件。测试请在独立客户端设置 `GHRAH_WINDOWS_SOURCE` 指向新源，运行 `python -B -m unittest discover -s tests -p test_native_source.py -v`，故障用例只操作临时副本。

### 从 Windows 本地源迭代设置双包

在普通权限 PowerShell 中用同批工具链的 `ghrah env init --env-dir $dev --from-repo "$work\source" --wheels "$deps\wheels" --builder $builder` 导入。这里 `$dev` 是独立的开发目录，`$builder` 指向本发行仓。安装和制包分别准备运行 wheel 与构建缓存。按工具链 README 中的「Windows 设置双包」准备原生工具和缓存。预热目标是 `%LOCALAPPDATA%\ghrah\Cache\dev-cache\<环境 ID>` 下的 `uv`、`pnpm\store` 和 `pnpm\meta`。原生十包初建的工作缓存布局不同，保留原目录供复验。

在 `ghrah-agentconf-client` 仓根运行 `ghrah env deploy --env-dir $dev --dry-run` 预览，去掉 `--dry-run` 后按[配方映射](.github/nightly.toml)分别构建服务和页面。[派生脚本](scripts/repo_derive.py)核对带动作的 Windows 构建回执中的宿主、目标与官方 MXC 执行器，按包内容决定是否升开发修订。默认读取开发目录的 `tools\Scripts\wxc-exec.exe`，可给部署或发布命令传入 `--wxc-exec` 绝对路径。只改页面时服务和其余八个成员应保留原锁。发布仅写开发目录的项目源。

单独执行 `ghrah env publish --env-dir $dev --json` 后保存 `data.publication.profile.sha256`。在新终端用同一环境查 `env status`，执行 `ghrah env update --env-dir $dev --profile-sha256 $hash` 应用或续办。源已推进时拒绝旧摘要，启动失败时保留日志和快照。

### 从 GitHub 主线直接建源

在 Linux x86_64 GNU 上使用带 `repo create` 的开发版工具链，在受信的发行仓根目录执行。建源程序与公钥取自 `--builder`，发行清单、依赖锁和制包源码取自 GitHub。每个仓库只选择一次 `main`，验签后按对应提交构建。运行环境需有 Git、GnuPG、curl、uv、Node、pnpm 和远端 mei 所需的配方隔离工具。开发版命令和远端制成的管理包可能处于不同提交。

```sh
export MEI_HOME="$(mktemp -d)"
unset MEI_ROOT MEI_INDEX
SOURCE="$MEI_HOME/repos/linux"
ghrah repo create linux --at "$SOURCE" --builder "$PWD" \
  --from-github ghrah-org/ghrah --include text-editor --json
python -m scripts.local_source list --source "$SOURCE"
mei sync linux --select ghrah --select text-editor
mei add ghrah -s --index "$SOURCE"
mei add ghrah text-editor -s --index "$SOURCE"
mei add mei ghrah-toolchain -s --index "$SOURCE/admin"
```

只需要主版时，去掉 `--include text-editor` 和消费命令中的编辑器请求。默认按锁获取第三方 wheel 并预热 uv、pnpm。已有预热缓存时可以加 `--wheels "$WHEELS"`，仍会重新拉取九夏源码。主版在空根重放，核对实际选择与组合锁。选装包只进入运行源索引，两个管理包单独放在 `admin/`，不会加入主版依赖。建源不编译原生桌面宿主或安装器，不生成正式 Nightly 成功回执。

新源在目标旁暂存，核验后移入指定路径，登记到当前 `MEI_HOME`。登记失败时保留已完成的目录，可核对 `build-report.json` 后用 `mei source add-directory linux "$SOURCE"` 补登记。已有名称和目录不覆盖。手工源可能保留同一包的多个历史修订，比较覆盖范围时按包 ID 和目标去重，新源的每份归档仍须能独立校验。已有完整批次也可走下文的导入流程。

### 接收第一批并登记

将 `SOURCE` 设为本机文件系统上的新目录，`BATCH` 指向含 `nightly.json` 和 `candidate/` 的 Linux 主线构建目录。`PIN` 是通过独立途径确认的成功验收回执 `nightly.json` 的完整 SHA-256。需保留 `candidate.json`、`locks/`、`receipts/` 和 `runtime/{index,release}/`。只拿到桌面安装器或仍为 pending 的回执时不能走此入口。

```sh
python -m scripts.local_source import --source "$SOURCE" --batch "$BATCH" --manifest-sha256 "$PIN"
python -m scripts.local_source list --source "$SOURCE"
python -m scripts.local_source list --source "$SOURCE" --json
```

首次试用可以改用固定样本。[样本表](tests/fixtures/local-source.json)固定单批索引和运行计划的原文摘要。下面的 `GHRAH_EDITOR_BATCHES` 由操作者显式提供，其中 `r21/` 和 `r22/` 各有 `index/` 与 `release/`。在空的测试源执行第一批导入，再用独立管理目录登记一次。

```sh
python -m scripts.local_source import --source "$SOURCE" --batch "$GHRAH_EDITOR_BATCHES/r21" --sample editor-21
export MEI_HOME="$(mktemp -d)"
unset MEI_INDEX MEI_ROOT
python -m mei source add-directory trial "$SOURCE" --target linux-x86_64-gnu
python -m mei source use trial
python -m mei sync trial --select ghrah --json
python -m scripts.local_source import --source "$SOURCE" --batch "$GHRAH_EDITOR_BATCHES/r22" --sample editor-22
python -m mei sync trial --select ghrah --json
python -m mei add ghrah --root-id ghrah -s --json
```

第二批只取组合和编辑器两个归档，共 9,886 字节，再次同步应为 0。查看 `data.sources.trial.transfer.archive_bytes`。本地目录的网络字节始终为 0。同步不切换实例，最后一条仅预览空根的包选择。

### 从本地源升级已有实例

在 Linux x86_64 GNU 上使用上文锁定的管理工具。准备好对应的 Python 3.15.2、uv 和本机 wheel 目录。这里使用工具链 0.3.0a7 的实例锁和内部暂存接口，升级工具版本时需复验锁内检查和恢复流程。更新范围是具名实例的主版运行包。独立安装的原生宿主、解释器和管理工具保持原样。

先把 `GHRAH_HOME` 设为**已有测试实例的父目录**，`MEI_HOME` 指向独立管理目录，`SOURCE` 指向核验过的累计源真实目录，`WHEELS` 指向对应运行依赖。以下示例的实例名为 `trial`。源要同时保留已装组合和目标组合的原包与原始计划。即使目标组合修订较高，也会拒绝任何成员降级或同号替换。只拿到已展开的安装目录时需向构建方索取原批次。

```sh
unset MEI_INDEX MEI_ROOT
export GHRAH_HOME MEI_HOME UV_OFFLINE=1 UV_NO_INDEX=1 UV_NO_CONFIG=1 UV_PYTHON_DOWNLOADS=never
export UV_FIND_LINKS="$WHEELS"
# 首次登记一次，已登记时跳过
python -m mei source add-directory trial "$SOURCE" --target linux-x86_64-gnu
ghrah distro status trial --json
python -m scripts.local_source list --source "$SOURCE"
PREVIEW="$(mktemp -d)/upgrade.json"
python -m scripts.local_source preview --source "$SOURCE" --instance trial --out "$PREVIEW"
```

默认选预览时的当前组合。指定历史目标可加 `--profile "$PROFILE_SHA"`，值取自列表的完整组合包摘要。预览在临时目录精确重放两代并检查原始计划，在实例、数据、快照、源和管理目录之外新建预览文件，不覆盖已有文件。核对当前代、目标、成员变化、缺件、停机及恢复条件。空间估算分别列出重放、数据副本和已占用的旧代，不含所有运行环境开销。预览仅供本人本机使用，文件内摘要用于检测意外修改，不能证明作者身份。

```sh
# 可单独补件并检查 transfer，apply 也会按相同清单补件
python -m scripts.local_source fetch --preview "$PREVIEW" --json
OP=trial-01
python -m scripts.local_source apply --preview "$PREVIEW" --operation "$OP"
```

同步只使用与真实路径和平台匹配的已登记源，不切换默认源。按两代原始锁的并集取件，缓存已有新版时也会补齐旧版。查看 `transfer.fetched`、`cache_hits`、`archive_bytes` 和 `network_bytes`。这几项记录 mei 的归档复制和网络传输，源内核验和临时重放还会读本机文件。

- `before-stop` 时旧实例仍在运行。保存工作后显式停机，再次提交同一预览和操作号。原本已经停机的实例可直接进入 `switched`。
- `unchanged` 或 `confirmed` 时已结束，无需再启动或确认。每次新升级换一个操作号。
- 预览有效期为 24 小时。进入切换前会复核源、撤回状态、原始计划、当前代、配置和数据目录身份。若已过期或发生变化，先查询未完成的操作，按需取消再重新预览。

```sh
# 仅在 before-stop 且已保存工作时执行
ghrah distro stop trial
python -m scripts.local_source apply --preview "$PREVIEW" --operation "$OP"
# 仅在 switched 后启动候选
ghrah distro start trial
ghrah distro status trial --json
ghrah distro local-update trial --operation "$OP" --json
```

等状态进入 `validating`，核对运行代等于预览的 `candidate.generation`、Observer 和已启用服务就绪、原业务数据可读，再执行 `ghrah distro local-update trial --operation "$OP" --confirm --json`。确认后 `last-good` 才指向新代。重复提交同号操作可复查结果。

**中断时先查状态**。用上面的 `local-update` 查询实际指针、阶段及快照位置，即使源已移走或预览过期也可查。指针仍在旧代时可用 `ghrah distro local-update trial --operation "$OP" --recover --json` 取消。若已切换，先保存工作、停止实例再用该命令恢复。兼容时恢复旧程序并验证启动，保留当前数据。无法证明旧版能读当前数据时会报错并记录 `manual`。保留两代、数据与快照，核对原因，勿直接覆盖数据。若决定继续候选，显式执行 `ghrah distro start trial --version "$CANDIDATE_GENERATION"` 后重新验证再确认。已确认的操作不能用恢复命令降级。

### 在离线交接目录复验升级

交接目录包含 `editor/`、`agentconf/` 两份双批源、`tools/` 管理工具及额外依赖、`wheels/` 运行依赖、`locks/`、验收脚本与 `SHA256SUMS`。只从可信介质接收，先通过独立渠道确认整个交接包摘要。宿主须预装 Linux x86_64 GNU、可用的 CPython 3.15.2 和 uv（验收使用 0.13.13）。本项验收通过 Observer 的本机接口读写测试项目，无需浏览器。保留独立的回环网络或确保 4112 端口空闲。

```sh
# 在已解包的 handoff/ 下执行
sha256sum -c SHA256SUMS
H="$PWD"
WORK="$(mktemp -d)"
export UV_OFFLINE=1 UV_NO_INDEX=1 UV_NO_CONFIG=1 UV_PYTHON_DOWNLOADS=never
export UV_CACHE_DIR="$WORK/cache" UV_LINK_MODE=copy PYTHONDONTWRITEBYTECODE=1
uv venv --python 3.15.2 "$WORK/env"
P="$WORK/env/bin/python"
uv pip install --python "$P" --require-hashes --find-links "$H/tools/deps" --find-links "$H/wheels" -r "$H/tools/requirements.txt"
uv pip install --python "$P" --no-deps "$H"/tools/*.whl
uv pip check --python "$P"
"$P" -m tests.verify_local_source_upgrade --handoff "$H" --source editor --out "$WORK/editor"
"$P" -m tests.verify_local_source_upgrade --handoff "$H" --source agentconf --out "$WORK/agentconf"
```

两次测试各自从全新的用户、包根和实例目录起步。在临时副本上先启用基线历史索引，安装并启动，随后原子启用第二批索引，原介质不变。脚本保留各阶段回执及实例，最后停止测试服务。查看 `verified.json`、`client-fetch.json`、`new-only-fetch.json` 和操作回执。若系统支持非特权用户与网络命名空间，可将每条验收命令分别放入 `unshare --user --map-root-user --net` 创建的独立环境中，先执行 `ip link set lo up`，无需关闭其他桌面。发行仓的单测可另设 `GHRAH_LOCAL_HANDOFF` 指向该交接目录以验证撤回和配置漂移。

### 并行验证日用桌面和开发桌面

在本仓用已安装 `ghrah_toolchain.dev_runtime` 和 mei 的 Python 3.15 运行。准备两个可独立安装的本机目录源、配套离线 wheel 和一个已运行且已初始化模型设置的日用 Observer。确认 `DAILY` 是该实例回执里的回环地址。验收期间请勿编辑日用配置或项目，以便前后比较。

```sh
"$P" -IB tests/verify_dev_isolation.py --daily-url "$DAILY" \
  --index "$BASE_SOURCE" --next-index "$NEXT_SOURCE" --wheels "$WHEELS" \
  --playwright "$PW"
```

`PW` 为已安装的 `@playwright/test` 模块目录。省略 `--playwright` 可只验证服务与存储，省略 `--next-index` 可跳过换代。脚本只查询日用实例的模型、MCP 和项目列表，浏览器用两个新上下文打开桌面。所有样本写入、停机、换代、快照恢复均限于新建的临时实例。脚本退出后清理试验目录，日用实例由原启动方管理。

开发桌面按同一 mei 快照装配独立的 `ghrah-trial`，包含本机目录保护配置，不能作为发行组合发布。Observer 绑定动态回环端口，每次启动后重新读取地址。工作区挂载关系随项目库恢复，工作区内的用户文件独立保留。验收不执行真实模型请求或远端 MCP 调用。

### 复验桌面的模型与 MCP 设置升级

带 `inputs/` 的扩展交接包可独立重建三个开发源。先按上一节核对交接目录并创建管理环境。本次原型锁定 Linux Nightly 第 7 批主版修订 62345298，基线来自已核验的发行回执、十个原始成员归档、装配声明和依赖锁。复建组合归档必须命中发行回执中的原摘要，空根复装的运行计划须逐字节等于桌面计划。缺包时停止。其他发行批次不能直接使用这组样本。

| 目录源 | 组合修订 | 变化 | 缓存只有旧代时复制 |
| --- | --- | --- | --- |
| `desktop-web` | 62345298 → 62710001 | 设置页 4 → 5，服务仍为 4，手填模型 | 38,808 字节 |
| `desktop-settings` | 62345298 → 62710002 | 设置页和服务均 4 → 5，支持获取模型 | 64,068 字节 |
| `desktop-editor` | 62710003 → 62710004 | 在完整桌面成员之外选装编辑器，编辑器 1 → 2 | 9,904 字节 |

每个目录源独立从自己的第一批升级。控制组 `agentconf-web`、`agentconf` 使用更早的设置基线，`editor` 使用编辑器 21、22。不要混合这些源的历史。开发组合仅供隔离试用，不改变 Nightly 成员或正式渠道。

从扩展交接包根目录执行以下命令。浏览器验收另需 Node 26、已安装的 `@playwright/test` 1.64.1 及配套 Chromium，`PW` 指向该模块目录。Chromium 默认读取 Linux 用户的 Playwright 缓存，也可显式设置 `PLAYWRIGHT_BROWSERS_PATH`。运行时首选仅开放回环接口的独立网络。下面的验收入口总是新建目录并停止试验服务，不能将其指向个人实例。

```sh
"$P" -m tests.build_desktop_samples --inputs "$H/inputs" --out "$WORK/rebuilt"
"$P" -m tests.verify_local_source_upgrade --handoff "$H" --source desktop-web \
  --playwright "$PW" --out "$WORK/web"
"$P" -m tests.verify_local_source_upgrade --handoff "$H" --source desktop-settings \
  --playwright "$PW" --out "$WORK/settings"
"$P" -m tests.verify_local_source_upgrade --handoff "$H" --source desktop-editor \
  --playwright "$PW" --out "$WORK/editor-new"
```

如本机已安装匹配的整包，可给前两种设置场景加 `--media /opt/ghrah-desktop` 并换一个全新输出目录。脚本会在隔离的 `XDG_DATA_HOME` 中用随包 `runtime.py` 安装及启动旧代，使用交接包工具链换代并确认，再从整包入口重新打开。该场景的回执在输出目录的 `ghrah-observer-desktop/state/`。浏览器访问运行中的 Observer，未启动原生窗口。省略 `--playwright` 只验证运行代和项目，不能证明设置保留。

对照 `browser-baseline.json`、`browser-restored.json`、`browser-candidate.json` 和 `browser-restarted.json`。脚本逐项核对供应商、端点、MCP 身份及服务 ID 和修订，确认认证绑定、脱敏显示和 SDK 中虚构凭据的原值。新版模型发现通过浏览器路由交给候选安装代的服务代码，仅替换上游读取，未调用真实厂商。其余设置请求均走真实 Observer。编辑器场景检查两种换行的格式提示和测试副本原始字节。

**保留桌面专用 HOME。** 该发行版在 `state/home/.agentconf/config.db` 保存模型和 MCP 设置，所有项目共用。切换安装代会沿用它。实例的停机快照只覆盖实例数据目录，没有包含这份配置库。不能依赖实例回退还原之后修改的配置。若设置服务已经启动且旧版读取能力无法确认，工具链会进入 `manual`，按前述恢复步骤核对。

`inputs/updates/` 里的配方回执副本删除了构建机的工具路径，`original_receipt_sha256` 保留原回执摘要。复建器另行固定副本摘要。可在 `src/` 查看两个编辑器修订和新版设置模块的源码，在 `releases/<组合摘要>/origin.json` 查看派生来源。脚本使用已交付的成员归档复建组合，无需重新编译这些组件。

### 更新项目开发源

#### 一条命令从工作树派生

已用工具链初始化独立开发桌面时，可在组件仓运行 `ghrah env deploy`。只想发布到该环境的 project 目录源时用 `ghrah env publish`，之后用 `ghrah env update` 升级。加 `--dry-run` 可先检查。试验模式按[同仓配方映射](.github/nightly.toml)选择成员，允许同版本配方提前声明下一正式修订。此时沿用源内正式基线分配开发号，在回执中保留 `recipe_revision`，原配方保持不变。下面的按名源操作仍使用严格基线。

使用支持开发修订的 mei 和工具链，按上文建立并登记独立的项目源。在发行仓根目录设置 `GHRAH_REPO_BUILDER`，也可在命令中传入 `--builder`。设置模块示例使用 `settings` 源。命令通过本机 MXC 离线执行受信源码中的构建动作。默认在 PATH 中查找 `lxc-exec`，也可通过 `--lxc-exec` 指定绝对路径。

```sh
export GHRAH_REPO_BUILDER="$PWD"
ghrah repo derive settings --component "$SETTINGS" --package agentconf-settings-web --dry-run
ghrah repo derive settings --component "$SETTINGS" \
  --package agentconf-settings-web --package ghrah-agentconf-client --json
```

- 目标由 `MEI_HOME` 中登记的名称确定。仅支持 Linux x86_64 GNU 上本仓维护的 unstable 目录源。默认基线是活动索引实际选择的组合。可用 `--base` 指定预期父组合完整摘要。源中必须已有该成员，配方的版本、正式修订、目标均须与成员锁相同。
- 点名的包要属于[同一个组件仓](.github/nightly.toml)，每个入口输出一个包。省略包名时只使用指定的工程根或配方文件，例如 `--component "$SETTINGS/web"`。先核对全部入口，再开始制包。没有自动扫描其他项目。
- `--dry-run` 只读检查基线和配方，显示拟分配的序号。正式执行时，组合和各成员分别取同版本、正式修订和目标下的历史最大开发序号加一，撤回记录也占号。比较包元数据和文件表摘要时忽略新分配的开发序号。未变成员保持原锁，全部未变时不追加历史。
- 制包期间不持有源写锁，提交时在写锁内复查原始索引摘要。基线或索引变化时拒绝本次写入，重新预览后再试。新组合经空根重放和完整计划核对后才替换活动索引。不会修改原配方、默认源或已安装实例。
- JSON 中 `data.profile.sha256` 是组合包摘要，另有 `data.index_sha256` 与 `data.plan_sha256`。将组合包摘要赋给 `PROFILE`，即可用 `ghrah distro local-update trial --from-repo settings --profile-sha256 "$PROFILE" --json` 从本地源预览已装实例。采用候选另加 `--operation "$OP"`。需要同步缓存和单独补件时仍可使用[已有实例升级流程](#从本地源升级已有实例)。

#### 从已有制包回执派生

在独立的项目源中导入基线。将 `BASE` 设为 `list --json` 中的 `default` 组合包完整摘要。以已安装的桌面为基线时，先核对该组合的 `plan_sha256` 与实例 `current/runtime-plan.json` 的 SHA-256。若不同，请使用与该桌面计划匹配的源副本。每个变化的成员给一组 `--replace`，依次传入单包构建回执和预先确认的回执摘要。支持 mei 的 `build.json` 和同级 `archives/` 目录，也支持早期将归档与回执并排存放的交接格式。原声明和运行依赖锁不变。新增成员或更改依赖锁时应重新走发行构建。

**工作树开发组合**需要同时使用支持开发修订的 mei、ghrah-toolchain 和本仓脚本。旧管理工具无法读取开发源和含开发历史的安装库。使用源码联调时，在带有工具链依赖的 Python 3.15 环境里显式指定两仓的 `src` 目录。以下命令在发行仓根目录运行，`SETTINGS` 是设置模块源码根，`WORK` 是源码之外的新输出目录。

```sh
export PYTHONPATH="$MEI_SRC:$TOOLCHAIN_SRC"
python -m mei recipe build "$SETTINGS/web" --target linux-x86_64 --development --development-revision 1 --out "$WORK/web"
python -m mei recipe build "$SETTINGS" --target linux-x86_64 --development --development-revision 1 --out "$WORK/service"
python -m scripts.local_source derive --source "$SOURCE" --base "$BASE" \
  --development-revision 1 \
  --replace "$WORK/web/build.json" "$WEB_SHA256" \
  --replace "$WORK/service/build.json" "$SERVICE_SHA256" --json
python -m scripts.local_source list --source "$SOURCE" --json
```

`WEB_SHA256` 和 `SERVICE_SHA256` 分别取两份 `build.json` 的摘要，可在制包时加 `--json` 读取 `data.build.receipt_sha256`。派生时 `--development-revision N` 沿用基线组合的版本与正式修订。序号由调用方指定，范围为 1 至 2147483647。下一轮使用新组合的摘要作为 `BASE`，给组合及改动的成员分别选择递增序号。只替换一个成员时只传一组 `--replace`，例如组合 `r7-dev.2` 可以同时锁定页面 `r5-dev.2` 和服务 `r5-dev.1`。工作树快照必须带开发序号。原包摘要、包记录和回执中的序号须一致。

**提交构建**沿用 `--revision`，`REVISION` 取高于该版本所有历史组合的正式修订。两种组合修订参数互斥。正式组合不能保留开发成员。从开发组合切到下一正式修订时，要为所有开发成员提供可升级的正式包。

```sh
python -m scripts.local_source derive --source "$SOURCE" --base "$BASE" \
  --revision "$REVISION" --replace "$BUILD_JSON" "$BUILD_SHA256"
python -m scripts.local_source list --source "$SOURCE" --json
```

工具会复用没变的原包，重建组合，随后从空根安装整套组合并逐字节复核计划。索引使用固定的真实目录。每次写入都在独立暂存区完成校验，保留只读归档和每批的原始计划，最后替换 `index.json`。单个目录上的写入串行。中断后先用 `list` 确认活动索引，再重试原命令。重复导入相同内容不会追加历史。不能把单批索引直接覆盖到累计源上。派生成功后，按[已有实例升级](#从本地源升级已有实例)预览和确认换代。

### 撤回与复验

按完整归档摘要撤回。下面示例假定只需同时撤回一个组合和一个成员。可重复传入 `--archive`。若其余组合仍依赖撤回成员，或默认选择会混装，整次操作失败。核对报错和全部仍在使用的组合后再决定如何处理。已撤回记录与原包保留，不能通过重新导入取消撤回。

```sh
python -m scripts.local_source yank --source "$SOURCE" --reason "$REASON" \
  --archive "$PROFILE_SHA" --archive "$MEMBER_SHA"
python -m mei index verify --index "$SOURCE"
```

交接时复制完整源目录，包括隐藏标识、`pool/`、`releases/` 和 `history/`，在接收端独立核对清单再通过真实路径重新登记。不要复制个人的 `MEI_HOME`。组合包摘要对应 `releases/<摘要>/runtime-plan.json`，同目录的 `origin.json` 保存输入证据。历史样本只用于演练，本地源本身不证明发布者身份。

要运行真实制品回归，显式设置上述 `GHRAH_EDITOR_BATCHES`，并将 `GHRAH_SETTINGS_BATCHES` 指向设有 `previous/runtime/`、`web/runtime/`、`service/runtime/`、`release/` 和 `distribution/.build/nightly/` 的已核验设置模块批次。早期同号冲突样本在其上一级的 `service/runtime/`。未提供归档的测试会标记跳过。

```sh
python -m unittest discover -s tests -p 'test_local_source.py' -v
```

## 校验和安装

只执行来源可信的本地构建。下列命令核对安装器，从空目录复装两个索引，并比较候选与整包内的运行计划。

```sh
(cd "$out/linux-x86_64" && sha256sum -c ./*.sha256)
"$out/linux-x86_64/portable/bin/python" -I -B tests/verify_candidate.py "$out"
uv run --no-project --offline --python 3.15.2 python -m unittest discover -s tests
```

依照[安装说明](README.md)选择对应系统包。升级前请保存工作并停止已有实例。

## Windows x64 整包

先完成上面的本地构建和校验。Windows 复用同批次的主版声明、通用组件文件和引导工具，在原生环境中用 mei 重新制包并解析 Windows 依赖。Linux 端负责交叉编译 Tauri 宿主并用 NSIS 制作安装器。

- Linux 端准备 Rust 的 `x86_64-pc-windows-gnu` 目标、MinGW-w64、NSIS 和离线 Cargo 缓存。将 `WINDOWS_DEPS` 指向含 `wheels/` 和 `tool-deps/` 的目录，内容见 [Windows 依赖清单](locks/windows-x86_64.sha256)。
- 将 SSH 别名 `windows` 指向可信的 Windows x64 构建机。需要非交互 SSH、SFTP、PowerShell 默认命令行、tar.exe、uv 和已安装的独立 CPython 3.15.2。SSH 和 SFTP 从同一用户目录开始。
- 每次使用全新的工作目录和输出目录，放在同一文件系统上。构建会打印远端临时目录名，保留输入、输出和中间文件供复核。核对回执后可清理该临时目录。

```sh
uv run --offline --no-project --python 3.15.2 python -B scripts/windows.py \
  --candidate "$out" --monorepo "$MONOREPO" --dependencies "$WINDOWS_DEPS" \
  --work .build/windows-r9 --out "$out/windows-x86_64" --ssh windows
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

## 独立构建和接收双平台升级候选

新的 Linux 系统包由包管理器维护程序目录、宿主和菜单。原有用户安装的独立更新制品仅供尚未迁移的旧实例使用。满足两个平台更新约束的新候选，须从同一份源锁重建并按运行计划核验三个原生包。独立更新工具从已核验的 DEB 数据区读取宿主和基础环境，Linux 宿主更新只包含程序本身。系统包模式不接管用户槽位。

[修订 25](candidates/r25.toml)含历史私有库摘要，保留供验收已存制品，不能用于制作新的 Linux 桌面包。下面的命令只适用于该历史输入，`out` 指向留存的原制品目录。

接收者使用已核验的发行仓和[本批接收锁](tests/fixtures/r25.json)核对原始文件。将下文的历史验收输入放在 `$inputs`。命令同时检查历史组合、修订 25 和六份更新归档。重建后的文件摘要可能变化，须独立审核新批次并保存新的接收锁。保留已验收文件和旧锁。

```sh
uv run --offline --no-project --python 3.15.2 python -I -B scripts/verify_package_releases.py \
  "$inputs" --policy tests/fixtures/acceptance.json \
  --candidate "$out" --candidate-policy tests/fixtures/r25.json
```

免重装验收沿用下文的独立实例步骤，清单摘要取自本批接收锁的 `updates/artifacts.json`。先看预览的 `rollback` 字段。只有 `verify-data` 支持在新版本启动后检查兼容性并自动恢复，适合用 `--recover` 验证中断重试。`manual-after-start` 表示启动新版本后可能存在旧版本读不懂的数据。确认前中断时保留两代、快照和现有数据，等待人工复核。不要强制移动指针或用旧安装器覆盖数据。测试窗口需独占图形会话，Linux 的 `TMPDIR` 使用短路径。

## macOS 双架构独立宿主

试装包 `ghrah-observer-macos-universal.zip` 包含一份同时支持 Apple Silicon 和 Intel 的 `ghrah Observer.app`，最低系统版本为 macOS 12.0。它只包含桌面窗口和本机连接功能，未附带 ghrah 运行环境。试装包使用临时签名，未经 Developer ID 签名或 Apple 公证，系统可能阻止打开。尚未在 Mac 上试用图形界面。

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

## 从交付物独立验收

验收使用已核验签名的发行仓检出。把[验收输入锁](tests/fixtures/acceptance.json)留在检出中，另把待验文件放入空目录。输入锁仅供离线复验指定批次。引用新候选时须由接收方独立核对提交和原始摘要，不能让候选自带的文件决定信任范围。

| 输入目录 | 内容 |
| --- | --- |
| `legacy/` | 含 SHA256SUMS 的原仓保全副本。托管运行只保留元数据时，不能据此证明远端归档仍可下载 |
| `runs/` | 每次 GitHub Actions 尝试的原始 JSON，以运行号命名。保留首次接收的文件字节，包括旧运行的归档副本 |
| `media/` | 已发布的日期版原始安装媒介、校验和与 release.json |
| `desktop/` | 独立启动器、宿主、基础环境的双平台原始归档及 artifacts.json |
| `sources/` | 每个来源的原始制包回执，按完整提交号命名为 JSON |
| `linux-x86_64/`、`windows-x86_64/` | `baseline/{5,6,7,9}.json` 保存对应安装中原始 runtime-plan.json。待验的 `first/` 和 `second/` 各含 index 和 release，两个修订之间仅允许组合和编辑器变化 |

在发行仓根目录执行总核对。将报告写到输入目录外。命令检查来源、历史、同一包身份的字节、成员依赖、文件归属和平台差异。报告中的组件来源按 Linux 交付回执登记，Windows 另核对锁定计划、对应包和可移植成员文件。总核对不会发布或改写发行锁。

```sh
uv run --offline --no-project --python 3.15.2 python -I -B scripts/verify_package_releases.py \
  "$inputs" --policy tests/fixtures/acceptance.json > report.json
```

再将目标目录、受信脚本和输入锁交给目标机。使用已验收的独立基础环境中的 Python 执行下面的命令。示例目标为 Linux，Windows 使用 `windows-x86_64`。两个空安装库各自读取 mei 原始源、还原运行计划并比对摘要。这个步骤只验指定平台，不代替总核对。

```sh
"$python" -I -B scripts/verify_package_releases.py "$inputs/linux-x86_64" \
  --policy tests/fixtures/acceptance.json --replay linux-x86_64
```

### 独立复验设置和编辑器

在 Linux x86_64 上使用带有 mei 和工具链的已验收 Python。先在独立仓核验提交签名，从干净检出离线制包。接收方另备一个输入目录 `$apps`，按下表保存原始文件。验收脚本和摘要锁从受信发行仓取得。

| 子目录 | 内容 |
| --- | --- |
| `r9/`、`r17/`、`r18/`、`r21/`、`r22/`、`r25/` | 各组合原始的 `index/` 和 `release/`。每份索引只含该组合及它的成员 |
| `agentconf/` | 独立复建的两个设置包及对应的 `agentconf-settings-web.build.json` 和 `ghrah-agentconf-client.build.json` |
| `editor/` | 独立复建的编辑器修订 2 和 `build.json` |
| `original/` | 按完整提交号命名的设置组件原始交付 JSON 和其中登记的原始 `ghrah-agentconf-client.build.json` |

```sh
"$python" -I -B scripts/verify_applications.py "$apps" \
  --fixtures tests/fixtures --out application-replay
```

输出目录须不存在。验收器从六个空库重装，逐一核对运行计划。9 → 17、17 → 18、21 → 22 各只允许组合包和指定成员变化。25 应沿用设置页和服务，编辑器仍为选装。所有复建包须与交付归档逐字节一致。设置服务允许回执中 Python 的绝对路径变化，解释器摘要和版本仍须相同。

通过后，`application-replay/report.json` 记录来源、计划摘要及变化归档的字节总数。另将六份输出分别装入隔离实例，用应用仓的安装后测试核对设置读写和文稿保存。此处只验证应用交付，不授予发布权限。测试期间可以先推进组件验收，跨版本人工恢复演练留到正式切换评审前。遇到 `manual-after-start` 仍按上文保留现场。

### 验证已接管实例

只在隔离的测试目录和普通用户桌面会话中运行。每次使用全新、已安装且已停机的测试实例，确保 4112 端口空闲。脚本修改测试快照配置、创建业务样本并启停实例。不要指定个人安装目录。准备工作如下。

1. 用受信的原安装器安装测试实例。Linux 将 XDG_DATA_HOME、Windows 将 LOCALAPPDATA 指向工作目录下的 `d6`。记录原安装目录的绝对路径为 `app`，保留原解释器。把完整安装器移出本次测试路径。
2. 在工作目录放置已核对的 artifacts.json 和本平台三个原始归档，分别解出 launcher、host 和 base，保留文件权限。从受信的验收输入锁读取 desktop 字段作为下方的 `pin`。单独提供与原代、目标代匹配的原始索引及目标计划。
3. 使用原安装内的 Python 运行已核验的脚本。下面示例重放修订 6 到 7，验证窗口占用、快照目录不可写、确认前退出、恢复、重试和幂等。省略 `--joint` 可先单独更新宿主，核对后台进程没有重启。仅验证首装时省略目标、计划、索引和故障选项。

```sh
"$original_python" -I -B "$checkout/scripts/verify_release_upgrade.py" \
  --app "$app" --data d6 --revision 6 --target 7 --artifacts-sha256 "$pin" \
  --plan "$new/release/runtime-plan.json" --index "$old/index" --index "$new/index" \
  --joint --faults --recover
```

保留 `proof-d6/` 中的回执、日志与中文文稿。脚本每 100 毫秒采样 Observer 静态入口，失败起点至首次恢复响应的时间是观测中断时长。没有完整观测时报告为空。整包升级另用 Windows 的 [PowerShell 入口](tests/run_windows_upgrade.ps1)，可传 `-Previous 6 -Current 9` 和相应摘要，目录中的文件名也应改为 `r6.exe`、`r9.exe`。
