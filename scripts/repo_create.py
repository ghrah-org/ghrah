# SPDX-License-Identifier: Apache-2.0
"""从 GitHub 主线或 Windows 原生制品建立本地源。只生产系统包，不签发 Nightly。"""

import argparse
import datetime
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mei.index import Index
from mei.native_artifact import execution_target
from mei.package import inspect_package

from scripts import (
    build,
    local_batch,
    local_source,
    nightly,
    nightly_history,
    split_build,
)
from scripts.build import ROOT, read, require, sha, write

OPTIONAL = {"text-editor": "ghrah-text-editor"}


def checkout(work, name):
    """一次 fetch 固定 main 并按本机发行工具提供的公钥验签。"""
    require(re.fullmatch("[a-z][a-z0-9-]*", name), "无效的仓库名")
    dest = work / name
    dest.mkdir()
    build.run("git", "init", "-q", cwd=dest)
    url = f"https://github.com/ghrah-org/{name}.git"
    for attempt in range(3):
        try:
            subprocess.run(
                [
                    "git",
                    "fetch",
                    "-q",
                    "--depth=1",
                    "--no-tags",
                    url,
                    "refs/heads/main",
                ],
                cwd=dest,
                timeout=120,
                check=True,
            )
            break
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError):
            if attempt == 2:
                raise
            time.sleep(2**attempt)
    commit = build.output("git", "rev-parse", "FETCH_HEAD", cwd=dest)
    build.run("git", "verify-commit", commit, cwd=dest)
    build.run("git", "checkout", "-q", "--detach", commit, cwd=dest)
    split_build.clean(dest, commit)
    print(f"已验签 {name} {commit}", flush=True)
    return commit


def freeze(work, include):
    commit = checkout(work, "ghrah")
    dist = work / "ghrah"
    locks = {p.name: dist / p.relative_to(ROOT) for p in split_build.LOCKS}
    policy = tomllib.loads(locks["r31.toml"].read_text())
    policy.update(tomllib.loads(locks["nightly.toml"].read_text()))
    require(policy["branch"] == "main", "仅支持 main")
    require(
        platform.python_version() == policy["python"], f"需要 Python {policy['python']}"
    )
    split_build.validate(
        policy,
        layout=locks["packages.toml"],
        members_lock=locks["distribution-lock.json"],
    )
    optional = {name: OPTIONAL[name] for name in include}
    names = sorted(set(policy["sources"]).union(optional.values()))
    with ThreadPoolExecutor(max_workers=4) as pool:
        sources = dict(
            zip(names, pool.map(lambda name: checkout(work, name), names), strict=True)
        )
    return {
        "commit": commit,
        "policy": policy,
        "optional": optional,
        "optional_sources": {repo: sources[repo] for repo in optional.values()},
        "sources": {repo: sources[repo] for repo in policy["sources"]},
        "version": policy["version"],
        "locks": {name: sha(path) for name, path in locks.items()},
    }


def assemble(work, batch, wheels):
    dist = work / "ghrah"
    if wheels is None:
        print("下载并校验锁定依赖，预热 uv 和 pnpm 缓存", flush=True)
        split_build.warm(
            work, wheel_lock=dist / build.WHEELS.relative_to(ROOT), desktop=False
        )
        for repo in batch["optional_sources"]:
            build.run(
                "pnpm",
                "install",
                "--frozen-lockfile",
                "--ignore-scripts",
                cwd=work / repo,
            )
        wheels = work / "wheels"
    ledger = nightly_history.load_history(None)
    config = dict(
        batch["policy"],
        sources=batch["sources"],
        baseline_sources=batch["policy"]["sources"],
        serial=nightly_history.serial(
            datetime.datetime.now(datetime.UTC), ledger, local=True
        ),
    )
    print("构建 Linux 系统包与组合", flush=True)
    batch["revision"] = split_build.packages(
        work, config, wheels, ledger, distribution=dist
    )
    split_build.clean(dist, batch["commit"])
    return nightly.check(batch, work / "candidate")


def build_optional(work, batch, verified):
    """单独构建选装包，保持主版精确锁和重放输入不变。"""
    archives = []
    for name, repo in batch["optional"].items():
        commit = batch["optional_sources"][repo]
        dest = work / "parts" / name
        build.run(
            work / "env/bin/python",
            "-I",
            "-B",
            "-m",
            "mei",
            "recipe",
            "build",
            work / repo,
            "--target",
            build.TARGET,
            "--out",
            dest,
            cwd=work,
        )
        split_build.clean(work / repo, commit)
        entry = split_build.verify_part(dest, name, commit, None)
        archive = dest / "archives" / entry["file"]
        package = inspect_package(archive, entry["sha256"])["package"]
        require(
            package["id"] == name and name not in verified["packages"], "选装包名不符"
        )
        verified["packages"][name] = {
            "version": package["version"],
            "revision": package["revision"],
            "sha256": entry["sha256"],
        }
        verified.setdefault("optional", {})[name] = local_batch.receipt(
            read(dest / "build.json"), name, entry["sha256"]
        )
        archives.append(archive)
    return archives


def publish(work, root, batch, verified):
    extras = build_optional(work, batch, verified)
    print("核对管理包并在空根重放主版组合", flush=True)
    candidate = work / "candidate"
    runtime = candidate / "runtime"
    admin = candidate / "admin"
    Index.load(admin).verify()
    metadata = read(candidate / "candidate.json")
    receipts = metadata["files"]
    evidence = {
        "kind": "github-build",
        "repository": "ghrah-org/ghrah",
        "commit": batch["commit"],
        "sources": batch["sources"] | batch["optional_sources"],
        "locks": batch["locks"],
        "verified": verified,
        "builder_sha256": sha(Path(__file__)),
        "receipts": {
            k: v["sha256"] for k, v in receipts.items() if k.startswith("receipts/")
        },
    }
    result = local_source.publish(
        SimpleNamespace(action="import", source=root, batch=runtime),
        built={
            "index_pin": receipts["runtime/index/index.json"]["sha256"],
            "plan_pin": verified["plan_sha256"],
            "evidence": evidence,
        },
        extras=extras,
    )
    require(
        result["default"] == verified["packages"]["ghrah"]["sha256"], "新源组合不符"
    )
    shutil.copytree(admin, root / "admin")
    Index.load(root / "admin").verify()
    view = local_source.describe(root)
    write(
        root / "build-report.json",
        {
            "schema": 1,
            "kind": "ghrah-repo-create",
            "repository": evidence["repository"],
            "commit": batch["commit"],
            "sources": evidence["sources"],
            "target": local_batch.EXECUTION,
            "profile_sha256": view["default"],
            "index_sha256": view["index_sha256"],
            "admin_sha256": sha(root / "admin/index.json"),
            "verified": verified,
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    origin = parser.add_mutually_exclusive_group(required=True)
    origin.add_argument("--from-github", choices=["ghrah-org/ghrah"])
    origin.add_argument("--from-native", type=Path)
    parser.add_argument("--input-sha256")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--wheels", type=Path)
    parser.add_argument(
        "--keep-wheels", action="store_true", help="随新源保留通过发行锁校验的运行依赖"
    )
    parser.add_argument(
        "--include", action="append", choices=sorted(OPTIONAL), default=[]
    )
    args = parser.parse_args()
    if args.from_native:
        from scripts.native_source import create

        require(
            args.wheels
            and args.input_sha256
            and not args.include
            and not args.keep_wheels,
            "原生建源需要固定输入与依赖目录，不支持附加选项",
        )
        create(
            args.from_native.resolve(strict=True),
            args.input_sha256,
            args.wheels.resolve(strict=True),
            args.out.absolute(),
        )
        return
    require(
        execution_target() == "linux-x86_64-gnu" and not args.input_sha256,
        "需要 Linux x86_64 GNU",
    )
    root = args.out.absolute()
    require(not root.exists() and not root.is_symlink(), "建源目标已存在")
    os.environ.update(GIT_TERMINAL_PROMPT="0", PYTHONDONTWRITEBYTECODE="1")
    os.environ["PATH"] = (
        str(Path(sys.base_prefix) / "bin") + os.pathsep + os.environ["PATH"]
    )
    for key in ("MEI_INDEX", "MEI_ROOT", "NIGHTLY_REPOS"):
        os.environ.pop(key, None)
    with (
        tempfile.TemporaryDirectory(dir=root.parent) as tmp,
        tempfile.TemporaryDirectory() as keys,
    ):
        work = Path(tmp)
        os.environ.update(GNUPGHOME=keys, MEI_HOME=str(work / "client"))
        build.run(
            "gpg",
            "--batch",
            "--no-autostart",
            "--import",
            ROOT / ".github/release/sources.asc",
        )
        batch = freeze(work, args.include)
        verified = assemble(work, batch, args.wheels)
        publish(work, root, batch, verified)
        if args.keep_wheels:
            shutil.copytree(work / "candidate/wheels", root / "wheels")


if __name__ == "__main__":
    main()
