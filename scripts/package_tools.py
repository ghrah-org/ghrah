"""用已构建的工具 wheel 原样分包，供日期发行和日构建共用。"""

import json
import shutil
import sys
from pathlib import Path

import tomlkit
import tomllib
from mei.application.packaging import stage_static
from mei.archive_writer import write_batch
from mei.index import build_index
from mei.recipe import load_recipe


def revised_packages(work, definitions, inputs, revisions, target):
    """为本地构建的不同字节分配独立修订，不改上游配方或已生成的归档。"""
    base = work / "local/ghrah"
    base.mkdir(parents=True)
    packages, stage = {}, []
    for name, revision in revisions.items():
        spec = definitions[name]
        if revision <= spec["revision"]:
            raise ValueError(f"本地修订必须递增 {name}")
        spec["revision"] = revision
        for dep in spec.get("requires", []):
            if dep["id"] in revisions and "revision" in dep:
                dep["revision"] = revisions[dep["id"]]
        packages[name] = spec
        for path, src in inputs[name]:
            dest = base / name / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
            stage.append({"from": f"recipe/{name}/{path}", "to": path})
    recipe = {
        "kind": "packaging",
        "schema": 3,
        "targets": [target],
        "packages": packages,
        "stage": stage,
    }
    (base / "recipe.toml").write_text(tomlkit.dumps(recipe))
    stage_static(load_recipe(base.parent), work / "stage")
    return write_batch(work / "stage/packages", work / "revised")["archives"]


def indexes(work, config):
    out = work / "candidate"
    definitions, inputs = {}, {}
    for name in ("mei", "ghrah-toolchain"):
        recipe = work / name / "ghrah/recipe.toml"
        definitions[name] = tomllib.loads(recipe.read_text())["packages"][name]
        (wheel,) = (out / "tools").glob(name.replace("-", "_") + "-*.whl")
        inputs[name] = [(f"lib/{name}/{wheel.name}", wheel)]
    author = json.loads((out / "tools/toolchain.json").read_bytes()).get(
        "ability_format"
    )
    if author:
        wheel = out / "tools" / author["wheel"]
        if wheel.parent != out / "tools" or wheel.is_symlink() or not wheel.is_file():
            raise ValueError("作者规则 wheel 路径无效")
        path = f"lib/ghrah-ability-format/{wheel.name}"
        definitions["ghrah-toolchain"]["files"].append(
            {"path": path, "name": "ability-format", "format": "wheel"}
        )
        inputs["ghrah-toolchain"].append((path, wheel))
    revisions = json.loads((work / "admin.json").read_bytes())
    archives = revised_packages(work, definitions, inputs, revisions, "linux-x86_64")
    # 只允许项目服务增加发行仓明确批准的工作区资源，保留其余资源约束。
    layout = work / "selection/packages.toml"
    document = tomlkit.parse(layout.read_text())
    resource = document["resources"]["workspace-abilities"]
    package = resource["package"]
    root = work / "parts" / package / "packages" / package / "control"
    files = json.loads((root / "files.json").read_bytes())
    prefix = "abilities/workspace/"
    members = sorted(
        f["path"][len(prefix) :] for f in files if f["path"].startswith(prefix)
    )
    required = set(resource["members"])
    if (
        not required
        <= set(members)
        <= required.union(config["optional_workspace_members"])
    ):
        raise ValueError("项目服务工作区资源超出发行仓允许的范围")
    if set(members) != required:
        original = resource["members"].as_string()
        resource["members"] = members
        updated = layout.read_text().replace(
            original, resource["members"].as_string(), 1
        )
        if tomllib.loads(updated) != document.unwrap():
            raise ValueError("候选布局只能更新工作区资源清单")
        layout.write_text(updated)
    build_index(
        out / "admin", [work / "revised" / entry["file"] for entry in archives.values()]
    )
    shutil.copyfile(work / "local/ghrah/recipe.toml", out / "receipts/admin.toml")
    parts = sorted((work / "parts").glob("*/archives/*.ghpkg"))
    build_index(work / "selection/index", parts)


if __name__ == "__main__":
    indexes(Path(sys.argv[1]), tomllib.loads(Path(sys.argv[2]).read_text()))
