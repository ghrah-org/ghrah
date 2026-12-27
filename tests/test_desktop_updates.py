"""用最小离线样本验证整包和独立更新之间的约束。"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import build

with patch.dict(sys.modules, build=build):
    from scripts import desktop_updates as updates


class DesktopUpdateTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def test_all_three_packages_must_match_before_extracting(self):
        folder = self.root / build.TARGET
        folder.mkdir()
        receipt = {"profile": {"revision": 9}, "files": {}}
        for name in build.linux_packages.names("2026.12.28", 9):
            f = folder / name
            f.write_bytes(b"test")
            digest = build.sha(f)
            (folder / (name + ".sha256")).write_text(f"{digest}  {name}\n")
            receipt["files"][build.TARGET + "/" + name] = {"sha256": digest}
        receipt["files"][build.TARGET + "/" + name]["sha256"] = "0" * 64
        dest = self.root / "unpacked"
        with self.assertRaisesRegex(ValueError, "摘要"):
            updates.unpack_linux(self.root, receipt, dest)
        self.assertFalse(dest.exists())

    def test_old_bootstrap_package_with_current_wheels(self):
        for folder in ("python", "release", "wheels"):
            (self.root / folder).mkdir()
        (self.root / "wheels/pyyaml-6.0.5-cp315-cp315-test.whl").touch()
        (self.root / "release/runtime-requirements.txt").write_text("pyyaml==6.0.5\n")
        metadata = self.root / "python/pyyaml-6.0.3.dist-info"
        metadata.mkdir()
        with self.assertRaisesRegex(ValueError, "基础环境"):
            updates.verify_runtime(self.root, "6.0.5")
        metadata.rename(metadata.with_name("pyyaml-6.0.5.dist-info"))
        updates.verify_runtime(self.root, "6.0.5")

    def test_cannot_mix_platforms(self):
        base = self.root / "base"
        base.mkdir()
        build.write(base / "part.json", {"part": "base", "platform": updates.WINDOWS})
        with self.assertRaisesRegex(ValueError, "平台"):
            updates.archive_part(base, self.root, build.TARGET)
