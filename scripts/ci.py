"""GitHub 托管构建的源码获取、依赖准备与平台交接。"""

import argparse
import os
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

import build
import windows

ROOT = build.ROOT
BASE = ROOT / ".build/ci-run"
PRODUCT = BASE / "ghrah-monorepo"
CHAIN = BASE / "ghrah-toolchain"
CANDIDATE = BASE / "candidate"
CONFIG = tomllib.loads(build.LOCK.read_text())
APP = PRODUCT / "ghrah-observer-tauri"


def sources(all_repos):
    BASE.mkdir(parents=True, exist_ok=True)
    for name, sha in CONFIG["sources"].items():
        if not all_repos and name != PRODUCT.name:
            continue
        path = BASE / name
        build.run("git", "init", "-q", path)
        build.run(
            "git",
            "fetch",
            "--depth=1",
            "--no-tags",
            f"https://github.com/ghrah-org/{name}.git",
            sha,
            cwd=path,
        )
        build.run("git", "checkout", "--detach", sha, cwd=path)
        build.run("git", "verify-commit", sha, cwd=path)
        build.require(
            build.output("git", "rev-parse", "HEAD", cwd=path) == sha, "上游提交不符"
        )


def fetch_wheels(product, chain, dest, *, linux_only=False):
    urls = {}
    for repo in (product, chain):
        for package in tomllib.loads((repo / "uv.lock").read_text())["package"]:
            for item in package.get("wheels", []):
                if "url" in item:
                    urls[item["hash"]] = item["url"]
    jobs = []
    for lock, folder in (
        (build.WHEELS, dest / "linux"),
        (windows.WHEELS, dest / "windows"),
    ):
        if linux_only and lock == windows.WHEELS:
            continue
        for row in lock.read_text().splitlines():
            digest, name = row.split()
            url = urls["sha256:" + digest]
            loc = urlsplit(url)
            build.require(
                loc.scheme == "https"
                and loc.netloc == "files.pythonhosted.org"
                and Path(loc.path).name == Path(name).name
                and (folder / name).resolve().is_relative_to(folder.resolve()),
                f"依赖来源不符 {name}",
            )
            jobs.append((url, folder / name, digest))

    def download(job):
        url, file, digest = job
        file.parent.mkdir(parents=True, exist_ok=True)
        build.run("curl", "-fsS", "--retry", "3", "--max-time", "90", url, "-o", file)
        build.require(build.sha(file) == digest, f"依赖摘要不符 {file.name}")

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(download, jobs))


def warm_tools():
    # 把构建前端和工具链的哈希锁预热到 uv 缓存，随后所有安装都离线运行。
    py = BASE / "deps/bin/python"
    build.run("uv", "venv", "--python", sys.executable, py.parent.parent)
    deps = BASE / "requirements.txt"
    build.run(
        "uv",
        "export",
        "--frozen",
        "--no-dev",
        "--no-emit-project",
        "--no-emit-package",
        "mei",
        "--no-header",
        "-o",
        deps,
        cwd=CHAIN,
    )
    build.run("uv", "pip", "install", "--python", py, "--require-hashes", "-r", deps)
    for constraints in (
        PRODUCT / "examples/subject-project-v2/uv-build-constraints.txt",
        BASE / "mei/uv-build-constraints.txt",
        CHAIN / "uv-build-constraints.txt",
    ):
        build.run("uv", "pip", "install", "--python", py, "-r", constraints)


def packages(*, linux_only=False):
    build.run(
        sys.executable,
        "-B",
        ROOT / "scripts/build.py",
        "--packages-only",
        "--monorepo",
        PRODUCT,
        "--mei",
        BASE / "mei",
        "--toolchain",
        CHAIN,
        "--wheels",
        BASE / "deps-cache/linux",
        "--out",
        CANDIDATE,
    )
    build.require(
        not build.read(CANDIDATE / "candidate.json")["distribution"]["dirty"],
        "发行仓不干净",
    )
    if not linux_only:
        windows.prepare(BASE, CANDIDATE, PRODUCT, BASE / "deps-cache/windows")


def linux():
    os.environ["UV_OFFLINE"] = "1"
    build.desktop(BASE, PRODUCT, Path(sys.executable), CONFIG, None)
    build.run(
        CANDIDATE / build.TARGET / "portable/bin/python",
        "-I",
        "-B",
        ROOT / "tests/verify_candidate.py",
        CANDIDATE,
    )


def win():
    plan = build.read(CANDIDATE / "runtime/release/runtime-plan.json")
    windows.bundle(BASE, PRODUCT, plan, CANDIDATE / windows.TARGET)
    build.run(sys.executable, "-I", "-B", ROOT / "tests/verify_windows.py", CANDIDATE)


def main():
    linux_only = os.environ.get("GHRAH_CI_LINUX_ONLY") == "true"
    actions = {
        "sources": lambda: sources(True),
        "product": lambda: sources(False),
        "wheels": lambda: fetch_wheels(
            PRODUCT, CHAIN, BASE / "deps-cache", linux_only=linux_only
        ),
        "warm": warm_tools,
        "packages": lambda: packages(linux_only=linux_only),
        "linux": linux,
        "windows": win,
    }
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=actions)
    actions[parser.parse_args().step]()


if __name__ == "__main__":
    main()
