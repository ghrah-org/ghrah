"""将受信单版候选的可移植成员交给 Windows 原生装配，再生成 Tauri 整包。"""

import argparse
import json
import re
import secrets
import shutil
import sys
import tomllib
from pathlib import Path
from zipfile import ZipFile

if __package__:
    from .build import (
        LOCK,
        ROOT,
        check_yaml,
        checkout,
        declaration,
        output,
        read,
        require,
        run,
        sha,
        write,
    )
else:
    from build import (
        LOCK,
        ROOT,
        check_yaml,
        checkout,
        declaration,
        output,
        read,
        require,
        run,
        sha,
        write,
    )

TARGET = "windows-x86_64"
WHEELS = ROOT / "locks/windows-x86_64.sha256"
INSTALLER = "ghrah-desktop-windows-x86_64.exe"
PACKAGING = Path("ghrah-observer-tauri/packaging")


def platform_wheels(folder):
    for row in WHEELS.read_text().splitlines():
        digest, name = row.split()
        path = folder / name
        require(
            path.is_file() and not path.is_symlink() and sha(path) == digest,
            f"Windows 依赖缺失或摘要不符 {name}",
        )
        yield path, name


def verify_members(plan, config, names):
    profile = plan["assembly"]["profile"]
    require(
        plan["id"] == profile["id"] == "ghrah"
        and plan["schema"] == 3
        and profile["revision"] == config["revision"]
        and profile["version"] == config["version"]
        and plan["assembly"]["layout_sha256"] == config["layout_sha256"]
        and names == plan["packages"].keys()
        and "observer" in plan["boot"],
        "主版组合或成员不匹配",
    )


def portable(file):
    if file.suffix == ".whl":
        require(
            file.name.endswith("-py3-none-any.whl"), f"成员不是通用 wheel {file.name}"
        )
        with ZipFile(file) as wheel:
            require(
                not any(
                    n.lower().endswith((".pyd", ".dll", ".so", ".exe", ".dylib"))
                    for n in wheel.namelist()
                ),
                f"成员含原生程序 {file.name}",
            )


def prepare(work, candidate, product, cache, lock=LOCK):
    config = tomllib.loads(lock.read_text())
    require(
        (candidate / "locks" / LOCK.name).read_bytes() == lock.read_bytes(),
        "两平台候选来源锁不同",
    )
    receipt = read(candidate / "candidate.json")
    require(
        receipt["sources"] == config["sources"]
        and receipt["local_revisions"] == config["local_revisions"],
        "请使用来源与修订匹配的本地候选",
    )
    definitions = {}
    for recipe in ("subject-project", "extensions", "recipe"):
        definitions.update(
            tomllib.loads((product / f"ghrah/{recipe}.toml").read_text())["packages"]
        )
    local = candidate / "receipts/local.toml"
    definitions.update(tomllib.loads(local.read_text())["packages"])
    return prepare_inputs(work, candidate, product, cache, config, definitions, local)


def prepare_inputs(work, candidate, product, cache, config, definitions, local=None):
    receipt = read(candidate / "candidate.json")
    require(receipt["sources"] == config["sources"], "两平台的源码提交不同")
    release = candidate / "runtime/release"
    layout = release / "packages.toml"
    names = declaration(layout, config)
    plan = read(release / "runtime-plan.json")
    verify_members(plan, config, names)
    require(
        plan["target"] == "linux-x86_64"
        and receipt["profile"] == plan["assembly"]["profile"],
        "来源运行计划与回执不符",
    )
    if "pyyaml" in config.get("desktop", {}):
        check_yaml(
            cache / "wheels",
            (release / "runtime-requirements.txt").read_text(),
            config["desktop"]["pyyaml"],
        )
    with ZipFile(work / "inputs.zip", "x") as archive:

        def include(path, name):
            entry = receipt["files"][path.relative_to(candidate).as_posix()]
            require(
                not path.is_symlink() and sha(path) == entry["sha256"],
                f"候选摘要不符 {name}",
            )
            archive.write(path, name)

        include(layout, "inputs/packages.toml")
        if local is not None:
            include(local, "local.toml")
        include(release / "runtime-plan.json", "source.json")
        for path in (candidate / "tools").iterdir():
            include(path, "tools/" + path.name)
        for path, name in platform_wheels(cache):
            archive.write(path, name)
        for script in ("prepare_release.py", "windows_runtime.py"):
            archive.write(product / PACKAGING / script, script)
        archive.write(ROOT / "scripts/windows_native.py", "windows_native.py")
        packages = {}
        for name in sorted(names):
            spec = definitions[name]
            member = plan["packages"][name]
            meta = member["package"]
            require(
                not meta["hooks"]
                and not spec.get("hooks")
                and spec["revision"] == meta["revision"]
                and spec["version"] == meta["version"],
                f"配方不匹配 {name}",
            )
            packages[name] = spec
            for item in member["files"]:
                rel = Path(item["path"])
                require(
                    not rel.is_absolute()
                    and ".." not in rel.parts
                    and item["mode"] == 0o644,
                    f"不支持的成员路径或权限 {rel}",
                )
                file = release / "packages" / name / rel
                require(sha(file) == item["sha256"], f"成员文件不符 {name}/{rel}")
                portable(file)
                include(file, f"ghrah/{name}/{rel.as_posix()}")
        archive.writestr("packages.json", json.dumps(packages))
    return plan


def transfer(work, host):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", host), "请指定 SSH 主机别名")
    key = "g8b" + secrets.token_hex(4)
    print("Windows 构建目录", key, flush=True)
    options = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]
    ssh = ["ssh", *options, host]
    run(*ssh, f"New-Item -ItemType Directory -ErrorAction Stop {key} | Out-Null")
    upload = work / "inputs.zip"
    run("scp", *options, upload, f"{host}:{key}/inputs.zip")
    command = f"""
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath {key}
if ((Get-FileHash inputs.zip).Hash -ne '{sha(upload)}') {{ throw 'inputs.zip digest mismatch' }}
tar.exe -xf inputs.zip
if ($LASTEXITCODE) {{ throw 'unpack failed' }}
$python = uv python find --offline --system 3.15.2
if ($LASTEXITCODE) {{ throw 'CPython 3.15.2 required' }}
& $python -I -B windows_native.py
if ($LASTEXITCODE) {{ throw 'native build failed' }}
(Get-FileHash result.zip).Hash
"""
    digest = output(*ssh, command).splitlines()[-1].lower()
    require(re.fullmatch("[0-9a-f]{64}", digest), "Windows 回传摘要缺失")
    run("scp", *options, f"{host}:{key}/result.zip", work / "result.zip")
    require(sha(work / "result.zip") == digest, "Windows 回传归档摘要不符")
    return key


def check_native(work, original, config):
    with ZipFile(work / "result.zip") as result:
        for name in result.namelist():
            require(
                re.fullmatch(
                    r"runtime\.zip|native\.json|index/(index\.json|pool/[a-f0-9]{64}\.ghpkg)",
                    name,
                ),
                f"未知原生输出 {name}",
            )
            with result.open(name) as src:
                path = work / name
                path.parent.mkdir(exist_ok=True)
                with path.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
    with ZipFile(work / "runtime.zip") as runtime:
        plan = json.loads(runtime.read("release/runtime-plan.json"))
        verify_members(plan, config, original["packages"].keys())
        require(
            plan["target"] in ("windows-amd64", TARGET)
            and plan["boot"] == original["boot"],
            "原生平台或启动服务不符",
        )
        for name, data in plan["packages"].items():
            require(
                data["files"] == original["packages"][name]["files"],
                f"跨平台成员不一致 {name}",
            )
        require(
            runtime.read("release/runtime-requirements.txt")
            == read(work / "native.json")["requirements"].encode(),
            "原生依赖锁不符",
        )
    items = read(work / "index/index.json")["packages"]
    pins = plan["assembly"]["lock"]["members"] + [plan["assembly"]["profile"]]
    require(
        len(pins) == len(items)
        and {p["id"] for p in pins} == set(original["packages"]) | {"ghrah"},
        "Windows 索引成员不符",
    )
    for pin in pins:
        require(
            pin["target"] == TARGET
            and any(
                not item["yanked"] and all(item[k] == v for k, v in pin.items())
                for item in items
            ),
            "Windows 组合锁与索引不符",
        )
        require(
            sha(work / "index/pool" / (pin["sha256"] + ".ghpkg")) == pin["sha256"],
            "Windows 包摘要不符",
        )
    return plan


def bundle(work, product, original, out, lock=LOCK, *, config=None):
    if config is None:
        config = tomllib.loads(lock.read_text())
    plan = check_native(work, original, config)
    sources = config["sources"]
    observer = "ghrah-observer" if "ghrah-observer" in sources else "ghrah-monorepo"
    stage = work / "desktop"
    run(
        sys.executable,
        "-I",
        product / "scripts/export_desktop.py",
        "bundle",
        "--target",
        "tauri",
        "--platform",
        TARGET,
        "--runtime",
        work / "runtime.zip",
        "--out",
        stage,
    )
    host = read(stage / "host.json")
    require(
        not host["dirty"]
        and host["source_commit"] == sources[observer]
        and host["distribution"]["archive_sha256"] == sha(work / "runtime.zip")
        and sha(stage / INSTALLER)
        == (stage / (INSTALLER + ".sha256")).read_text().split()[0],
        "宿主来源或安装器摘要不符",
    )
    if observer == "ghrah-observer":
        for file in ("windows_install.py", "windows.nsi", "runtime.py"):
            require(
                host["sources"]["packaging/" + file] == sha(product / PACKAGING / file),
                f"Windows 安装源码不符 {file}",
            )
        require(
            sha(stage / "runtime/runtime.py")
            == host["sources"]["packaging/runtime.py"],
            "运行时脚本不符",
        )
    shutil.copytree(work / "index", stage / "index")
    shutil.copyfile(work / "native.json", stage / "native.json")
    shutil.copyfile(WHEELS, stage / WHEELS.name)
    write(
        stage / "candidate.json",
        {
            "kind": "ghrah-windows-local",
            "schema": 1,
            "source": original["assembly"]["profile"],
            "profile": plan["assembly"]["profile"],
            "host": host["source_commit"],
            "inputs_sha256": sha(work / "inputs.zip"),
            "result_sha256": sha(work / "result.zip"),
            "scripts": {
                n: sha(ROOT / "scripts" / n)
                for n in ("windows.py", "windows_native.py")
            },
            "files": {
                n: sha(stage / n)
                for n in (
                    INSTALLER,
                    "native.json",
                    "index/index.json",
                    "host.json",
                    WHEELS.name,
                )
            },
        },
    )
    stage.rename(out)
    print(out / INSTALLER, sha(out / INSTALLER))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("candidate", "monorepo", "dependencies", "work", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument(
        "--ssh", required=True, help="运行 PowerShell 的 Windows x64 主机别名"
    )
    parser.add_argument("--lock", type=Path, default=LOCK)
    args = parser.parse_args()
    lock = args.lock.resolve(strict=True)
    work = args.work.resolve()
    out = args.out.absolute()
    require(not out.exists() and not out.is_symlink(), "输出目录已存在")
    out.parent.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True)
    product = work / "product"
    checkout(
        args.monorepo,
        product,
        tomllib.loads(lock.read_text())["sources"]["ghrah-monorepo"],
    )
    plan = prepare(work, args.candidate, product, args.dependencies, lock)
    transfer(work, args.ssh)
    bundle(work, product, plan, out, lock)


if __name__ == "__main__":
    main()
