# SPDX-License-Identifier: Apache-2.0
"""将本批已验收的管理工具交付给开发者，不再次选源、解析依赖或构建 wheel。"""

import hashlib
import subprocess
import tempfile
from pathlib import Path
from shutil import copyfile
from zipfile import ZipFile

from scripts import ability_tools, make_devkit
from scripts.build import ROOT, read, require, sha

NAME = "ghrah-dev.pyz"


def inputs(base, batch):
    root = base / "candidate"
    manifest = root / "candidate.json"
    require(sha(manifest) == batch["verified"]["candidate_sha256"], "候选回执已变化")
    candidate = read(manifest)
    require(
        candidate["distribution"] == {"commit": batch["commit"], "dirty": False}
        and candidate["sources"] == batch["sources"],
        "开发工具与本批选源不符",
    )

    def checked(name):
        require(Path(name).name == name, "管理工具文件名无效")
        src = root / "tools" / name
        require(
            not src.is_symlink()
            and src.is_file()
            and candidate["files"][f"tools/{name}"]
            == {"sha256": sha(src), "size": src.stat().st_size},
            f"候选工具已变化 {name}",
        )
        return src

    record = read(checked("toolchain.json"))
    deps = checked("requirements.txt")
    require(sha(deps) == record["requirements_sha256"], "依赖锁与管理工具不符")
    files = [deps]
    for repo, tool in (("ghrah-toolchain", record), ("mei", record["mei"])):
        wheel = checked(tool["wheel"])
        require(
            tool["commit"] == batch["sources"][repo]
            and sha(wheel) == tool["wheel_sha256"],
            f"工具来源或摘要不符 {repo}",
        )
        files.append(wheel)
    version = ability_tools.required_version(files[1])
    author = record.get("ability_format")
    if version or author:
        require(
            author
            and version
            and author["version"] == version
            and author["commit"] == batch["sources"]["ghrah-core"]
            and author["wheel"] == f"ghrah_ability_format-{version}-py3-none-any.whl",
            "作者规则与选源或工具链不符",
        )
        wheel = checked(author["wheel"])
        require(sha(wheel) == author["wheel_sha256"], "作者规则摘要不符")
        ability_tools.check_rules(wheel, author)
        files.extend([wheel, checked("toolchain.json")])
    return files


def create(base, batch):
    files = inputs(base, batch)
    binary = base / "env/bin"
    for command, needle in (
        (["ghrah", "env", "init"], "--from-github"),
        (["ghrah", "env", "deploy"], "--dry-run"),
        (["mei", "recipe", "build"], "--development-revision"),
    ):
        help_text = subprocess.check_output(
            [binary / command[0], *command[1:], "--help"], text=True
        )
        require(needle in help_text, f"本批工具缺少开发命令 {needle}")
    dest = base / "devkit"
    dest.mkdir()
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        payload = make_devkit.stage(folder)
        for src in files:
            copyfile(src, payload / src.name)
        make_devkit.pack(folder, dest / NAME)
    (dest / "SHA256SUMS").write_text(f"{sha(dest / NAME)}  {NAME}\n", encoding="ascii")


def receipt(base, batch):
    kit = base / "devkit" / NAME
    digest = sha(kit)
    require(
        (kit.parent / "SHA256SUMS").read_bytes() == f"{digest}  {NAME}\n".encode(),
        "开发引导包校验清单与原件不符",
    )
    pins = {file.name: sha(file) for file in inputs(base, batch)}
    with ZipFile(kit) as archive:
        require(archive.testzip() is None, "引导包损坏")
        entries = archive.namelist()
        require(
            len(entries) == len(set(entries))
            and {n for n in entries if n.endswith(".whl")}
            == {f"payload/{n}" for n in pins if n.endswith(".whl")},
            "引导包内的管理工具集合不符",
        )
        for name, expected in pins.items():
            with archive.open(f"payload/{name}") as stream:
                require(
                    hashlib.file_digest(stream, "sha256").hexdigest() == expected,
                    f"引导包与本批输入不符 {name}",
                )
    return {
        "file": NAME,
        "sha256": digest,
        "size": kit.stat().st_size,
        "inputs": pins,
    }


if __name__ == "__main__":
    work = ROOT / ".build/nightly"
    create(work, read(work / "nightly.json"))
