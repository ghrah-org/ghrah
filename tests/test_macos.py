"""在没有 Mac 和构建缓存的机器上检查试装包的验收边界。"""

import io
import plistlib
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

from tests import verify_macos as mac


class MacOSTests(unittest.TestCase):
    def setUp(self):
        self.files = {
            mac.BINARY: b"binary",
            mac.PREFIX + "Info.plist": plistlib.dumps(
                {
                    "CFBundleIdentifier": "org.ghrah.observer.desktop",
                    "CFBundleVersion": "0.3.0",
                    "LSMinimumSystemVersion": "12.0",
                    "CFBundleExecutable": mac.HOST,
                }
            ),
            mac.PREFIX + "Resources/icon.icns": b"icon",
            mac.PREFIX + "_CodeSignature/CodeResources": b"resources",
        }

    def check_archive(self, binary_mode=0o100755):
        host = {
            "version": "0.3.0-alpha.1",
            "files": {name: mac.digest(data) for name, data in self.files.items()},
        }
        with ZipFile(io.BytesIO(), "w") as archive:
            for name, data in self.files.items():
                info = ZipInfo(name)
                info.external_attr = (
                    binary_mode if name == mac.BINARY else 0o100644
                ) << 16
                archive.writestr(info, data)
            return mac.contents(archive, host)

    def test_executable_required(self):
        self.assertEqual(self.check_archive(), b"binary")
        with self.assertRaisesRegex(ValueError, "执行权限"):
            self.check_archive(0o100644)
        with self.assertRaisesRegex(ValueError, "文件类型"):
            self.check_archive(0o120777)

    def test_extra_runtime_rejected_even_if_listed(self):
        self.files[mac.PREFIX + "runtime/python"] = b"python"
        with self.assertRaisesRegex(ValueError, "额外文件"):
            self.check_archive()

    def test_system_dependencies_only(self):
        webkit = "/System/Library/Frameworks/WebKit.framework/Versions/A/WebKit"
        with patch.object(mac.subprocess, "check_output") as output:
            output.return_value = f"host:\n\t{webkit} (compatibility version 1.0.0)\n"
            self.assertEqual(mac.libraries("host", "arm64"), [webkit])
            output.return_value += "\t/opt/build/libcustom.dylib\n"
            with self.assertRaisesRegex(ValueError, "非系统库"):
                mac.libraries("host", "x86_64")
            output.return_value = "host:\n\t/usr/lib/libSystem.B.dylib\n"
            with self.assertRaisesRegex(ValueError, "WebKit"):
                mac.libraries("host", "arm64")
