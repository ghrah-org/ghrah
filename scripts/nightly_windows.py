"""复用已通过 Linux 验收的独立仓批次，原生装配 Windows 后交叉编译宿主。"""

import argparse
import os
import tomllib
from pathlib import Path
from zipfile import ZipFile

from scripts import build, nightly, split_build, windows
from scripts.build import read, require, sha
from tests import verify_windows

OBSERVER = "ghrah-observer"
WORK = nightly.BASE / "windows"


def config_for(batch, plan):
    selection = nightly.selection()
    require(
        batch["result"] == "success"
        and batch["repository"] == "ghrah-org/ghrah"
        and batch["commit"] == build.output("git", "rev-parse", "HEAD")
        and batch["locks"] == selection["locks"]
        and batch["policy"] == selection["policy"]
        and batch["sources"].keys() == batch["policy"]["sources"].keys()
        and all(nightly.SHA.fullmatch(v) for v in batch["sources"].values()),
        "Windows 所需的 Linux 批次或来源不符",
    )
    if batch["event"] != "local" or os.getenv("GITHUB_ACTIONS"):
        require(
            batch["run_id"] == os.environ["GITHUB_RUN_ID"]
            and batch["commit"] == os.environ["GITHUB_SHA"]
            and batch["attempt"] == os.environ["LINUX_ATTEMPT"],
            "跨作业的批次不一致",
        )
    config = {k: batch[k] for k in ("version", "revision", "sources")}
    # 组合时会写入实际修订和成员锁，应核对已验收计划中的布局。
    config["layout_sha256"] = plan["assembly"]["layout_sha256"]
    names = {n for recipes in batch["policy"]["recipes"].values() for n in recipes}
    windows.verify_members(plan, config, names)
    return config


def definitions(work, policy):
    specs = {}
    for repo, recipes in policy["recipes"].items():
        for name, relative in recipes.items():
            path = work / repo / relative
            if path.is_dir():
                path = path / "ghrah/recipe.toml"
            require(path.resolve().is_relative_to((work / repo).resolve()), "配方越界")
            specs[name] = tomllib.loads(path.read_text())["packages"][name]
    return specs


def prepare(batch, cache):
    root = nightly.CANDIDATE
    plan = read(root / "runtime/release/runtime-plan.json")
    config = config_for(batch, plan)
    require(batch["verified"] == nightly.check(batch, root), "Linux 候选发生变化")
    for repo, commit in batch["sources"].items():
        split_build.clean(nightly.BASE / repo, commit)
    WORK.mkdir()
    if cache is None:
        cache = WORK / "wheels"
        split_build.fetch_wheels(windows.WHEELS, cache)
    windows.prepare_inputs(
        WORK,
        root,
        nightly.BASE / OBSERVER,
        cache,
        config,
        definitions(nightly.BASE, batch["policy"]),
    )
    print("inputs.zip", sha(WORK / "inputs.zip"))


def bundle(batch):
    with ZipFile(WORK / "inputs.zip") as archive:
        source = archive.read("source.json")
    root = nightly.CANDIDATE
    plan_path = root / "runtime/release/runtime-plan.json"
    if not root.exists():
        plan_path.parent.mkdir(parents=True)
        plan_path.write_bytes(source)
    require(
        plan_path.read_bytes() == source
        and sha(plan_path) == batch["verified"]["plan_sha256"],
        "跨平台运行计划不一致",
    )
    plan = read(plan_path)
    config = config_for(batch, plan)
    repo = nightly.BASE / OBSERVER
    if not repo.exists():
        split_build.sources(
            nightly.BASE, {"sources": {OBSERVER: config["sources"][OBSERVER]}}, None
        )
        build.run(
            "cargo",
            "fetch",
            "--locked",
            "--manifest-path",
            repo / "ghrah-observer-tauri/Cargo.toml",
        )
    split_build.clean(repo, config["sources"][OBSERVER])
    out = root / windows.TARGET
    windows.bundle(WORK, repo, plan, out, config=config)
    verify_windows.verify_candidate(root, config, split_build.REQUIREMENTS.read_text())
    report = read(out / "candidate.json")
    report.update(
        kind="ghrah-nightly-windows",
        result="success",
        commit=batch["commit"],
        run_id=batch["run_id"],
        run_number=batch["run_number"],
        publish_mode=batch["publish_mode"],
        linux_revision=batch["linux_revision"],
        native_attempt=os.getenv("NATIVE_ATTEMPT", batch["attempt"]),
        installer_sizes={
            **batch["installer_sizes"],
            windows.INSTALLER: (out / windows.INSTALLER).stat().st_size,
        },
        linux_attempt=batch["attempt"],
        attempt=os.getenv("GITHUB_RUN_ATTEMPT", batch["attempt"]),
        linux_sha256=sha(nightly.REPORT),
        sources=batch["sources"],
        installers_sha256={
            **batch["installers_sha256"],
            windows.INSTALLER: sha(out / windows.INSTALLER),
        },
    )
    build.write(WORK / "windows.json", report)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
            print(f"### 双平台验收通过 · 修订 {batch['revision']}\n", file=summary)
            for name, digest in report["installers_sha256"].items():
                print(f"- {name} · `{digest}`", file=summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=["prepare", "bundle", "local"])
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--ssh")
    args = parser.parse_args()
    batch = read(nightly.REPORT)
    if args.step == "local":
        require(
            batch["event"] == "local" and args.ssh and args.cache,
            "须指定本地依赖和 Windows 主机",
        )
    if args.step != "bundle":
        prepare(batch, args.cache)
    if args.step == "local":
        windows.transfer(WORK, args.ssh)
    if args.step != "prepare":
        bundle(batch)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("请启用断言")
    main()
