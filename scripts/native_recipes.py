"""用已验签的六仓检出，在本机通过 MXC 离线制包两次。"""

import argparse
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from scripts import split_build
from scripts.build import TARGET, read, require, run, sha, write

WINDOWS = "windows-x86_64"
EXECUTORS = {WINDOWS: "wxc-exec", TARGET: "lxc-exec"}


def check_host(target, executor):
    require(sys.version_info[:3] == (3, 15, 2), "需要 Python 3.15.2")
    require(
        sys.platform == ("win32" if target == WINDOWS else "linux")
        and platform.machine().lower() in ("amd64", "x86_64"),
        f"需要 {target} 本机环境",
    )
    require(executor.is_file(), f"缺少 {EXECUTORS[target]} 执行器")
    # 使用同一环境安装的 mei 固定官方二进制，实际调用仍由 mei 再次检查。
    from mei import recipe_mxc, recipe_wxc

    backend = recipe_wxc if target == WINDOWS else recipe_mxc
    expected = backend.executor_receipt()
    require(sha(executor) == expected["sha256"], "MXC 执行器摘要不符")
    return expected


def projects(sources, commits, recipes):
    require(commits.keys() == recipes.keys(), "提交清单与配方仓不符")
    result = {}
    for repo, entries in recipes.items():
        root = (sources / repo).resolve(strict=True)
        split_build.clean(root, commits[repo])
        for name, entry in entries.items():
            path = (root / entry).resolve(strict=True)
            require(
                path.is_relative_to(root) and name not in result,
                f"配方路径或归属错误 {name}",
            )
            result[name] = (repo, path)
    return result


def cache_env(cache, target):
    env = dict(os.environ, CI="true", UV_NO_CONFIG="1", UV_CACHE_DIR=str(cache / "uv"))
    if target == WINDOWS:
        env.update(
            pnpm_config_store_dir=str(cache / "pnpm"),
            pnpm_config_cache_dir=str(cache / "meta"),
            pnpm_config_node_linker="hoisted",
        )
    else:
        env.update(
            XDG_CACHE_HOME=str(cache),
            PNPM_HOME=str(cache / "pnpm-home"),
            pnpm_config_store_dir=str(cache / "pnpm-home/store"),
        )
    return env


def warm(entries, env, target):
    """只在临时目录安装构建依赖，不在检出中运行安装脚本。"""
    with tempfile.TemporaryDirectory(dir=Path(env["UV_CACHE_DIR"]).parent) as tmp:
        root = Path(tmp)
        requirements = []
        for name, (_, path) in entries.items():
            # Observer 的壳配方与实际 Web 工程不在同一目录。
            if name == "ghrah-observer":
                path = path.parents[1] / "ghrah-observer-web"
            constraints = path / "uv-build-constraints.txt"
            if constraints.is_file():
                requirements.extend(["-r", constraints])
                continue
            dest = root / name
            dest.mkdir()
            for file in ("package.json", "pnpm-lock.yaml"):
                shutil.copyfile(path / file, dest / file)
            vendor = path / "src/vendor"
            if vendor.is_dir():
                shutil.copytree(vendor, dest / "src/vendor")
            run(
                "pnpm.exe" if target == WINDOWS else "pnpm",
                "install",
                "--ignore-scripts",
                "--frozen-lockfile",
                cwd=dest,
                env=env,
            )
        run(
            "uv",
            "pip",
            "install",
            "--no-config",
            "--only-binary",
            ":all:",
            "--python",
            sys.executable,
            "--target",
            root / "deps",
            *requirements,
            cwd=root,
            env=env,
        )


def build_one(path, dest, name, commit, target, executor, expected, env):
    mei = (sys.executable, "-IB", "-m", "mei")
    run(
        *mei,
        "recipe",
        "build",
        path,
        "--target",
        target,
        "--" + EXECUTORS[target],
        executor,
        "--out",
        dest,
        env=env,
    )
    entry = split_build.verify_part(dest, name, commit, None, target=target)
    record = read(dest / "build.json")
    require(
        record["host"] == target
        and record["offline"] is True
        and record["executor"] == expected
        and record["actions"]
        and record["tools"],
        f"原生构建回执不符 {name}",
    )
    run(*mei, "verify", dest / "archives" / entry["file"], env=env)
    return record


def build(args):
    expected = check_host(args.target, args.executor)
    commits = read(args.commits)
    recipes = tomllib.loads(split_build.LOCK.read_text(encoding="utf8"))["recipes"]
    entries = projects(args.sources, commits, recipes)
    env = cache_env(args.cache, args.target)
    args.out.mkdir(parents=True)
    if args.prepare:
        args.cache.mkdir(parents=True)
        warm(entries, env, args.target)
    require(args.cache.is_dir(), "请先用 --prepare 预热独立缓存")
    env.update(UV_OFFLINE="1", UV_PYTHON_DOWNLOADS="never", npm_config_offline="true")
    records = {}
    for folder in ("first", "repeat"):
        dest = args.out / folder
        dest.mkdir()
        for name, (repo, path) in entries.items():
            record = build_one(
                path,
                dest / name,
                name,
                commits[repo],
                args.target,
                args.executor,
                expected,
                env,
            )
            require(
                records.setdefault(name, record) == record, f"两轮构建回执不一致 {name}"
            )
        for repo, commit in commits.items():
            split_build.clean(args.sources / repo, commit)
    write(
        args.out / "verified.json",
        {
            "target": args.target,
            "sources": commits,
            "executor": expected,
            "packages": {n: r["archives"][n] for n, r in records.items()},
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=EXECUTORS, required=True)
    for name in ("sources", "commits", "cache", "executor", "out"):
        parser.add_argument(
            "--" + name, type=lambda value: Path(value).resolve(), required=True
        )
    parser.add_argument("--prepare", action="store_true", help="先联网预热新的独立缓存")
    try:
        build(parser.parse_args())
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"原生制包失败：{error}\n")


if __name__ == "__main__":
    main()
