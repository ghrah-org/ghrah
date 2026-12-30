# SPDX-License-Identifier: Apache-2.0
"""核验 Windows 原生提交包和开发快照，构建独立开发源。"""

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import tomllib
from pathlib import Path
from types import SimpleNamespace

from mei import recipe_wxc
from mei.index import Index
from mei.package_allocation import encode_record
from mei.package_contract import PackageRecord

from scripts import (
    build,
    local_source,
    native_recipes,
    package_tools,
    split_build,
    windows,
)
from scripts import (
    local_batch as batch,
)
from scripts.build import require, sha, write
from scripts.verify_package_releases import read

TARGET = windows.TARGET
ADMIN = ("mei", "ghrah-toolchain")


def config():
    return tomllib.loads(split_build.LOCK.read_text(encoding="utf8"))


def develop(folder, sources, executor, cache):
    """从与提交回执相同的干净检出构建首批开发包。"""
    expected = native_recipes.check_host(TARGET, executor)
    report = read(folder / "native/verified.json")
    require(
        report["executor"] == expected and report["target"] == TARGET,
        "需要 Windows 原生回执",
    )
    entries = native_recipes.projects(sources, report["sources"], config()["recipes"])
    require(entries.keys() == report["packages"].keys(), "制包清单与提交回执不符")
    env = native_recipes.cache_env(cache, TARGET)
    env.update(UV_OFFLINE="1", UV_PYTHON_DOWNLOADS="never", npm_config_offline="true")
    out = folder / "dev"
    out.mkdir()
    for name, (repo, path) in entries.items():
        dest = out / name
        build.run(
            sys.executable,
            "-IB",
            "-m",
            "mei",
            "recipe",
            "build",
            path,
            "--target",
            TARGET,
            "--wxc-exec",
            executor,
            "--development",
            "--development-revision",
            "1",
            "--out",
            dest,
            env=env,
        )
        commit = report["sources"][repo]
        split_build.clean(sources / repo, commit)
        with tempfile.TemporaryDirectory() as tmp:
            archive = member(folder, name, commit, report["packages"][name], Path(tmp))
            build.run(sys.executable, "-IB", "-m", "mei", "verify", archive, env=env)


def inputs(folder, sources, revision, admin_revision):
    """记录受信取源方已验签的提交和实际输入摘要，不能用此步骤代替验签。"""
    recipes = config()["recipes"]
    require(
        set(sources) == set(recipes) | set(ADMIN) | {"ghrah"}
        and all(re.fullmatch("[0-9a-f]{40}", v) for v in sources.values()),
        "需要发行仓和八仓完整提交",
    )
    require(0 < revision <= 2147483647 and 1 < admin_revision <= 2147483647, "修订无效")
    names = [name for items in recipes.values() for name in items]
    paths = ["native/verified.json"]
    for name in names:
        paths.extend([f"native/first/{name}/build.json", f"dev/{name}/build.json"])
    for name in ADMIN:
        paths.append(f"{name}/ghrah/recipe.toml")
        (wheel,) = (folder / "tools").glob(name.replace("-", "_") + "-*.whl")
        paths.append("tools/" + wheel.name)
    return {
        "kind": "native-development",
        "schema": 1,
        "target": TARGET,
        "sources": sources,
        "revision": revision,
        "admin_revision": admin_revision,
        "locks": {
            p.name: sha(p)
            for p in (split_build.LOCK, split_build.LAYOUT, windows.WHEELS)
        },
        "files": {p: sha(batch.regular(folder / p)) for p in paths},
    }


def member(folder, name, commit, entry, work, *, pins=None):
    """开发包与提交包必须具有相同来源、构建动作和完整载荷。"""
    records = []
    for mode, prefix in (("commit", "native/first"), ("development", "dev")):
        root = batch.directory(folder / prefix / name)
        expected = pins[f"{prefix}/{name}/build.json"] if pins is not None else None
        receipt = read(batch.regular(root / "build.json"), expected)
        require(
            receipt["source_mode"] == mode
            and receipt["host"] == receipt["target"] == TARGET
            and receipt["offline"] is True
            and receipt["executor"] == recipe_wxc.executor_receipt()
            and receipt["actions"]
            and set(receipt["sources"]) == {"main", "recipe"}
            and all(v["commit"] == commit for v in receipt["sources"].values())
            and set(receipt["archives"]) == {name},
            f"原生构建回执不符 {name}",
        )
        item = receipt["archives"][name]
        if mode == "commit":
            require(
                item == entry and "development_revision" not in receipt,
                f"提交归档不符 {name}",
            )
            evidence = batch.receipt(receipt, name, entry["sha256"])
        else:
            evidence = batch.development_receipt(receipt, name, item["sha256"])
            require(evidence["development_revision"] == 1, f"新源需要 dev.1 {name}")
        file = item["file"]
        require(
            Path(file).name == file and file.endswith(".ghpkg") and ":" not in file,
            "归档路径越界",
        )
        archive = batch.regular(batch.directory(root / "archives") / file)
        data = archive.read_bytes()
        package = PackageRecord(data)
        meta = package.metadata()
        require(
            len(data) == item["size"]
            and package.pin()["sha256"] == item["sha256"]
            and meta["id"] == name
            and meta["target"] == TARGET
            and meta.get("development_revision") == evidence.get("development_revision")
            and hashlib.sha256(encode_record(meta)).hexdigest()
            == receipt["packages"][name],
            f"包身份或内容与回执不符 {name}",
        )
        meta.pop("development_revision", None)
        records.append(
            (
                meta,
                receipt["sources"],
                receipt["actions"],
                receipt["recipe"],
                evidence["tools"],
            )
        )
    require(records[0] == records[1], f"提交包和开发快照不一致 {name}")
    dest = work / "parts" / name
    (dest / "archives").mkdir(parents=True)
    path = dest / "archives" / file
    path.write_bytes(data)
    base = dest / "packages" / name
    (base / "control").mkdir(parents=True)
    write(base / "control/files.json", package.files())
    package.materialize(base / "data")
    return path


def assemble(folder, deps, work, spec):
    policy = config()
    native = read(
        folder / "native/verified.json", spec["files"]["native/verified.json"]
    )
    sources = spec["sources"]
    names = {n for items in policy["recipes"].values() for n in items}
    require(
        native["target"] == TARGET
        and native["executor"] == recipe_wxc.executor_receipt()
        and native["sources"] == {repo: sources[repo] for repo in policy["recipes"]}
        and set(native["packages"]) == names
        and len(names) == 10,
        "需要同批六仓十份 Windows 原生包",
    )
    for src, relative in windows.platform_wheels(deps):
        dest = work / relative
        dest.parent.mkdir(exist_ok=True)
        shutil.copyfile(src, dest)
    list(windows.platform_wheels(work))
    paths = {}
    for repo, items in policy["recipes"].items():
        for name in items:
            paths[name] = member(
                folder,
                name,
                sources[repo],
                native["packages"][name],
                work,
                pins=spec["files"],
            )
    selection = work / "selection"
    selection.mkdir()
    shutil.copyfile(split_build.LAYOUT, selection / "packages.toml")
    split_build.grant_personal_skill(work, policy)
    split_build.grant_directory_picker(work, policy)
    (work / "candidate/receipts").mkdir(parents=True)
    for key, digest in spec["files"].items():
        if key.startswith("tools/") or key.endswith("/recipe.toml"):
            dest = work / ("candidate" if key.startswith("tools/") else ".") / key
            dest.parent.mkdir(parents=True, exist_ok=True)
            batch.copy_file(folder / key, dest, digest)
    write(work / "admin.json", dict.fromkeys(ADMIN, spec["admin_revision"]))
    package_tools.indexes(work, policy, target=TARGET)
    wheels = sorted((work / "parts").glob("*/packages/*/data/**/*.whl"))
    # 设置服务另带 Observer 客户端，按已验包中的全部 wheel 求解。
    build.lock_dependencies(work, wheels, work / "wheels")
    members = Index.load(selection / "index")
    members.verify()
    return batch.assemble(work, selection, paths, members, spec["revision"], 1)


def create(folder, pin, deps, out):
    require(
        batch.EXECUTION == TARGET and sys.version_info[:3] == (3, 15, 2),
        "需要 Windows x64 和 Python 3.15.2",
    )
    require(not out.exists() and not out.is_symlink(), "需要新建源目录")
    spec = read(batch.regular(folder / "source.json"), batch.digest(pin))
    require(
        spec
        == inputs(folder, spec["sources"], spec["revision"], spec["admin_revision"]),
        "输入清单或固定摘要不符",
    )
    out.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        work = Path(tmp)
        os.environ.update(
            MEI_HOME=str(work / "client"),
            UV_OFFLINE="1",
            UV_NO_INDEX="1",
            UV_NO_CONFIG="1",
            UV_PYTHON_DOWNLOADS="never",
        )
        runtime = assemble(folder, deps, work, spec)
        root = work / "source"
        plan = sha(runtime / "release" / batch.PLAN)
        evidence = {"kind": spec["kind"], "input_sha256": pin, "inputs": spec}
        result = local_source.publish(
            SimpleNamespace(action="import", source=root, batch=runtime),
            built={
                "index_pin": sha(runtime / "index/index.json"),
                "plan_pin": plan,
                "evidence": evidence,
            },
        )
        admin = root / "admin"
        batch.copy_file(folder / "source.json", root / "source.json", pin)
        (work / "candidate/admin").rename(admin)
        indexes = [Index.load(root), Index.load(admin)]
        for index in indexes:
            index.verify()
        packages = {
            r["id"]: {
                k: r[k]
                for k in ("version", "revision", "development_revision", "sha256")
                if k in r
            }
            for index in indexes
            for r in index.entries
        }
        require(
            len(packages) == 13
            and all(packages[n]["revision"] == spec["admin_revision"] for n in ADMIN),
            "管理包或运行包集合不符",
        )
        write(
            root / "build-report.json",
            {
                "schema": 1,
                "kind": "ghrah-repo-create",
                "repository": "ghrah-org/ghrah",
                "commit": spec["sources"]["ghrah"],
                "sources": {k: v for k, v in spec["sources"].items() if k != "ghrah"},
                "target": batch.EXECUTION,
                "input_sha256": pin,
                "profile_sha256": result["default"],
                "index_sha256": indexes[0].digest,
                "admin_sha256": indexes[1].digest,
                "verified": {
                    "packages": packages,
                    "plan_sha256": plan,
                    "members_sha256": sha(runtime / "release/distribution-lock.json"),
                    "requirements_sha256": sha(
                        runtime / "release/runtime-requirements.txt"
                    ),
                },
            },
        )
        root.rename(out)


def replay(root):
    """从已提交目录源重放当前组合。只使用对应批次的索引和按摘要存放的原包。"""
    with (
        local_source.source_lock(root, shared=True),
        tempfile.TemporaryDirectory() as tmp,
    ):
        index, events, key = local_source.snapshot(root)
        require(key is not None, "没有活动组合")
        if batch.EXECUTION == TARGET and any(
            (root / p).exists() for p in ("admin", "source.json", "build-report.json")
        ):
            from ghrah_toolchain.commands.repo import _verify

            if len(events) == 1:
                _verify(root, "ghrah-org/ghrah", TARGET, [])
            else:
                Index.load(
                    root / "admin",
                    expected=read(root / "build-report.json")["admin_sha256"],
                ).verify()
        docs = root / "releases" / key
        pins = next(e["files"] for e in events if e.get("profile") == key)
        work = Path(tmp)
        runtime = work / "runtime"
        (runtime / "index/pool").mkdir(parents=True)
        batch.copy_file(
            docs / "index.json", runtime / "index/index.json", pins["index.json"]
        )
        for row in Index.load(runtime / "index").entries:
            dest = runtime / "index/pool" / (row["sha256"] + ".ghpkg")
            batch.copy_file(root / "pool" / dest.name, dest, row["sha256"])
        (runtime / "release").mkdir()
        for name in batch.DOCUMENTS:
            batch.copy_file(docs / name, runtime / "release" / name, pins[name])
        batch.validate(runtime, work, pins[batch.PLAN], read(docs / "origin.json"))
        return {
            "index_sha256": index.digest,
            "profile_sha256": key,
            "plan_sha256": pins[batch.PLAN],
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    snapshot = commands.add_parser("develop")
    for name in ("inputs", "sources", "executor", "cache"):
        snapshot.add_argument("--" + name, type=Path, required=True)
    freeze = commands.add_parser("freeze")
    freeze.add_argument("--inputs", type=Path, required=True)
    freeze.add_argument("--commits", type=Path, required=True)
    freeze.add_argument("--revision", type=int, required=True)
    freeze.add_argument("--admin-revision", type=int, required=True)
    commands.add_parser("replay").add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "develop":
        develop(
            args.inputs.resolve(strict=True),
            args.sources.resolve(strict=True),
            args.executor.resolve(strict=True),
            args.cache.resolve(strict=True),
        )
    elif args.action == "freeze":
        path = args.inputs / "source.json"
        require(not path.exists() and not path.is_symlink(), "输入清单已存在")
        write(
            path,
            inputs(args.inputs, read(args.commits), args.revision, args.admin_revision),
        )
        print(sha(path))
    else:
        print(json.dumps(replay(args.source.resolve(strict=True))))


if __name__ == "__main__":
    main()
