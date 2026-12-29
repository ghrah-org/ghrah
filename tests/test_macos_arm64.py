# SPDX-License-Identifier: Apache-2.0
"""跨平台检查 Apple Silicon 构建输入和验收边界。"""

import contextlib
import io
import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import macos_arm64 as mac
from tests import verify_macos_arm64 as verify


class AppleSiliconTests(unittest.TestCase):
    def test_exact_sources_and_wheels(self):
        config = tomllib.loads(mac.LOCK.read_text())
        self.assertEqual(
            set(config["sources"]), {"mei", "ghrah-toolchain", "ghrah-observer"}
        )
        for repo, commit in config["sources"].items():
            self.assertRegex(commit, "^[0-9a-f]{40}$")
            if repo == "ghrah-toolchain":
                self.assertEqual(commit, config["upstream"][repo])
        names = set()
        groups = {"tool-deps": 0, "wheels": 0, "uv": 0}
        for line in mac.WHEELS.read_text().splitlines():
            digest, path = line.split()
            group, name = path.split("/")
            self.assertNotIn(path, names)
            names.add(path)
            groups[group] += 1
            self.assertRegex(digest, "^[0-9a-f]{64}$")
            self.assertTrue(
                name.endswith(("-any.whl", "_arm64.whl", "_universal2.whl"))
            )
        self.assertEqual(groups, {"tool-deps": 14, "wheels": 48, "uv": 1})

    def test_reject_asset_before_extraction(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(mac.subprocess, "run") as run,
        ):
            with self.assertRaisesRegex(ValueError, "介质摘要"):
                mac.extract(mac.LOCK, Path(directory), {"sha256": "0" * 64})
            run.assert_not_called()

    def test_reject_archive_before_extraction(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(verify, "run") as run,
        ):
            root = Path(directory)
            (root / "build.json").write_text(
                json.dumps({"target": mac.TARGET, "archive": "0" * 64})
            )
            (root / mac.ZIP).write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "交接件"):
                verify.verify(root, root)
            run.assert_not_called()

    def test_diagnostics_do_not_print_raw_receipts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "logs").mkdir()
            log = root / "logs/failed.log"
            log.write_text(
                '  File "/private/alice/run.py", line 24\nOSError: [Errno 48] test-secret\n'
            )
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                verify.diagnose(
                    root, {"state": "failed", "log": str(log), "error": "test-secret"}
                )
            self.assertIn("Errno 48", stream.getvalue())
            self.assertIn("run.py", stream.getvalue())
            self.assertNotIn("test-secret", stream.getvalue())
            self.assertNotIn("alice", stream.getvalue())
