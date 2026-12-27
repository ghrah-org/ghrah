"""按日期清单核验原始安装包，生成 GitHub Release 的交付文件。"""

import argparse
import datetime
import hashlib
import json
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

if __package__:
    from . import linux_packages
else:
    import linux_packages

ROOT = Path(__file__).resolve().parents[1]
LEGACY = "2026.12.26"
WINDOWS = "ghrah-desktop-windows-x86_64.exe"
MAC = "ghrah-observer-macos-universal.zip"


def manifest(tag):
    if not re.fullmatch(r"[0-9]{4}\.[0-9]{2}\.[0-9]{2}", tag):
        raise ValueError("标签须为 YYYY.MM.DD")
    datetime.date.fromisoformat(tag.replace(".", "-"))
    data = json.loads((ROOT / ".github/release" / f"{tag}.json").read_bytes())
    lock = tomllib.loads((ROOT / "locks/linux-x86_64.toml").read_text())
    if data["tag"] != tag or any(
        data[key] != lock[key] for key in ("version", "revision", "sources")
    ):
        raise ValueError("发布清单与标签或来源锁不一致")
    if not data["members"]:
        raise ValueError("发行清单缺少运行组件")
    return data


def checksum(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def metadata(data):
    return {
        name + ".sha256": f"{item['sha256']}  {name}\n".encode()
        for name, item in data["assets"].items()
    } | {"release.json": (json.dumps(data, indent=2) + "\n").encode()}


def read(path):
    return json.loads(path.read_bytes())


PLATFORMS = {
    "linux": (None, "linux-x86_64", "portable"),
    "windows": (WINDOWS, "windows-x86_64", "runtime"),
    "macos": (MAC, "darwin-universal", None),
}


def filenames(data, system):
    if system != "linux":
        return (PLATFORMS[system][0],)
    if data["tag"] == LEGACY:
        return ("ghrah-desktop.run",)
    return linux_packages.names(data["tag"], data["revision"])


def prepare(data, root, out, commit):
    if out.exists() or out.is_symlink():
        raise ValueError("请指定尚不存在的交付目录")
    lock = tomllib.loads((ROOT / "locks/linux-x86_64.toml").read_text())
    assets = {}
    profiles = {}
    for system, (_, platform, runtime) in PLATFORMS.items():
        folder = root / system
        host = read(
            folder / ("portable/host.json" if system == "linux" else "host.json")
        )
        if (
            host["platform"] != platform
            or host["version"] != data["version"]
            or host["source_commit"] != data["sources"]["ghrah-monorepo"]
            or host["dirty"] is not False
            or host["host"] != "ghrah-observer-tauri"
        ):
            raise ValueError(f"宿主来源或版本不符 {system}")
        if runtime:
            tools = read(folder / runtime / "toolchain.json")
            if (
                tools["commit"] != data["sources"]["ghrah-toolchain"]
                or tools["mei"]["commit"] != data["sources"]["mei"]
                or tools["wheel_sha256"] != lock["tools"]["toolchain_sha256"]
                or tools["mei"]["wheel_sha256"] != lock["tools"]["mei_sha256"]
                or tools.get("dirty")
                or tools["mei"].get("dirty")
            ):
                raise ValueError(f"工具链来源不符 {system}")
            plan = read(folder / runtime / "release/runtime-plan.json")
            profile = plan["assembly"]["profile"]
            members = {
                item["id"]: [item["version"], item["revision"]]
                for item in plan["assembly"]["lock"]["members"]
            }
            if (
                profile["id"] != "ghrah"
                or profile["target"] != platform
                or profile["version"] != data["version"]
                or profile["revision"] != data["revision"]
                or len(members) != len(plan["assembly"]["lock"]["members"])
                or members != data["members"]
            ):
                raise ValueError(f"运行组件或主版修订不符 {system}")
            profiles[platform] = profile["sha256"]
        if system == "linux" and data["tag"] != LEGACY:
            linux_packages.media(folder, data["tag"], data["revision"])
        for name in filenames(data, system):
            path = folder / name
            digest = checksum(path)
            if (
                path.is_symlink()
                or not path.stat().st_size
                or (folder / (name + ".sha256")).read_text().split() != [digest, name]
            ):
                raise ValueError(f"原始制品摘要不符 {name}")
            assets[name] = {"size": path.stat().st_size, "sha256": digest}
    receipt = data | {"commit": commit, "profiles": profiles, "assets": assets}
    out.mkdir(parents=True)
    for system in PLATFORMS:
        for name in filenames(data, system):
            shutil.copyfile(root / system / name, out / name)
    for name, content in metadata(receipt).items():
        (out / name).write_bytes(content)
    return verify(data, out, commit)


def verify(data, folder, commit):
    receipt = read(folder / "release.json")
    if (
        any(receipt[k] != v for k, v in data.items())
        or receipt["commit"] != commit
        or set(receipt["assets"]) != {*filenames(data, "linux"), WINDOWS, MAC}
    ):
        raise ValueError("制品回执与发行提交或清单不符")
    files = metadata(receipt)
    if {p.name for p in folder.iterdir()} != files.keys() | receipt["assets"].keys():
        raise ValueError("交付文件集合不符")
    for name, info in receipt["assets"].items():
        path = folder / name
        if (
            path.is_symlink()
            or path.stat().st_size != info["size"]
            or checksum(path) != info["sha256"]
        ):
            raise ValueError(f"交付文件摘要不符 {name}")
    for name, content in files.items():
        if (folder / name).read_bytes() != content:
            raise ValueError(f"校验文件不符 {name}")
    return receipt


def api(endpoint, *options):
    return json.loads(subprocess.check_output(["gh", "api", endpoint, *options]))


def check_assets(data, remote, *, complete=True):
    originals = {name: item["sha256"] for name, item in data["assets"].items()}
    expected = originals | {
        name: hashlib.sha256(content).hexdigest()
        for name, content in metadata(data).items()
    }
    return verify_remote_assets(expected, remote, complete=complete)


def verify_remote_assets(expected, remote, *, complete=True):
    names = {item["name"] for item in remote}
    if (
        len(names) != len(remote)
        or not names <= expected.keys()
        or (complete and names != expected.keys())
    ):
        raise ValueError("草稿文件集合与发布清单不符")
    for asset in remote:
        name = asset["name"]
        if (
            asset["state"] != "uploaded"
            or asset["digest"] != "sha256:" + expected[name]
        ):
            raise ValueError(f"远端文件未上传完成或摘要不符 {name}")
    return expected


def publish(data, commit, folder):
    tag = data["tag"]
    repo = "repos/ghrah-org/ghrah"
    if api(f"{repo}/commits/{tag}")["sha"] != commit:
        raise ValueError("远端标签与本次工作流提交不符")
    pages = api(f"{repo}/releases?per_page=100", "--paginate", "--slurp")
    matches = [r for page in pages for r in page if r["tag_name"] == tag]
    if not matches:
        matches = [
            api(
                f"{repo}/releases",
                "-f",
                f"tag_name={tag}",
                "-f",
                f"target_commitish={commit}",
                "-F",
                "draft=true",
                "-F",
                "prerelease=true",
            )
        ]
    if len(matches) != 1 or not matches[0]["draft"]:
        raise ValueError("需要唯一的同名草稿，禁止覆盖已发布版本")
    draft = matches[0]
    if draft["target_commitish"] != commit:
        raise ValueError("草稿指向了不同的发行提交")
    expected = check_assets(data, draft["assets"], complete=False)
    existing = {asset["name"] for asset in draft["assets"]}
    missing = [folder / name for name in expected if name not in existing]
    if missing:
        subprocess.run(
            ["gh", "release", "upload", tag, *missing, "--repo", "ghrah-org/ghrah"],
            check=True,
        )
    endpoint = f"{repo}/releases/{draft['id']}"
    latest = api(endpoint)
    if (
        not latest["draft"]
        or latest["tag_name"] != tag
        or latest["target_commitish"] != commit
    ):
        raise ValueError("草稿状态已变化")
    check_assets(data, latest["assets"])
    if api(f"{repo}/commits/{tag}")["sha"] != commit:
        raise ValueError("发布期间远端标签已改变")
    notes = (ROOT / ".github/release" / f"{tag}.md").read_text()
    result = api(
        endpoint,
        "--method",
        "PATCH",
        "-F",
        "draft=false",
        "-F",
        "prerelease=true",
        "-f",
        "make_latest=false",
        "-f",
        f"name=九夏 ghrah {tag}",
        "-f",
        "body=" + notes,
    )
    if result["draft"] or not result["prerelease"] or result["tag_name"] != tag:
        raise ValueError("发布结果与预期不符")
    check_assets(data, result["assets"])
    print(result["html_url"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("commit")
    parser.add_argument("--dist", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--out", type=Path)
    mode.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    data = manifest(args.tag)
    if args.publish:
        publish(verify(data, args.dist, args.commit), args.commit, args.dist)
    else:
        prepare(data, args.dist, args.out, args.commit)


if __name__ == "__main__":
    main()
