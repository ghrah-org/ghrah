# SPDX-License-Identifier: Apache-2.0
"""从冻结的旧源码中调用装配函数，不执行其用户安装器生成步骤。"""

import argparse
import json
import platform
import runpy
import shutil
import subprocess
from pathlib import Path

PRECOMPILE_FROM = "2026.12.30"


def compile_base(root):
    """系统安装目录只读，在生成清单前预编译基础解释器和管理工具。"""
    base = root / "python"
    subprocess.run(
        [
            root / "bin/python",
            "-IBS",
            "-m",
            "compileall",
            "-qf",
            "--invalidation-mode=checked-hash",
            "-s",
            root,
            "-e",
            base,
            base,
        ],
        check=True,
    )


def copy_runtime(source, target, version):
    """仅调整新版 Linux 系统包内的安装环境，保留旧日期的复建路径。"""
    if version < PRECOMPILE_FROM:
        shutil.copy2(source, target)
        return

    # r9 的工具链不会预编译服务依赖。让离线 uv 在安装代发布前完成，
    # 避免首次导入占用内核等待服务登记的两秒。外部 UV_* 已由入口过滤。
    content = source.read_bytes()
    anchor = b'        UV_LINK_MODE="copy",\n'
    if content.count(anchor) != 1 or b"UV_COMPILE_BYTECODE" in content:
        raise ValueError("旧版桌面安装环境已变化，请复核预编译设置")
    target.write_bytes(
        content.replace(anchor, anchor + b'        UV_COMPILE_BYTECODE="1",\n')
    )
    shutil.copymode(source, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    for name in ("product", "host", "release", "tools", "wheels", "uv", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    scripts = args.product / "ghrah-observer-tauri/packaging"
    old = runpy.run_path(str(scripts / "bundle.py"))
    digest = old["_digest"]
    root = args.out / "portable"
    args.out.mkdir()
    root.mkdir()
    old["_host"](args.host, root)
    old["_release"](args.release, root)
    old["_bootstrap"](root, args.tools, args.uv)
    old["_offline"](root, args.wheels)
    for lock in (root / "python").glob("*/lib/python*/site-packages/.lock"):
        lock.unlink()
    if args.version >= PRECOMPILE_FROM:
        compile_base(root)
    copy_runtime(scripts / "runtime.py", root / "runtime.py", args.version)
    shutil.copy2(scripts / "ghrah-desktop", root)
    shutil.copy2(args.product / "LICENSE", root)
    files = {}
    links = {}
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            links[name] = str(path.readlink())
        elif path.is_file():
            files[name] = digest(path)
    receipt = {
        "schema": 1,
        "platform": "linux-x86_64",
        "python": platform.python_version(),
        "uv": json.loads((root / "toolchain.json").read_bytes())["uv"],
        "files": files,
        "links": links,
    }
    (root / "bundle.json").write_text(json.dumps(receipt, indent=2) + "\n")
    checks = {
        n: digest(root / n)
        for n in (
            "bundle.json",
            "host.json",
            "toolchain.json",
            "release/runtime-plan.json",
            "release/runtime-requirements.txt",
            "bin/uv",
            "bin/python",
        )
    }
    (args.out / "checksums.json").write_text(json.dumps(checks, indent=2) + "\n")


if __name__ == "__main__":
    main()
