# SPDX-License-Identifier: Apache-2.0
"""离线核对两条发行流水线、独立组件回执与双平台候选。只输出证据。"""

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path, PurePosixPath

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import linux_packages, release

TARGETS = {"linux-x86_64": "linux-x86_64", "windows-x86_64": "windows-amd64"}
LEGACY = "distribution-release"
WORKFLOWS = {LEGACY, "package-release", "publish"}


def require(ok, problem):
    if not ok:
        raise ValueError(problem)


def unique(pairs):
    data = dict(pairs)
    require(len(data) == len(pairs), "重复的 JSON 键或包身份")
    return data


def read(path, pin=None):
    if pin is not None:
        require(release.checksum(path) == pin, f"来源摘要不符 {path.name}")
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def runs(folder, expected, media):
    seen = {}
    for key, pin in expected.items():
        workflow = pin["workflow"]
        require(key.isdecimal() and workflow in WORKFLOWS, "未知发行作业")
        data = read(folder / f"{key}.json", pin["sha256"])
        repo = "ghrah-org/ghrah-monorepo" if workflow == LEGACY else "ghrah-org/ghrah"
        require(
            data["repository"]["full_name"]
            == data["head_repository"]["full_name"]
            == repo
            and data["html_url"] == f"https://github.com/{repo}/actions/runs/{key}"
            and data["path"] == f".github/workflows/{workflow}.yml"
            and data["id"] == int(key)
            and data["head_sha"] == pin["commit"]
            and data["run_attempt"] == pin["attempt"]
            and data["status"] == "completed"
            and data["conclusion"] == "success",
            f"运行身份或结果不符 {key}",
        )
        if workflow != LEGACY:
            require(media["commit"] == data["head_sha"], "新发行提交不同")
        if workflow == "publish":
            require(data["head_branch"] == media["tag"], "发布标签不符")
        seen[key] = dict(repo=repo, **pin)
    require({p["workflow"] for p in seen.values()} == WORKFLOWS, "运行证据不完整")
    return seen


def sources(folder, pins):
    records = {}
    for commit, entry in pins.items():
        require(re.fullmatch("[0-9a-f]{40}", commit) and entry["repo"], "缺少来源提交")
        doc = read(folder / f"{commit}.json", entry["receipt"])
        require(doc["source_mode"] == "commit", "拒绝未提交的来源")
        if "archives" in doc:
            origin = doc["sources"]["main"]["commit"]
            files = {p["sha256"] for p in doc["archives"].values()}
        else:
            origin = doc.get("source") or doc["sources"]["python"]
            files = {v for k, v in doc.get("files", {}).items() if k.endswith(".ghpkg")}
            if not files:
                files = {p["sha256"] for p in doc["packages"].values()}
        require(
            origin == commit and files == set(entry["packages"].values()),
            "交接回执不匹配",
        )
        for name, sha in entry["packages"].items():
            require((name, sha) not in records, "同一归档出现多个来源")
            records[name, sha] = {"repository": entry["repo"], "commit": commit}
    return records


def revision_key(item, *, dependency=False):
    # 独立验收器也在没有安装 mei 的环境运行。
    label = f"依赖 {item['id']}" if dependency else "包"
    revision = item.get("revision", 1 if dependency else None)
    require(type(revision) is int and 1 <= revision <= 2147483647, f"{label}修订号无效")
    number = item.get("development_revision", 0)
    if "development_revision" in item:
        require(
            "revision" in item and type(number) is int and 1 <= number <= 2147483647,
            f"{label}开发序号无效或缺少基线修订",
        )
    return revision, number


def dependencies(row, locked):
    require(not row["conflicts"] and not row.get("hooks"), "未经批准的维护动作或冲突")
    for dep in row["requires"]:
        candidate = locked.get(dep["id"])
        require(
            candidate
            and dep["version"] == "=" + candidate["version"]
            and revision_key(dep, dependency=True) <= revision_key(candidate),
            f"依赖不满足 {dep['id']}",
        )


def ownership(packages):
    paths = set()
    for name, package in packages.items():
        for file in package["files"]:
            value = file["path"]
            path = PurePosixPath(value)
            require(
                value
                and not path.is_absolute()
                and ".." not in path.parts
                and "\\" not in value
                and ":" not in value
                and str(path) == value
                and value.casefold() not in paths,
                f"路径无效或重复所有者 {name}/{value}",
            )
            paths.add(value.casefold())


def inspect(folder, target, pin, *, index_root=None):
    require(target in TARGETS, "未知目标")
    src = folder / "release"
    plan = read(src / "runtime-plan.json", pin)
    assembly = plan["assembly"]
    profile = assembly["profile"]
    require(
        plan["kind"] == "runtime-plan"
        and plan["schema"] == 3
        and plan["id"] == profile["id"] == "ghrah"
        and plan["version"] == profile["version"]
        and plan["target"] == assembly["target"] == TARGETS[target]
        and assembly["snapshot_target"]
        == ("linux-x86_64-gnu" if target == "linux-x86_64" else target),
        "运行计划目标不符",
    )
    require(
        read(src / "distribution-lock.json") == assembly["lock"]
        and read(src / "distribution-inputs.json") == assembly["inputs"]
        and release.checksum(src / "packages.toml") == assembly["layout_sha256"]
        and release.checksum(src / "runtime-requirements.txt")
        == assembly["requirements_sha256"],
        "伴随文件与计划不一致",
    )
    locked = unique([(p["id"], p) for p in [profile, *assembly["lock"]["members"]]])
    require(
        "development_revision" in profile
        or all(
            "development_revision" not in pin for pin in assembly["lock"]["members"]
        ),
        "正式组合不能锁定开发成员",
    )
    pool = index_root or folder / "index"
    index = read(pool / "index.json")
    require(index["kind"] == "package-index" and index["schema"] == 2, "不支持的索引")
    rows = unique([(p["id"], p) for p in index["packages"]])
    require(
        rows.keys() == locked.keys()
        and plan["packages"].keys() == locked.keys() - {"ghrah"},
        "成员集合不同",
    )
    ownership(plan["packages"])
    for name, identity in locked.items():
        row = rows[name]
        require(
            identity["target"] == target
            and not row["yanked"]
            and revision_key(identity) == revision_key(row)
            and all(row[k] == v for k, v in identity.items()),
            f"撤回或归档身份错误 {name}",
        )
        dependencies(row, locked)
        if name == "ghrah":
            require(
                {d["id"] for d in row["requires"]} == plan["packages"].keys()
                and all(
                    revision_key(d) == revision_key(locked[d["id"]])
                    for d in row["requires"]
                ),
                "组合依赖与成员锁不符",
            )
        else:
            package = plan["packages"][name]["package"]
            require(
                not package["hooks"]
                and revision_key(package) == revision_key(row)
                and all(
                    package[k] == row[k]
                    for k in (
                        "id",
                        "version",
                        "revision",
                        "target",
                        "requires",
                        "conflicts",
                    )
                ),
                "包声明不匹配",
            )
        sha = identity["sha256"]
        require(re.fullmatch("[0-9a-f]{64}", sha), "无效归档摘要")
        file = pool / "pool" / (sha + ".ghpkg")
        require(
            file.stat().st_size == row["size"] and release.checksum(file) == sha,
            f"归档损坏 {name}",
        )
    return plan, rows


def transition(before, after, member="text-editor"):
    require(before.keys() == after.keys(), "成员发生增删")
    changed = {name for name in before if before[name] != after[name]}
    require(member != "ghrah" and changed == {"ghrah", member}, "未授权的成员变化")
    for name in changed:
        a, b = before[name], after[name]
        require(
            a["version"] == b["version"]
            and revision_key(a) < revision_key(b)
            and a["sha256"] != b["sha256"],
            "修订未递增或归档未变化",
        )
    return sum(after[n]["size"] for n in changed)


def legacy(folder, pin):
    inventory = folder / "SHA256SUMS"
    require(release.checksum(inventory) == pin, "历史清单不符")
    files = {}
    for line in inventory.read_text(encoding="utf-8").splitlines():
        sha, name = line.split("  ", 1)
        file = (folder / name).resolve(strict=True)
        require(
            file.is_relative_to(folder.resolve())
            and file not in files
            and release.checksum(file) == sha,
            f"历史文件损坏 {name}",
        )
        files[file] = sha
    return len(files)


def replay_release(folder, pin, phase, output):
    """将一个已经核对过的组合安装到临时空根，复装后核对完整运行计划。"""
    from ghrah_toolchain.distribution_packages import assemble_release
    from mei.application.offline import apply, preview
    from mei.index import Index
    from mei.package_allocation import encode_record

    index = (folder / "index").resolve()
    Index.load(index).verify()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        options = {"root": work / "device", "root_id": "ghrah", "index": index}
        choice = preview("add", ["ghrah"], **options)
        require(choice["compatible"], "独立安装计划不可用")
        record = apply(
            "add",
            ["ghrah"],
            **options,
            plan=encode_record(choice["plan"]),
            operation=phase,
        )
        assemble_release(options["root"], "ghrah", output, revision=record["revision"])
        digest = release.checksum(output / "runtime-plan.json")
        require(digest == pin, f"重放结果不符 {phase}")
    return digest


def replay(root, policy, target):
    """在目标机用交付的解释器、mei 与工具链，从两个空库重放原始包。"""
    batches = {}
    checks = {}
    for phase in ("first", "second"):
        folder = root / phase
        pin = policy["plans"][target][phase]
        _, batches[phase] = inspect(folder, target, pin)
        with tempfile.TemporaryDirectory() as tmp:
            checks[phase] = replay_release(
                folder, pin, phase, Path(tmp).resolve() / "release"
            )
    return {
        "target": target,
        "plans": checks,
        "upgrade_archive_bytes": transition(batches["first"], batches["second"]),
    }


def remember(identities, entries):
    for entry in entries:
        key = (entry["target"], entry["id"], entry["version"], *revision_key(entry))
        sha = entry["sha256"]
        require(identities.setdefault(key, sha) == sha, f"同身份不同字节 {key}")


def history(folder, target, policy, media, identities):
    matrix = {}
    for rev in ("5", "6", "7", "9"):
        plan = read(folder / f"{rev}.json", policy["baseline"][target][rev])
        assembly = plan["assembly"]
        profile = assembly["profile"]
        require(
            plan["target"] == TARGETS[target]
            and plan["id"] == profile["id"] == "ghrah"
            and profile["target"] == target
            and profile["revision"] == int(rev),
            "错误的历史运行计划",
        )
        members = assembly["lock"]["members"]
        remember(identities, [profile, *members])
        if rev == str(media["revision"]):
            require(
                profile["sha256"] == media["profiles"][target]
                and media["members"]
                == {m["id"]: [m["version"], m["revision"]] for m in members},
                "已发布媒介与历史成员不一致",
            )
        matrix[rev] = {"profile": profile, "members": members}
    return matrix


def check_candidate(root, pins, identities):
    """核对接收方固定的整包、独立更新和运行计划，复用历史包身份表。"""
    require(
        "revision" in pins and ("linux_version" in pins or pins["revision"] == 25),
        "候选锁缺项",
    )
    if pins["revision"] == 25 and "linux_version" not in pins:
        # 仅允许原修订 25 的接收锁回放旧归档。
        linux = ("ghrah-desktop.run",)
    else:
        linux = linux_packages.names(pins["linux_version"], pins["revision"])
    installers = {
        "linux-x86_64": ["linux-x86_64/" + name for name in linux],
        "windows-x86_64": ["windows-x86_64/" + release.WINDOWS],
    }
    required = {
        "candidate.json",
        "windows-x86_64/candidate.json",
        "updates/artifacts.json",
        "locks/linux-x86_64.toml",
        *installers["linux-x86_64"],
        *installers["windows-x86_64"],
    }
    require(
        pins["files"].keys() == required and pins["plans"].keys() == TARGETS.keys(),
        "候选锁缺项或含未知目标",
    )
    for name, digest in pins["files"].items():
        file = root / name
        require(
            file.resolve(strict=True) == file and release.checksum(file) == digest,
            f"候选交付文件不符 {name}",
        )
    updates = read(
        root / "updates/artifacts.json", pins["files"]["updates/artifacts.json"]
    )
    require(
        updates["lock_sha256"] == pins["files"]["locks/linux-x86_64.toml"],
        "独立更新和整包的来源锁不同",
    )
    build = read(root / "candidate.json")
    windows_build = read(root / "windows-x86_64/candidate.json")
    require(
        not build["distribution"]["dirty"]
        and windows_build["source"] == build["profile"]
        and windows_build["host"]
        == updates["host_commit"]
        == build["sources"]["ghrah-monorepo"]
        and updates["toolchain_commit"] == build["sources"]["ghrah-toolchain"]
        and updates["mei_commit"] == build["sources"]["mei"],
        "平台构建或更新来源不同",
    )
    plans = {}
    for target in TARGETS:
        win = target == "windows-x86_64"
        platform = root / target if win else root
        runtime = platform / "runtime"
        plan, rows = inspect(
            runtime,
            target,
            pins["plans"][target],
            index_root=platform / "index" if win else None,
        )
        receipt = windows_build if win else build
        for installer in installers[target]:
            digest = (
                receipt["files"][Path(installer).name]
                if win
                else receipt["files"][installer]["sha256"]
            )
            require(
                rows["ghrah"]["revision"] == pins["revision"]
                and plan["assembly"]["profile"] == receipt["profile"]
                and digest == pins["files"][installer],
                "候选修订或安装器与回执不符",
            )
        remember(identities, rows.values())
        plans[target] = plan
        for part in ("base", "host", "launcher"):
            name = target + "/" + part + (".zip" if win else ".tar.gz")
            item = updates["packages"][name]
            file = root / "updates" / name
            require(
                file.resolve(strict=True) == file
                and file.stat().st_size == item["bytes"]
                and release.checksum(file) == item["sha256"],
                f"更新包不符 {name}",
            )
    linux = plans["linux-x86_64"]
    windows = plans["windows-x86_64"]
    require(
        linux["boot"] == windows["boot"]
        and linux["packages"].keys() == windows["packages"].keys(),
        "两平台候选组合不同",
    )
    for name, member in linux["packages"].items():
        other = windows["packages"][name]
        require(
            other["package"] == member["package"] | {"target": "windows-x86_64"}
            and other["files"] == member["files"],
            f"两平台的候选成员不同 {name}",
        )
    return {
        "files": pins["files"],
        "updates": updates,
        "assemblies": {key: p["assembly"]["profile"] for key, p in plans.items()},
        "distinct_package_identities": len(identities),
    }


def verify(root, policy, candidate=None, pins=None):
    media = read(root / "media/release.json", policy["media"])
    provenance = runs(root / "runs", policy["runs"], media)
    release.verify(release.manifest(media["tag"]), root / "media", media["commit"])
    for key, run in provenance.items():
        if run["workflow"] == LEGACY:
            snapshot = root / "legacy/hosted" / key / f"attempts-{run['attempt']}.json"
            require(release.checksum(snapshot) == run["sha256"], "历史运行与归档不一致")
    desktop = read(root / "desktop/artifacts.json", policy["desktop"])
    for name, entry in desktop["packages"].items():
        path = root / "desktop" / name
        require(
            path.stat().st_size == entry["bytes"]
            and release.checksum(path) == entry["sha256"],
            f"桌面制品不符 {name}",
        )
    origins = sources(root / "sources", policy["sources"])
    result = {
        "legacy_files": legacy(root / "legacy", policy["legacy"]),
        "runs": provenance,
        "media": media,
        "desktop": desktop,
        "candidates": {},
        "release_authorized": False,
    }
    cross = {}
    identities = {}
    for target in TARGETS:
        baseline = history(
            root / target / "baseline", target, policy, media, identities
        )
        batches = {}
        for phase in ("first", "second"):
            plan, rows = inspect(
                root / target / phase, target, policy["plans"][target][phase]
            )
            for name, member in plan["packages"].items():
                key = phase, name
                if target == "linux-x86_64":
                    source = origins.get((name, rows[name]["sha256"]))
                    require(source, f"无独立来源的成员 {name}")
                    cross[key] = (member["files"], source, rows[name])
                else:
                    files, source, linux = cross[key]
                    require(
                        files == member["files"]
                        and all(
                            linux[k] == rows[name][k]
                            for k in ("version", "revision", "requires")
                        ),
                        f"跨平台成员不符 {name}",
                    )
            remember(identities, rows.values())
            batches[phase] = rows
        size = transition(batches["first"], batches["second"])
        result["candidates"][target] = {
            "baseline": baseline,
            "upgrade_archive_bytes": size,
            **batches,
        }
    if candidate is not None:
        result["candidate"] = check_candidate(
            candidate.resolve(strict=True), pins, identities
        )
    result["components"] = {
        phase: {
            name: source
            for (stage, name), (_, source, _) in cross.items()
            if stage == phase
        }
        for phase in ("first", "second")
    }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--policy", type=Path, required=True, help="从受信检出单独提供")
    parser.add_argument("--replay", choices=TARGETS, help="仅重放目标目录内的两个组合")
    parser.add_argument("--candidate", type=Path, help="附加核对未发布的整包与独立更新")
    parser.add_argument("--candidate-policy", type=Path, help="接收方单独核验的候选锁")
    args = parser.parse_args()
    if bool(args.candidate) != bool(args.candidate_policy) or (
        args.candidate and args.replay
    ):
        parser.error("总核对时须同时提供候选和候选锁，不能与单平台重放混用")
    policy = read(args.policy)
    root = args.root.resolve(strict=True)
    require(
        not any(f.is_symlink() or f.is_junction() for f in root.rglob("*")),
        "输入含链接",
    )
    if args.replay:
        result = replay(root, policy, args.replay)
    else:
        result = verify(
            root,
            policy,
            args.candidate,
            read(args.candidate_policy) if args.candidate else None,
        )
    print(json.dumps(result, indent=2, ensure_ascii=False))
