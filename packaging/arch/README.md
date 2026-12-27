# Arch Linux 本地安装

发行仓从同一批程序目录生成 DEB、RPM 和 `ghrah-desktop-bin`。Arch 的 [PKGBUILD 模板](PKGBUILD.in)在构建时写入日期、修订和 DEB 的 SHA-256。配方只读取已校验 DEB 的数据区。没有提交 AUR 或建立软件源。

## 使用本地包

在已完整更新的 Arch Linux x86_64 上，先核对同名校验文件和可信来源。进入仅含本批次文件的目录。先用 `-Up` 预览，再确认安装。

```sh
sha256sum -c ./*.pkg.tar.zst.sha256 &&
    pacman -Up --print-format '%n %v' ./*.pkg.tar.zst &&
    sudo pacman -U ./*.pkg.tar.zst
```

pacman 从官方库解析 [webkit2gtk-4.1](https://archlinux.org/packages/extra/x86_64/webkit2gtk-4.1/)、GTK 3、libsoup 3 等运行依赖。WebKitGTK 包同时提供 JavaScriptCore 和辅助程序。引擎的依赖包括 libmanette 和 woff2。

## 从本地配方复建

如果持有同批次生成的 `PKGBUILD` 和 DEB，可以在已安装 `base-devel` 的 Arch 机器上复建。请先审核配方和固定摘要，然后以普通用户在含这两个文件的目录运行以下命令。模板自身不能直接执行。

```sh
work=$(mktemp -d)
cp PKGBUILD ghrah-desktop_*_amd64.deb "$work/"
cd "$work" || exit 1
makepkg --verifysource && makepkg -si
```

首次启动运行 `/usr/bin/ghrah-desktop`。更新前停止实例，卸载使用 `sudo pacman -R ghrah-desktop-bin`。用户目录、配置及快照会保留。旧用户菜单和解释器路径见[安装说明](../../README.md)。本地包未配置自动更新，请勿绕过签名策略。
