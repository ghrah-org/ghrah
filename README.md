# 九夏 / ghrah

> 参伍以变，错综其数

这里是九夏 AgentOS 的主发行仓库。日期版本使用 `YYYY.MM.DD` 标签。Nightly 独立跟踪开发主线，开放分发时以 `nightly-YYYY.MM.DD.运行序号` 标记 GitHub 预发布。

## 下载与安装

Nightly 首期提供三种 Linux x86_64 系统包与 Windows x64 整包，暂不提供 macOS。Agent 仍处于 **unstable** 阶段，请用项目副本试用并先备份。反馈时请附上完整标签，旧版回退前请核对数据库兼容性。

下表适用于新构建。历史版本按当时的发行说明安装。请在 [GitHub Releases](https://github.com/ghrah-org/ghrah/releases) 选择版本，从 **Assets** 下载安装文件和同名的 `.sha256` 校验文件。

| 平台 | 下载文件 | 安装方式 |
| --- | --- | --- |
| Windows x64 | `ghrah-desktop-windows-x86_64.exe` | 双击安装，按向导完成设置 |
| Ubuntu 24.04、Debian 13 amd64 | `.deb` | `sudo apt install ./文件名.deb` |
| Fedora 45 x86_64 | `.rpm` | `sudo dnf install ./文件名.rpm` |
| Arch Linux x86_64 | `.pkg.tar.zst` | `sudo pacman -U ./文件名.pkg.tar.zst` |
| macOS 12 及以上 | `ghrah-observer-macos-universal.zip` | 解压后将 `ghrah Observer.app` 拖入「应用程序」 |

Windows 和 Linux 整包包含 ghrah 运行环境。Windows 需要 WebView2，Linux 需要系统提供 GTK 3、WebKitGTK 4.1 和 libsoup 3。升级前请保存工作并关闭桌面。Windows 请选择原安装目录，Linux 请先停止已有实例。

Linux 只需选择与当前系统匹配的一种包。软件包管理器会解析系统库。安装后从系统菜单或终端启动 `/usr/bin/ghrah-desktop`，首次运行以普通用户初始化实例。查询状态用 `ghrah-desktop --status`，停机用 `ghrah-desktop --stop`。更新前请先备份资料并停止实例。新版本仍需下载本地包安装，未启用自动更新软件源。[Arch 配方及复建](packaging/arch/README.md)仅供本地使用。

原自解压版本用户请保留旧安装目录，旧快照和同版实例可能仍引用其中的 Python。旧用户菜单可能覆盖系统菜单，请先从终端启动并确认实例。若已通过独立启动器接管，请先在原入口完成更新或恢复。卸载系统包会保留 `${XDG_DATA_HOME:-$HOME/.local/share}/ghrah-observer-desktop/state` 中的数据。

macOS 试用包仅含 Observer 桌面宿主，支持 Apple Silicon 和 Intel。使用完整桌面需要连接已有的本机实例。

[更新记录](CHANGELOG) · [构建与验收](BUILDING.md) · [组件源码](https://github.com/ghrah-org/ghrah-monorepo)
