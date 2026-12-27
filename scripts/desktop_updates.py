"""从同一批已核验的双平台整包导出独立宿主、基础环境和接管程序。"""

import argparse
import re
import sys
import tarfile
import tempfile
import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from build import (
    LOCK,
    ROOT,
    TARGET,
    check_yaml,
    checkout,
    read,
    require,
    run,
    sha,
    webkit_digest,
    write,
)

WINDOWS = "windows-x86_64"


def unpack_linux(installer, expected, dest):
    """直接读取已记录摘要的自解压整包，避免打入旧安装或被修改的运行目录。"""
    require(sha(installer) == expected, "Linux 安装器摘要不符")
    with installer.open("rb") as stream:
        match = re.search(rb"^tail -n \+(\d+) -- ", stream.read(4096), re.MULTILINE)
        require(match and 1 <= int(match[1]) <= 256, "无法识别 Linux 安装器")
        stream.seek(0)
        for _ in range(int(match[1]) - 1):
            stream.readline()
        with tarfile.open(fileobj=stream, mode="r:gz") as archive:
            archive.extractall(dest, filter="data")


def verify_runtime(runtime, version):
    """同时检查引导解释器、运行依赖锁与新安装所用的离线池。"""
    check_yaml(
        runtime / "wheels",
        (runtime / "release/runtime-requirements.txt").read_text(),
        version,
    )
    metadata = list((runtime / "python").rglob("pyyaml-*.dist-info"))
    require(
        len(metadata) == 1 and metadata[0].name == f"pyyaml-{version}.dist-info",
        "基础环境 PyYAML 与锁不符",
    )


def archive_part(folder, directory, platform):
    part = folder.name
    item = {}
    if part != "launcher":
        manifest = folder / "part.json"
        doc = read(manifest)
        require(
            doc["platform"] == platform and doc["part"] == part, "更新包平台或类型错误"
        )
        item.update(pin=sha(manifest), identity=doc["identity"])
    if platform == WINDOWS:
        path = directory / (part + ".zip")
        with ZipFile(path, "x", compression=ZIP_DEFLATED, compresslevel=4) as archive:
            for file in sorted(folder.rglob("*")):
                if file.is_file():
                    archive.write(file, file.relative_to(folder.parent).as_posix())
        with ZipFile(path) as archive:
            require(archive.testzip() is None, "ZIP 校验失败")
    else:
        path = directory / (part + ".tar.gz")
        with tarfile.open(path, "x:gz", compresslevel=4) as archive:
            archive.add(folder, arcname=part)
    return platform + "/" + path.name, dict(
        item, sha256=sha(path), bytes=path.stat().st_size
    )


def export(args):
    candidate = args.candidate.resolve(strict=True)
    lock = args.lock.resolve(strict=True)
    config = tomllib.loads(lock.read_text())
    receipt = read(candidate / "candidate.json")
    sources = config["sources"]
    require(
        (candidate / "locks" / LOCK.name).read_bytes() == lock.read_bytes()
        and receipt["sources"] == sources
        and receipt["profile"]["revision"] == config["revision"]
        and not receipt["distribution"]["dirty"],
        "候选来源与锁不符",
    )
    for name, key in (("mei", "mei_sha256"), ("ghrah_toolchain", "toolchain_sha256")):
        (wheel,) = (candidate / "tools").glob(name + "-*.whl")
        require(sha(wheel) == config["tools"][key], "引导工具与锁不符")
    out = args.out.absolute()
    require(not out.exists() and not out.is_symlink(), "请指定全新目录")
    out.parent.mkdir(parents=True, exist_ok=True)
    run(
        sys.executable,
        "-I",
        "-B",
        ROOT / "tests/verify_windows.py",
        candidate,
        "--lock",
        lock,
    )
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        work = Path(tmp)
        stage = work / "archives"
        product = work / "product"
        checkout(args.monorepo, product, sources["ghrah-monorepo"])
        record = {
            "host_commit": sources["ghrah-monorepo"],
            "toolchain_commit": sources["ghrah-toolchain"],
            "mei_commit": sources["mei"],
            "lock_sha256": sha(lock),
            "packages": {},
        }
        for platform in (TARGET, WINDOWS):
            dest = stage / platform
            dest.mkdir(parents=True)
            if platform == TARGET:
                name = TARGET + "/ghrah-desktop.run"
                runtime = host = work / "linux"
                unpack_linux(
                    candidate / name, receipt["files"][name]["sha256"], runtime
                )
                require(
                    webkit_digest(host) == config["desktop"]["webkit_sha256"],
                    "缺少锁定的 WebKit",
                )
            else:
                host = candidate / platform
                runtime = host / "runtime"
            verify_runtime(runtime, config["desktop"]["pyyaml"])
            require(
                read(host / "host.json")["source_commit"] == record["host_commit"],
                "宿主来源不符",
            )
            for part in ("launcher", "host", "base"):
                folder = work / platform / part
                run(
                    sys.executable,
                    "-I",
                    "-B",
                    product / "scripts/export_desktop.py",
                    "update",
                    "--target",
                    "tauri",
                    "--platform",
                    platform,
                    "--part",
                    part,
                    "--host",
                    host,
                    "--runtime",
                    runtime,
                    "--tools",
                    candidate / "tools",
                    "--out",
                    folder,
                )
                if platform == TARGET and part == "host":
                    require(
                        webkit_digest(folder / "payload")
                        == config["desktop"]["webkit_sha256"],
                        "宿主未带齐 WebKit",
                    )
                key, item = archive_part(folder, dest, platform)
                record["packages"][key] = item
        write(stage / "artifacts.json", record)
        paths = ["artifacts.json", *sorted(record["packages"])]
        (stage / "SHA256SUMS").write_text(
            "".join(f"{sha(stage / p)}  {p}\n" for p in paths)
        )
        stage.rename(out)
    print(out / "artifacts.json", sha(out / "artifacts.json"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("monorepo", "candidate", "lock", "out"):
        parser.add_argument("--" + option, type=Path, required=True)
    export(parser.parse_args())
