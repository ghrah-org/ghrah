# SPDX-License-Identifier: Apache-2.0
"""从固定的发行回执、成员原包和独立配方回执复建三组 Linux 桌面升级样本。"""

import argparse
import tempfile
from pathlib import Path
from types import SimpleNamespace

from ghrah_toolchain.distribution_packages import assemble_release, pack_release
from mei.index import build_index

from scripts.build import require, sha, write
from scripts.local_batch import PLAN, SAMPLES, copy_file, install, receipt, regular
from scripts.local_source import describe, publish
from scripts.verify_package_releases import read

NIGHTLY = "9fc14c7c0e77728ccf89d6eb0f2bed2c1ba296c438bccf8c38176303f897c938"
WEB = "agentconf-settings-web"
SERVICE = "ghrah-agentconf-client"
# 交接副本去掉 tools.*.path，保留原回执摘要、工具版本和工具摘要。
UPDATES = {
    WEB: "2cdcee89ab0c27153790eb8d33431457641a79c43b35f5d0ff5244dad90448a6",
    SERVICE: "ad0e566ff5211ef5a7e12b33ca1fdabe4b675c757229d9b946482389799b0c74",
    "editor-r1": "a007fae41bae14ffc09f7f51a8a32a818c89cca79612097c63d9ab8c57bf6d8e",
    "editor-r2": "f4b80e9eb08c635d87bbdf7f1f744780a0fb20c29a7083fd55bf54764153dc5b",
}


def editor_layout(layout):
    """仅对本次锁定的桌面声明增加编辑器，保留原资源及许可。"""
    return (
        layout.replace(
            '    "subject-project-web",\n]',
            '    "subject-project-web",\n    "text-editor",\n]',
        ).replace(
            "[settings.observer]",
            """[settings.observer]
desktop_tabs = ["text-editor"]
desktop_files = ["text-editor"]
desktop_borrow_hosts = ["text-editor"]""",
        )
        + """
[resources.text-editor]
package = "text-editor"
export = "text-editor"
format = "web-assets"
members = ["application.json", "editor.js"]

[projections.observer.text-editor]
kind = "resource"
resource = "text-editor"
to = "/desktop_modules/text-editor"
"""
    )


def baseline(inputs, work, *, editor=False):
    nightly = read(regular(inputs / "nightly.json"), NIGHTLY)
    verified = nightly["verified"]
    assembly = read(regular(inputs / PLAN), verified["plan_sha256"])["assembly"]
    work.mkdir()
    paths = []
    for row in assembly["lock"]["members"]:
        key = row["sha256"]
        name = row["id"]
        require(verified["packages"][name]["sha256"] == key, "桌面与发行回执的成员不符")
        path = work / (key + ".ghpkg")
        copy_file(inputs / "pool" / path.name, path, key)
        paths.append(path)
    layout = work / "packages.toml"
    requirements = work / "runtime-requirements.txt"
    copy_file(inputs / layout.name, layout, assembly["layout_sha256"])
    copy_file(inputs / requirements.name, requirements, assembly["requirements_sha256"])
    revision = nightly["revision"]
    if editor:
        layout.write_text(editor_layout(layout.read_text()))
        record = read(
            regular(inputs / "updates/editor-r1.build.json"), UPDATES["editor-r1"]
        )
        entry = record["archives"]["text-editor"]
        receipt(record, "text-editor", entry["sha256"])
        path = work / "editor.ghpkg"
        copy_file(inputs / "updates" / entry["file"], path, entry["sha256"])
        paths.append(path)
        revision = 62710003

    members = build_index(work / "members", paths)
    rev = install(members, work / "root", sorted(r["id"] for r in members.entries))
    assemble_release(
        work / "root",
        "ghrah",
        work / "assembled",
        revision=rev,
        layout=layout,
        requirements=requirements,
    )
    pack_release(work / "assembled", work / "profile", revision)
    (profile,) = (work / "profile").glob("*.ghpkg")
    if not editor:
        require(
            sha(profile) == verified["packages"]["ghrah"]["sha256"],
            "重建组合与原始归档不符",
        )
    batch = work / "batch"
    index = build_index(batch / "index", [*paths, profile])
    rev = install(index, work / "profile-root", ["ghrah"])
    assemble_release(work / "profile-root", "ghrah", batch / "release", revision=rev)
    if not editor:
        require(
            sha(batch / "release/distribution-lock.json") == verified["members_sha256"]
            and (batch / "release" / PLAN).read_bytes() == (inputs / PLAN).read_bytes(),
            "桌面运行计划或成员锁不符",
        )
    return batch


def build(inputs, output):
    fixtures = read(SAMPLES)
    output.mkdir()
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        desktop = baseline(inputs, Path(tmp) / "base")
        editor = baseline(inputs, Path(tmp) / "editor", editor=True)
        for name, revision, keys in (
            ("desktop-web", 62710001, [WEB]),
            ("desktop-settings", 62710002, [WEB, SERVICE]),
            ("desktop-editor", 62710004, ["editor-r2"]),
        ):
            source = output / name
            with_editor = name == "desktop-editor"
            base = publish(
                SimpleNamespace(
                    source=source,
                    action="import",
                    batch=editor if with_editor else desktop,
                    sample="desktop-editor-base" if with_editor else "desktop-base",
                    manifest_sha256=None,
                )
            )
            updates = [
                (inputs / "updates" / (key + ".build.json"), UPDATES[key])
                for key in keys
            ]
            result = publish(
                SimpleNamespace(
                    source=source,
                    action="derive",
                    base=base["default"],
                    revision=revision,
                    replace=updates,
                )
            )
            summary = describe(source)
            require(
                summary["index_sha256"] == fixtures[name]["source_sha256"]
                and summary["releases"][0]["plan_sha256"]
                == fixtures[name]["plan_sha256"]
                and set(summary["releases"][0]["added"])
                == {"ghrah", *(["text-editor"] if with_editor else keys)},
                "派生组合与固定样本不符",
            )
            write(output / (name + ".json"), summary)
            print(name, result["default"], summary["index_sha256"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    build(args.inputs, args.out)
