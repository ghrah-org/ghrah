# SPDX-License-Identifier: Apache-2.0
"""本地源的输入边界。只接收固定样本、已验收的 Nightly 或显式指定的开发制品。"""

import re
import shutil
from hashlib import sha256
from pathlib import Path

from ghrah_toolchain.distribution_packages import assemble_release, pack_release
from mei.application.offline import apply, preview
from mei.channel import check_target
from mei.entity.selection import release
from mei.index import Index, build_index
from mei.native_artifact import execution_target
from mei.package_allocation import encode_record
from mei.package_contract import IDENTITY, PackageRecord

from scripts import split_build, windows
from scripts.build import ROOT, require, sha, write
from scripts.verify_package_releases import inspect, read, replay_release

EXECUTION = execution_target()
TARGET = {windows.TARGET: windows.TARGET, "linux-x86_64-gnu": "linux-x86_64"}.get(
    EXECUTION
)
require(TARGET is not None, f"不支持本地源目标 {EXECUTION}")
SAMPLES = ROOT / "tests/fixtures/local-source.json"
PLAN = "runtime-plan.json"
DOCUMENTS = (
    PLAN,
    "distribution-lock.json",
    "distribution-inputs.json",
    "runtime-requirements.txt",
    "packages.toml",
)


def revision_text(row):
    if "development_revision" not in row:
        return str(row["revision"])
    from mei.entity.revision import revision_text as display

    return display(row)


def directory(path):
    require(
        not path.is_symlink() and not path.is_junction() and path.is_dir(),
        f"需要真实目录 {path}",
    )
    return path


def regular(path):
    require(not path.is_symlink() and path.is_file(), f"需要普通文件 {path}")
    return path


def digest(value):
    require(
        isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value),
        f"要求完整 SHA-256 摘要 {value}",
    )
    return value


def copy_file(path, dest, pin):
    shutil.copyfile(regular(path), dest)
    require(sha(dest) == digest(pin), f"文件摘要不符 {path.name}，预期 {pin}")


def receipt(record, name, expected):
    """保存可移交的证据，不带构建机的命令路径和工作目录。"""
    commit = record["sources"]["main"]["commit"]
    require(
        record["kind"] == "recipe-build" and re.fullmatch("[0-9a-f]{40}", commit),
        f"需要已提交的配方和源码 {name}",
    )
    split_build.verify_record(record, name, commit, expected, target=TARGET)
    require(record["tools"], f"缺少工具摘要 {name}")
    return {
        "commit": commit,
        "tools": {k: digest(t["sha256"]) for k, t in record["tools"].items()},
        "archive_sha256": expected,
    }


def nightly(folder, pin):
    """外部固定的成功回执绑定 candidate.json，再由后者绑定配方、工具与单批索引。"""
    report = read(regular(folder / "nightly.json"), digest(pin))
    require(
        report["result"] == "success"
        and report["target"] == TARGET == "linux-x86_64"
        and report["repository"] == "ghrah-org/ghrah",
        "需要成功的 Linux Nightly 回执",
    )
    verified = report["verified"]
    candidate = directory(folder / "candidate")
    manifest = read(regular(candidate / "candidate.json"), verified["candidate_sha256"])
    require(
        manifest["kind"] == "ghrah-split-build"
        and manifest["schema"] == 1
        and manifest["distribution"]["dirty"] is False
        and manifest["distribution"]["commit"] == report["commit"]
        and re.fullmatch("[0-9a-f]{40}", report["commit"])
        and manifest["sources"] == report["sources"]
        and manifest["profile"]["revision"] == report["revision"]
        and manifest["profile"]["sha256"] == verified["packages"]["ghrah"]["sha256"],
        "构建来源与验收回执不符",
    )
    locks = directory(candidate / "locks")
    for name, value in report["locks"].items():
        require(
            Path(name).name == name and sha(regular(locks / name)) == digest(value),
            f"锁不符 {name}",
        )
    require(
        {"nightly.toml", "runtime-requirements.txt", "linux-x86_64.sha256"}
        <= report["locks"].keys()
        and {"mei_sha256", "toolchain_sha256"} <= report["policy"]["tools"].keys(),
        "缺少配方或工具锁",
    )
    receipts = directory(candidate / "receipts")
    members = {}
    for repo, names in report["policy"]["recipes"].items():
        for name in names:
            require(
                re.fullmatch("[a-z0-9-]+", name) and name not in members,
                "配方成员重复或无效",
            )
            key = manifest["files"][f"receipts/{name}.json"]["sha256"]
            record = read(regular(receipts / (name + ".json")), digest(key))
            item = receipt(record, name, verified["packages"][name]["sha256"])
            require(item["commit"] == report["sources"][repo], f"来源提交不符 {name}")
            members[name] = dict(item, receipt_sha256=key)
    evidence = {
        "kind": "nightly",
        "manifest_sha256": pin,
        "commit": report["commit"],
        "run_id": report["run_id"],
        "attempt": report["attempt"],
        "tools": {k: digest(v) for k, v in report["policy"]["tools"].items()},
        "sources": report["sources"],
        "locks": report["locks"],
        "candidate_sha256": verified["candidate_sha256"],
        "members": members,
        "profile": manifest["profile"],
        "lock_sha256": verified["members_sha256"],
    }
    return (
        directory(candidate / "runtime"),
        manifest["files"]["runtime/index/index.json"]["sha256"],
        verified["plan_sha256"],
        evidence,
    )


def receive(folder, work, sample, pin):
    directory(folder)
    if sample:
        fixtures = read(SAMPLES)
        require(sample in fixtures, f"未登记的历史样本 {sample}")
        record = fixtures[sample]
        index_pin, plan_pin = record["index_sha256"], record["plan_sha256"]
        evidence = {
            "kind": "fixture",
            "sample": sample,
            "fixtures_sha256": sha(SAMPLES),
            "limitations": "仅限演练，未附完整源码、工具锁与整批验收回执",
        }
    else:
        folder, index_pin, plan_pin, evidence = nightly(folder, pin)

    return receive_runtime(folder, work, index_pin, plan_pin, evidence)


def receive_runtime(folder, work, index_pin, plan_pin, evidence):
    """使用调用方验收的索引和运行计划，在独立目录复验本批原包。"""
    # 只在独立副本上解析、校验和重放。归档路径由已解析的摘要重建。
    batch = work / "batch"
    pool = batch / "index/pool"
    pool.mkdir(parents=True)
    incoming = directory(folder / "index")
    copy_file(incoming / "index.json", batch / "index/index.json", index_pin)
    index = Index.load(batch / "index")
    check_target(index, EXECUTION)
    directory(incoming / "pool")
    for row in index.entries:
        filename = row["sha256"] + ".ghpkg"
        copy_file(incoming / "pool" / filename, pool / filename, row["sha256"])
    docs = directory(folder / "release")
    (batch / "release").mkdir()
    for name in DOCUMENTS:
        shutil.copyfile(regular(docs / name), batch / "release" / name)
    return validate(batch, work, plan_pin, evidence)


def validate(batch, work, pin, evidence):
    plan, rows = inspect(batch, TARGET, digest(pin))
    assembly = plan["assembly"]
    require(
        assembly["snapshot_target"] == EXECUTION
        and assembly["root"] == "ghrah"
        and assembly["revision"] == 1,
        "组合的逻辑根、执行目标或安装修订不符",
    )
    folder = batch / "release"
    if evidence["kind"] == "nightly":
        require(
            assembly["profile"] == evidence["profile"]
            and sha(folder / "distribution-lock.json") == evidence["lock_sha256"]
            and {k: r["sha256"] for k, r in rows.items() if k != "ghrah"}
            == {k: v["archive_sha256"] for k, v in evidence["members"].items()},
            "成员、组合或发行锁与 Nightly 回执不符",
        )
    replay_release(batch, pin, "local-source", work / "replay")
    for name in DOCUMENTS:
        require(
            (folder / name).read_bytes() == (work / "replay" / name).read_bytes(),
            f"空根复装不一致 {name}",
        )
    docs = work / "documents"
    docs.mkdir()
    for name in DOCUMENTS:
        shutil.copyfile(folder / name, docs / name)
    shutil.copyfile(batch / "index/index.json", docs / "index.json")
    write(
        docs / "origin.json",
        dict(evidence, index_sha256=sha(docs / "index.json"), plan_sha256=pin),
    )
    return docs, rows


def install(index, root, names):
    options = {"root": root, "root_id": "ghrah", "index": index.root}
    selection = preview("add", names, **options)
    require(selection["compatible"], f"组合不可安装 {selection['diagnostics']}")
    result = apply(
        "add",
        names,
        plan=encode_record(selection["plan"]),
        operation="assemble",
        **options,
    )
    return result["revision"]


def check_executor(record, name):
    """Windows 上带构建动作的开发包须来自匹配的本机隔离执行器。"""
    if TARGET == windows.TARGET and record["actions"]:
        from mei.recipe_wxc import executor_receipt

        require(
            record.get("host") == record["target"] == TARGET
            and record.get("executor") == executor_receipt(),
            f"Windows 原生构建回执不符 {name}",
        )


def development_receipt(record, name, expected):
    """工作树回执只进入开发组合，保留源码及配方快照摘要。"""
    from mei.entity.revision import check_development_revision
    from mei.inputs import input_digest

    check_executor(record, name)
    number = record.get("development_revision")
    check_development_revision(number)
    sources = record["sources"]
    require(
        record["kind"] == "recipe-build"
        and record["schema"] == 1
        and record["target"] == TARGET
        and record["offline"] is True
        and {"main", "recipe"} <= sources.keys()
        and all(
            input_digest(s["files"]) == digest(s["sha256"]) for s in sources.values()
        ),
        f"开发配方来源或快照摘要不符 {name}",
    )
    return {
        "source_mode": "development",
        "development_revision": number,
        "commit": sources["main"]["commit"],
        "sources": {k: s["sha256"] for k, s in sources.items()},
        "tools": {k: digest(t["sha256"]) for k, t in record["tools"].items()},
        "archive_sha256": expected,
    }


def derive(source, base, revision, replacements, work, *, development_revision=None):
    """从已锁组合替换指定成员。组合序号与成员各自的开发序号相互独立。"""
    docs = source / "releases" / base
    assembly = read(docs / PLAN)["assembly"]
    require(
        (revision is None) != (development_revision is None), "只能选择一种组合修订"
    )
    if development_revision is not None:
        require("development_revision" in IDENTITY, "当前 mei 不支持开发修订")
        from mei.entity.revision import check_development_revision

        check_development_revision(development_revision)
        revision = assembly["profile"]["revision"]
        require(
            development_revision > assembly["profile"].get("development_revision", 0),
            "组合开发序号必须递增",
        )
    pins = {p["id"]: p for p in assembly["lock"]["members"]}
    paths = {k: source / "pool" / (p["sha256"] + ".ghpkg") for k, p in pins.items()}
    records = {}
    for filename, pin in replacements:
        path = regular(Path(filename))
        record = read(path, digest(pin))
        require(len(record["archives"]) == 1, "每份回执只能替换一个成员")
        name, entry = next(iter(record["archives"].items()))
        require(name in pins and name not in records, f"重复或非基线成员 {name}")
        require(Path(entry["file"]).name == entry["file"], "归档路径越界")
        expected = digest(entry["sha256"])
        if record["source_mode"] == "development":
            require(development_revision is not None, "工作树开发包需要开发组合")
            item = development_receipt(record, name, expected)
        else:
            require("development_revision" not in record, "提交回执不能声明开发修订")
            item = receipt(record, name, expected)
        dest = work / (name + ".ghpkg")
        # 原生构建输出归档在 archives/，早期交接目录把归档与回执并排存放。
        parent = path.parent
        if (parent / "archives").exists():
            parent = directory(parent / "archives")
        copy_file(parent / entry["file"], dest, expected)
        package = PackageRecord(dest.read_bytes()).metadata()
        require(
            package["id"] == name
            and package.get("development_revision") == item.get("development_revision")
            and dest.stat().st_size == entry["size"]
            and sha256(encode_record(package)).hexdigest() == record["packages"][name],
            f"成员身份、开发修订或包记录与回执不符 {name}",
        )
        records[name] = dict(item, receipt_sha256=pin)
        paths[name] = dest
    members = build_index(work / "members", list(paths.values()))
    check_target(members, EXECUTION)
    selected = {r["id"]: r for r in members.entries}
    require(selected.keys() == pins.keys(), "替换后的成员不完整")
    for name, item in records.items():
        require(
            selected[name]["sha256"] == item["archive_sha256"]
            and release(selected[name]) > release(pins[name]),
            f"成员身份不符或未提高版本 {name}",
        )
    batch = assemble(work, docs, paths, members, revision, development_revision)
    evidence = {"kind": "development", "base": base, "replacements": records}
    return validate(batch, work, sha(batch / "release" / PLAN), evidence)


def assemble(work, docs, paths, members, revision, development_revision):
    """先装入十个成员生成精确锁，再仅按组合请求安装到另一空根。"""
    rev = install(members, work / "root", sorted(paths))
    assemble_release(
        work / "root",
        "ghrah",
        work / "assembled",
        revision=rev,
        layout=docs / "packages.toml",
        requirements=docs / "runtime-requirements.txt",
    )
    options = (
        {}
        if development_revision is None
        else {"development_revision": development_revision}
    )
    pack_release(work / "assembled", work / "profile", revision, **options)
    batch = work / "batch"
    (profile,) = (work / "profile").glob("*.ghpkg")
    index = build_index(batch / "index", [*paths.values(), profile])
    rev = install(index, work / "profile-root", ["ghrah"])
    assemble_release(work / "profile-root", "ghrah", batch / "release", revision=rev)
    return batch
