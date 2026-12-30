# SPDX-License-Identifier: Apache-2.0
"""跟随工具链锁选择作者规则，始终从同批 Core 的静态源码构建。"""

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile

import tomllib

NAME = "ghrah-ability-format"
PREFIX = "ghrah_ability_format"
EXCLUDE = ("--no-emit-package", NAME)


def locked(chain):
    packages = tomllib.loads((chain / "uv.lock").read_text())["package"]
    return next((p for p in packages if p["name"] == NAME), None)


def stage(chain, core, dest, *, commit=None):
    pin = locked(chain)
    if pin is None:
        return {}
    if core is None:
        raise ValueError("该工具链需要 --core 指定已核验的 Core 检出")
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "author"
        subprocess.run(
            [
                sys.executable,
                "-IB",
                core / "tools/build_ability_format.py",
                "--out",
                output,
            ],
            check=True,
        )
        info = json.loads((output / "receipt.json").read_bytes())
        (wheel,) = output.glob(f"{PREFIX}-*.whl")
        digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
        version = pin["version"]
        if not (
            info["source"]
            and (commit is None or info["source"] == commit)
            and info["project"]["name"] == NAME
            and info["project"]["version"] == version
            and info["wheel"] == wheel.name == f"{PREFIX}-{version}-py3-none-any.whl"
            and info["wheel_sha256"] == digest
            and pin["wheels"] == [{"filename": wheel.name, "hash": "sha256:" + digest}]
        ):
            raise ValueError("作者规则与 Core 来源或工具链锁不符")
        shutil.copyfile(wheel, dest / wheel.name)
        return {
            "ability_format": {
                "commit": info["source"],
                "version": version,
                "wheel": wheel.name,
                "wheel_sha256": digest,
                "source_files": info["source_files"],
            }
        }


def check_rules(wheel, record, *, core=False):
    prefix = "ghrah/legacy/ability/package" if core else PREFIX
    with ZipFile(wheel) as archive:
        files = record["source_files"]
        if not core and {
            n for n in archive.namelist() if n.startswith(prefix + "/")
        } != {f"{prefix}/{name}" for name in files}:
            raise ValueError("作者规则文件集合不符")
        if not files or any(
            hashlib.sha256(archive.read(f"{prefix}/{name}")).hexdigest() != digest
            for name, digest in files.items()
        ):
            raise ValueError("作者规则与构建清单不符")


def required_version(wheel):
    with ZipFile(wheel) as archive:
        entries = [n for n in archive.namelist() if n.endswith(".dist-info/METADATA")]
        if len(entries) != 1:
            raise ValueError("工具链 wheel 元数据缺失或重复")
        (entry,) = entries
        metadata = BytesParser().parsebytes(archive.read(entry))
        for dep in metadata.get_all("Requires-Dist", []):
            name, sep, version = dep.replace(" ", "").partition("==")
            if name.replace("_", "-").lower() == NAME and sep:
                return version
    return None
