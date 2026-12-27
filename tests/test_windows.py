"""Windows 构建的输入和回传校验，不需要 SSH 或 Windows 主机。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from scripts import build, windows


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
            windows.check_native(self.root, {}, {})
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


class NightlyWindowsTests(unittest.TestCase):
    def setUp(self):
        from scripts import nightly, nightly_windows

        self.win = nightly_windows
        self.enterContext(
            patch.dict(
                "os.environ",
                GITHUB_RUN_ID="42",
                GITHUB_SHA="a" * 40,
                GITHUB_RUN_ATTEMPT="2",
                GITHUB_EVENT_NAME="schedule",
                LINUX_ATTEMPT="1",
                NIGHTLY_MODE="main",
            )
        )
        self.enterContext(patch.object(build, "output", return_value="a" * 40))
        self.batch = dict(nightly.inputs(), result="success", attempt="1")
        self.batch["sources"] = self.batch["baseline_sources"].copy()
        self.batch["sources"]["ghrah-observer"] = "b" * 40
        self.plan = {
            "schema": 3,
            "id": "ghrah",
            "boot": ["observer"],
            "packages": {
                name: {}
                for recipes in self.batch["policy"]["recipes"].values()
                for name in recipes
            },
            "assembly": {
                "layout_sha256": "c" * 64,
                "profile": {
                    "id": "ghrah",
                    "revision": self.batch["revision"],
                    "version": self.batch["version"],
                },
            },
        }

    def test_rerun_uses_original_observer_and_assembled_layout(self):
        config = self.win.config_for(self.batch, self.plan)
        self.assertEqual(config["sources"]["ghrah-observer"], "b" * 40)
        self.assertEqual(config["layout_sha256"], "c" * 64)
        self.assertEqual(
            self.batch["locks"][windows.WHEELS.name], build.sha(windows.WHEELS)
        )

    def test_refuse_other_runs_and_incomplete_receipts(self):
        for key, value in (
            ("run_id", "43"),
            ("attempt", "2"),
            ("commit", "b" * 40),
            ("result", "failure"),
            ("locks", {}),
            ("sources", {}),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.win.config_for(dict(self.batch, **{key: value}), self.plan)

    def test_refuse_missing_member(self):
        del self.plan["packages"]["ghrah-observer"]
        with self.assertRaisesRegex(ValueError, "成员不匹配"):
            self.win.config_for(self.batch, self.plan)

    def test_independent_recipe_entries(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp) / "ghrah-observer"
            (repo / "backend/ghrah").mkdir(parents=True)
            (repo / "backend/ghrah/recipe.toml").write_text(
                "[packages.backend]\nrevision=3"
            )
            (repo / "web.toml").write_text("[packages.web]\nrevision=4")
            recipes = {"ghrah-observer": {"backend": "backend", "web": "web.toml"}}
            self.assertEqual(
                self.win.definitions(repo.parent, {"recipes": recipes}),
                {"backend": {"revision": 3}, "web": {"revision": 4}},
            )
            recipes["ghrah-observer"]["web"] = "../outside.toml"
            with self.assertRaisesRegex(ValueError, "越界"):
                self.win.definitions(repo.parent, {"recipes": recipes})
