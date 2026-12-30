# SPDX-License-Identifier: Apache-2.0
"""按目录源历史给组合和成员分别分号，已有桌面样本验证真实提交。"""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

try:
    from mei.errors import MeiError

    from scripts import local_source, repo_derive
except ModuleNotFoundError as exc:
    if exc.name not in {"mei", "mei.entity.revision", "ghrah_toolchain", "fcntl"}:
        raise
    repo_derive = None

HANDOFF = os.getenv("GHRAH_LOCAL_HANDOFF")
WEB = "agentconf-settings-web"


@unittest.skipUnless(repo_derive, "需要支持开发修订的 mei 和工具链")
class RevisionTests(unittest.TestCase):
    def setUp(self):
        self.pin = {
            "id": WEB,
            "version": "1.0.0",
            "target": "linux-x86_64",
            "revision": 5,
        }

    def test_executor_target_before_selection(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            args = SimpleNamespace(
                source=root, lxc_exec=None, wxc_exec=root / "wxc-exec.exe"
            )
            with (
                patch.object(repo_derive, "TARGET", "linux-x86_64"),
                self.assertRaisesRegex(ValueError, "本机执行器"),
            ):
                repo_derive.derive(args)
            args.wxc_exec = Path("wxc-exec.exe")
            with (
                patch.object(repo_derive, "TARGET", "windows-x86_64"),
                self.assertRaisesRegex(ValueError, "绝对路径"),
            ):
                repo_derive.derive(args)

    def test_native_executor_receipt(self):
        from mei.recipe_wxc import executor_receipt

        from scripts import local_batch

        target = "windows-x86_64"
        record = {
            "host": target,
            "target": target,
            "actions": ["build"],
            "executor": executor_receipt(),
        }
        with patch.object(local_batch, "TARGET", target):
            local_batch.check_executor(record, WEB)
            for change in (
                {"host": "linux-x86_64-gnu"},
                {"executor": None},
                {"executor": dict(record["executor"], sha256="0" * 64)},
            ):
                with self.assertRaisesRegex(ValueError, "原生构建回执"):
                    local_batch.check_executor(dict(record, **change), WEB)

    def test_numbers_are_per_identity_and_never_reuse_withdrawals(self):
        rows = [
            self.pin,
            dict(self.pin, revision=4, development_revision=200),
            dict(self.pin, id="other", development_revision=90),
            dict(self.pin, target="windows-x86_64", development_revision=80),
            dict(self.pin, version="0.9.0", development_revision=70),
            dict(self.pin, development_revision=10, yanked=True),
            dict(self.pin, development_revision=2),
        ]
        self.assertEqual(
            repo_derive.next_identity(self.pin, rows),
            dict(self.pin, development_revision=11),
        )

    def test_exhaustion_or_newer_history_blocks_allocation(self):
        for row in (
            dict(self.pin, development_revision=2147483647),
            dict(self.pin, revision=6, yanked=True),
        ):
            with self.assertRaises((MeiError, ValueError)):
                repo_derive.next_identity(self.pin, [self.pin, row])


@unittest.skipUnless(repo_derive and HANDOFF, "需 GHRAH_LOCAL_HANDOFF 桌面交接目录")
class DeriveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.source = root / "source"
        shutil.copytree(Path(HANDOFF) / "desktop-settings", self.source)
        self.web = root / "component/web"
        (self.web / "ghrah").mkdir(parents=True)
        self.recipe = self.web / "ghrah/recipe.toml"
        self.recipe.write_text(
            """kind="packaging"
schema=3
targets=["linux-x86_64"]
[sources.main]
kind="local"
path="."
include=["connections.js"]
[[stage]]
from="main/connections.js"
to="web/agentconf/connections.js"
[packages.agentconf-settings-web]
version="0.3.0-alpha.0"
revision=5
summary="测试页面"
license="Apache-2.0"
maintainers=["test"]
files=[{path="web/agentconf/",export="agentconf",format="web-assets",members=["connections.js"]}]
"""
        )
        (self.web / "connections.js").write_text("/* local */")
        self.args = SimpleNamespace(
            source=self.source,
            component=self.web.parent,
            package=[WEB],
            dry_run=False,
            base=None,
            lxc_exec=None,
        )
        self.before = local_source.describe(self.source)

    def test_dry_run_build_repeat_and_stale_parent(self):
        self.args.dry_run = True
        with patch.object(repo_derive, "build_recipe", side_effect=AssertionError):
            preview = repo_derive.derive(self.args)
        self.assertEqual(preview["status"], "planned")
        self.assertEqual(local_source.describe(self.source), self.before)
        self.args.dry_run = False
        first = repo_derive.derive(self.args)
        self.assertEqual(first["status"], "published")
        self.assertEqual(first["profile"]["development_revision"], 1)
        self.assertEqual(first["members"][WEB]["after"]["development_revision"], 1)
        now = local_source.describe(self.source)
        self.assertEqual(now["packages"], self.before["packages"] + 2)
        self.assertEqual(repo_derive.derive(self.args)["status"], "unchanged")
        self.args.base = self.before["default"]
        with self.assertRaisesRegex(ValueError, "指定基线"):
            repo_derive.derive(self.args)
        self.assertEqual(local_source.describe(self.source), now)

    def test_failed_second_recipe_does_not_publish_first(self):
        self.args.package.append("ghrah-agentconf-client")
        dest = self.web.parent / "ghrah"
        dest.mkdir()
        (dest / "recipe.toml").write_text(
            self.recipe.read_text().replace(WEB, "ghrah-agentconf-client")
        )
        with self.assertRaisesRegex(MeiError, "connections.js"):
            repo_derive.derive(self.args)
        self.assertEqual(local_source.describe(self.source), self.before)

    def test_trial_infers_siblings_from_root_output(self):
        dest = self.web.parent / "ghrah"
        dest.mkdir()
        (dest / "recipe.toml").write_text(
            self.recipe.read_text().replace(WEB, "ghrah-agentconf-client")
        )
        self.args.package = []
        self.args.dry_run = True
        self.assertEqual(
            set(repo_derive.derive(self.args)["members"]), {"ghrah-agentconf-client"}
        )
        self.args.trial = True
        self.assertEqual(
            set(repo_derive.derive(self.args)["members"]),
            {WEB, "ghrah-agentconf-client"},
        )
        self.args.package = [WEB]
        self.assertEqual(set(repo_derive.derive(self.args)["members"]), {WEB})

    def test_trial_builds_next_recipe_against_current_base_only(self):
        text = self.recipe.read_text().replace("revision=5", "revision=6")
        self.recipe.write_text(text)
        with self.assertRaisesRegex(ValueError, "配方与基线不符"):
            repo_derive.derive(self.args)
        self.args.trial = True
        report = repo_derive.derive(self.args)
        item = report["members"][WEB]
        self.assertEqual(item["recipe_revision"], 6)
        self.assertEqual(item["after"]["revision"], 5)
        self.assertEqual(item["after"]["development_revision"], 1)
        self.assertEqual(self.recipe.read_text(), text)
        self.assertEqual(repo_derive.derive(self.args)["status"], "unchanged")
        for bad in ("revision=4", "revision=7"):
            self.recipe.write_text(text.replace("revision=6", bad))
            with self.assertRaisesRegex(ValueError, "配方与基线不符"):
                repo_derive.derive(self.args)

    def test_concurrent_change_at_commit(self):
        # 模拟第一位开发者选好序号后、提交前，另一位已先写入。
        publish = local_source.publish

        def race(request, **kwargs):
            publish(request)
            return publish(request, **kwargs)

        with (
            patch.object(local_source, "publish", race),
            self.assertRaisesRegex(ValueError, "制包期间"),
        ):
            repo_derive.derive(self.args)
        after = local_source.describe(self.source)
        self.assertEqual(len(after["history"]), len(self.before["history"]) + 1)

    def test_invalid_selection_rejected_before_build(self):
        with patch.object(repo_derive, "build_recipe", side_effect=AssertionError):
            for packages in ([WEB, WEB], ["nonexistent"], [WEB, "ghrah-core"]):
                self.args.package = packages
                with self.assertRaises(ValueError):
                    repo_derive.derive(self.args)
            self.args.package = []
            self.args.component = self.web
            self.recipe.write_text(
                self.recipe.read_text().replace("revision=5", "revision=9")
            )
            with self.assertRaisesRegex(ValueError, "配方与基线不符"):
                repo_derive.derive(self.args)
        self.assertEqual(local_source.describe(self.source), self.before)
