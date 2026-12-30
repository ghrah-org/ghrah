# SPDX-License-Identifier: Apache-2.0
"""管理本机的累计目录源。活动 index.json 是唯一提交点。"""

import argparse
import json
import os
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from mei.channel import check_target
from mei.channel_cache import check_history
from mei.entity.resolution import Candidates
from mei.entity.selection import release
from mei.errors import MeiError
from mei.index import Index, build_index, location

from scripts import local_batch as batch
from scripts.build import require, sha, write
from scripts.local_batch import EXECUTION, PLAN, digest, directory, regular
from scripts.verify_package_releases import TARGETS, read

MARK = ".ghrah-local-source"
FORMAT = f"ghrah-local-source/1 {EXECUTION} unstable\n".encode()
FILES = (*batch.DOCUMENTS, "index.json", "origin.json")


@contextmanager
def source_lock(path, *, shared=False):
    if os.name == "nt":
        from ghrah_toolchain.locks import source_lock as windows_lock

        with windows_lock(path, shared=shared):
            yield
        return
    # 保留已有 Linux 工具 wheel 和目录锁协议。
    import fcntl

    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def sync_dir(path):
    if os.name == "nt":
        return
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def freeze(path):
    with path.open("r+b" if os.name == "nt" else "rb") as file:
        os.fsync(file.fileno())
    path.chmod(0o444)


@contextmanager
def writer(root):
    root.mkdir(parents=True, exist_ok=True)
    directory(root)
    with source_lock(root):
        marker = root / MARK
        if not marker.exists():
            require(not any(root.iterdir()), "拒绝接管已有目录，请新建独立的本地源")
            with marker.open("xb") as file:
                file.write(FORMAT)
            freeze(marker)
        require(regular(marker).read_bytes() == FORMAT, "本地源标识不符")
        for name in ("pool", "releases", "history"):
            child = root / name
            child.mkdir(exist_ok=True)
            directory(child)
        sync_dir(root)
        with tempfile.TemporaryDirectory(prefix=".stage-", dir=root) as temp:
            yield Path(temp)


def profiles(index):
    return {row["sha256"]: row for row in index.entries if row["id"] == "ghrah"}


def changes(old, new):
    before = {r["sha256"]: r for r in old.entries} if old else {}
    added, yanked = [], []
    for row in new.entries:
        key = row["sha256"]
        if key not in before:
            added.append(key)
        elif row["yanked"] and not before[key]["yanked"]:
            yanked.append(key)
    return {"added": sorted(added), "yanked": sorted(yanked)}


def history(root, index):
    """只沿活动索引的前驱链读取，忽略未完成的发布。"""
    events = []
    seen = set()
    while index:
        key = index.digest
        require(key not in seen, "历史记录成环")
        seen.add(key)
        folder = directory(root / "history" / key)
        event = read(regular(folder / "record.json"))
        require(
            event["index_sha256"] == key and sha(regular(folder / "index.json")) == key,
            f"历史索引不符 {key}",
        )
        prev = event["previous"]
        prior = None
        if prev is not None:
            prior = Index.load(
                directory(root / "history" / digest(prev)), expected=prev
            )
            check_history(prior, index)
        delta = changes(prior, index)
        require(delta == event["changes"], f"历史变更不符 {key}")
        if event["action"] == "yank":
            require(
                event["reason"].strip() and not delta["added"] and delta["yanked"],
                "撤回记录不完整",
            )
        else:
            require(
                event["action"] in ("import", "derive")
                and not delta["yanked"]
                and set(profiles(index)) - (set(profiles(prior)) if prior else set())
                == {event["profile"]},
                "组合历史不符",
            )
        events.append(event)
        index = prior
    return events


def check_selection(index, locks):
    """检查每个仍可用的精确锁，并复核 mei 对默认 ghrah 请求的实际选择。"""
    available = {row["sha256"] for row in index.entries if not row["yanked"]}
    active = available.intersection(locks)
    for key in active:
        missing = set(locks[key].values()) - available
        require(not missing, f"组合 {key} 仍锁定缺失或撤回成员 {sorted(missing)}")
    if active:
        selected, _ = Candidates(index.entries).solve({"ghrah"}, EXECUTION)
        key = selected["ghrah"]["sha256"]
        actual = {k: v["sha256"] for k, v in selected.items() if k != "ghrah"}
        mismatch = [
            k
            for k in sorted(actual.keys() | locks[key].keys())
            if locks[key].get(k) != actual.get(k)
        ]
        require(not mismatch, f"组合 {key} 将混选 {mismatch}，请一并处理相关成员")
        return key
    return None


def files(folder):
    return {name: sha(regular(folder / name)) for name in FILES}


def snapshot(root):
    directory(root)
    require(regular(root / MARK).read_bytes() == FORMAT, "本地源标识不符")
    for name in ("pool", "releases", "history"):
        directory(root / name)
    index = Index.load(root)
    check_target(index, EXECUTION)
    index.verify()
    events = history(root, index)
    locks = {}
    for event in events:
        if event["action"] == "yank":
            continue
        key = digest(event["profile"])
        folder = directory(root / "releases" / key)
        require(files(folder) == event["files"], f"组合伴随材料损坏 {key}")
        plan = read(folder / PLAN)
        assembly = plan["assembly"]
        require(
            assembly["profile"]["sha256"] == key
            and assembly["snapshot_target"] == EXECUTION
            and assembly["target"] == plan["target"] == TARGETS[batch.TARGET]
            and assembly["lock"] == read(folder / "distribution-lock.json"),
            f"组合计划不符 {key}",
        )
        locks[key] = {r["id"]: r["sha256"] for r in assembly["lock"]["members"]}
    require(locks.keys() == profiles(index).keys(), "发行计划与当前索引不符")
    default = check_selection(index, locks)
    return index, events, default


def describe(root):
    index, events, default = snapshot(root)
    versions = []
    for event in events:
        if event["action"] == "yank":
            continue
        key = event["profile"]
        row = profiles(index)[key]
        versions.append(
            {
                "version": row["version"],
                "revision": row["revision"],
                **{k: row[k] for k in ("development_revision",) if k in row},
                "sha256": key,
                "target": row["target"],
                "yanked": row["yanked"],
                "plan": f"releases/{key}/{PLAN}",
                "plan_sha256": event["files"][PLAN],
                "added": [
                    r["id"]
                    for r in index.entries
                    if r["sha256"] in event["changes"]["added"]
                ],
            }
        )
    return {
        "index_sha256": index.digest,
        "packages": len(index.entries),
        "default": default,
        "releases": versions,
        "history": [{k: v for k, v in e.items() if k != "files"} for e in events],
    }


def store_dir(staged, dest):
    # 这里只写新摘要。相同路径的未提交目录可能来自上一次中断。
    for file in staged.iterdir():
        freeze(regular(file))
    sync_dir(staged)
    if dest.exists() or dest.is_symlink():
        directory(dest)
        dest.rename(staged.with_name(staged.name + "-abandoned"))
    staged.rename(dest)
    sync_dir(dest.parent)


def activate(root, pending):
    freeze(pending)
    dest = root / "index.json"
    if os.name == "nt" and dest.exists():
        # Windows 拒绝替换只读文件，不能为其他硬链接修改属性。
        require(regular(dest).stat().st_nlink == 1, "活动索引不能为硬链接")
        dest.chmod(0o600)
        try:
            os.replace(pending, dest)
        except BaseException:
            dest.chmod(0o444)
            raise
    else:
        os.replace(pending, dest)
    sync_dir(root)


def commit(root, work, index, event, docs):
    for key in event["changes"]["added"]:
        name = f"{key}.ghpkg"
        dest = root / "pool" / name
        if not dest.exists() and not dest.is_symlink():
            blob = index.root / "pool" / name
            freeze(blob)
            if os.name == "nt":
                blob.rename(dest)
            else:
                os.link(blob, dest)
        require(sha(regular(dest)) == key, f"归档冲突 {key}")
    sync_dir(root / "pool")
    if docs:
        store_dir(docs, root / "releases" / event["profile"])
    record = work / "record"
    record.mkdir()
    pending = index.root / "index.json"
    shutil.copyfile(pending, record / "index.json")
    write(record / "record.json", event)
    store_dir(record, root / "history" / index.digest)
    pointer = root / "index.json"
    previous = sha(regular(pointer)) if pointer.exists() else None
    require(previous == event["previous"], "提交前活动索引已变化")
    activate(root, pending)


def prepare(old, work, archives, yanked):
    path = work / "next"
    if old:
        (path / "pool").mkdir(parents=True)
        shutil.copyfile(old.root / "index.json", path / "index.json")
        copy = shutil.copyfile if os.name == "nt" else os.link
        for row in old.entries:
            copy(old.archive(row), path / location(row))
    index = build_index(path, archives, yank=tuple(yanked))
    check_target(index, EXECUTION)
    if old:
        check_history(old, index)
    index.verify()
    return index


def publish(args, *, built=None, extras=(), expected_index=None):
    require(not extras or built is not None, "仅新建源可以附带选装包")
    root = args.source
    if args.action == "import":
        require(
            not args.batch.resolve().is_relative_to(root.resolve())
            and not root.resolve().is_relative_to(args.batch.resolve()),
            "输入批次与本地源不能嵌套",
        )
    else:
        regular(root / MARK)
    with writer(root) as work:
        old = default = None
        pointer = root / "index.json"
        if pointer.exists() or pointer.is_symlink():
            old, _, default = snapshot(root)
        if expected_index is not None:
            require(
                old and old.digest == expected_index, "制包期间软件源已变化，请重新派生"
            )
        docs = None
        archives = []
        yanked = []
        event = {"action": args.action, "previous": old.digest if old else None}
        if args.action == "yank":
            require(old and args.reason.strip(), "撤回需要已有源和非空原因")
            yanked = sorted({digest(value) for value in args.archive})
            event["reason"] = args.reason.strip()
        else:
            if args.action == "derive":
                require(old and args.base in profiles(old), "请指定已知的基线组合摘要")
                docs, rows = batch.derive(
                    root,
                    args.base,
                    args.revision,
                    args.replace,
                    work,
                    development_revision=getattr(args, "development_revision", None),
                )
            elif built is not None:
                require(args.action == "import" and old is None, "建源必须使用新目录")
                docs, rows = batch.receive_runtime(args.batch, work, **built)
            else:
                docs, rows = batch.receive(
                    args.batch, work, args.sample, args.manifest_sha256
                )
            profile = rows["ghrah"]
            key = profile["sha256"]
            if old and key in profiles(old):
                require(
                    files(root / "releases" / key)[PLAN] == sha(docs / PLAN),
                    "已有组合的计划不一致",
                )
                return {
                    "status": "unchanged",
                    "index_sha256": old.digest,
                    "profile": key,
                    "yanked": profiles(old)[key]["yanked"],
                }
            if old:
                if args.action == "derive":
                    require(default == args.base, "派生基线已变化，请重新选择当前组合")
                require(
                    all(release(profile) > release(r) for r in profiles(old).values()),
                    "组合版本或修订必须递增，禁止同号替换",
                )
            archives = [work / "batch/index" / location(r) for r in rows.values()]
            archives.extend(extras)
            event.update(profile=key, files=files(docs))

        candidate = prepare(old, work, archives, yanked)
        if not old:
            # 首批中断允许原批重试。已有其他历史时不能把丢失的指针当成空源。
            require(
                all(p.name == candidate.digest for p in (root / "history").iterdir()),
                "活动索引缺失且存在其他历史，请先核对并恢复原始索引",
            )
        if old and old.digest == candidate.digest:
            return {"status": "unchanged", "index_sha256": old.digest}
        locks = {}
        for key in profiles(candidate):
            folder = docs if key == event.get("profile") else root / "releases" / key
            locks[key] = {
                r["id"]: r["sha256"]
                for r in read(folder / "distribution-lock.json")["members"]
            }
        selected = check_selection(candidate, locks)
        require(not docs or selected == event["profile"], "新组合未被默认选择")
        event.update(index_sha256=candidate.digest, changes=changes(old, candidate))
        commit(root, work, candidate, event, docs)
        return dict(
            status="published",
            packages=len(candidate.entries),
            default=selected,
            **event,
        )


def main():
    from scripts import local_upgrade

    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(dest="action", required=True)
    for action, help_text in (
        ("import", "接收已核验的整批原包"),
        ("derive", "替换成员并重建开发组合"),
        ("list", "核验并列出组合和历史"),
        ("yank", "按摘要撤回，保留原包"),
    ):
        cmd = cmds.add_parser(action, help=help_text)
        cmd.add_argument("--source", type=Path, required=True)
        cmd.add_argument("--json", action="store_true")
        if action == "import":
            cmd.add_argument("--batch", type=Path, required=True)
            inputs = cmd.add_mutually_exclusive_group(required=True)
            inputs.add_argument(
                "--manifest-sha256", help="独立确认的 nightly.json 摘要"
            )
            inputs.add_argument(
                "--sample", help="固定演练样本名称，批次路径指向其 runtime 目录"
            )
        elif action == "derive":
            cmd.add_argument("--base", required=True)
            numbers = cmd.add_mutually_exclusive_group(required=True)
            numbers.add_argument(
                "--revision", type=int, help="新的正式组合修订，仅接受提交构建"
            )
            numbers.add_argument(
                "--development-revision",
                type=int,
                metavar="N",
                help="沿用基线组合的正式修订，附加开发序号 N",
            )
            cmd.add_argument(
                "--replace",
                nargs=2,
                action="append",
                required=True,
                metavar=("BUILD_JSON", "SHA256"),
            )
        elif action == "yank":
            cmd.add_argument("--archive", action="append", required=True)
            cmd.add_argument("--reason", required=True)
    local_upgrade.register(cmds)
    args = parser.parse_args()
    try:
        if args.action == "preview":
            result = local_upgrade.preview(args)
        elif args.action in ("fetch", "apply"):
            result = local_upgrade.execute(args)
        else:
            if args.action == "list":
                with source_lock(args.source, shared=True):
                    result = describe(args.source)
            else:
                result = publish(args)
    except (
        MeiError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
    ) as exc:
        error = {"error": str(exc)}
        if hasattr(exc, "detail"):
            error["data"] = exc.detail
        print(json.dumps(error, ensure_ascii=False), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif args.action in ("preview", "fetch", "apply"):
        local_upgrade.report(result)
    elif args.action == "list":
        print(f"{result['packages']} 个归档，索引 {result['index_sha256']}")
        for row in result["releases"]:
            state = "撤回" if row["yanked"] else "历史"
            if row["sha256"] == result["default"]:
                state = "当前"
            print(
                f"{state}  {row['version']} 修订 {batch.revision_text(row)}  "
                f"{row['target']}  {row['sha256']}"
            )
            print("      新增归档 " + "、".join(row["added"]))
    else:
        print(
            "已发布" if result["status"] == "published" else "无变化",
            result["index_sha256"],
        )
        if result.get("default"):
            print("当前组合", result["default"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
