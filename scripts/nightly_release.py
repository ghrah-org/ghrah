"""从同批已验收的桌面原件生成 Nightly 预发布清单和说明。"""

import json
import re
import shutil
import subprocess
import tomllib

from scripts import linux_packages
from scripts.build import ROOT, read, require, sha
from scripts.release import WINDOWS

REPO = "ghrah-org/ghrah"
TAG = re.compile(r"nightly-([0-9]{4}\.[0-9]{2}\.[0-9]{2})\.([1-9][0-9]*)")
SHA = re.compile("[a-f0-9]{40}")
DIGEST = re.compile("[a-f0-9]{64}")
TRACKING = "<!-- ghrah-nightly-v1 "
TEMPLATE = ROOT / ".github/release/nightly.md"


def check_run(run, workflow_id):
    require(
        run["repository"]["full_name"] == run["head_repository"]["full_name"] == REPO
        and run["workflow_id"] == workflow_id
        and run["path"] == ".github/workflows/nightly.yml"
        and run["head_branch"] == "main"
        and run["event"] in ("schedule", "workflow_dispatch")
        and run["status"] == "completed"
        and run["conclusion"] == "success"
        and SHA.fullmatch(run["head_sha"])
        and all(
            type(run[k]) is int and run[k] > 0
            for k in ("id", "run_attempt", "run_number")
        ),
        "仅允许指定仓库 main 上通过验收的 Nightly",
    )


def check_receipt(run, linux):
    require(
        linux["repository"] == REPO
        and linux["event"] == run["event"]
        and linux["result"] == "success"
        and linux["target"] == "linux-x86_64"
        and linux["run_id"] == str(run["id"])
        and linux["attempt"] == str(run["run_attempt"])
        and linux["run_number"] == str(run["run_number"])
        and linux["commit"] == run["head_sha"]
        and linux["publish_mode"] in ("off", "draft", "public"),
        "上游运行与 Linux 回执不符",
    )


def check_sources(linux):
    recipes = tomllib.loads((ROOT / ".github/nightly.toml").read_text())["recipes"]
    members = {name for repo in recipes.values() for name in repo}
    packages = linux["verified"]["packages"]
    require(
        linux["sources"].keys() == recipes.keys() | {"mei", "ghrah-toolchain"}
        and all(SHA.fullmatch(v) for v in linux["sources"].values())
        and packages.keys() == members | {"ghrah", "mei", "ghrah-toolchain"}
        and all(
            re.fullmatch(r"[0-9][0-9A-Za-z.+-]{0,63}", p["version"])
            and type(p["revision"]) is int
            and p["revision"] > 0
            and DIGEST.fullmatch(p["sha256"])
            for p in packages.values()
        ),
        "独立仓来源或组件回执不完整",
    )


def verify_receipts(run, folder):
    receipt = folder / "nightly.json"
    linux = read(receipt)
    win = read(folder / "windows.json")
    check_receipt(run, linux)
    check_sources(linux)
    date = linux["date"].replace("-", ".")
    package_revision = linux["linux_revision"]
    names = set(linux_packages.names(date, package_revision))
    require(
        linux["publish_mode"] in ("draft", "public")
        and win["kind"] == "ghrah-nightly-windows"
        and win["result"] == "success"
        and win["linux_sha256"] == sha(receipt)
        and all(
            win[k] == linux[k]
            for k in (
                "run_id",
                "run_number",
                "attempt",
                "commit",
                "sources",
                "linux_revision",
                "publish_mode",
            )
        )
        and all(type(v) is int and v > 0 for v in win["installer_sizes"].values())
        and all(DIGEST.fullmatch(v) for v in win["installers_sha256"].values())
        and win["native_attempt"] == win["linux_attempt"] == linux["attempt"]
        and win["host"] == linux["sources"]["ghrah-observer"]
        and package_revision == linux["serial"]
        and package_revision % 2 == 0,
        "跨平台批次不一致或未授权发布，请重跑全部作业",
    )
    profile = linux["verified"]["packages"]["ghrah"]
    require(
        win["source"] == dict(profile, id="ghrah", target=linux["target"])
        and win["profile"]["target"] == "windows-x86_64"
        and win["profile"]["id"] == "ghrah"
        and all(
            profile[k] == linux[k] == win["profile"][k] for k in ("revision", "version")
        )
        and linux["installers_sha256"] == linux["tested"]
        and linux["installers_sha256"].keys()
        == linux["installer_sizes"].keys()
        == names
        and win["installers_sha256"]
        == {**linux["installers_sha256"], WINDOWS: win["files"][WINDOWS]}
        and win["installer_sizes"].keys() == names | {WINDOWS}
        and linux["installer_sizes"].items() <= win["installer_sizes"].items(),
        "主版修订、平台清单或安装器回执不符",
    )
    tag = f"nightly-{date}.{run['run_number']}"
    require(TAG.fullmatch(tag), "标签格式错误")
    return tag, linux, win["installers_sha256"]


def verify(run, folder):
    tag, linux, digests = verify_receipts(run, folder)
    names = set(linux["installers_sha256"])
    win = read(folder / "windows.json")
    for platform, wanted in (("linux", names), ("windows", {WINDOWS})):
        root = folder / platform
        require(
            not root.is_symlink() and {p.name for p in root.iterdir()} == wanted,
            f"{platform} 原件缺失或多件",
        )
        for name in wanted:
            file = root / name
            require(
                file.is_file()
                and not file.is_symlink()
                and file.stat().st_size == win["installer_sizes"][name] > 0
                and sha(file) == win["installers_sha256"][name],
                f"原件大小或摘要不符 {name}",
            )
    return tag, linux, digests


def prepare(run, folder, out):
    tag, linux, digests = verify(run, folder)
    out.mkdir()
    for name, digest in digests.items():
        shutil.copyfile(
            folder / ("windows" if name == WINDOWS else "linux") / name, out / name
        )
        (out / (name + ".sha256")).write_bytes(f"{digest}  {name}\n".encode())
    subprocess.run(
        [
            "sha256sum",
            "--strict",
            "--check",
            *sorted(p.name for p in out.glob("*.sha256")),
        ],
        cwd=out,
        check=True,
    )
    return tag, linux, {p.name: sha(p) for p in out.iterdir()}


def previous_release(releases, tag):
    """按上游运行序号排序，旧批次不能在新批次之后发布。"""
    number = int(TAG.fullmatch(tag)[2])
    previous = None
    largest = 0
    for item in releases:
        match = TAG.fullmatch(item["tag_name"])
        if not match or item["draft"]:
            continue
        other = int(match[2])
        require(other < number or item["tag_name"] == tag, "已有更新批次或运行序号冲突")
        if largest < other < number:
            previous, largest = item, other
    return previous


def notes(tag, linux, digests, previous):
    packages = linux["verified"]["packages"]
    state = {
        "sources": linux["sources"],
        "packages": {
            name: f"{p['version']} r{p['revision']}"
            for name, p in packages.items()
            if name != "ghrah"
        },
        "linux_revision": linux["linux_revision"],
    }
    baseline = None
    if previous:
        raw = previous["body"].split(TRACKING)
        require(len(raw) == 2, "上一批来源记录缺失或重复")
        baseline = json.loads(raw[1].split(" -->")[0])
        require(
            state["linux_revision"] > baseline["linux_revision"], "Linux 包修订未递增"
        )
    date, number = TAG.fullmatch(tag).groups()
    title = f"九夏 Nightly · {date} · 第 {number} 次构建"
    rows = [
        f"`{tag}` · {linux['version']} · 主版修订 {linux['revision']} · Linux 包修订 {linux['linux_revision']}",
        f"[验收运行 {linux['run_id']}.{linux['attempt']}](https://github.com/{REPO}/actions/runs/{linux['run_id']}/attempts/{linux['attempt']}) · [发行提交 {linux['commit'][:10]}](https://github.com/{REPO}/commit/{linux['commit']})",
        TEMPLATE.read_text(encoding="utf-8").strip(),
        "## 相对上一批的变化" if previous else "## 首次公开的组件基线",
    ]
    if previous:
        rows.append(
            f"对照 [`{previous['tag_name']}`](https://github.com/{REPO}/releases/tag/{previous['tag_name']})。"
        )
    for key, label in (("sources", "来源仓库"), ("packages", "组件")):
        changes = []
        for name, value in sorted(state[key].items()):
            old = baseline[key].get(name) if baseline else None
            if old is not None:
                require(
                    re.fullmatch(r"[0-9A-Za-z.+ -]{1,96}", old),
                    "上次版本说明含无效记录",
                )
            if value != old:
                changes.append(f"`{name}` {old + ' → ' if old else ''}{value}")
        rows.append(
            label
            + ("有变化\n\n" if previous else "\n\n")
            + "\n".join("- " + c for c in changes)
            if changes
            else label + "没有变化。"
        )
    rows.append(
        "## 安装包 SHA-256\n\n```text\n"
        + "".join(
            f"{digests[n]}  {n}\n"
            for n in sorted(linux["installers_sha256"].keys() | {WINDOWS})
        )
        + "```"
    )
    rows.append(
        TRACKING + json.dumps(state, sort_keys=True, separators=(",", ":")) + " -->"
    )
    return title, "\n\n".join(rows)
