"""双平台原生制包的输入、平台与重放约束。"""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import build, split_build
from scripts import native_recipes as native


class NativeRecipesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.commit = "a" * 40
        self.dest = self.root / "part"
        self.archive = self.dest / "archives/demo.ghpkg"
        self.archive.parent.mkdir(parents=True)
        self.archive.write_bytes(b"test")
        self.report = {
            "target": native.WINDOWS,
            "host": native.WINDOWS,
            "source_mode": "commit",
            "sources": {k: {"commit": self.commit} for k in ("recipe", "main")},
            "offline": True,
            "executor": {"name": "wxc-exec"},
            "actions": [{"name": "wheel"}],
            "tools": {"uv": {}},
            "archives": {
                "demo": {
                    "file": self.archive.name,
                    "size": 4,
                    "sha256": build.sha(self.archive),
                }
            },
        }

    def build_windows(self):
        build.write(self.dest / "build.json", self.report)
        return native.build_one(
            self.root,
            self.dest,
            "demo",
            self.commit,
            native.WINDOWS,
            self.root / "wxc-exec.exe",
            {"name": "wxc-exec"},
            {},
        )

    def test_explicit_executor_and_target_leave_nightly_linux_only(self):
        with patch.object(native, "run") as run:
            self.assertEqual(self.build_windows(), self.report)
            command, verify = run.call_args_list
            self.assertEqual(
                command.args[-6:-2],
                (
                    "--target",
                    "windows-x86_64",
                    "--wxc-exec",
                    self.root / "wxc-exec.exe",
                ),
            )
            self.assertEqual(verify.args[-2:], ("verify", self.archive))
        with self.assertRaises(ValueError):
            split_build.verify_part(self.dest, "demo", self.commit, None)

    def test_rejects_wrong_host_executor_source_or_archive(self):
        with patch.object(native, "run"):
            for key, wrong in [
                ("host", native.TARGET),
                ("target", native.TARGET),
                ("offline", False),
                ("executor", {"name": "lxc-exec"}),
                ("source_mode", "development"),
                ("tools", {}),
                ("actions", []),
            ]:
                with (
                    self.subTest(key=key),
                    patch.dict(self.report, {key: wrong}),
                    self.assertRaises(ValueError),
                ):
                    self.build_windows()
            with (
                patch.dict(self.report["sources"]["main"], commit="b" * 40),
                self.assertRaises(ValueError),
            ):
                self.build_windows()
            self.archive.write_bytes(b"fake")
            with self.assertRaises(ValueError):
                self.build_windows()

    def test_disallows_missing_commit_duplicate_or_outside_entry(self):
        pins = {"part": self.commit}
        with patch.object(split_build, "clean"):
            with self.assertRaises(ValueError):
                native.projects(self.root, {}, {"part": {"demo": "."}})
            with self.assertRaises(ValueError):
                native.projects(self.root, pins, {"part": {"demo": ".."}})
            (self.root / "other").mkdir()
            with self.assertRaises(ValueError):
                native.projects(
                    self.root,
                    dict(pins, other=self.commit),
                    {"part": {"demo": "."}, "other": {"demo": "."}},
                )

    def test_repeat_change_stops_before_verified_summary(self):
        args = SimpleNamespace(
            out=self.root / "result",
            target=native.TARGET,
            cache=self.root,
            commits=self.root / "pins",
            sources=self.root,
            prepare=False,
            executor=None,
        )
        build.write(args.commits, {"part": self.commit})
        with (
            patch.object(native, "check_host"),
            patch.object(
                native, "projects", return_value={"demo": ("part", self.root)}
            ),
            patch.object(split_build, "clean"),
            patch.object(
                native,
                "build_one",
                side_effect=[self.report, dict(self.report, tools={})],
            ) as invoke,
            self.assertRaisesRegex(ValueError, "两轮"),
        ):
            native.build(args)
        self.assertEqual(invoke.call_count, 2)
        self.assertEqual(invoke.call_args.args[-1]["UV_OFFLINE"], "1")
        self.assertFalse((args.out / "verified.json").exists())

    def test_linux_pnpm_store_matches_mxc_mount(self):
        env = native.cache_env(self.root, native.TARGET)
        self.assertEqual(
            Path(env["pnpm_config_store_dir"]), Path(env["PNPM_HOME"]) / "store"
        )
