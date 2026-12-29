# SPDX-License-Identifier: Apache-2.0
"""核对预览有效期、身份绑定、撤回及离线缓存边界。"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.build import write

try:
    from scripts import local_upgrade as upgrade
    from scripts.local_source import describe
    from tests.verify_local_source_upgrade import Trial
except ModuleNotFoundError as exc:
    if exc.name not in {"mei", "ghrah_toolchain", "fcntl"}:
        raise
    upgrade = None

HANDOFF = os.getenv("GHRAH_LOCAL_HANDOFF")


@unittest.skipUnless(upgrade, "需要 Linux 发行工具")
class PreviewTests(unittest.TestCase):
    def test_deadline_cannot_be_extended(self):
        end = 100 + upgrade.LIFETIME
        doc = {"created": 100, "expires": end}
        with patch.object(upgrade.time, "time", return_value=100) as clock:
            upgrade.check_time(doc)
            with self.assertRaisesRegex(ValueError, "过期"):
                upgrade.check_time({**doc, "expires": end + 1})
            for instant in (99, end):
                clock.return_value = instant
                with self.assertRaisesRegex(ValueError, "过期"):
                    upgrade.check_time(doc)

    def test_tampered_preview_or_different_client(self):
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.dict(os.environ, MEI_HOME=temp),
        ):
            path = Path(temp) / "saved.json"
            doc = {
                "kind": "local-upgrade",
                "schema": 1,
                "mei_home": temp,
                "archives": [],
            }
            doc["sha256"] = upgrade.checksum(doc)
            write(path, doc)
            self.assertEqual(upgrade.load_preview(path)["archives"], [])
            with (
                patch.dict(os.environ, MEI_HOME=temp + "/other"),
                self.assertRaisesRegex(ValueError, "管理目录"),
            ):
                upgrade.load_preview(path)
            write(path, {**doc, "archives": ["other"]})
            with self.assertRaisesRegex(ValueError, "文件发生变化"):
                upgrade.load_preview(path)

    def test_compare_replayed_identity_not_space_estimate(self):
        saved = dict.fromkeys(upgrade.BOUND, "original")
        upgrade.compare(saved, {**saved, "space_bytes": {"data_copy": 1024}})
        for key in (
            "baseline",
            "candidate",
            "source_sha256",
            "configuration",
            "service_contract_sha256",
            "previous_good",
            "changes",
            "rollback",
            "requires_stop",
        ):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                upgrade.compare(saved, {**saved, key: "changed"})


@unittest.skipUnless(upgrade and HANDOFF, "需 GHRAH_LOCAL_HANDOFF 指向离线交接目录")
class UpgradeTests(unittest.TestCase):
    def test_refuse_drift_before_staging(self):
        with tempfile.TemporaryDirectory() as temp:
            handoff = Path(HANDOFF).resolve()
            work = Path(temp) / "trial"
            trial = Trial(work, handoff)
            info = describe(handoff / "editor")
            target = info["releases"][0]
            trial.install(handoff / "editor", info)
            (work / "next.json").replace(trial.source / "index.json")
            current = trial.instance / "current"
            old = current.resolve(strict=True)
            path = work / "update.json"
            args = ("preview", "--instance", "trial", "--source", trial.source, "--out")
            trial.cli(*args, trial.instance / "forbidden.json", error="请将预览保存")
            preview = trial.cli(*args, path)
            self.assertEqual(preview["cache"]["bytes"], 9886)
            trial.cli(
                "fetch", "--preview", path, client="unregistered", error="管理目录变化"
            )
            other = work / "other.json"
            trial.prepare(other, target["sha256"], "unregistered")
            trial.cli("fetch", "--preview", other, client="unregistered", error="登记")
            apply = ("apply", "--preview", path, "--operation")
            trial.cli(*apply, "", error="操作号")
            config = trial.instance / "distro.toml"
            raw = config.read_bytes()
            config.write_bytes(raw + b"# changed\n")
            trial.cli(*apply, "changed", error="配置")
            config.write_bytes(raw)
            archives = [
                s
                for key in info["history"][0]["changes"]["added"]
                for s in ("--archive", key)
            ]
            trial.cli(
                "yank", "--source", trial.source, "--reason", "测试撤回", *archives
            )
            trial.cli(*apply, "yanked", error="重新预览")
            trial.cli(
                *args,
                work / "withdrawn.json",
                "--profile",
                target["sha256"],
                error="已撤回",
            )
            self.assertEqual(current.resolve(), old)
            self.assertFalse((trial.instance / ".local-updates").exists())
            self.assertFalse((trial.instance / "forbidden.json").exists())
