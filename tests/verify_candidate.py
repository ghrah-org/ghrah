"""使用可信本地候选自带的 Python 从两个索引重新选包，核对装配结果。"""

import hashlib
import json
import sys
import tempfile
from pathlib import Path

from ghrah_toolchain.distribution_packages import assemble_release
from mei.application.offline import apply, preview
from mei.index import Index
from mei.installation import open_snapshot
from mei.package_allocation import encode_record


def verify(root: Path) -> None:
    receipt = json.loads((root / "candidate.json").read_bytes())
    for name, entry in receipt["files"].items():
        path = root / name
        if not path.resolve().is_relative_to(root) or path.is_symlink():
            raise ValueError(f"无效文件路径 {name}")
        with path.open("rb") as stream:
            if (
                path.stat().st_size != entry["size"]
                or hashlib.file_digest(stream, "sha256").hexdigest() != entry["sha256"]
            ):
                raise ValueError(f"文件与回执不符 {name}")
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        for source, name in (("admin", "ghrah-toolchain"), ("runtime/index", "ghrah")):
            index = root / source
            catalog = Index.load(index)
            catalog.verify()
            device = work / name
            options = {"root": device, "root_id": name, "index": index}
            result = preview("add", [name], **options)
            if not result["compatible"]:
                raise ValueError(result["diagnostics"])
            apply(
                "add",
                [name],
                **options,
                plan=encode_record(result["plan"]),
                operation="initial",
            )
            with open_snapshot(device) as snapshot:
                pins = snapshot.pins()
                if len(pins) != len(catalog.entries) or any(
                    pins[item["id"]]["sha256"] != item["sha256"]
                    for item in catalog.entries
                ):
                    raise ValueError(f"索引有未选包或摘要不符 {name}")
            print(name, "从空根安装通过，归档数", len(pins))
        release = work / "replay"
        assemble_release(work / "ghrah", "ghrah", release)
        plan = (release / "runtime-plan.json").read_bytes()
        for other in ("runtime/release", "linux-x86_64/portable/release"):
            if (root / other / "runtime-plan.json").read_bytes() != plan:
                raise ValueError(f"重放结果不符 {other}")
        data = json.loads(plan)
        if data["assembly"]["profile"] != receipt["profile"] or data["id"] != "ghrah":
            raise ValueError("正式组合与回执不符")
        print("候选与整包的运行计划一致", hashlib.sha256(plan).hexdigest())


if __name__ == "__main__":
    verify(Path(sys.argv[1]).resolve(strict=True))
