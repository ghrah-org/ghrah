"""在刚构建的隔离工具环境中调用 mei 的静态制包与索引接口。"""

import json
import shutil
import sys
import tomllib
from pathlib import Path

from mei.index import build_index

sys.path.insert(0, str(Path(__file__).resolve().parent))
from package_tools import revised_packages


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
