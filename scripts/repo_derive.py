# SPDX-License-Identifier: Apache-2.0
"""从本地配方派生已登记目录源的下一份开发组合。"""

import argparse
import json
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import tomllib

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mei.application.packaging import build_recipe
from mei.entity.revision import check_development_revision, identity_fields
from mei.entity.selection import release
from mei.errors import MeiError
from mei.package_contract import PackageRecord
from mei.recipe import load_recipe

from scripts import local_source
from scripts.build import require, sha
from scripts.local_batch import PLAN, TARGET, check_executor, digest, directory, regular
from scripts.local_upgrade import locked_source
from scripts.split_build import LOCK
from scripts.verify_package_releases import read


def next_identity(pin, entries):
    """撤回不释放序号。每个包只在自己的版本、基线修订和目标内递增。"""
    rows = [r for r in entries if r["id"] == pin["id"] and r["target"] == pin["target"]]
    numbers = [
        r.get("development_revision", 0)
        for r in rows
        if r["version"] == pin["version"] and r["revision"] == pin["revision"]
    ]
    require(numbers, f"源中没有基线包 {pin['id']}")
    number = max(numbers) + 1
    check_development_revision(number)
    proposed = dict(identity_fields(pin), development_revision=number)
    require(
        all(release(proposed) > release(r) for r in rows),
        f"{pin['id']} 已有更高的历史版本，请核对基线",
    )
    return proposed


def recipes(component, names, *, trial=False):
    """显式点名时使用发行清单映射，不扫描工作树或按仓库目录名猜测。"""
    component = component.expanduser().resolve(strict=True)
    groups = (
        tomllib.loads(LOCK.read_text(encoding="utf-8"))["recipes"]
        if names or trial
        else {}
    )
    if trial and not names and component.is_dir():
        # 按入口配方的真实输出关联同仓成员。独立子目录只构建该目录的配方。
        if (component / "ghrah/recipe.toml").is_file():
            entry = load_recipe(component, target=TARGET)
            candidates = [
                list(group)
                for group in groups.values()
                if any(group.get(name) == "." for name in entry.packages)
            ]
        else:
            candidates = [
                list(group)
                for group in groups.values()
                if all((component / path).exists() for path in group.values())
            ]
        require(len(candidates) <= 1, "组件映射不唯一，请显式指定 --package")
        if candidates:
            names = candidates[0]
    if not names:
        recipe = load_recipe(component, target=TARGET)
        require(len(recipe.packages) == 1, "每份配方须只输出一个包")
        return {next(iter(recipe.packages)): recipe}
    require(len(names) == len(set(names)), "重复指定了输出包")
    matches = [group for group in groups.values() if set(names) <= group.keys()]
    require(len(matches) == 1, "所选包须属于同一份已知组件仓清单")
    selected = {}
    for name in names:
        entry = component / matches[0][name]
        require(
            entry.resolve(strict=True).is_relative_to(component), "配方越出组件目录"
        )
        recipe = load_recipe(entry, target=TARGET)
        require(set(recipe.packages) == {name}, f"配方输出与指定成员不符 {name}")
        selected[name] = recipe
    return selected


def plan(root, selected, base, *, trial=False):
    with locked_source(root):
        index, _, key = local_source.snapshot(root)
        require(key, "软件源缺少可用的默认组合")
        require(base is None or digest(base) == key, "指定基线与当前默认组合不同")
        folder = root / "releases" / key
        assembly = read(folder / PLAN)["assembly"]
        pins = {r["id"]: r for r in assembly["lock"]["members"]}
        profile = assembly["profile"]
        changes = {}
        for name, recipe in selected.items():
            require(name in pins, f"当前组合不含成员 {name}")
            pin = pins[name]
            package = recipe.packages[name]
            require(
                pin["target"] == recipe.target
                and pin["version"] == package["version"]
                and (
                    pin["revision"] == package["revision"]
                    or (trial and package["revision"] == pin["revision"] + 1)
                ),
                f"{name} 配方与基线不符，需要 {pin['version']} r{pin['revision']} {pin['target']}",
            )
            changes[name] = {"before": pin, "after": next_identity(pin, index.entries)}
            if package["revision"] != pin["revision"]:
                changes[name]["recipe_revision"] = package["revision"]
        return {
            "kind": "ghrah-repo-derive",
            "schema": 1,
            "status": "planned",
            "previous_index_sha256": index.digest,
            "base": profile,
            "profile": next_identity(profile, index.entries),
            "members": changes,
        }


def content(archive):
    # 包记录覆盖文件表摘要、关系、制品与维护脚本。仅忽略本次分配的序号。
    record = PackageRecord(archive.read_bytes()).metadata()
    record.pop("development_revision", None)
    return record


def derive(args):
    root = directory(args.source)
    trial = getattr(args, "trial", False)
    wxc_exec = getattr(args, "wxc_exec", None)
    for binary, target in (
        (wxc_exec, "windows-x86_64"),
        (args.lxc_exec, "linux-x86_64"),
    ):
        if binary is not None:
            require(
                target == TARGET and binary.is_absolute(),
                f"需要 {TARGET} 本机执行器的绝对路径",
            )
    selected = recipes(args.component, args.package, trial=trial)
    report = plan(root, selected, args.base, trial=trial)
    if args.dry_run:
        return report
    base = report["base"]["sha256"]
    with tempfile.TemporaryDirectory(prefix="ghrah-derive-") as tmp:
        replacements = []
        for name, recipe in selected.items():
            item = report["members"][name]
            if "recipe_revision" in item:
                # 下一正式修订尚未入源。只改本次开发包身份，保留磁盘原文和来源摘要。
                package = dict(
                    recipe.packages[name], revision=item["before"]["revision"]
                )
                recipe = replace(recipe, packages={name: package})
            out = Path(tmp) / name
            result = build_recipe(
                recipe,
                out,
                development=True,
                development_revision=item["after"]["development_revision"],
                lxc_exec=args.lxc_exec,
                wxc_exec=wxc_exec,
            )
            receipt = read(out / "build.json", result["build"]["receipt_sha256"])
            check_executor(receipt, name)
            if receipt["actions"]:
                item["executor"] = receipt["executor"]
            item["receipt_sha256"] = result["build"]["receipt_sha256"]
            entry = result["archives"][name]
            before = regular(root / "pool" / (item["before"]["sha256"] + ".ghpkg"))
            if content(before) == content(out / "archives" / entry["file"]):
                item["after"] = item["before"]
                continue
            item["after"]["sha256"] = entry["sha256"]
            replacements.append((out / "build.json", item["receipt_sha256"]))
        # 构建时不占用写锁。提交时由唯一写入入口在锁内复核完整索引。
        if replacements:
            request = SimpleNamespace(
                action="derive",
                source=root,
                base=base,
                revision=None,
                development_revision=report["profile"]["development_revision"],
                replace=replacements,
            )
            event = local_source.publish(
                request, expected_index=report["previous_index_sha256"]
            )
            report["profile"]["sha256"] = event["profile"]
            report.update(
                status=event["status"],
                index_sha256=event["index_sha256"],
                plan_sha256=event["files"][PLAN],
            )
        else:
            with locked_source(root):
                require(
                    sha(root / "index.json") == report["previous_index_sha256"],
                    "制包期间软件源已变化，请重新派生",
                )
                report.update(
                    status="unchanged",
                    profile=report["base"],
                    index_sha256=report["previous_index_sha256"],
                    plan_sha256=sha(root / "releases" / base / PLAN),
                )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--component", type=Path, required=True)
    parser.add_argument("--package", action="append", default=[])
    parser.add_argument("--base")
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--lxc-exec", type=Path)
    options.add_argument("--wxc-exec", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--trial", action="store_true", help="为开发桌面选择组件输出并沿用源内基线"
    )
    args = parser.parse_args()
    try:
        report = derive(args)
    except (MeiError, ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
