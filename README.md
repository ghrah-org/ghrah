# 九夏 / ghrah

> 参伍以变，错综其数

这里是九夏 AgentOS 的主发行仓库。我们每周一构建新版本，使用日期作为发行标签。

## 下载与安装

在 [GitHub Releases](https://github.com/ghrah-org/ghrah/releases) 选择版本，从 **Assets** 下载安装文件和同名的 `.sha256` 校验文件。

| 平台 | 下载文件 | 安装方式 |
| --- | --- | --- |
| Windows x64 | `ghrah-desktop-windows-x86_64.exe` | 双击安装，按向导完成设置 |
| Linux x86_64 | `ghrah-desktop.run` | 在下载目录运行 `chmod +x ghrah-desktop.run`，再运行 `./ghrah-desktop.run` |
| macOS 12 及以上 | `ghrah-observer-macos-universal.zip` | 解压后将 `ghrah Observer.app` 拖入「应用程序」 |

Windows 和 Linux 整包包含 ghrah 运行环境。Windows 需要 WebView2，Linux 需要系统提供 GTK 3、WebKitGTK 4.1 和 libsoup 3。升级前请保存工作并关闭桌面。Windows 请选择原安装目录，Linux 请先停止已有实例。

macOS 试用包仅含 Observer 桌面宿主，支持 Apple Silicon 和 Intel。使用完整桌面需要连接已有的本机实例。

[更新记录](CHANGELOG) · [构建与验收](BUILDING.md) · [组件源码](https://github.com/ghrah-org/ghrah-monorepo)
