"""Linux Nightly 的候选修订和跨批次归档核对。历史仅从成功验收的回执继承。"""

import hashlib
import json
from pathlib import Path

from scripts.build import TARGET, read, require, sha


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
    return prior["history"]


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
        if wheel["wheel_sha256"] == config["tools"][key] and (
            name == "mei" or revisions["mei"] == config["admin_revisions"]["mei"]
        ):
            revisions[name] = config["admin_revisions"][name]
        else:
            inputs = [
                wheel["wheel_sha256"],
                sha(work / name / "ghrah/recipe.toml"),
                revisions.copy(),
            ]
            revisions[name] = allocate(history, name, inputs, config["serial"])
    return revisions
