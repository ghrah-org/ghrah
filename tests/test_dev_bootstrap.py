# SPDX-License-Identifier: Apache-2.0
"""引导入口的工具锁、归档选择与已有安装保护。"""

import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

try:
    from scripts import dev_bootstrap as bootstrap
except ModuleNotFoundError as exc:
    if exc.name not in {"platformdirs", "fcntl"}:
        raise
    bootstrap = None


@unittest.skipUnless(bootstrap, "需要 Linux 和 platformdirs")
class DevBootstrapTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_reuse_only_checked_download_and_extract_selected_member(self):
        archive = self.root / "first.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("tool", b"ok")
            z.writestr("../escape", b"other")
        key = bootstrap.digest(archive)
        archive.rename(self.root / key)
        tools = {"uv": ("https://invalid.invalid/tool.zip", key, "tool")}
        with (
            patch.dict(bootstrap.TOOLS, tools),
            patch.object(bootstrap.subprocess, "run", side_effect=AssertionError),
        ):
            binary = bootstrap.directory(self.root / "bin")
            bootstrap.executable("uv", self.root, binary)
            self.assertEqual((binary / "uv").read_bytes(), b"ok")
            self.assertTrue(os.access(binary / "uv", os.X_OK))
            self.assertFalse((self.root / "escape").exists())

    def test_invalid_download_never_published(self):
        name = "pnpm"
        key = bootstrap.TOOLS[name][1]
        old = self.root / key
        old.write_bytes(b"stale")

        def download(cmd, **kwargs):
            Path(cmd[cmd.index("-o") + 1]).write_bytes(b"bad")

        with (
            patch.object(bootstrap.subprocess, "run", side_effect=download),
            self.assertRaisesRegex(ValueError, "摘要"),
        ):
            bootstrap.fetch(name, self.root)
        self.assertEqual(old.read_bytes(), b"stale")

    def test_reject_links_and_foreign_command(self):
        path = self.root / "cmd"
        path.symlink_to("absent")
        with self.assertRaises(ValueError):
            bootstrap.check_launcher(path, "new")
        with self.assertRaises(ValueError):
            bootstrap.directory(path / "dev")
        own = self.root / "other"
        own.write_text("old")
        with self.assertRaises(ValueError):
            bootstrap.check_launcher(own, "new")
        self.assertEqual(own.read_text(), "old")

    def test_launcher_preserves_arguments_and_prefers_private_tools(self):
        folder = bootstrap.directory(self.root / "工作 目录")
        cli = folder / "ghrah"
        cli.write_text('#!/bin/sh\nprintf "%s\\n" "$PATH" "$@"\n')
        cli.chmod(0o755)
        launcher = self.root / "ghrah-dev"
        text = bootstrap.launcher(cli, folder)
        launcher.write_text(text)
        launcher.chmod(0o755)
        bootstrap.check_launcher(launcher, text)
        actual = subprocess.check_output(
            [launcher, "deploy", "--component", "with space"],
            text=True,
            env={"PATH": "/usr/bin"},
        )
        self.assertEqual(
            actual.splitlines(),
            [str(folder) + ":/usr/bin", "env", "deploy", "--component", "with space"],
        )

        actual = subprocess.check_output(
            [launcher, "ability", "build", "my path", "--check"], text=True
        )
        self.assertEqual(
            actual.splitlines()[1:], ["ability", "build", "my path", "--check"]
        )

    def test_cached_tools_must_match_archive(self):
        archive = self.root / "kit.pyz"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("payload/author.whl", b"data")
        payload = self.root / "payload"
        payload.mkdir()
        wheel = payload / "author.whl"
        wheel.write_bytes(b"data")
        bootstrap.verify_payload(archive, payload)
        wheel.write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "内容已变化"):
            bootstrap.verify_payload(archive, payload)
        (payload / "extra.whl").touch()
        with self.assertRaisesRegex(ValueError, "集合已变化"):
            bootstrap.verify_payload(archive, payload)

    def test_matching_actions_locks(self):
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github/actions/build-tools/action.yml"
        )
        spec = workflow.read_text()
        for name in ("pnpm", "lxc-exec"):
            url, key, _ = bootstrap.TOOLS[name]
            self.assertIn(url, spec)
            self.assertIn(key, spec)
        self.assertIn(bootstrap.MXC_SHA, spec)
