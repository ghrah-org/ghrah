# SPDX-License-Identifier: Apache-2.0
"""从本地累计源选定两代原包，预览和换代共同使用工具链的精确重放。"""

import fcntl
import hashlib
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

from ghrah_toolchain import local_update, update_journal
from ghrah_toolchain.layout import DistroLayout, resolve_distro_root
from ghrah_toolchain.locks import acquire_distro_lock
from mei import channel_cache, sources
from mei.errors import MeiError
from mei.index import Index

from scripts.build import require
from scripts.local_batch import (
    EXECUTION,
    PLAN,
    digest,
    directory,
    regular,
    revision_text,
)
from scripts.local_source import profiles, snapshot
from scripts.verify_package_releases import read

LIFETIME = 24 * 3600
# 数据目录大小可能随工作变化，不参与目标身份比较。
BOUND = (
    "name",
    "baseline",
    "candidate",
    "root_id",
    "target",
    "source_sha256",
    "configuration",
    "service_contract_sha256",
    "changes",
    "rollback",
    "requires_stop",
    "changed_archive_bytes",
    "previous_good",
)


@contextmanager
def locked_source(path):
    """与发布者的写锁互斥，直到本次操作返回。"""
    root = directory(path.expanduser()).resolve()
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        yield root
    finally:
        os.close(fd)


def layout_for(name):
    layout = DistroLayout(directory(resolve_distro_root(name).absolute()))
    directory(layout.generations)
    require(not (layout.root / ".kernel-recovery.json").exists(), "请先处理跨内核切换")
    return layout


def release_plan(root, index, key):
    row = profiles(index).get(digest(key))
    require(row is not None, f"源中缺少组合原包 {key}，请先导入对应批次")
    require(not row["yanked"], f"组合已撤回 {key}")
    return regular(root / "releases" / key / PLAN)


def archives(root, index, doc):
    """两个精确锁的并集，涵盖已装旧代。不得用最新版本补缺。"""
    wanted = set()
    for side in ("baseline", "candidate"):
        entry = doc[side]
        key = entry["profile"]["sha256"]
        path = release_plan(root, index, key)
        plan = read(path, entry["runtime_plan_sha256"])
        wanted.add(key)
        wanted.update(pin["sha256"] for pin in plan["assembly"]["lock"]["members"])
    return sorted(wanted)


def cache_report(index, wanted):
    # 按 mei 的归档规则复核共享缓存。预览不创建、不修复缓存。
    cache = Index(
        sources._home() / "binary-cache", index.entries, index.digest, binary=True
    )
    rows = {row["sha256"]: row for row in index.entries}
    missing = []
    for key in wanted:
        row = rows[key]
        try:
            cache.inspect(row)
        except (MeiError, OSError):
            fields = ("id", "revision", "development_revision", "sha256", "size")
            missing.append({k: row[k] for k in fields if k in row})
    return {"missing": missing, "bytes": sum(row["size"] for row in missing)}


def checksum(doc):
    raw = json.dumps(
        doc, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode()
    return hashlib.sha256(raw).hexdigest()


def preview(args):
    layout = layout_for(args.instance)
    with locked_source(args.source) as root:
        index, _, default = snapshot(root)
        key = default if args.profile is None else args.profile
        require(key, "源中没有可选组合")
        plan = release_plan(root, index, key)
        result = local_update.local_update(args.instance, plan=plan, indexes=[root])
        require(result["source_sha256"] == index.digest, "源在预览期间变化")
        wanted = archives(root, index, result)
        now = int(time.time())
        doc = {
            "kind": "local-upgrade",
            "schema": 1,
            "created": now,
            "expires": now + LIFETIME,
            "source": str(root),
            "instance_root": str(layout.root.resolve()),
            "mei_home": str(sources._home()),
            "archives": wanted,
            "cache": cache_report(index, wanted),
            "preview": result,
        }
        doc["sha256"] = checksum(doc)
        output = args.out.expanduser()
        data = Path(result["configuration"]["data_identity"][0])
        for reserved in (
            layout.root.resolve(),
            data,
            Path(result["configuration"]["snapshots"]),
            root,
            sources._home(),
        ):
            require(
                not output.resolve().is_relative_to(reserved),
                "请将预览保存到实例、数据、缓存和源目录外",
            )
        with output.open("x", encoding="utf-8") as file:
            json.dump(doc, file, ensure_ascii=False, indent=2)
            file.write("\n")
        return doc


def load_preview(path):
    doc = read(regular(path.expanduser()))
    require(doc["kind"] == "local-upgrade" and doc["schema"] == 1, "预览格式不符")
    pin = doc.pop("sha256")
    require(checksum(doc) == pin, "预览文件发生变化，请重新预览")
    require(str(sources._home()) == doc["mei_home"], "mei 管理目录变化，请重新预览")
    return doc


def check_time(doc):
    require(
        doc["created"] <= time.time() < doc["expires"] == doc["created"] + LIFETIME,
        "预览尚未生效或已过期，请重新预览",
    )


def compare(saved, actual):
    for key in BOUND:
        require(saved[key] == actual[key], f"预览与实际 {key} 不一致，请重新预览")


def check_instance(layout, saved):
    local_update._bound(layout, saved)
    require(
        local_update._current(layout).version == saved["baseline"]["generation"],
        "当前安装代变化，请先查询操作状态并重新预览",
    )
    previous = layout.last_good.resolve().name if layout.last_good.exists() else None
    require(previous == saved["previous_good"], "上次成功启动的安装代变化，请重新预览")


def sync(root, index, wanted):
    """只更新已登记的目录源，不改变默认源，也不使用 MEI_INDEX。"""
    names = [
        name
        for name, record in sources.configure("list")["sources"].items()
        if record.get("kind") == "directory"
        and record["path"] == str(root)
        and record["channel"] == index.suite
        and record["target"] == EXECUTION
    ]
    require(names, f"请先用 mei source add-directory 登记 {root}，目标 {EXECUTION}")
    name = min(names)
    source = sources.configure("sync", name, archives=tuple(wanted))["sources"][name]
    require(
        source["kind"] == "directory"
        and source["path"] == str(root)
        and source["sha256"] == index.digest
        and source["target"] == EXECUTION,
        "同步期间来源改变，请重新预览",
    )
    cache = channel_cache.cached(sources._home(), source)
    return cache.root, source["transfer"]


def resume(layout, operation, saved):
    """操作已进入切换阶段时只查证，不按新索引重做。"""
    folder = update_journal.directory(layout, operation)
    doc = local_update._active(layout, operation)
    if doc:
        compare(saved, doc)
        if doc["state"] != "before-stop":
            return local_update.local_update(layout.root.name, operation=operation)
    elif folder.exists():
        # 工具链可能在暂存提交和写入 before-stop 回执之间中断。
        compare(saved, read(regular(folder / "intent.json")))
    return None


def execute(args):
    doc = load_preview(args.preview)
    saved = doc["preview"]
    layout = layout_for(saved["name"])
    require(
        str(layout.root.resolve()) == doc["instance_root"], "实例路径变化，请重新预览"
    )
    operation = args.operation if args.action == "apply" else None
    if operation is not None:
        result = resume(layout, operation, saved)
        if result:
            return result
    check_time(doc)
    check_instance(layout, saved)
    with locked_source(Path(doc["source"])) as root:
        require(str(root) == doc["source"], "软件源路径变化，请重新预览")
        index, _, _ = snapshot(root)
        require(index.digest == saved["source_sha256"], "源或撤回记录变化，请重新预览")
        wanted = archives(root, index, saved)
        require(wanted == doc["archives"], "两代所需归档变化，请重新预览")
        plan = release_plan(root, index, saved["candidate"]["profile"]["sha256"])
        cache, transfer = sync(root, index, wanted)
        if operation is None:
            return {
                "state": "fetched",
                "source_sha256": index.digest,
                "transfer": transfer,
            }
        # 0.3.0a7 的公开命令在进入实例锁后会直接暂存并可能切换。
        # 在同一把锁中复核用户看到的基线，再交还原事务，避免两次调用之间被换代。
        with acquire_distro_lock(layout.root):
            require(
                layout_for(saved["name"]).root.resolve() == Path(doc["instance_root"]),
                "实例路径发生变化",
            )
            result = resume(layout, operation, saved)
            if result:
                return result
            pending = update_journal.pending(layout)
            if pending:
                require(
                    pending["operation"] == operation,
                    "另有未完成的操作，请先确认或恢复",
                )
                check_instance(layout, pending)
            else:
                actual = local_update.local_update(
                    saved["name"], plan=plan, indexes=[cache]
                )
                compare(saved, actual)
            check_time(doc)
            raw = plan.read_bytes()
            require(
                hashlib.sha256(raw).hexdigest()
                == saved["candidate"]["runtime_plan_sha256"],
                "目标运行计划变化，请重新预览",
            )
            result = local_update._prepare_update(layout, raw, [cache], operation)
            return {**result, "transfer": transfer}


def register(commands):
    sub = commands.add_parser("preview", help="预览已有实例升级，不改安装或缓存")
    sub.add_argument("--source", type=Path, required=True)
    sub.add_argument("--instance", required=True)
    sub.add_argument("--profile", help="组合包完整摘要，默认选择本次预览的当前组合")
    sub.add_argument("--out", type=Path, required=True)
    sub.add_argument("--json", action="store_true")
    for action, label in (
        ("fetch", "只补齐预览指定的两代归档"),
        ("apply", "按预览和操作号提交或继续升级"),
    ):
        sub = commands.add_parser(action, help=label)
        sub.add_argument("--preview", type=Path, required=True)
        sub.add_argument("--json", action="store_true")
        if action == "apply":
            sub.add_argument("--operation", required=True)


def report(result):
    if "preview" in result:

        def version(item):
            return f"{item['version']} r{revision_text(item)}" if item else "无"

        previewed = result["preview"]
        print(f"实例 {previewed['name']}  {result['instance_root']}")
        print("当前安装代", previewed["baseline"]["generation"])
        print("源索引", previewed["source_sha256"])
        print("目标组合", previewed["candidate"]["profile"]["sha256"])
        print("目标计划", previewed["candidate"]["runtime_plan_sha256"])
        for row in previewed["changes"]:
            print(f"  {row['id']}  {version(row['before'])} → {version(row['after'])}")
        print(
            f"变化归档 {previewed['changed_archive_bytes']} 字节，需补齐 {result['cache']['bytes']} 字节"
        )
        for row in result["cache"]["missing"]:
            print(
                f"  {row['id']} r{revision_text(row)}  {row['size']} 字节  {row['sha256']}"
            )
        recovery = {
            "no-change": "没有变化",
            "verify-data": "恢复前需验证数据兼容性",
            "manual-after-start": "候选启动后无法保证自动恢复，需人工核对数据",
        }
        print(
            f"停机 {'需要' if previewed['requires_stop'] else '无需'}，{recovery[previewed['rollback']]}"
        )
        space = previewed["space_bytes"]
        print(
            f"空间估算（字节） 暂存 {space['staged']}，数据快照 {space['data_copy']}，保留旧代 {space['previous_generation']}"
        )
        return
    print("状态", result["state"])
    if result.get("operation"):
        print("操作号", result["operation"])
    if result.get("transfer"):
        print("本次复制归档字节", result["transfer"]["archive_bytes"])
    if result["state"] == "before-stop":
        print(
            f"请先保存工作。准备好后执行 ghrah distro stop {result['name']}，再以原操作号重复 apply。"
        )
    if result["state"] == "switched":
        print(
            f"请执行 ghrah distro start {result['name']}，验证服务和业务数据后再确认。"
        )
    if result["state"] in ("switched", "validating"):
        print(
            f"确认命令  ghrah distro local-update {result['name']} --operation {result['operation']} --confirm --json"
        )
    if result["state"] in ("manual", "before-switch", "restoring"):
        print(
            f"请先核对指针和恢复条件  ghrah distro local-update {result['name']} --operation {result['operation']} --json"
        )
