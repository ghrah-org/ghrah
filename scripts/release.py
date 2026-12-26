"""按日期清单核验原始安装包，生成 GitHub Release 的交付文件。"""

import argparse
import datetime
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINUX = "ghrah-desktop.run"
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
    if set(data["assets"]) not in ({LINUX, WINDOWS}, {LINUX, WINDOWS, MAC}):
        raise ValueError("发布清单含未批准文件或缺少整包")
    for item in data["assets"].values():
        if item["size"] <= 0 or not re.fullmatch("[a-f0-9]{64}", item["sha256"]):
            raise ValueError("制品大小或摘要无效")
    return data


def checksum(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def metadata(data):
    return {
        name + ".sha256": f"{item['sha256']}  {name}\n".encode()
        for name, item in data["assets"].items()
    } | {"release.json": (json.dumps(data, indent=2) + "\n").encode()}


def prepare(data, sources, out):
    if out.exists() or out.is_symlink():
        raise ValueError("请指定尚不存在的交付目录")
    for name, item in data["assets"].items():
        path = sources[name]
        if (
            not path.is_file()
            or path.is_symlink()
            or path.stat().st_size != item["size"]
            or checksum(path) != item["sha256"]
        ):
            raise ValueError(f"制品不符合已验收的清单 {name}")
    out.mkdir(parents=True)
    for name, item in data["assets"].items():
        dest = out / name
        shutil.copyfile(sources[name], dest)
        if checksum(dest) != item["sha256"]:
            raise ValueError(f"复制过程中制品发生变化 {name}")
    for name, content in metadata(data).items():
        (out / name).write_bytes(content)


def api(endpoint, *options):
    return json.loads(subprocess.check_output(["gh", "api", endpoint, *options]))


def check_assets(data, remote, *, complete=True):
    originals = {name: item["sha256"] for name, item in data["assets"].items()}
    expected = originals | {
        name: hashlib.sha256(content).hexdigest()
        for name, content in metadata(data).items()
    }
    names = {item["name"] for item in remote}
    if (
        len(names) != len(remote)
        or not originals.keys() <= names <= expected.keys()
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


def publish(data, commit):
    tag = data["tag"]
    repo = "repos/ghrah-org/ghrah"
    if api(f"{repo}/commits/{tag}")["sha"] != commit:
        raise ValueError("远端标签与本次工作流提交不符")
    pages = api(f"{repo}/releases?per_page=100", "--paginate", "--slurp")
    matches = [r for page in pages for r in page if r["tag_name"] == tag]
    if len(matches) != 1 or not matches[0]["draft"]:
        raise ValueError("需要唯一的同名草稿，禁止覆盖已发布版本")
    draft = matches[0]
    if draft["target_commitish"] != commit:
        raise ValueError("草稿指向了不同的发行提交")
    expected = check_assets(data, draft["assets"], complete=False)
    with tempfile.TemporaryDirectory() as folder:
        for asset in draft["assets"]:
            name = asset["name"]
            path = Path(folder) / name
            with path.open("xb") as stream:
                subprocess.run(
                    [
                        "gh",
                        "api",
                        f"{repo}/releases/assets/{asset['id']}",
                        "-H",
                        "Accept: application/octet-stream",
                    ],
                    stdout=stream,
                    check=True,
                )
            if checksum(path) != expected[name]:
                raise ValueError(f"从草稿下载的文件摘要不一致 {name}")
            print("校验通过", name)
        # 重试时只补齐缺少的校验文件，已有附件不覆盖。
        missing = []
        for name, content in metadata(data).items():
            path = Path(folder) / name
            if not path.exists():
                path.write_bytes(content)
                missing.append(path)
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
    parser.add_argument("--dist", type=Path, default=ROOT / "dist")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--out", type=Path)
    mode.add_argument("--publish", metavar="COMMIT")
    args = parser.parse_args()
    data = manifest(args.tag)
    if args.publish:
        publish(data, args.publish)
        return
    version = data["version"]
    product = args.dist / f"ghrah-{version}-r{data['revision']}"
    source = data["sources"]["ghrah-monorepo"][:8]
    mac = args.dist / f"ghrah-observer-{version}-{source}"
    sources = {
        LINUX: product / "linux-x86_64" / LINUX,
        WINDOWS: product / "windows-x86_64" / WINDOWS,
        MAC: mac / "macos-universal" / MAC,
    }
    prepare(data, sources, args.out)


if __name__ == "__main__":
    main()
