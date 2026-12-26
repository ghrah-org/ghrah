"""在刚构建的隔离工具环境中调用 mei 的静态制包与索引接口。"""

import json
import shutil
import sys
import tomllib
from pathlib import Path

import tomlkit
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


def main(work, lock):
    config = tomllib.loads(lock.read_text())
    product = work / "ghrah-monorepo"
    output = work / "candidate"
    source = work / "selection"
    metadata = json.loads((work / "selection.json").read_bytes())
    definitions, inputs = {}, {}
    for name, archive in metadata.items():
        path = Path(archive)
        build = path.parents[1]
        recipe = product / "ghrah" / f"{build.name}.toml"
        definitions[name] = tomllib.loads(recipe.read_text())["packages"][name]
        data = build / "packages" / name / "data"
        inputs[name] = [
            (p.relative_to(data).as_posix(), p)
            for p in sorted(data.rglob("*"))
            if p.is_file()
        ]
    # 两个管理包使用与引导环境相同的 wheel，避免重复构建。
    for name in ("mei", "ghrah-toolchain"):
        definitions[name] = tomllib.loads(
            (work / name / "ghrah/recipe.toml").read_text()
        )["packages"][name]
        (wheel,) = (output / "tools").glob(name.replace("-", "_") + "-*.whl")
        inputs[name] = [(f"lib/{name}/{wheel.name}", wheel)]
    archives = revised_packages(
        work, definitions, inputs, config["local_revisions"], "linux-x86_64"
    )
    revised = {name: work / "revised" / info["file"] for name, info in archives.items()}
    build_index(output / "admin", [revised.pop("mei"), revised.pop("ghrah-toolchain")])
    if not revised.keys() <= metadata.keys():
        raise ValueError("修订中含未选中成员")
    build_index(
        source / "index",
        [revised.get(name, Path(path)) for name, path in metadata.items()],
    )
    shutil.copyfile(work / "local/ghrah/recipe.toml", output / "receipts/local.toml")


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
