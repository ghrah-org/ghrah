# SPDX-License-Identifier: Apache-2.0
"""从已核验的无脚本成员还原声明，使用 mei 生成目标包。"""

import hashlib
import json
import shutil
import sys
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory

import tomlkit
from ghrah_toolchain.package_release import (
    check_requirements,
    verify_release_inputs,
    verify_runtime_rules,
)
from mei.application.packaging import stage_static
from mei.archive_writer import write_batch
from mei.index import build_index
from mei.package_runtime import verify_packages
from mei.recipe import load_recipe

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.windows import portable, require


def stage(source, out):
    target = "darwin-arm64"
    plan = json.loads((source / "runtime-plan.json").read_bytes())
    verify_release_inputs(source, plan)
    verify_packages(source, plan)
    verify_runtime_rules(source, plan)
    check_requirements(
        (source / "runtime-requirements.txt").read_bytes(), plan["wheels"]
    )
    members = tomllib.loads((source / "packages.toml").read_text())["members"]
    require(
        plan["schema"] == 3
        and plan["id"] == "ghrah"
        and plan["target"] == "linux-x86_64"
        and len(members) == 10
        and set(members) == plan["packages"].keys()
        and "observer" in plan["boot"],
        "来源组合不匹配",
    )
    with TemporaryDirectory() as temp:
        work = Path(temp)
        recipe = {
            "kind": "packaging",
            "schema": 3,
            "targets": [target],
            "stage": [],
            "packages": {},
        }
        for name, member in plan["packages"].items():
            meta = member["package"]
            require(
                not meta["hooks"]
                and all(
                    a["format"]
                    in {
                        "wheel",
                        "web-assets",
                        "ghrah-service",
                        "ability-definitions",
                        "toml-defaults",
                    }
                    for a in meta["artifacts"]
                ),
                f"成员不可移植 {name}",
            )
            spec = {
                key: meta[key]
                for key in [
                    "version",
                    "revision",
                    "license",
                    "maintainers",
                    "summary",
                    "requires",
                    "conflicts",
                ]
            }
            spec["files"] = meta["artifacts"]
            for rule in spec["files"]:
                prefix = rule["path"]
                if prefix.endswith("/"):
                    rule["members"] = [
                        f["path"][len(prefix) :]
                        for f in member["files"]
                        if f["path"].startswith(prefix)
                    ]
            recipe["packages"][name] = spec
            for item in member["files"]:
                path = item["path"]
                require(
                    not Path(path).is_absolute()
                    and ".." not in Path(path).parts
                    and item["mode"] == 0o644,
                    f"非法成员路径或模式 {path}",
                )
                original = source / "packages" / name / path
                require(
                    original.is_file()
                    and not original.is_symlink()
                    and hashlib.sha256(original.read_bytes()).hexdigest()
                    == item["sha256"],
                    f"成员摘要不符 {path}",
                )
                portable(original)
                dest = work / "ghrah" / name / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(original, dest)
                recipe["stage"].append({"from": f"recipe/{name}/{path}", "to": path})
        (work / "ghrah/recipe.toml").write_text(tomlkit.dumps(recipe))
        stage_static(load_recipe(work), work / "stage")
        write_batch(work / "stage/packages", work / "archives")
        members = sorted((work / "archives").glob("*.ghpkg"))
        require(len(members) == 10, "目标包数量不符")
        out.mkdir(parents=True)
        build_index(out / "index", members)
    for name in ["runtime-requirements.txt", "packages.toml"]:
        shutil.copyfile(source / name, out / name)
    (out / "origin.json").write_text(
        json.dumps(
            {
                "target": target,
                "revision": plan["assembly"]["profile"]["revision"],
                "source": plan["source_commit"],
            }
        )
    )


if __name__ == "__main__":
    stage(Path(sys.argv[1]), Path(sys.argv[2]).resolve())
