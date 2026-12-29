# SPDX-License-Identifier: Apache-2.0
"""GitHub 本地建源与主版桌面发行的边界。"""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import split_build
from scripts.build import ROOT

try:
    from scripts import repo_create as create
except ModuleNotFoundError as exc:
    if exc.name not in {"mei", "ghrah_toolchain", "fcntl"}:
        raise
    create = None


@unittest.skipUnless(create, "需要已安装 mei 和 ghrah-toolchain 的 Linux 环境")
class RepoCreateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        for lock in split_build.LOCKS:
            dest = self.work / "ghrah" / lock.relative_to(ROOT)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(lock, dest)

    def freeze(self, include=()):
        with (
            patch.object(create, "checkout", return_value="a" * 40) as fetch,
            patch.object(create.platform, "python_version", return_value="3.15.2"),
        ):
            batch = create.freeze(self.work, include)
            names = [call.args[1] for call in fetch.call_args_list]
            self.assertEqual(names[0], "ghrah")
            self.assertCountEqual(
                names[1:], [*batch["sources"], *batch["optional_sources"]]
            )
            return batch

    def test_optional_separate_from_main(self):
        base = self.freeze()
        full = self.freeze(["text-editor"])
        self.assertEqual(base["sources"], full["sources"])
        self.assertEqual(base["optional"], {})
        self.assertEqual(full["optional"], {"text-editor": "ghrah-text-editor"})
        self.assertEqual(full["optional_sources"], {"ghrah-text-editor": "a" * 40})
        self.assertNotIn("ghrah-text-editor", full["policy"]["sources"])

    def test_remote_lock_is_checked_before_component_fetch(self):
        lock = self.work / "ghrah" / split_build.MEMBERS.relative_to(ROOT)
        lock.write_bytes(lock.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "组合锁"):
            self.freeze()

    def test_invalid_source_name(self):
        with self.assertRaisesRegex(ValueError, "仓库名"):
            create.checkout(self.work, "../other")

    def test_unverified_commit_is_never_checked_out(self):
        with (
            patch.object(create.subprocess, "run"),
            patch.object(create.build, "output", return_value="b" * 40),
            patch.object(
                create.build, "run", side_effect=[None, ValueError("签名")]
            ) as run,
            self.assertRaisesRegex(ValueError, "签名"),
        ):
            create.checkout(self.work, "example")
        self.assertEqual(run.call_args.args[:2], ("git", "verify-commit"))

    def test_package_build_skips_native_and_uses_remote_locks(self):
        batch = self.freeze()
        dist = self.work / "ghrah"
        with (
            patch.object(split_build, "warm") as warm,
            patch.object(split_build, "packages", return_value=123) as packages,
            patch.object(split_build, "clean"),
            patch.object(create.nightly, "check") as check,
        ):
            create.assemble(self.work, batch, None)
            warm.assert_called_once_with(
                self.work,
                wheel_lock=dist / create.build.WHEELS.relative_to(ROOT),
                desktop=False,
            )
            self.assertEqual(packages.call_args.kwargs["distribution"], dist)
            self.assertEqual(packages.call_args.args[1]["sources"], batch["sources"])
            self.assertEqual(batch["revision"], 123)
            check.assert_called_once_with(batch, self.work / "candidate")
            warm.reset_mock()
            create.assemble(self.work, batch, self.work / "cached")
            warm.assert_not_called()
