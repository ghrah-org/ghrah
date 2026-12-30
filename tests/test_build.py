"""发行范围和制品完整性回归，不需要本机源码仓。"""

import sys
import tempfile
import unittest
from importlib.util import cache_from_source, source_hash
from pathlib import Path
from unittest.mock import patch

from scripts import build, legacy_linux


class BuildTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.layout = self.root / "packages.toml"
        self.layout.write_text('id="ghrah"\nversion="1"\nmembers=["ghrah-core"]\n')
        self.config = {"version": "1", "layout_sha256": build.sha(self.layout)}

    def test_selected_layout(self):
        self.assertEqual(build.declaration(self.layout, self.config), {"ghrah-core"})

    def test_legacy_linux_compiles_services_only_in_new_media(self):
        source = self.root / "runtime.py"
        target = self.root / "packaged.py"
        original = b'env = dict(\n        UV_LINK_MODE="copy",\n)\n'
        source.write_bytes(original)
        legacy_linux.copy_runtime(source, target, "2026.12.28")
        self.assertEqual(target.read_bytes(), original)
        legacy_linux.copy_runtime(source, target, "2026.12.30")
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(
            target.read_bytes(),
            original.replace(b")\n", b'        UV_COMPILE_BYTECODE="1",\n)\n'),
        )

    @unittest.skipUnless(sys.platform == "linux", "需要 Linux 解释器")
    def test_legacy_linux_base_bytecode_is_relocatable_and_checked(self):
        (self.root / "bin").mkdir()
        (self.root / "bin/python").symlink_to(sys.executable)
        module = self.root / "python/example.py"
        module.parent.mkdir()
        module.write_bytes(b"value = 1\n")
        legacy_linux.compile_base(self.root)
        cached = Path(cache_from_source(str(module))).read_bytes()
        self.assertEqual(int.from_bytes(cached[4:8], "little"), 3)
        self.assertEqual(cached[8:16], source_hash(module.read_bytes()))
        self.assertNotIn(str(self.root).encode(), cached)

    def test_legacy_linux_rejects_changed_install_environment(self):
        source = self.root / "runtime.py"
        target = self.root / "packaged.py"
        anchor = b'        UV_LINK_MODE="copy",\n'
        for content in (
            b"",
            anchor * 2,
            anchor + b'        UV_COMPILE_BYTECODE="0",\n',
        ):
            with self.subTest(content=content):
                source.write_bytes(content)
                with self.assertRaisesRegex(ValueError, "预编译"):
                    legacy_linux.copy_runtime(source, target, "2026.12.30")
                self.assertFalse(target.exists())

    def test_example_with_same_members(self):
        self.layout.write_text(
            self.layout.read_text().replace('"ghrah"', '"subject-abilities"')
        )
        self.config["layout_sha256"] = build.sha(self.layout)
        with self.assertRaisesRegex(ValueError, "主版身份"):
            build.declaration(self.layout, self.config)

    def test_changed_layout(self):
        self.layout.write_text(self.layout.read_text() + 'boot=["example"]\n')
        with self.assertRaisesRegex(ValueError, "摘要"):
            build.declaration(self.layout, self.config)

    def test_duplicate_and_example_members(self):
        for extra in ("ghrah-core", "ghrah-minimal-agent", "ghrah-agent-room-example"):
            self.layout.write_text(
                f'id="ghrah"\nversion="1"\nmembers=["ghrah-core","{extra}"]\n'
            )
            self.config["layout_sha256"] = build.sha(self.layout)
            with self.assertRaisesRegex(ValueError, "成员"):
                build.declaration(self.layout, self.config)

    def test_corrupt_wheel(self):
        lock = self.root / "wheels.sha256"
        wheel = self.root / "test.whl"
        wheel.write_bytes(b"original")
        lock.write_text(f"{build.sha(wheel)}  test.whl\n")
        wheel.write_bytes(b"unexpected")
        with (
            patch.object(build, "WHEELS", lock),
            self.assertRaisesRegex(ValueError, "摘要"),
        ):
            build.copy_wheels(self.root, self.root / "out")

    def test_exact_index(self):
        pool = self.root / "pool"
        pool.mkdir()
        digest = build.sha(self.layout)
        archive = pool / f"{digest}.ghpkg"
        archive.write_bytes(self.layout.read_bytes())
        item = {
            "id": "ghrah",
            "target": build.TARGET,
            "sha256": digest,
            "yanked": False,
        }
        for items in (
            [],
            [item, item],
            [item, dict(item, id="agent-room")],
            [dict(item, target="windows-x86_64")],
            [dict(item, yanked=True)],
        ):
            build.write(self.root / "index.json", {"packages": items})
            with self.assertRaises(ValueError):
                build.check_index(self.root, {"ghrah"})
        build.write(self.root / "index.json", {"packages": [item]})
        self.assertEqual(build.check_index(self.root, {"ghrah"}), [item])
        archive.write_bytes(b"broken")
        with self.assertRaisesRegex(ValueError, "摘要"):
            build.check_index(self.root, {"ghrah"})

    def test_only_locked_yaml_for_python315(self):
        wheel = self.root / "pyyaml-6.0.5-cp315-cp315-linux.whl"
        wheel.touch()
        build.check_yaml(self.root, "pyyaml==6.0.5\n", "6.0.5")
        with self.assertRaisesRegex(ValueError, "PyYAML"):
            build.check_yaml(self.root, "pyyaml==6.0.3", "6.0.5")
        (self.root / "pyyaml-6.0.3-cp315-cp315-linux.whl").touch()
        with self.assertRaisesRegex(ValueError, "PyYAML"):
            build.check_yaml(self.root, "pyyaml==6.0.5", "6.0.5")

    def test_system_libraries_cannot_enter_package(self):
        build.write(self.root / "bundle.json", {"platform": build.TARGET, "schema": 1})
        for name in (
            "webkit",
            "libwebkit2gtk-4.1.so.0",
            "libjavascriptcoregtk-4.1.so.0",
            "WebKitWebProcess",
            "libmanette-0.2.so.0",
            "libwoff2dec.so.1",
            "test.run",
        ):
            with self.subTest(name=name):
                bad = self.root / name
                bad.touch()
                with self.assertRaisesRegex(ValueError, "系统 WebKitGTK"):
                    build.linux_packages.check_tree(self.root)
                bad.unlink()
        (self.root / "bad").symlink_to(self.root.parent)
        with self.assertRaisesRegex(ValueError, "越界"):
            build.linux_packages.check_tree(self.root)

    def test_system_packages_bind_revision_and_architecture(self):
        for revision in (0, -1, True, "9"):
            with self.assertRaises(ValueError):
                build.linux_packages.names("2026.12.28", revision)
        with self.assertRaises(ValueError):
            build.linux_packages.names("2026.02.30", 1)
        self.assertEqual(
            build.linux_packages.names("2026.12.28", 9),
            (
                "ghrah-desktop_2026.12.28-9_amd64.deb",
                "ghrah-desktop-2026.12.28-9.x86_64.rpm",
                "ghrah-desktop-bin-2026.12.28-9-x86_64.pkg.tar.zst",
            ),
        )
