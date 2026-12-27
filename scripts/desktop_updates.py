"""从同一批已核验的双平台整包导出独立宿主、基础环境和接管程序。"""

import argparse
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
    linux_packages,
    read,
    require,
    run,
    sha,
    write,
)

WINDOWS = "windows-x86_64"


def unpack_linux(candidate, receipt, dest):
    """只接受同一候选的三份原生制品，取 DEB 内的系统程序供旧实例升级。"""
    folder = candidate / TARGET
    (deb,) = folder.glob("ghrah-desktop_*_amd64.deb")
    version = deb.name.removeprefix("ghrah-desktop_").split("-")[0]
    digests = linux_packages.media(folder, version, receipt["profile"]["revision"])
    for name, digest in digests.items():
        require(
            receipt["files"][TARGET + "/" + name]["sha256"] == digest,
            "Linux 系统包摘要不符",
        )
    linux_packages.unpack(deb, dest)
    root = dest / linux_packages.APP
    linux_packages.check_tree(root, installed=True)
    return root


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
                runtime = host = unpack_linux(candidate, receipt, work / "linux")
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
                        {p.name for p in (folder / "payload").iterdir()}
                        == {"ghrah-observer-tauri"},
                        "Linux 宿主只允许使用系统 WebKitGTK",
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
