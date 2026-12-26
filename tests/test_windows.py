"""Windows 构建的输入和回传校验，不需要 SSH 或 Windows 主机。"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from scripts import build

with patch.dict(sys.modules, build=build):
    from scripts import windows


class WindowsBuildTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_ssh_option_is_not_a_host(self):
        with patch.object(windows, "run") as run:
            for name in ("-oProxyCommand=bad", "host;bad", "host:path"):
                with self.assertRaisesRegex(ValueError, "主机别名"):
                    windows.transfer(self.root, name)
            run.assert_not_called()

    def test_only_portable_members(self):
        file = self.root / "example-1-py3-none-any.whl"
        with ZipFile(file, "w") as wheel:
            wheel.writestr("example/code.py", "")
        windows.portable(file)
        with ZipFile(file, "a") as wheel:
            wheel.writestr("example/helper.DLL", "")
        with self.assertRaisesRegex(ValueError, "原生程序"):
            windows.portable(file)
        with self.assertRaisesRegex(ValueError, "通用 wheel"):
            windows.portable(self.root / "example-1-cp315-cp315-linux_x86_64.whl")

    def test_corrupt_cached_wheel(self):
        lock = self.root / "wheels.sha256"
        file = self.root / "example.whl"
        file.write_bytes(b"expected")
        lock.write_text(f"{build.sha(file)}  {file.name}\n")
        with patch.object(windows, "WHEELS", lock):
            self.assertEqual(
                list(windows.platform_wheels(self.root)), [(file, file.name)]
            )
            file.write_bytes(b"unexpected")
            with self.assertRaisesRegex(ValueError, "摘要不符"):
                list(windows.platform_wheels(self.root))

    def test_unexpected_native_output(self):
        with ZipFile(self.root / "result.zip", "w") as result:
            result.writestr("index/../unexpected", b"")
        with self.assertRaisesRegex(ValueError, "未知原生输出"):
            windows.check_native(self.root, {})
        self.assertFalse((self.root / "unexpected").exists())

    def test_example_cannot_substitute_main_profile(self):
        config = {"version": "1", "revision": 8, "layout_sha256": "digest"}
        profile = {"id": "ghrah", "version": "1", "revision": 8}
        plan = {
            "id": "ghrah",
            "schema": 3,
            "packages": {"obs": {}},
            "boot": ["observer"],
            "assembly": {"profile": profile, "layout_sha256": "digest"},
        }
        windows.verify_members(plan, config, {"obs"})
        profile["id"] = "subject-abilities"
        with self.assertRaisesRegex(ValueError, "主版组合"):
            windows.verify_members(plan, config, {"obs"})
