"""独立核对 macOS 宿主来源、交付 ZIP 与两种架构的动态库依赖。"""

import hashlib
import json
import plistlib
import stat
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
ZIP = "ghrah-observer-macos-universal.zip"
PREFIX = "ghrah Observer.app/Contents/"
HOST = "ghrah-observer-tauri"
BINARY = PREFIX + "MacOS/" + HOST


def digest(data):
    return hashlib.sha256(data).hexdigest()


def libraries(binary, arch):
    lines = subprocess.check_output(
        ["otool", "-arch", arch, "-L", binary]
        if sys.platform == "darwin"
        else ["llvm-objdump", "--macho", f"--arch={arch}", "--dylibs-used", binary],
        text=True,
    ).splitlines()[1:]
    paths = [line.strip().split(" (", 1)[0] for line in lines]
    if not any("/WebKit.framework/" in path for path in paths):
        raise ValueError(f"{arch} 缺少系统 WebKit")
    for path in paths:
        if (
            not path.startswith(("/System/Library/", "/usr/lib/"))
            or ".." in Path(path).parts
        ):
            raise ValueError(f"{arch} 引用了非系统库 {path}")
    return paths


def contents(archive, host):
    files = {
        BINARY,
        PREFIX + "Info.plist",
        PREFIX + "Resources/icon.icns",
        PREFIX + "_CodeSignature/CodeResources",
    }
    if sorted(archive.namelist()) != sorted(files) or host["files"].keys() != files:
        raise ValueError("ZIP 含重复、缺失或额外文件")
    for name in files:
        mode = archive.getinfo(name).external_attr >> 16
        if not stat.S_ISREG(mode) or digest(archive.read(name)) != host["files"][name]:
            raise ValueError(f"文件类型或摘要不符 {name}")
    info = plistlib.loads(archive.read(PREFIX + "Info.plist"))
    if (
        info["CFBundleIdentifier"] != "org.ghrah.observer.desktop"
        or info["CFBundleVersion"] != host["version"].split("-")[0]
        or info["LSMinimumSystemVersion"] != "12.0"
        or info["CFBundleExecutable"] != HOST
        or archive.getinfo(BINARY).external_attr >> 16 & 0o111 != 0o111
    ):
        raise ValueError("应用标识、版本或执行权限不符")
    return archive.read(BINARY)


def verify(folder):
    commit = tomllib.loads((ROOT / "locks/linux-x86_64.toml").read_text())["sources"][
        "ghrah-monorepo"
    ]
    receipt = json.loads((folder / "candidate.json").read_bytes())
    host = json.loads((folder / "host.json").read_bytes())
    if not (
        receipt["kind"] == "ghrah-observer-macos-local"
        and receipt["source_commit"] == host["source_commit"] == commit
        and receipt["version"] == host["version"]
        and host["host"] == HOST
        and host["platform"] == "darwin-universal"
        and host["signing"] == "ad-hoc"
        and not host["dirty"]
        and host["runtime_included"] is False
    ):
        raise ValueError("宿主来源或类型不符")
    for name in ("build.py", "macos.py"):
        if receipt["scripts"][name] != digest((ROOT / "scripts" / name).read_bytes()):
            raise ValueError(f"构建脚本摘要不符 {name}")
    for name in (ZIP, "host.json"):
        if receipt["files"][name] != digest((folder / name).read_bytes()):
            raise ValueError(f"交付文件摘要不符 {name}")
    checksum = receipt["files"][ZIP]
    if (folder / (ZIP + ".sha256")).read_text() != f"{checksum}  {ZIP}\n":
        raise ValueError("校验文件不符")
    with ZipFile(folder / ZIP) as archive, tempfile.TemporaryDirectory() as temp:
        binary = Path(temp) / HOST
        binary.write_bytes(contents(archive, host))
        for arch in ("arm64", "x86_64"):
            print(arch, len(libraries(binary, arch)), "个系统库")
    print("macOS 宿主验证通过", checksum)


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
