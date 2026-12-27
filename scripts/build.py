"""从固定提交和离线依赖构建 ghrah Linux 候选。"""

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = "linux-x86_64"
LOCK = ROOT / "locks" / f"{TARGET}.toml"
WHEELS = LOCK.with_suffix(".sha256")
PROFILE = "ghrah"


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_bytes())


def write(path, value):
    path.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    )


def run(*args, cwd=ROOT, env=None):
    subprocess.run(args, cwd=cwd, env=env, check=True)


def output(*args, cwd=ROOT):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def checkout(source, dest, commit):
    # 本地输入只作为 Git 对象来源，忽略提供方工作树与未跟踪文件。
    run(
        "git",
        "-c",
        "advice.detachedHead=false",
        "clone",
        "-q",
        "--no-local",
        "--depth=1",
        f"--revision={commit}",
        source.resolve(strict=True),
        dest,
    )
    require(output("git", "rev-parse", "HEAD", cwd=dest) == commit, "检出提交不符")
    run("git", "verify-commit", commit, cwd=dest)
    require(not output("git", "status", "--porcelain", cwd=dest), "检出目录不干净")


def copy_wheels(source, dest):
    dest.mkdir()
    for line in WHEELS.read_text().splitlines():
        digest, name = line.split()
        path = source / name
        require(
            Path(name).name == name
            and name.endswith(".whl")
            and path.is_file()
            and not path.is_symlink(),
            f"缺少普通 wheel 文件 {name}",
        )
        local = dest / name
        shutil.copyfile(path, local)
        require(sha(local) == digest, f"依赖摘要不符 {name}")


def bootstrap(work, product, config, tools):
    """只读核对服务契约，按上游依赖锁生成引导工具。"""
    mei, chain = work / "mei", work / "ghrah-toolchain"
    pins = config["tools"]
    python = work / "env/bin/python"
    run("uv", "venv", "--python", sys.executable, work / "env")
    run(
        "uv",
        "export",
        "--frozen",
        "--offline",
        "--no-dev",
        "--no-emit-project",
        "--no-emit-package",
        "mei",
        "--no-header",
        "--quiet",
        "--output-file",
        work / "deps.txt",
        cwd=chain,
    )
    run("uv", "pip", "sync", "--python", python, "--require-hashes", work / "deps.txt")
    manager = product / "ghrah-service-manager"
    export = [
        python,
        "-B",
        manager / "tools/export_service_contract.py",
        "--mei",
        mei,
        "--toolchain",
        chain,
    ]
    env = dict(os.environ, PYTHONPATH=str(manager / "src"))
    run(*export, env=env)
    run(
        "bash",
        product / "scripts/distribution_release.sh",
        "prepare",
        chain,
        config["sources"]["ghrah-toolchain"],
        tools,
        env=dict(os.environ, MEI_REPO=str(mei), MEI_COMMIT=config["sources"]["mei"]),
    )
    receipt = read(tools / "toolchain.json")
    require(
        receipt["mei"]["wheel_sha256"] == pins["mei_sha256"]
        and receipt["wheel_sha256"] == pins["toolchain_sha256"],
        "引导工具摘要不符",
    )
    for repo in (product, mei, chain):
        require(
            not output("git", "status", "--porcelain", cwd=repo),
            f"上游检出发生变化 {repo.name}",
        )
    require(receipt["lock_sha256"] == sha(chain / "uv.lock"), "上游依赖锁不符")
    run(
        "uv",
        "pip",
        "install",
        "--python",
        python,
        "--no-deps",
        *sorted(tools.glob("*.whl")),
    )
    run("uv", "pip", "check", "--python", python)
    return python


def declaration(layout, config):
    data = tomllib.loads(layout.read_text())
    require(
        data["id"] == PROFILE
        and data["version"] == config["version"]
        and sha(layout) == config["layout_sha256"],
        "主版身份或清单摘要不匹配",
    )
    names = set(data["members"])
    require(
        len(names) == len(data["members"])
        and not names.intersection({"ghrah-agent-room-example", "ghrah-minimal-agent"}),
        "主版成员不合法",
    )
    return names


def members(python, work, product, config, names, receipts):
    receipts.mkdir()
    archives = {}
    wheels = []
    for recipe in ("subject-project", "extensions", "recipe"):
        dest = work / recipe
        run(
            python,
            "-I",
            "-m",
            "mei",
            "recipe",
            "build",
            product / f"ghrah/{recipe}.toml",
            "--out",
            dest,
            cwd=work,
        )
        record = read(dest / "build.json")
        require(
            record["source_mode"] == "commit"
            and record["target"] == TARGET
            and record["sources"]["main"]["commit"]
            == config["sources"]["ghrah-monorepo"],
            "配方来源不符",
        )
        shutil.copyfile(dest / "build.json", receipts / f"{recipe}.json")
        for name, item in record["archives"].items():
            if name == "ghrah-agent-room-example":
                continue
            file = dest / "archives" / item["file"]
            require(
                name in names and name not in archives and sha(file) == item["sha256"],
                f"归档重复、未选中或摘要不符 {name}",
            )
            archives[name] = file
            wheels.extend((dest / "packages" / name / "data").rglob("*.whl"))
    require(archives.keys() == names, f"缺少归档 {names - archives.keys()}")
    return archives, sorted(wheels)


def lock_dependencies(work, wheels, dependencies):
    # 从实际交付的 wheel 读取依赖。只求解当前平台，排除已由成员提供的包。
    names = sorted(wheel.name.split("-")[0] for wheel in wheels)
    require(names and len(set(names)) == len(names), "成员 wheel 缺失或重名")
    requirements = work / "members.in"
    requirements.write_text("".join(f"{w.as_uri()}\n" for w in wheels))
    excluded = [arg for name in names for arg in ("--no-emit-package", name)]
    run(
        "uv",
        "pip",
        "compile",
        "--offline",
        "--no-config",
        "--no-index",
        "--no-cache",
        "--no-build",
        "--no-header",
        "--no-annotate",
        "--python",
        sys.executable,
        "--find-links",
        dependencies,
        *excluded,
        requirements,
        "-o",
        work / "selection/runtime-requirements.txt",
        cwd=work,
    )


def check_index(root, names):
    items = read(root / "index.json")["packages"]
    require(
        len(items) == len(names) and {p["id"] for p in items} == names,
        "索引不是指定的精确选择",
    )
    for p in items:
        require(p["target"] == TARGET and not p["yanked"], "归档不适用或已被撤回")
        path = root / "pool" / (p["sha256"] + ".ghpkg")
        require(sha(path) == p["sha256"], "制品摘要不符")
    return items


def assemble(work, product, config, python, names, archives, wheels, lock=LOCK):
    selection = work / "selection"
    selection.mkdir()
    out = work / "candidate"
    write(work / "selection.json", {k: str(v) for k, v in archives.items()})
    write(
        selection / "origin.json",
        {"target": TARGET, "source": config["sources"]["ghrah-monorepo"]},
    )
    shutil.copyfile(
        product / "examples/ghrah/packages.toml", selection / "packages.toml"
    )
    run(python, "-I", ROOT / "scripts/assemble.py", work, lock)
    check_index(out / "admin", {"mei", "ghrah-toolchain"})
    check_index(selection / "index", names)
    lock_dependencies(work, wheels, out / "wheels")
    # 上游原生装配入口将成员生成组合包，再在空根仅安装该组合包重放。
    run(
        python,
        "-I",
        product / "ghrah-observer-tauri/packaging/prepare_release.py",
        "assemble",
        "--source",
        selection,
        "--out",
        out / "runtime",
        "--revision",
        str(config["revision"]),
    )
    items = check_index(out / "runtime/index", names | {PROFILE})
    plan = read(out / "runtime/release/runtime-plan.json")
    profile = plan["assembly"]["profile"]
    require(
        plan["id"] == PROFILE
        and plan["target"] == TARGET
        and "observer" in plan["boot"]
        and profile["revision"] == config["revision"]
        and profile["version"] == config["version"]
        and plan["assembly"]["layout_sha256"] == config["layout_sha256"]
        and profile["sha256"] == next(p["sha256"] for p in items if p["id"] == PROFILE),
        "复装结果与主版声明不符",
    )
    return profile


def desktop(work, product, python, config, arch_usr):
    export_desktop(work, product, python, config["sources"]["ghrah-monorepo"], arch_usr)


def export_desktop(work, product, python, source_commit, arch_usr):
    out = work / "candidate"
    export = [python, "-I", product / "scripts/export_desktop.py"]
    host = work / "host"
    run(*export, "host", "--target", "tauri", "--out", host)
    record = read(host / "host.json")
    require(
        not record["dirty"] and record["source_commit"] == source_commit,
        "宿主来源不匹配",
    )
    args = ["--arch-usr", arch_usr.resolve(strict=True)] if arch_usr else []
    run(
        *export,
        "bundle",
        "--target",
        "tauri",
        "--out",
        out / TARGET,
        "--release",
        out / "runtime/release",
        "--tools",
        out / "tools",
        "--host",
        host,
        "--wheels",
        out / "wheels",
        "--uv",
        shutil.which("uv"),
        *args,
    )
    bundle = out / TARGET
    require(
        sha(bundle / "ghrah-desktop.run")
        == read(bundle / "checksums.json")["ghrah-desktop.run"]
        and sha(bundle / "portable/release/runtime-plan.json")
        == sha(out / "runtime/release/runtime-plan.json"),
        "安装器与候选运行计划不匹配",
    )


def webkit_digest(portable):
    """把库、辅助进程、符号链接和许可一起锁定，避免误用其他构建机的库。"""
    files = {}
    for name in ("webkit", "licenses"):
        for path in sorted((portable / name).rglob("*")):
            key = path.relative_to(portable).as_posix()
            if path.is_symlink():
                require(
                    path.resolve(strict=True).is_relative_to(portable),
                    "WebKit 链接越界",
                )
                files[key] = {"link": os.readlink(path)}
            elif path.is_file():
                files[key] = sha(path)
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def check_yaml(folder, requirements, expected):
    wheels = list(folder.glob("pyyaml-*.whl"))
    require(
        len(wheels) == 1
        and wheels[0].name.startswith(f"pyyaml-{expected}-cp315-")
        and f"pyyaml=={expected}" in requirements.splitlines(),
        "PyYAML 离线池与候选版本不符",
    )


def build(args):
    lock = args.lock.resolve(strict=True)
    config = tomllib.loads(lock.read_text())
    deps = config.get("desktop", {})
    if deps.get("webkit_sha256") and not args.packages_only:
        require(args.arch_usr, "此候选需要 --arch-usr 提供已核验的 WebKit")
    require(
        platform.python_version() == config["python"]
        and f"{sys.platform}-{platform.machine()}" == TARGET,
        f"需要 {TARGET} CPython {config['python']}",
    )
    os.environ.update(
        UV_OFFLINE="1",
        UV_PYTHON_DOWNLOADS="never",
        UV_PYTHON=config["python"],
        SOURCE_DATE_EPOCH="315532800",
        PYTHONNOUSERSITE="1",
    )
    os.environ.pop("VIRTUAL_ENV", None)
    os.environ.pop("PYTHONPATH", None)
    os.environ.setdefault("CARGO_BUILD_JOBS", "5")
    dest = args.out.absolute()
    require(not dest.exists() and not dest.is_symlink(), "请使用不存在的输出目录")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".ghrah-", dir=dest.parent) as temp:
        work = Path(temp)
        out = work / "candidate"
        out.mkdir()
        os.environ["MEI_HOME"] = str(work / "mei-home")
        copy_wheels(args.wheels, out / "wheels")
        repos = {
            "ghrah-monorepo": args.monorepo,
            "mei": args.mei,
            "ghrah-toolchain": args.toolchain,
        }
        for name, source in repos.items():
            checkout(source, work / name, config["sources"][name])
        product = work / "ghrah-monorepo"
        names = declaration(product / "examples/ghrah/packages.toml", config)
        python = bootstrap(work, product, config, out / "tools")
        archives, wheels = members(
            python, work, product, config, names, out / "receipts"
        )
        profile = assemble(work, product, config, python, names, archives, wheels, lock)
        if "pyyaml" in deps:
            check_yaml(
                out / "wheels",
                (out / "runtime/release/runtime-requirements.txt").read_text(),
                deps["pyyaml"],
            )
        if not args.packages_only:
            desktop(work, product, python, config, args.arch_usr)
            if "webkit_sha256" in deps:
                require(
                    webkit_digest(out / TARGET / "portable") == deps["webkit_sha256"],
                    "WebKit 交付文件与锁不匹配",
                )
        shutil.copytree(ROOT / "locks", out / "locks")
        shutil.copyfile(lock, out / "locks" / LOCK.name)
        files = [
            p
            for p in out.rglob("*")
            if p.is_file() and "portable" not in p.relative_to(out).parts
        ]
        write(
            out / "candidate.json",
            {
                "kind": "ghrah-local-build",
                "schema": 1,
                "profile": profile,
                "distribution": {
                    "commit": output("git", "rev-parse", "HEAD"),
                    "dirty": bool(output("git", "status", "--porcelain")),
                    "scripts": {
                        p.name: sha(p) for p in sorted((ROOT / "scripts").glob("*.py"))
                    },
                },
                "sources": config["sources"],
                "local_revisions": config["local_revisions"],
                "versions": {
                    tool: output(tool, "--version")
                    for tool in ("uv", "node", "pnpm", "rustc", "cargo")
                },
                "files": {
                    str(p.relative_to(out)): {
                        "sha256": sha(p),
                        "size": p.stat().st_size,
                    }
                    for p in files
                },
            },
        )
        out.rename(dest)
    print(
        "构建完成", dest if args.packages_only else dest / TARGET / "ghrah-desktop.run"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--packages-only",
        action="store_true",
        help="仅装配主版，交由平台任务制作安装器",
    )
    parser.add_argument("--lock", type=Path, default=LOCK, help="受信任的候选来源锁")
    for arg in ("monorepo", "mei", "toolchain", "wheels", "out"):
        parser.add_argument("--" + arg, required=True, type=Path)
    parser.add_argument(
        "--arch-usr", type=Path, help="附带 Arch WebKitGTK 库的 usr 目录"
    )
    try:
        build(parser.parse_args())
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
