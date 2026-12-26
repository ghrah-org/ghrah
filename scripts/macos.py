"""在 macOS 或 Linux 上从固定提交构建双架构 Observer 独立宿主。"""

import argparse
import json
import os
import sys
import tomllib
from pathlib import Path

from build import LOCK, ROOT, checkout, output, read, require, run, sha, write

ARCHIVE = "ghrah-observer-macos-universal.zip"
TARGET = "darwin-universal"


def environment(work, sdk, sysroot):
    env = os.environ.copy()
    env.update(SDKROOT=str(sdk), MACOSX_DEPLOYMENT_TARGET="12.0")
    for rust, apple in (("aarch64", "arm64"), ("x86_64", "x86_64")):
        libs = sysroot / f"lib/rustlib/{rust}-apple-darwin/lib"
        require(any(libs.glob("libstd-*.rlib")), f"缺少目标标准库 {libs}")
        # objc2 的辅助库由 cc-rs 单独编译，不能沿用 Linux 的系统 cc。
        env[f"CC_{rust}_apple_darwin"] = "clang"
        env[f"AR_{rust}_apple_darwin"] = "llvm-ar"
        linker = work / f"ld-{apple}"
        linker.write_text(
            "#!/bin/sh\n"
            f'exec clang --target={apple}-apple-macos12 -fuse-ld=lld -isysroot "$SDKROOT" "$@"\n'
        )
        linker.chmod(0o755)
        prefix = f"CARGO_TARGET_{rust.upper()}_APPLE_DARWIN"
        env[prefix + "_LINKER"] = str(linker)
        env[prefix + "_RUSTFLAGS"] = f"--sysroot={sysroot}"
    return env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("monorepo", "work", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("sdk", "sysroot"):
        parser.add_argument("--" + name, type=Path, required=sys.platform != "darwin")
    args = parser.parse_args()
    work = args.work.resolve()
    out = args.out.absolute()
    require(not out.exists() and not out.is_symlink(), "输出目录已存在")
    tools = {
        name: output(name, "--version").splitlines()[0]
        for name in ("cargo", "clang", "rcodesign")
    }
    work.mkdir(parents=True)
    if sys.platform == "darwin":
        tools["sdk"] = output("xcrun", "--sdk", "macosx", "--show-sdk-version")
        env = dict(os.environ, MACOSX_DEPLOYMENT_TARGET="12.0")
    else:
        sdk = args.sdk.resolve(strict=True)
        settings = read(sdk / "SDKSettings.json")
        require(settings["DefaultVariant"] == "macos", "请提供 macOS SDK")
        tools["sdk"] = settings["DisplayName"]
        tools["ld64.lld"] = output("ld64.lld", "--version")
        tools["llvm-lipo"] = output("llvm-lipo", "--version")
        env = environment(work, sdk, args.sysroot.resolve(strict=True))
    # tauri-build 会按应用配置重新设置 rustc 的部署目标，必须与链接器一致。
    env["TAURI_CONFIG"] = json.dumps(
        {"bundle": {"macOS": {"minimumSystemVersion": env["MACOSX_DEPLOYMENT_TARGET"]}}}
    )
    product = work / "product"
    commit = tomllib.loads(LOCK.read_text())["sources"]["ghrah-monorepo"]
    checkout(args.monorepo, product, commit)
    stage = work / "macos-universal"
    run(
        sys.executable,
        "-I",
        "-B",
        product / "scripts/export_desktop.py",
        "client",
        "--target",
        "tauri",
        "--platform",
        TARGET,
        "--out",
        stage,
        env=env,
    )
    host = read(stage / "host.json")
    digest = sha(stage / ARCHIVE)
    require(
        host["source_commit"] == commit
        and not host["dirty"]
        and host["platform"] == TARGET
        and host["runtime_included"] is False
        and host["signing"] == "ad-hoc"
        and (stage / (ARCHIVE + ".sha256")).read_text().split() == [digest, ARCHIVE],
        "独立宿主来源、平台或归档摘要不符",
    )
    write(
        stage / "candidate.json",
        {
            "kind": "ghrah-observer-macos-local",
            "schema": 1,
            "source_commit": commit,
            "version": host["version"],
            "tools": tools | {"rust": host["rust"]},
            "scripts": {
                name: sha(ROOT / "scripts" / name) for name in ("build.py", "macos.py")
            },
            "files": {ARCHIVE: digest, "host.json": sha(stage / "host.json")},
        },
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    stage.rename(out)
    print(out / ARCHIVE, digest)


if __name__ == "__main__":
    main()
