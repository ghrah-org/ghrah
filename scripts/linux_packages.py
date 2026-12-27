# SPDX-License-Identifier: Apache-2.0
"""从同一个 Observer 程序目录生成 DEB、RPM、Arch 包并逐件复核。"""

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

RECIPES = Path(__file__).resolve().parents[1] / "packaging"
LINUX = RECIPES / "linux"
APP = Path("opt/ghrah-desktop")
MENU = "org.ghrah.observer.desktop.desktop"
EXTENSIONS = (".deb", ".rpm", ".pkg.tar.zst")


def names(version, revision):
    if not re.fullmatch(r"\d{4}\.\d{2}\.\d{2}", version):
        raise ValueError("Linux 系统包版本须为 YYYY.MM.DD")
    datetime.date.fromisoformat(version.replace(".", "-"))
    if type(revision) is not int or revision < 1:
        raise ValueError("无效的运行计划修订")
    return (
        f"ghrah-desktop_{version}-{revision}_amd64.deb",
        f"ghrah-desktop-{version}-{revision}.x86_64.rpm",
        f"ghrah-desktop-bin-{version}-{revision}-x86_64.pkg.tar.zst",
    )


def digest(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(file):
    return json.loads(file.read_bytes())


def inventory(root):
    """包括权限和相对链接，拒绝越界或失效的链接。"""
    result = {}
    for file in root.rglob("*"):
        name = file.relative_to(root).as_posix()
        if file.is_symlink():
            target = file.readlink()
            if target.is_absolute() or not file.resolve(strict=True).is_relative_to(
                root.resolve()
            ):
                raise ValueError(f"程序目录链接越界 {name}")
            result[name] = (str(target), None)
        elif file.is_file():
            result[name] = (digest(file), file.stat().st_mode & 0o7777)
        elif not file.is_dir():
            raise ValueError(f"特殊文件 {name}")
    return result


def check_tree(root, *, installed=False):
    """在封装与独立更新两条路径上验证系统库边界及原始清单。"""
    manifest = read(root / "bundle.json")
    if manifest["platform"] != "linux-x86_64" or manifest["schema"] != 1:
        raise ValueError("Observer 程序目录与 Linux 目标不匹配")
    for p in root.rglob("*"):
        if p.name.lower().startswith(
            ("webkit", "libwebkit", "libjavascriptcore", "libmanette", "libwoff2")
        ) or p.name.endswith(".run"):
            raise ValueError(f"Linux 仅允许系统 WebKitGTK，含禁止交付的文件 {p}")
    actual = inventory(root)
    actual.pop("bundle.json")
    if installed:
        if (root / "system-package").read_bytes() != b"ghrah-desktop\n":
            raise ValueError("缺少系统包标记")
        actual.pop("system-package")
    files = {n: value for n, (value, mode) in actual.items() if mode is not None}
    links = {n: value for n, (value, mode) in actual.items() if mode is None}
    if files != manifest["files"] or links != manifest["links"]:
        raise ValueError("Observer 程序目录与 bundle.json 不一致")
    for name in ("ghrah-observer-tauri", "ghrah-desktop", "bin/python", "bin/uv"):
        if not (root / name).is_file() or not os.access(root / name, os.X_OK):
            raise ValueError(f"缺少可执行程序 {name}")


def stage(source, tree):
    check_tree(source)
    shutil.copytree(source, tree / APP, symlinks=True)
    (tree / APP / "system-package").write_text("ghrah-desktop\n")
    for src, name in (
        (LINUX / "ghrah-desktop", "bin/ghrah-desktop"),
        (LINUX / MENU, f"share/applications/{MENU}"),
        (source / "icon.png", "share/icons/hicolor/128x128/apps/ghrah-desktop.png"),
    ):
        dest = tree / "usr" / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        dest.chmod(0o755 if name.startswith("bin/") else 0o644)
    licenses = tree / "usr/share/licenses/ghrah-desktop"
    licenses.mkdir(parents=True)
    for path in (
        source / "LICENSE",
        LINUX / "SYSTEM-LIBRARIES.md",
        LINUX / "LGPL-2.0-only.txt",
        LINUX / "LGPL-2.1-only.txt",
    ):
        shutil.copyfile(path, licenses / path.name)


def unpack(package, dest):
    dest.mkdir()
    if package.name.endswith(".deb"):
        cmd = ["dpkg-deb", "-x", package, dest]
    else:
        cmd = ["bsdtar", "-xf", package, "-C", dest, "--no-same-owner"]
    subprocess.run(cmd, check=True)


def compare(package, expected, dest):
    unpack(package, dest)
    actual = inventory(dest)
    if package.name.endswith(".pkg.tar.zst"):
        for name in (".PKGINFO", ".BUILDINFO", ".MTREE"):
            actual.pop(name)
    if actual != expected:
        bad = sorted(
            n
            for n in actual.keys() | expected.keys()
            if actual.get(n) != expected.get(n)
        )
        raise ValueError(
            f"{package.name} 解包内容、链接或权限变化 {bad[:5]}，首项 {expected.get(bad[0])} → {actual.get(bad[0])}"
        )


def media(folder, version, revision):
    """只允许完整的一组三种包，拒绝旧安装器、额外包及错误的校验文件。"""
    wanted = set(names(version, revision))
    found = {p.name for p in folder.iterdir() if p.name.endswith((*EXTENSIONS, ".run"))}
    sidecars = {p.name.removesuffix(".sha256") for p in folder.glob("*.sha256")}
    if found != wanted or sidecars != wanted:
        raise ValueError(
            f"Linux 包集合不符 {sorted((found ^ wanted) | (sidecars ^ wanted))}"
        )
    result = {}
    for name in sorted(wanted):
        file = folder / name
        sidecar = folder / (name + ".sha256")
        if file.is_symlink() or not file.stat().st_size or sidecar.is_symlink():
            raise ValueError(f"Linux 包无效 {name}")
        result[name] = digest(file)
        if sidecar.read_text() != f"{result[name]}  {name}\n":
            raise ValueError(f"Linux 包摘要不符 {name}")
    return result


def package(bundle, version, *, package_revision=None):
    bundle = bundle.resolve(strict=True)
    root = bundle / "portable"
    checks = read(bundle / "checksums.json")
    if digest(root / "bundle.json") != checks["bundle.json"]:
        raise ValueError("Observer 文件清单摘要不符")
    profile = read(root / "release/runtime-plan.json")["assembly"]["profile"]
    revision = profile["revision"] if package_revision is None else package_revision
    deb, rpm, arch = names(version, revision)
    if {f.name for f in bundle.iterdir()} != {"portable", "checksums.json"}:
        raise ValueError("仅接受全新导出的 Observer 程序目录和回执")

    def render(path):
        return (
            path.read_text()
            .replace("@VERSION@", version)
            .replace("@REVISION@", str(revision))
        )

    with tempfile.TemporaryDirectory(dir=bundle.parent) as tmp:
        work = Path(tmp)
        tree = work / "tree"
        stage(root, tree)
        expected = inventory(tree)
        env = dict(os.environ, LC_ALL="C.UTF-8", TZ="UTC")
        control = tree / "DEBIAN/control"
        control.parent.mkdir()
        control.write_text(render(LINUX / "control"))
        subprocess.run(
            [
                "dpkg-deb",
                "--root-owner-group",
                "-Zxz",
                "-z4",
                "--build",
                tree,
                work / deb,
            ],
            check=True,
            env=env,
        )
        shutil.rmtree(control.parent)
        spec = work / "desktop.spec"
        spec.write_text(render(LINUX / "desktop.spec"))
        # RPM 6 的默认格式不能由当前 bsdtar 解包，统一使用兼容的 v4 格式。
        subprocess.run(
            [
                "rpmbuild",
                "--define",
                f"_topdir {work}",
                "--define",
                "_dbpath %{_topdir}/rpmdb",
                "--define",
                "_rpmformat 4",
                "-bb",
                spec,
            ],
            check=True,
            env=env,
        )
        (work / "RPMS/x86_64" / rpm).rename(work / rpm)
        recipe = render(RECIPES / "arch/PKGBUILD.in").replace(
            "@SHA256@", digest(work / deb)
        )
        (work / "PKGBUILD").write_text(recipe)
        # 构建机可为 Ubuntu。依赖留给目标机器的 pacman 处理。
        env.update(
            HOME=tmp, PKGDEST=tmp, SRCDEST=tmp, BUILDDIR=tmp, PKGEXT=".pkg.tar.zst"
        )
        config = work / "makepkg.conf"
        config.write_text(
            Path("/etc/makepkg.conf").read_text()
            + "\nPKGEXT='.pkg.tar.zst'\nCOMPRESSZST=(zstd -c -T2 -8 -)\n"
        )
        subprocess.run(
            ["makepkg", "--config", config, "--nodeps", "--noconfirm"],
            cwd=work,
            env=env,
            check=True,
        )
        for name in (deb, rpm, arch):
            compare(work / name, expected, work / (name + ".unpacked"))
            checks[name] = digest(work / name)
            (work / (name + ".sha256")).write_text(f"{checks[name]}  {name}\n")
        media(work, version, revision)
        for name in (deb, rpm, arch):
            for ext in ("", ".sha256"):
                (work / (name + ext)).rename(bundle / (name + ext))
        (work / "PKGBUILD").rename(bundle / "PKGBUILD")
        (bundle / "checksums.json").write_text(json.dumps(checks, indent=2) + "\n")
    return media(bundle, version, revision)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    print(json.dumps(package(args.bundle, args.version), indent=2))
