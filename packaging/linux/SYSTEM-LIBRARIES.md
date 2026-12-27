# Linux 桌面的系统库

ghrah 桌面动态链接系统提供的 WebKitGTK 4.1、JavaScriptCore、GTK 3、GLib、libsoup 3 等库。WebKit 的部分代码适用 GNU Library/Lesser GPL 和 BSD 许可。具体版权、声明及构建版本以所安装的系统包为准。相关条款可参阅随附的 LGPL 2.0、2.1 正文和 [WebKit 许可说明](https://webkit.org/licensing-webkit/)。

请按系统安装的版本取得相应源代码和发行版补丁。Debian 和 Ubuntu 可启用相应版本的源码仓库后获取 webkit2gtk 源码包，Fedora 可获取 webkitgtk 源码 RPM，Arch 可从 webkit2gtk-4.1 的打包仓库取得对应版本的 PKGBUILD 和源码地址。其他库按各自来源包查找。

允许用户为自身使用修改相关库、以接口兼容的版本替换系统库，并为调试这些修改进行逆向工程。替换 WebKitGTK 时请保持 JavaScriptCore、辅助进程和资源版本配套，重启桌面后生效。
