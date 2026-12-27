"""只读比较独立仓的已审核交付和 Linux 组合，不执行交付目录中的代码。"""

import argparse
import json
import tomllib
from pathlib import Path

from scripts import build, nightly


def compare(baseline, directory, digest, names):
    receipt = directory / "receipt.json"
    build.require(
        not receipt.is_symlink() and build.sha(receipt) == digest, "交付回执摘要不符"
    )
    data = build.read(receipt)
    packages = data["packages"]
    build.require(
        data["schema"] == 1
        and data["target"] == build.TARGET
        and data["source_mode"] == "commit"
        and nightly.SHA.fullmatch(data["source"])
        and set(names) == packages.keys()
        and packages.keys() <= baseline.keys(),
        "交付来源、目标或成员集合不符",
    )
    result = {}
    for name, item in packages.items():
        file = directory / item["file"]
        build.require(
            file.name == item["file"]
            and file.suffix == ".ghpkg"
            and not file.is_symlink()
            and file.is_file()
            and file.stat().st_size == item["size"]
            and build.sha(file) == item["sha256"],
            f"独立归档不符 {name}",
        )
        old = baseline[name]
        changed = old["sha256"] != item["sha256"]
        if old["version"] == item["version"] and old["revision"] == item["revision"]:
            build.require(not changed, f"同版本同修订出现不同字节 {name}")
        result[name] = {
            "changed": changed,
            "before": old,
            "after": {k: item[k] for k in ("version", "revision", "sha256")},
            "requires": item["requires"],
        }
    return {"source": data["source"], "receipt_sha256": digest, "packages": result}


def main():
    # 保留历史修订 9 对照入口，不把旧组合带入日构建。
    policy = tomllib.loads((build.ROOT / ".github/release/r9-compare.toml").read_text())
    batch = dict(
        tomllib.loads(build.LOCK.read_text()),
        policy=policy,
        locks={p.name: build.sha(p) for p in (build.LOCK, build.WHEELS)},
    )
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("repo", choices=policy["pending"])
    parser.add_argument("directory", type=Path)
    parser.add_argument("receipt_sha256")
    args = parser.parse_args()
    verified = nightly.check(batch, args.candidate)
    result = compare(
        verified["packages"],
        args.directory,
        args.receipt_sha256,
        policy["pending"][args.repo],
    )
    print(
        json.dumps(
            {"repo": args.repo, "baseline": verified["plan_sha256"], **result}, indent=2
        )
    )


if __name__ == "__main__":
    main()
