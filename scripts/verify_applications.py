# SPDX-License-Identifier: Apache-2.0
"""在 Linux 空目录复装设置与编辑器组合，核对独立应用仓的交付边界。"""

import argparse
import json
import sys
import tempfile
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.build import sha, write
from scripts.verify_package_releases import (
    inspect,
    read,
    remember,
    replay_release,
    require,
    transition,
)

TARGET = "linux-x86_64"
WEB = "agentconf-settings-web"
SERVICE = "ghrah-agentconf-client"
EDITOR = "text-editor"


def check_receipt(original, path, name, commit, pin):
    """编辑器直接锁回执，设置组件先从已锁的总回执取得各自的回执摘要。"""
    if name == EDITOR:
        return read(path, pin)
    delivery = read(original / f"{commit}.json", pin)
    require(delivery["source"] == commit, "设置组件交付来源不符")
    expected = delivery["files"][path.name]
    if name == WEB:
        return read(path, expected)
    prior = read(original / path.name, expected)
    actual = read(path)
    # 同一解释器可能经虚拟环境链接调用。只允许该字段不同，保留两份原始回执。
    current = actual["tools"]["python3.15"]["path"]
    require(isinstance(current, str) and Path(current).is_absolute(), "解释器路径无效")
    prior["tools"]["python3.15"]["path"] = current
    require(
        json.dumps(prior, sort_keys=True) == json.dumps(actual, sort_keys=True),
        "设置服务回执除解释器路径外发生变化",
    )
    return actual


def check_build(root, name, commit, entry):
    """只接收指定仓的离线提交构建，内容必须与接收方之前保留的包一致。"""
    receipt = (
        root / "editor" / "build.json"
        if name == EDITOR
        else root / "agentconf" / (name + ".build.json")
    )
    digest = entry["packages"][name]
    doc = check_receipt(root / "original", receipt, name, commit, entry["receipt"])
    require(
        doc["kind"] == "recipe-build"
        and doc["schema"] == 1
        and doc["target"] == TARGET
        and doc["offline"] is True
        and doc["source_mode"] == "commit"
        and doc["sources"].keys() == {"main", "recipe"}
        and all(source["commit"] == commit for source in doc["sources"].values())
        and doc["archives"].keys() == {name},
        f"独立来源不符 {name}",
    )
    archive = doc["archives"][name]
    path = receipt.parent / archive["file"]
    require(
        path.name == archive["file"]
        and path.suffix == ".ghpkg"
        and path.is_file()
        and not path.is_symlink()
        and path.stat().st_size == archive["size"]
        and sha(path) == archive["sha256"] == digest,
        f"复建与历史交付不符 {name}",
    )
    return {"commit": commit, "sha256": digest, "receipt": sha(receipt)}


def check_series(plans, batches, rebuilt):
    changed = {}
    for old, new, name in (
        ("r9", "r17", WEB),
        ("r17", "r18", SERVICE),
        ("r21", "r22", EDITOR),
    ):
        before, after = plans[old]["assembly"], plans[new]["assembly"]
        require(
            all(
                before[key] == after[key]
                for key in ("layout_sha256", "requirements_sha256")
            )
            and plans[old]["boot"] == plans[new]["boot"],
            f"单包更新改变组合或原生依赖 {name}",
        )
        changed[name] = transition(batches[old], batches[new], name)
        require(
            batches[new][name]["sha256"] == rebuilt[name]["sha256"],
            f"未使用复建制品 {name}",
        )
    for name in (WEB, SERVICE):
        require(batches["r25"][name] == batches["r18"][name], f"主版组件不同 {name}")
    require(EDITOR not in batches["r25"], "主版意外包含选装编辑器")
    return changed


def verify(root, fixtures, out):
    require(not out.exists() and not out.is_symlink(), "请指定全新输出目录")
    require(
        not any(p.is_symlink() or p.is_junction() for p in root.rglob("*")),
        "输入含链接",
    )
    policy = read(fixtures / "acceptance.json")
    agentconf = read(fixtures / "agentconf.json")[TARGET]
    pins = {
        "r9": policy["baseline"][TARGET]["9"],
        "r17": agentconf["r17"],
        "r18": agentconf["r18"],
        "r21": policy["plans"][TARGET]["first"],
        "r22": policy["plans"][TARGET]["second"],
        "r25": read(fixtures / "r25.json")["plans"][TARGET],
    }
    plans, batches, identities = {}, {}, {}
    for phase, pin in pins.items():
        plan, rows = inspect(root / phase, TARGET, pin)
        require(phase == "r" + str(rows["ghrah"]["revision"]), "组合修订错误")
        remember(identities, rows.values())
        plans[phase], batches[phase] = plan, rows
    rebuilt = {}
    for name, phase in ((WEB, "r17"), (SERVICE, "r18"), (EDITOR, "r22")):
        repo = "text-editor" if name == EDITOR else "ghrah-agentconf-client"
        matches = [
            (commit, item)
            for commit, item in policy["sources"].items()
            if item["repo"] == repo
            and item["packages"].get(name) == batches[phase][name]["sha256"]
        ]
        require(len(matches) == 1, f"接收锁中来源不唯一 {name}")
        rebuilt[name] = check_build(root, name, *matches[0])
    changed = check_series(plans, batches, rebuilt)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        stage = Path(tmp) / "replay"
        stage.mkdir()
        for phase, pin in pins.items():
            replay_release(root / phase, pin, phase, stage / phase)
        write(
            stage / "report.json",
            {
                "target": TARGET,
                "plans": pins,
                "rebuilt": rebuilt,
                "changed_archive_bytes": changed,
                "release_authorized": False,
            },
        )
        stage.rename(out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--fixtures", type=Path, required=True, help="从受信验收仓提供")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    verify(args.root.resolve(strict=True), args.fixtures, args.out.absolute())
