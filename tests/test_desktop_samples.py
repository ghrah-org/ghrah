# SPDX-License-Identifier: Apache-2.0
"""真实桌面组合与本地升级样本的来源和成员边界。"""

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from scripts.build import read, sha

try:
    from tests import build_desktop_samples as samples
except ModuleNotFoundError as exc:
    if exc.name not in {"mei", "ghrah_toolchain", "fcntl"}:
        raise
    samples = None

HANDOFF = os.getenv("GHRAH_LOCAL_HANDOFF")


@unittest.skipUnless(
    samples and HANDOFF and (Path(HANDOFF) / "inputs").is_dir(),
    "需要带实际桌面输入的 GHRAH_LOCAL_HANDOFF",
)
class DesktopSamples(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.inputs = Path(HANDOFF) / "inputs"

    def test_rebuild_from_original_archives(self):
        out = self.work / "rebuilt"
        samples.build(self.inputs, out)
        plan = read(self.inputs / samples.PLAN)
        for name in ("desktop-web", "desktop-settings", "desktop-editor"):
            with self.subTest(name=name):
                source = out / name
                releases = read(out / (name + ".json"))["releases"]
                self.assertEqual(
                    sha(source / "index.json"), sha(Path(HANDOFF) / name / "index.json")
                )
                for row in releases:
                    folder = source / "releases" / row["sha256"]
                    assembly = read(folder / samples.PLAN)["assembly"]
                    self.assertEqual(
                        assembly["requirements_sha256"],
                        plan["assembly"]["requirements_sha256"],
                    )
                    pins = {r["id"]: r for r in assembly["lock"]["members"]}
                    self.assertEqual(len(pins), 11 if name == "desktop-editor" else 10)
                    for old in plan["assembly"]["lock"]["members"]:
                        if old["id"] not in row["added"] or name == "desktop-editor":
                            self.assertEqual(pins[old["id"]], old)
                if name != "desktop-editor":
                    self.assertEqual(
                        releases[1]["plan_sha256"], sha(self.inputs / samples.PLAN)
                    )

    def test_changed_plan_or_member_is_rejected(self):
        inputs = self.work / "inputs"
        shutil.copytree(self.inputs, inputs)
        path = inputs / samples.PLAN
        raw = path.read_bytes()
        path.write_bytes(raw + b"\n")
        with self.assertRaisesRegex(ValueError, "摘要不符"):
            samples.baseline(inputs, self.work / "first")
        path.write_bytes(raw)
        archive = next((inputs / "pool").glob("*.ghpkg"))
        archive.write_bytes(b"broken")
        with self.assertRaisesRegex(ValueError, "摘要不符"):
            samples.baseline(inputs, self.work / "second")
