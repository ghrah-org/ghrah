"""从本地候选和仓内锁独立核对 Windows 整包，无须访问构建机。"""

import argparse
import hashlib
import json
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = "windows-x86_64"
EXE = "ghrah-desktop-windows-x86_64.exe"


def read(file):
    return json.loads(file.read_bytes())


def verify_files(root, table):
    for name, expected in table.items():
        file = root / name
        assert (
            file.resolve().is_relative_to(root.resolve()) and not file.is_symlink()
        ), name
        with file.open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == expected, name


def verify_members(source, plan):
    assert source["target"] == "linux-x86_64" and plan["target"] == "windows-amd64"
    assert source["boot"] == plan["boot"]
    assert source["packages"].keys() == plan["packages"].keys()
    for name, original in source["packages"].items():
        other = plan["packages"][name]
        assert other["package"] == original["package"] | {"target": TARGET}, name
        assert other["files"] == original["files"], name


def verify(base, source=ROOT / "locks/linux-x86_64.toml"):
    config = tomllib.loads(source.read_text())
    assert (base / "locks/linux-x86_64.toml").read_bytes() == source.read_bytes()
    verify_candidate(
        base, config, (base / "runtime/release/runtime-requirements.txt").read_text()
    )


def verify_candidate(base, config, linux_requirements):
    win = base / TARGET
    receipt = read(win / "candidate.json")
    verify_files(ROOT / "scripts", receipt["scripts"])
    verify_files(win, receipt["files"])
    checksum, name = (win / (EXE + ".sha256")).read_text().split()
    assert name == EXE and checksum == receipt["files"][EXE]
    host = read(win / "host.json")
    assert host["platform"] == TARGET and host["runtime_included"] and not host["dirty"]
    sources = config["sources"]
    observer = "ghrah-observer" if "ghrah-observer" in sources else "ghrah-monorepo"
    assert receipt["host"] == host["source_commit"] == sources[observer]
    verify_files(win, host["files"])
    runtime = win / "runtime"
    manifest = read(runtime / "runtime.json")
    assert manifest["platform"] == TARGET
    verify_files(runtime, manifest["files"])
    files = {
        f.relative_to(runtime).as_posix() for f in runtime.rglob("*") if f.is_file()
    }
    assert files == set(manifest["files"]) | {"runtime.json", "runtime.py", "LICENSE"}

    release = runtime / "release"
    source = read(base / "runtime/release/runtime-plan.json")
    plan = read(release / "runtime-plan.json")
    verify_members(source, plan)
    assert receipt["source"] == source["assembly"]["profile"]
    profile = plan["assembly"]["profile"]
    assert profile == receipt["profile"] and profile["id"] == "ghrah"
    assert (
        profile["revision"] == config["revision"]
        and profile["version"] == config["version"]
    )
    verify_files(
        release,
        {
            "packages.toml": config["layout_sha256"],
            "runtime-plan.json": host["distribution"]["plan_sha256"],
        },
    )
    for name, member in plan["packages"].items():
        verify_files(
            release / "packages" / name,
            {f["path"]: f["sha256"] for f in member["files"]},
        )

    pins = plan["assembly"]["lock"]["members"] + [profile]
    index = read(win / "index/index.json")["packages"]
    assert len(pins) == len(index) == len(plan["packages"]) + 1
    assert {p["id"] for p in pins} == set(plan["packages"]) | {"ghrah"}
    for pin in pins:
        assert pin["target"] == TARGET
        assert any(not p["yanked"] and pin.items() <= p.items() for p in index)
    pool = {p["sha256"] + ".ghpkg": p["sha256"] for p in pins}
    assert {p.name for p in (win / "index/pool").iterdir()} == pool.keys()
    verify_files(win / "index/pool", pool)

    lock = ROOT / "locks/windows-x86_64.sha256"
    assert lock.read_bytes() == (win / lock.name).read_bytes()
    wheels = {
        name: digest
        for digest, name in map(str.split, lock.read_text().splitlines())
        if name.startswith("wheels/")
    }
    assert wheels == {
        k: v for k, v in manifest["files"].items() if k.startswith("wheels/")
    }
    requirements = (release / "runtime-requirements.txt").read_bytes().decode()
    assert requirements == read(win / "native.json")["requirements"]
    linux = linux_requirements.splitlines()
    assert sorted(requirements.splitlines()) == sorted([*linux, "pywin32==312"])
    print(
        f"验证通过，Windows 主版修订 {profile['revision']}，{len(pins)} 个包，{len(wheels)} 个依赖，{checksum}"
    )


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("请启用断言")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("--lock", type=Path, default=ROOT / "locks/linux-x86_64.toml")
    args = parser.parse_args()
    verify(args.base, args.lock)
