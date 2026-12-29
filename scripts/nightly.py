"""冻结独立仓输入，核对 Linux 组合和验收结果。"""

import argparse
import datetime
import os
import re
import subprocess
import tomllib
from pathlib import Path

from scripts import build, linux_packages, split_build
from scripts import nightly_history as history

POLICY = split_build.LOCK
BASE = build.ROOT / ".build/nightly"
REPORT = BASE / "nightly.json"
CANDIDATE = BASE / "candidate"
SHA = re.compile("[0-9a-f]{40}")


def selection():
    config = tomllib.loads(split_build.BASELINE.read_text())
    if os.getenv("NIGHTLY_MODE", "main") == "main":
        config.update(tomllib.loads(POLICY.read_text()))
        build.require(config["branch"] == "main", "只允许选择 main")
    else:
        build.require(
            os.environ["NIGHTLY_MODE"] == "r31"
            and os.environ["GITHUB_EVENT_NAME"] == "local",
            "历史复建仅在本地执行",
        )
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
        "baseline_sources": sources,
        "locks": {p.name: build.sha(p) for p in split_build.LOCKS},
        "policy": config,
    }


def publish_mode():
    event = os.environ["GITHUB_EVENT_NAME"]
    if event == "schedule":
        return "public" if os.getenv("NIGHTLY_PUBLISH_ENABLED") == "true" else "off"
    if event != "workflow_dispatch":
        return "off"
    draft = os.getenv("NIGHTLY_DRAFT_ONLY") == "true"
    public = os.getenv("NIGHTLY_PUBLISH") == "true"
    build.require(not (draft and public), "草稿与公开互斥")
    if draft:
        build.require(os.getenv("NIGHTLY_DRAFT_ENABLED") == "true", "草稿开关未启用")
        return "draft"
    if public:
        build.require(os.getenv("NIGHTLY_PUBLISH_ENABLED") == "true", "公开开关未启用")
        return "public"
    return "off"


def inputs():
    return {
        **selection(),
        "repository": "ghrah-org/ghrah",
        "commit": os.environ["GITHUB_SHA"],
        "run_id": os.environ["GITHUB_RUN_ID"],
        "run_number": os.getenv("GITHUB_RUN_NUMBER", ""),
        "publish_mode": publish_mode(),
        "attempt": os.environ["GITHUB_RUN_ATTEMPT"],
        "event": os.environ["GITHUB_EVENT_NAME"],
    }


def observe(repo, branch, local=None):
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
        "state": "main",
    }


def resolve(batch):
    original = batch["baseline_sources"]
    if batch["attempt"] != "1":
        snapshot = Path(os.getenv("NIGHTLY_RETRY", ""))
        build.require(
            snapshot.is_file() and not snapshot.is_symlink(),
            "首次快照缺失，请发起新运行",
        )
        previous = build.read(snapshot)
        build.require(
            all(
                previous[k] == batch[k]
                for k in (
                    "repository",
                    "run_id",
                    "run_number",
                    "commit",
                    "locks",
                    "event",
                    "policy",
                )
            )
            and previous["attempt"] == "1"
            and set(previous["sources"]) == set(original)
            and all(SHA.fullmatch(v) for v in previous["sources"].values())
            and type(previous["serial"]) is int
            and previous["serial"] > 31
            and previous["linux_revision"] == previous["serial"]
            and previous["date"]
            == datetime.date.fromisoformat(previous["date"]).isoformat()
            and {
                name: obs.get("head") for name, obs in previous["observations"].items()
            }
            == previous["sources"],
            "无法重用首次运行的完整来源快照",
        )
        build.require(
            batch["publish_mode"] in ("off", previous["publish_mode"]),
            "重跑不能扩大或切换首次发布范围",
        )
        for key in ("sources", "observations", "serial", "date"):
            batch[key] = previous[key]
        return
    for repo, commit in original.items():
        if "branch" in batch["policy"]:
            observation = observe(repo, "main", os.getenv("NIGHTLY_REPOS"))
            observation["queried_at"] = datetime.datetime.now(datetime.UTC).isoformat()
            batch["observations"][repo] = observation
            build.require("head" in observation, f"无法读取 {repo}/main")
            batch["sources"][repo] = observation["head"]
        else:
            batch["sources"][repo] = commit
            batch["observations"][repo] = {"state": "r31", "head": commit}


def freeze():
    batch = inputs()
    build.require(
        build.output("git", "rev-parse", "HEAD") == batch["commit"]
        and not build.output("git", "status", "--porcelain"),
        "须从本次提交干净检出",
    )
    BASE.mkdir(parents=True, exist_ok=True)
    build.require(not REPORT.exists() and not CANDIDATE.exists(), "不能覆盖原批次")
    now = datetime.datetime.now(datetime.UTC)
    batch.update(
        started_at=now.isoformat(),
        date=now.astimezone(datetime.timezone(datetime.timedelta(hours=8)))
        .date()
        .isoformat(),
        sources={},
        revision=None,
        observations={},
        result="pending",
    )
    try:
        batch["history"] = history.load_history(os.getenv("NIGHTLY_PREVIOUS"))
        if batch["attempt"] == "1":
            batch["serial"] = history.serial(
                now, batch["history"], local=batch["event"] == "local"
            )
        resolve(batch)
        batch["linux_revision"] = batch["serial"]
        for member in build.read(split_build.MEMBERS)["members"]:
            history.remember(batch["history"], member["id"], member)
    except Exception:
        finish(batch, "failure")
        raise
    build.write(REPORT, batch)
    build.write(
        BASE / "snapshot.json",
        {
            k: batch[k]
            for k in (
                "sources",
                "serial",
                "date",
                "observations",
                "linux_revision",
                "publish_mode",
                "run_number",
            )
        },
    )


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
    dynamic = (
        "branch" in batch["policy"] and batch["revision"] != batch["policy"]["revision"]
    )
    build.require(
        (dynamic or build.sha(lock_file) == batch["policy"]["members_sha256"])
        and build.read(lock_file) == plan["assembly"]["lock"],
        "运行成员偏离已审核的组合锁",
    )
    members = plan["assembly"]["lock"]["members"]
    names = {item["id"] for item in members}
    build.require(len(names) == len(members) and "ghrah" not in names, "成员重复")
    if "recipes" in batch["policy"]:
        build.require(
            names
            == {n for recipes in batch["policy"]["recipes"].values() for n in recipes},
            "成员集合不符",
        )
        snapshot = build.read(root / "locks/snapshot.json")
        build.require(
            snapshot["sources"] == batch["sources"]
            and snapshot["revision"] == batch["revision"],
            "候选快照不符",
        )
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
    for item in [profile, *admin]:
        name = item["id"]
        if "recipes" in batch["policy"] and name != "ghrah":
            build.require(
                snapshot["admin_revisions"][name] == item["revision"], "管理包修订不符"
            )
            if item["revision"] != batch["policy"]["admin_revisions"][name]:
                continue
        if name == "ghrah" and dynamic:
            continue
        build.require(
            item["sha256"] == expected[name], "组合或管理包偏离已核准的归档摘要"
        )
    if "history" in batch:
        for name, item in packages.items():
            history.remember(batch["history"], name, item)
    return {
        "candidate_sha256": build.sha(root / "candidate.json"),
        "members_sha256": build.sha(lock_file),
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
        digests = linux_packages.media(
            bundle, batch["date"].replace("-", "."), batch["linux_revision"]
        )
        checks = build.read(bundle / "checksums.json")
        build.require(
            digests == batch["tested"]
            and all(checks[n] == v for n, v in digests.items()),
            "Linux 系统包已变化",
        )
        host = build.read(bundle / "portable/host.json")
        build.require(
            host["source_commit"] == batch["sources"]["ghrah-observer"]
            and host["dirty"] is False
            and host["platform"] == build.TARGET,
            "宿主不是本批独立仓构建",
        )
        batch["host_sha256"] = build.sha(bundle / "portable/host.json")
        if "branch" in batch["policy"]:
            from scripts import nightly_devkit

            build.require(
                batch["devkit"] == nightly_devkit.receipt(BASE, batch),
                "开发引导包在验收期间发生变化",
            )
        batch["installers_sha256"] = digests
        batch["installer_sizes"] = {
            name: (bundle / name).stat().st_size for name in digests
        }
    if result != "success":
        contract = BASE / "contract/manifest.json"
        if contract.exists():
            batch["contract_differences"] = build.read(contract)[
                "downstream_differences"
            ]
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
            f"\n{batch['version']} · {batch.get('date', '本地')} · "
            f"修订 {batch['revision'] or '未装配'}，分发模式 {batch.get('publish_mode', 'off')}。\n",
            file=summary,
        )
        if result != "success":
            print(f"未通过的步骤 · {batch['failed_step']}\n", file=summary)
        for path in batch.get("contract_differences") or {}:
            print(f"- 服务契约不一致 · `{path}`", file=summary)
        for repo, info in batch["observations"].items():
            print(
                f"- {repo} · {info['state']} · 基线 `{batch['baseline_sources'].get(repo, '—')}`"
                f" · 分支头 `{info.get('head', '未知')}`",
                file=summary,
            )
        for repo, names in batch["policy"]["recipes"].items():
            print(f"- {repo} · {', '.join(names)}", file=summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "step", choices=["freeze", "sources", "packages", "devkit", "linux", "finish"]
    )
    step = parser.parse_args().step
    if step == "freeze":
        freeze()
        return
    batch = build.read(REPORT)
    build.require(
        batch["result"] == "pending"
        and all(batch[k] == v for k, v in inputs().items() if k != "revision"),
        "运行号、尝试次数或冻结输入改变",
    )
    snapshot = BASE / "snapshot.json"
    build.require(
        build.sha(snapshot) == os.environ["NIGHTLY_SNAPSHOT_SHA256"]
        and all(batch[k] == v for k, v in build.read(snapshot).items()),
        "本批来源快照发生变化",
    )
    config = dict(
        batch["policy"],
        sources=batch["sources"],
        baseline_sources=batch["baseline_sources"],
        serial=batch["serial"],
    )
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
        batch["revision"] = split_build.packages(BASE, config, wheels, batch["history"])
        batch["verified"] = check(batch, CANDIDATE)
        build.write(REPORT, batch)
    elif step == "devkit":
        from scripts import nightly_devkit

        batch["devkit"] = nightly_devkit.receipt(BASE, batch)
        build.write(REPORT, batch)
    elif step == "linux":
        build.require(batch["verified"] == check(batch, CANDIDATE), "受验批次发生变化")
        version = batch["date"].replace("-", ".")
        split_build.linux(BASE, config, version)
        batch["tested"] = linux_packages.media(
            CANDIDATE / build.TARGET, version, batch["linux_revision"]
        )
        build.write(REPORT, batch)
    else:
        finish(batch, os.environ["RESULT"])


if __name__ == "__main__":
    main()
