"""Linux Nightly 的候选修订和跨批次归档核对。历史仅从成功验收的回执继承。"""

import datetime
import hashlib
import json
from pathlib import Path

from scripts.build import TARGET, read, require, sha


def serial(now, ledger, *, local):
    # 配方修订上限为有符号 32 位。按秒计数，时钟回退或同秒重跑时避开已用值。
    epoch = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    # 本地作业共用一份历史，奇数给本机，偶数给托管，避免同秒异地构建撞号。
    previous = max(
        ledger.get("last_serial", 31), max(ledger["allocations"].values(), default=31)
    )
    value = 2 * max(int((now - epoch).total_seconds()), previous // 2 + 1) + int(local)
    require(31 < value <= 2147483647, "候选修订超出配方范围")
    return value


def load_history(path):
    if not path:
        return {"packages": {}, "allocations": {}}
    prior = read(Path(path))
    require(
        prior["repository"] == "ghrah-org/ghrah"
        and prior["target"] == TARGET
        and prior["result"] == "success",
        "前次验收记录不符",
    )
    ledger = prior["history"]
    # 即使组合未变化，每次构建的系统包也有自己的修订。
    ledger["last_serial"] = max(ledger.get("last_serial", 31), prior["serial"])
    return ledger


def remember(history, name, package):
    key = f"{name}/{package['version']}/{package['revision']}"
    digest = package["sha256"]
    require(
        history["packages"].setdefault(key, digest) == digest,
        f"同版本同修订出现不同字节 {key}",
    )


def allocate(history, name, inputs, serial):
    digest = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    key = f"{name}/{digest}"
    return history["allocations"].setdefault(key, serial)


def admin_revisions(work, config, history):
    tools = read(work / "candidate/tools/toolchain.json")
    revisions = {}
    for name, key, wheel in (
        ("mei", "mei_sha256", tools["mei"]),
        ("ghrah-toolchain", "toolchain_sha256", tools),
    ):
        author = tools.get("ability_format") if name == "ghrah-toolchain" else None
        if (
            not author
            and wheel["wheel_sha256"] == config["tools"][key]
            and (name == "mei" or revisions["mei"] == config["admin_revisions"]["mei"])
        ):
            revisions[name] = config["admin_revisions"][name]
        else:
            inputs = [
                wheel["wheel_sha256"],
                sha(work / name / "ghrah/recipe.toml"),
                revisions.copy(),
            ]
            if author:
                inputs.append(author["wheel_sha256"])
            revisions[name] = allocate(history, name, inputs, config["serial"])
    return revisions
