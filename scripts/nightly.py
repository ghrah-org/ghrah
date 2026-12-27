"""冻结独立仓输入，核对 Linux 组合和验收结果。"""

import argparse
import datetime
import os
import re
import subprocess
import tomllib
from pathlib import Path

from scripts import build, split_build

POLICY = split_build.LOCK
BASE = build.ROOT / ".build/nightly"
REPORT = BASE / "nightly.json"
CANDIDATE = BASE / "candidate"
SHA = re.compile("[0-9a-f]{40}")


def selection():
    config = tomllib.loads(POLICY.read_text())
    split_build.validate(config)
    sources = config["sources"]
    build.require(
        all(
            re.fullmatch("[a-z][a-z0-9-]*", name) and SHA.fullmatch(commit)
            for name, commit in sources.items()
        ),
        "无效的仓库名或来源提交",
    )
    return {
        "target": build.TARGET,
        "version": config["version"],
        "revision": config["revision"],
        "sources": sources,
        "locks": {p.name: build.sha(p) for p in split_build.LOCKS},
        "policy": config,
    }


def inputs():
    return {
        **selection(),
        "repository": "ghrah-org/ghrah",
        "commit": os.environ["GITHUB_SHA"],
        "run_id": os.environ["GITHUB_RUN_ID"],
        "attempt": os.environ["GITHUB_RUN_ATTEMPT"],
        "event": os.environ["GITHUB_EVENT_NAME"],
    }


def observe(repo, branch, locked, local=None):
    ref = f"refs/heads/{branch}"
    try:
        output = subprocess.check_output(
            [
                "git",
                "ls-remote",
                "--exit-code",
                "--refs",
                str(Path(local) / repo)
                if local
                else f"https://github.com/ghrah-org/{repo}.git",
                ref,
            ],
            text=True,
            timeout=30,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return {"ref": ref, "state": "unavailable"}
    commit, actual = output.split()
    build.require(actual == ref and SHA.fullmatch(commit), f"分支回执不符 {repo}")
    return {
        "ref": ref,
        "head": commit,
        "state": "locked" if commit == locked else "unselected",
    }


def freeze():
    batch = inputs()
    build.require(
        build.output("git", "rev-parse", "HEAD") == batch["commit"]
        and not build.output("git", "status", "--porcelain"),
        "须从本次提交干净检出",
    )
    BASE.mkdir(parents=True, exist_ok=True)
    build.require(not REPORT.exists() and not CANDIDATE.exists(), "不能覆盖原批次")
    batch["started_at"] = datetime.datetime.now(datetime.UTC).isoformat()
    batch["observations"] = {
        repo: observe(repo, "main", commit, os.getenv("NIGHTLY_REPOS"))
        for repo, commit in batch["sources"].items()
    }
    build.write(REPORT, dict(batch, result="pending"))


def check(batch, root):
    receipt = build.read(root / "candidate.json")
    source = receipt["distribution"]
    plan = build.read(root / "runtime/release/runtime-plan.json")
    profile = plan["assembly"]["profile"]
    build.require(
        SHA.fullmatch(source["commit"])
        and ("commit" not in batch or source["commit"] == batch["commit"])
        and source["dirty"] is False
        and receipt["sources"] == batch["sources"]
        and profile == receipt["profile"]
        and profile["version"] == batch["version"]
        and profile["revision"] == batch["revision"]
        and profile["target"] == build.TARGET
        and profile["id"] == "ghrah",
        "候选来源或组合与冻结输入不符",
    )
    for filename, digest in batch["locks"].items():
        build.require(
            build.sha(root / "locks" / filename) == digest,
            "候选锁不符",
        )
    lock_file = root / "runtime/release/distribution-lock.json"
    build.require(
        build.sha(lock_file) == batch["policy"]["members_sha256"]
        and build.read(lock_file) == plan["assembly"]["lock"],
        "运行成员偏离已审核的组合锁",
    )
    members = plan["assembly"]["lock"]["members"]
    names = {item["id"] for item in members}
    build.require(len(names) == len(members) and "ghrah" not in names, "成员重复")
    if "recipes" in batch["policy"]:
        for repo, recipes in batch["policy"]["recipes"].items():
            for name in recipes:
                log = build.read(root / "receipts" / f"{name}.json")
                pin = next(p for p in members if p["id"] == name)
                split_build.verify_record(
                    log, name, batch["sources"][repo], pin["sha256"]
                )
    runtime = build.check_index(root / "runtime/index", names | {"ghrah"})
    admin = build.check_index(root / "admin", {"mei", "ghrah-toolchain"})
    packages = {p["id"]: p for p in runtime + admin}
    for item in [profile, *members]:
        build.require(
            all(
                packages[item["id"]][key] == item[key]
                for key in ("version", "revision", "target", "sha256")
            ),
            f"成员与运行计划不符 {item['id']}",
        )
    expected = batch["policy"]["archives"]
    build.require(
        {p["id"]: p["sha256"] for p in [profile, *admin]} == expected,
        "组合或管理包偏离已核准的归档摘要",
    )
    return {
        "candidate_sha256": build.sha(root / "candidate.json"),
        "plan_sha256": build.sha(root / "runtime/release/runtime-plan.json"),
        "tools": receipt["versions"],
        "packages": {
            name: {k: p[k] for k in ("version", "revision", "sha256")}
            for name, p in packages.items()
        },
    }


def finish(batch, result):
    build.require(result in ("success", "failure", "cancelled"), "未知作业结果")
    if result == "success":
        # 最后一次核验中断时，保留失败状态供只读回执上传。
        build.write(REPORT, dict(batch, result="failure"))
        build.require(batch["verified"] == check(batch, CANDIDATE), "受验批次发生变化")
        bundle = CANDIDATE / build.TARGET
        installer = bundle / "ghrah-desktop.run"
        digest = build.sha(installer)
        build.require(
            digest
            == batch["tested"]
            == build.read(bundle / "checksums.json")[installer.name],
            "安装器已变化",
        )
        host = build.read(bundle / "portable/host.json")
        build.require(
            host["source_commit"] == batch["sources"]["ghrah-observer"]
            and host["dirty"] is False
            and host["platform"] == build.TARGET,
            "宿主不是本批独立仓构建",
        )
        batch["host_sha256"] = build.sha(bundle / "portable/host.json")
        batch["installer_sha256"] = digest
    if result != "success":
        batch["failed_step"] = os.environ.get("NIGHTLY_STEP", "unknown")
    batch["result"] = result
    batch["finished_at"] = datetime.datetime.now(datetime.UTC).isoformat()
    build.write(REPORT, batch)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
        print(
            f"### Linux 日构建 {batch['run_id']}.{batch['attempt']} · {result}",
            file=summary,
        )
        print(
            f"\n{batch['version']} 修订 {batch['revision']}，只做集成验证。\n",
            file=summary,
        )
        if result != "success":
            print(f"未通过的步骤 · {batch['failed_step']}\n", file=summary)
        for repo, info in batch["observations"].items():
            print(
                f"- {repo} · {info['state']} · 锁定 `{batch['sources'].get(repo, '—')}`"
                f" · 分支头 `{info.get('head', '未知')}`",
                file=summary,
            )
        for repo, names in batch["policy"]["recipes"].items():
            print(f"- {repo} · {', '.join(names)}", file=summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "step", choices=["freeze", "sources", "packages", "linux", "finish"]
    )
    step = parser.parse_args().step
    if step == "freeze":
        freeze()
        return
    batch = build.read(REPORT)
    build.require(
        batch["result"] == "pending"
        and all(batch[k] == v for k, v in inputs().items()),
        "运行号、尝试次数或冻结输入改变",
    )
    config = batch["policy"]
    if step == "sources":
        local = os.getenv("NIGHTLY_REPOS")
        split_build.sources(BASE, config, local)
        if not local:
            split_build.warm(BASE)
    elif step == "packages":
        wheels = (
            Path(os.environ["NIGHTLY_WHEELS"])
            if os.getenv("NIGHTLY_REPOS")
            else BASE / "wheels"
        )
        split_build.packages(BASE, config, wheels)
        batch["verified"] = check(batch, CANDIDATE)
        build.write(REPORT, batch)
    elif step == "linux":
        build.require(batch["verified"] == check(batch, CANDIDATE), "受验批次发生变化")
        split_build.linux(BASE, config)
        batch["tested"] = build.sha(CANDIDATE / build.TARGET / "ghrah-desktop.run")
        build.write(REPORT, batch)
    else:
        finish(batch, os.environ["RESULT"])


if __name__ == "__main__":
    main()
