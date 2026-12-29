# SPDX-License-Identifier: Apache-2.0
"""由受信源码制作 Linux 开发者引导包。发布机器需要 uv 和工具链锁中的 platformdirs。"""

import argparse
import hashlib
import importlib.metadata
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from shutil import copyfile

ROOT = Path(__file__).resolve().parents[1]
BUILDER = (
    "build",
    "linux_packages",
    "local_batch",
    "local_source",
    "local_upgrade",
    "nightly",
    "nightly_history",
    "package_tools",
    "release",
    "repo_create",
    "repo_derive",
    "split_build",
    "verify_package_releases",
    "windows",
)


def stage(folder):
    copyfile(ROOT / "scripts/dev_bootstrap.py", folder / "__main__.py")
    dirs = importlib.metadata.distribution("platformdirs")
    if dirs.version != "4.14.5":
        raise ValueError("请使用工具链锁定的 platformdirs 4.14.5")
    for file in dirs.files:
        if (
            file.parts[0] == "platformdirs" and file.suffix == ".py"
        ) or file.name == "LICENSE":
            dest = folder / file
            dest.parent.mkdir(parents=True, exist_ok=True)
            copyfile(dirs.locate_file(file), dest)
    payload = folder / "payload"
    builder = payload / "builder"
    for name in BUILDER:
        dest = builder / "scripts" / f"{name}.py"
        dest.parent.mkdir(parents=True, exist_ok=True)
        copyfile(ROOT / "scripts" / dest.name, dest)
    for pattern in (
        "locks/**/*",
        ".github/release/sources.asc",
        ".github/nightly.toml",
    ):
        for path in sorted(ROOT.glob(pattern)):
            if path.is_file() and not path.is_symlink():
                dest = builder / path.relative_to(ROOT)
                dest.parent.mkdir(parents=True, exist_ok=True)
                copyfile(path, dest)
    return payload


def build_tools(payload, chain, mei):
    for repo in (chain, mei):
        subprocess.run(
            [
                "uv",
                "build",
                "--no-sources",
                "--python",
                sys.executable,
                "--wheel",
                "--out-dir",
                payload,
                "--build-constraints",
                "uv-build-constraints.txt",
                ".",
            ],
            check=True,
            cwd=repo,
            env=dict(os.environ, SOURCE_DATE_EPOCH="315532800"),
        )
    subprocess.run(
        [
            "uv",
            "export",
            "--frozen",
            "--no-header",
            "--no-dev",
            "--quiet",
            "--no-emit-project",
            "--no-emit-package",
            "mei",
            "-o",
            payload / "requirements.txt",
        ],
        check=True,
        cwd=chain,
    )


def pack(folder, out):
    """固定顺序、权限和时间戳，避免相同输入改变安装目录。"""
    payload = folder / "payload"
    for name, entry in (
        ("mei", "mei/entity/revision.py"),
        ("ghrah_toolchain", "ghrah_toolchain/dev_deploy.py"),
    ):
        (wheel,) = payload.glob(f"{name}-*-py3-none-any.whl")
        with zipfile.ZipFile(wheel) as package:
            if entry not in package.namelist() or package.testzip() is not None:
                raise ValueError(f"管理工具不支持开发部署或归档已损坏 {name}")
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "x") as archive:
        for file in sorted(folder.rglob("*")):
            if file.is_file() and file.name != ".gitignore":
                info = zipfile.ZipInfo(file.relative_to(folder).as_posix())
                archive.writestr(info, file.read_bytes(), zipfile.ZIP_DEFLATED)
    subprocess.run([sys.executable, "-IS", out, "--help"], check=True)
    print(out, hashlib.sha256(out.read_bytes()).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--toolchain", required=True, type=Path)
    parser.add_argument("--mei", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        build_tools(
            stage(folder),
            args.toolchain.resolve(strict=True),
            args.mei.resolve(strict=True),
        )
        pack(folder, args.out)


if __name__ == "__main__":
    main()
