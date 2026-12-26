"""Windows x64 构建机上的离线阶段，仅使用已核验的输入目录。"""

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent
TARGET = "windows-x86_64"


def run(*args):
    subprocess.run(args, cwd=ROOT, check=True, stdout=sys.stderr)


def stage():
    import tomlkit
    from mei.application.packaging import stage_static
    from mei.archive_writer import write_batch
    from mei.index import build_index
    from mei.recipe import load_recipe

    packages = json.loads(Path("packages.json").read_bytes())
    source = json.loads(Path("source.json").read_bytes())
    files = []
    wheels = []
    for name in packages:
        for item in source["packages"][name]["files"]:
            path = item["path"]
            file = Path("ghrah") / name / path
            if hashlib.sha256(file.read_bytes()).hexdigest() != item["sha256"]:
                raise ValueError(f"文件校验失败 {name}/{path}")
            files.append({"from": f"recipe/{name}/{path}", "to": path})
            if file.suffix == ".whl":
                wheels.append(file.resolve())
    recipe = {
        "kind": "packaging",
        "schema": 3,
        "targets": [TARGET],
        "stage": files,
        "packages": packages,
    }
    Path("ghrah/recipe.toml").write_text(
        tomlkit.dumps(recipe), encoding="utf-8", newline="\n"
    )
    stage_static(load_recipe(ROOT), ROOT / "stage")
    write_batch(ROOT / "stage/packages", ROOT / "archives")
    build_index(ROOT / "inputs/index", sorted((ROOT / "archives").glob("*.ghpkg")))
    Path("inputs/origin.json").write_text(
        json.dumps({"target": TARGET}), encoding="utf-8"
    )
    # 原生求解包含 Windows 专有依赖，不能沿用 Linux 的运行锁。
    Path("members.in").write_text(
        "".join(f"{p.as_uri()}\n" for p in sorted(wheels)), encoding="utf-8"
    )
    exclude = [s for p in wheels for s in ("--no-emit-package", p.name.split("-")[0])]
    req = Path("inputs/runtime-requirements.txt")
    run(
        "uv",
        "pip",
        "compile",
        "--no-config",
        "--no-cache",
        "--no-build",
        "--no-index",
        "--offline",
        "--no-annotate",
        "--no-header",
        "--python",
        sys.executable,
        "--find-links",
        "wheels",
        *exclude,
        "members.in",
        "-o",
        req,
    )
    revision = source["assembly"]["profile"]["revision"]
    run(
        sys.executable,
        "-I",
        "-B",
        "prepare_release.py",
        "assemble",
        "--source",
        "inputs",
        "--revision",
        str(revision),
        "--out",
        "native",
    )
    run(
        sys.executable,
        "-I",
        "-B",
        "windows_runtime.py",
        "--release",
        "native/release",
        "--out",
        "payload",
        "--tools",
        "tools",
        "--tool-wheels",
        "tool-deps",
        "--wheels",
        "wheels",
        "--uv",
        shutil.which("uv"),
    )
    record = {
        "platform": TARGET,
        "python": platform.python_version(),
        "uv": subprocess.check_output(["uv", "--version"], text=True).strip(),
        "requirements": req.read_bytes().decode(),
    }
    with ZipFile("result.zip", "x") as result:
        result.write("payload/runtime.zip", "runtime.zip")
        result.writestr("native.json", json.dumps(record, indent=2))
        for file in (ROOT / "native/index").rglob("*"):
            if file.is_file():
                result.write(file, file.relative_to(ROOT / "native").as_posix())


def main():
    if (
        sys.platform != "win32"
        or platform.python_version() != "3.15.2"
        or platform.machine().lower() != "amd64"
    ):
        raise RuntimeError("需要 Windows x64 和 CPython 3.15.2")
    os.chdir(ROOT)
    os.environ.update(
        UV_OFFLINE="1",
        UV_NO_INDEX="1",
        UV_PYTHON_DOWNLOADS="never",
        UV_NO_CONFIG="1",
        UV_NO_CACHE="1",
        MEI_HOME=str(ROOT / "mei-home"),
    )
    if sys.argv[1:] == ["stage"]:
        stage()
        return
    python = ROOT / "env/Scripts/python.exe"
    run("uv", "venv", "--python", sys.executable, ROOT / "env")
    run(
        "uv",
        "pip",
        "sync",
        "--python",
        python,
        "--find-links",
        "tool-deps",
        "--require-hashes",
        "tools/requirements.txt",
    )
    run(
        "uv",
        "pip",
        "install",
        "--python",
        python,
        "--no-deps",
        *sorted(Path("tools").glob("*.whl")),
    )
    run("uv", "pip", "check", "--python", python)
    run(python, "-I", "-B", __file__, "stage")


if __name__ == "__main__":
    main()
