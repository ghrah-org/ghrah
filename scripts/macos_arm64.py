# SPDX-License-Identifier: Apache-2.0
"""从已验收的无脚本成员和验签源码构建 Apple Silicon 桌面。"""

import os
import platform
import plistlib
import shutil
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path
from zipfile import ZipFile

from scripts import split_build
from scripts.build import ROOT, output, read, require, run, sha, write

LOCK = ROOT / "locks/darwin-arm64.toml"
WHEELS = LOCK.with_suffix(".sha256")
FILES = ROOT / "packaging/macos"
TARGET = "darwin-arm64"
APP = "ghrah Desktop.app"
ZIP = "ghrah-desktop-macos-arm64.zip"


def extract(asset, destination, config):
    require(sha(asset) == config["sha256"], "发行介质摘要不符")
    # 仅读取 data 中的声明和成员，不安装 deb，不执行维护脚本。
    archive = destination / "data.tar.xz"
    with archive.open("xb") as stream:
        subprocess.run(["ar", "p", asset, "data.tar.xz"], stdout=stream, check=True)
    prefix = Path("opt/ghrah-desktop/release")
    with tarfile.open(archive) as data:
        for entry in data:
            if Path(entry.name).is_relative_to(prefix):
                require(entry.isfile() or entry.isdir(), "拒绝发行输入中的链接或设备")
                data.extract(entry, destination, filter="data")
    source = destination / prefix
    require(sha(source / "runtime-plan.json") == config["plan_sha256"], "运行计划不符")
    return source


def tools(work, site):
    wheels = work / "tools"
    for name in ("mei", "ghrah-toolchain"):
        repo = work / name
        run(
            "uv",
            "build",
            "--no-sources",
            "--python",
            sys.executable,
            "--wheel",
            "--out-dir",
            wheels,
            "--build-constraints",
            repo / "uv-build-constraints.txt",
            ".",
            cwd=repo,
        )
    files = sorted(wheels.glob("*.whl"))
    require(len(files) == 2, "工具数量不符")
    run(
        "uv",
        "pip",
        "install",
        "--offline",
        "--no-index",
        "--no-config",
        "--no-build",
        "--link-mode",
        "copy",
        "--python",
        sys.executable,
        "--target",
        site,
        "--find-links",
        work / "deps/tool-deps",
        *files,
    )
    shutil.rmtree(site / "bin")
    for p in site.glob("*.dist-info/direct_url.json"):
        p.unlink()
    (site / ".lock").unlink(missing_ok=True)
    return {p.name: sha(p) for p in files}


def runtime(work, config):
    root = work / "runtime"
    dist = f"cpython-{config['python']}-macos-aarch64-none"
    py = root / "python" / dist
    original = Path(sys.base_prefix).resolve()
    require(
        original.name == dist and platform.python_version() == config["python"],
        "请使用指定的 uv 管理解释器",
    )
    shutil.copytree(
        original,
        py,
        symlinks=True,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "site-packages"),
    )
    site = py / "lib/python3.15/site-packages"
    cfg = site.parent / "_sysconfigdata__darwin_darwin.py"
    # uv 写入安装前缀，迁移后由随包解释器确定自身位置。
    require(str(original) in cfg.read_text(), "未找到构建机解释器前缀")
    cfg.write_text(
        cfg.read_text().replace(str(original), "@GHRAH_BASE@")
        + "\nimport sys\nfor key, value in build_time_vars.items():\n"
        "    if isinstance(value, str):\n"
        '        build_time_vars[key] = value.replace("@GHRAH_BASE@", sys.base_prefix)\n'
    )
    hashes = tools(work, site)
    (root / "bin").mkdir()
    python = root / "bin/python"
    python.symlink_to("../python/" + dist + "/bin/python3")
    uv = root / "bin/uv"
    with ZipFile(next((work / "deps/uv").glob("*.whl"))) as wheel:
        version = config["uv"]
        uv.write_bytes(wheel.read(f"uv-{version}.data/scripts/uv"))
        uv.chmod(0o755)
        for name in ("LICENSE-APACHE", "LICENSE-MIT"):
            (root / ("uv-" + name)).write_bytes(
                wheel.read(f"uv-{version}.dist-info/licenses/{name}")
            )
    shutil.copytree(work / "deps/wheels", root / "wheels")
    shutil.copy2(FILES / "ghrah", root / "bin")
    pack = work / "ghrah-observer/ghrah-observer-tauri/packaging"
    shutil.copy2(pack / "runtime.py", root)
    for repo in ("ghrah-toolchain", "mei"):
        shutil.copy2(work / repo / "LICENSE", root / (repo + "-LICENSE"))
    run(uv, "pip", "check", "--offline", "--no-config", "--python", python)
    return hashes


def assemble(work, source):
    root = work / "runtime"
    python = root / "bin/python"
    pack = work / "ghrah-observer/ghrah-observer-tauri/packaging"
    run(python, "-IB", FILES / "stage.py", source, work / "index")
    revision = read(work / "index/origin.json")["revision"]
    run(
        python,
        "-IB",
        pack / "prepare_release.py",
        "assemble",
        "--source",
        work / "index",
        "--out",
        work / "native",
        "--revision",
        str(revision),
    )
    (work / "native/release").rename(root / "release")
    plan = read(root / "release/runtime-plan.json")
    require(
        plan["target"] == TARGET
        and plan["assembly"]["profile"]["revision"] == revision
        and all(
            entry["package"]["target"] == TARGET for entry in plan["packages"].values()
        ),
        "原生重放目标或修订不符",
    )
    run(
        python,
        "-IBS",
        "-m",
        "compileall",
        "-qf",
        "--invalidation-mode=checked-hash",
        "-s",
        root,
        "-e",
        root / "python",
        root / "python",
    )
    for link in root.rglob("*"):
        if link.is_symlink():
            require(
                not link.readlink().is_absolute()
                and link.resolve(strict=True).is_relative_to(root),
                f"运行时链接越界 {link}",
            )
    return plan["assembly"]["profile"]


def prepare(work, config):
    work.mkdir(parents=True)
    split_build.sources(work, config, None)
    asset = work / config["asset"]
    run(
        "curl",
        "-fsSL",
        "--retry",
        "3",
        "--proto",
        "=https",
        f"https://github.com/ghrah-org/ghrah/releases/download/{config['tag']}/{asset.name}",
        "-o",
        asset,
    )
    source = extract(asset, work, config)
    split_build.fetch_wheels(WHEELS, work / "deps")
    hashes = runtime(work, config)
    profile = assemble(work, source)
    write(
        work / "receipt.json",
        {
            "target": TARGET,
            "profile": profile,
            "inputs": config,
            "commit": output("git", "rev-parse", "HEAD"),
            "run": os.getenv("GITHUB_RUN_ID"),
            "attempt": os.getenv("GITHUB_RUN_ATTEMPT"),
            "tools": hashes,
            "wheels": sha(WHEELS),
            "plan": sha(work / "runtime/release/runtime-plan.json"),
        },
    )


def bundle(work):
    contents = work / APP / "Contents"
    res = contents / "Resources"
    res.mkdir(parents=True)
    launcher = contents / "MacOS/ghrah-desktop"
    launcher.parent.mkdir()
    run("clang", "-arch", "arm64", "-Os", FILES / "launch.c", "-o", launcher)
    tauri = work / "ghrah-observer/ghrah-observer-tauri"
    host = launcher.with_name("ghrah-observer-tauri")
    shutil.copy2(tauri / "target/release" / host.name, host)
    shutil.copy2(tauri / "src-tauri/icons/icon.icns", res)
    shutil.copy2(FILES / "launch.sh", res)
    receipt = read(work / "receipt.json")
    plist = {
        "CFBundleExecutable": launcher.name,
        "CFBundleIdentifier": "org.ghrah.desktop.arm64",
        "CFBundleName": "ghrah Desktop",
        "CFBundlePackageType": "APPL",
        "CFBundleIconFile": "icon.icns",
        "CFBundleVersion": str(receipt["profile"]["revision"]),
        "CFBundleShortVersionString": "0.3.0",
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
    }
    (contents / "Info.plist").write_bytes(plistlib.dumps(plist))
    archive = res / "runtime.tar.gz"
    with tarfile.open(archive, "w:gz", compresslevel=6) as stream:
        stream.add(work / "runtime", arcname=".")
    digest = sha(archive)
    (res / "runtime.sha256").write_text(digest + "\n")
    run("codesign", "--force", "--sign", "-", host)
    run("codesign", "--force", "--sign", "-", contents.parent)
    run("codesign", "--verify", "--deep", "--strict", contents.parent)
    out = work / "out"
    out.mkdir()
    run("ditto", "-c", "-k", "--keepParent", contents.parent, out / ZIP)
    receipt.update(
        archive=sha(out / ZIP),
        runtime=digest,
        host=sha(host),
        rust=output("rustc", "--version"),
        macos=platform.mac_ver()[0],
    )
    write(out / "build.json", receipt)
    (out / (ZIP + ".sha256")).write_text(f"{receipt['archive']}  {ZIP}\n")


if __name__ == "__main__":
    require(
        platform.system() == "Darwin" and platform.machine() == "arm64",
        "需要原生 Apple Silicon",
    )
    work = ROOT / ".build/mac"
    if sys.argv[1:] == ["prepare"]:
        prepare(work, tomllib.loads(LOCK.read_text()))
    elif sys.argv[1:] == ["bundle"]:
        bundle(work)
    else:
        sys.exit("python -m scripts.macos_arm64 prepare|bundle")
