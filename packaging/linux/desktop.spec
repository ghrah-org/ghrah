# SPDX-License-Identifier: Apache-2.0
Name: ghrah-desktop
Version: @VERSION@
Release: @REVISION@
Summary: ghrah AgentOS desktop
License: Apache-2.0
URL: https://github.com/ghrah-org/ghrah
BuildArch: x86_64
# 私有 Python 与离线 wheel 由原清单锁定，避免把它们注册为系统提供的库。
AutoReqProv: no
Requires: glibc >= 2.34, libgcc, glib2, gdk-pixbuf2, cairo, dbus-libs
Requires: gtk3, libsoup3, webkit2gtk4.1, javascriptcoregtk4.1, hicolor-icon-theme
Requires: /bin/sh, /usr/bin/id
%global __os_install_post %{nil}
%global debug_package %{nil}
%global _build_id_links none
%global _binary_payload w6.zstdio

%description
ghrah desktop with a private Python runtime and system WebKitGTK 4.1.

%install
mkdir -p "%{buildroot}"
cp -a "%{_topdir}/tree/." "%{buildroot}/"

%files
%defattr(-,root,root,-)
/opt/ghrah-desktop
/usr/bin/ghrah-desktop
/usr/share/applications/org.ghrah.observer.desktop.desktop
/usr/share/icons/hicolor/128x128/apps/ghrah-desktop.png
/usr/share/licenses/ghrah-desktop
