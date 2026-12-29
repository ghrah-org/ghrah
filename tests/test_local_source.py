# SPDX-License-Identifier: Apache-2.0
"""本地源的独立拒绝样本和显式传入真实归档的离线回归。"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts.build import ROOT, sha, write

try:
    from mei.errors import MeiError

    from scripts import local_source as source
except ModuleNotFoundError as exc:
    if exc.name not in {"mei", "ghrah_toolchain", "fcntl"}:
        raise
    source = None

EDITOR = os.getenv("GHRAH_EDITOR_BATCHES")
SETTINGS = os.getenv("GHRAH_SETTINGS_BATCHES")
HANDOFF = os.getenv("GHRAH_LOCAL_HANDOFF")
DEVELOPMENT = os.getenv("GHRAH_DEVELOPMENT_BUILDS")


@unittest.skipUnless(source, "需要已安装 mei 和 ghrah-toolchain 的 Linux 环境")
class StoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.root = self.work / "source"

    def test_refuse_unmanaged_and_link(self):
        self.root.mkdir()
        old = self.root / "index.json"
        old.write_text("legacy")
        with self.assertRaisesRegex(ValueError, "已有目录"), source.writer(self.root):
            self.fail("不得接管旧目录")
        self.assertEqual(old.read_text(), "legacy")
        link = self.work / "link"
        link.symlink_to(self.root)
        with self.assertRaisesRegex(ValueError, "真实目录"), source.writer(link):
            self.fail("不能登记符号链接")

    def test_fail_closed_before_import(self):
        report = self.work / "nightly.json"
        write(report, {"result": "pending"})
        with self.assertRaisesRegex(ValueError, "摘要不符"):
            source.batch.nightly(self.work, "0" * 64)
        with self.assertRaisesRegex(ValueError, "成功"):
            source.batch.nightly(self.work, sha(report))
        with self.assertRaisesRegex(ValueError, "未登记"):
            source.batch.receive(self.work, self.work, "../override", None)

    def test_missing_locked_member(self):
        row = {"sha256": "one", "yanked": False}
        with self.assertRaisesRegex(ValueError, "组合 one.*two"):
            source.check_selection(
                SimpleNamespace(entries=[row]), {"one": {"web": "two"}}
            )


class RealBatches(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.root = self.work / "source"
        self.env = dict(os.environ, MEI_HOME=str(self.work / "home"), UV_OFFLINE="1")
        self.env.pop("MEI_INDEX", None)

    def command(self, *args):
        output = subprocess.check_output(
            [sys.executable, "-B", "-m", *args, "--json"], cwd=ROOT, env=self.env
        )
        return json.loads(output)

    def sync(self):
        data = self.command("mei", "sync", "test", "--select", "ghrah")["data"]
        transfer = data["sources"]["test"]["transfer"]
        self.assertEqual(transfer["network_bytes"], 0)
        return transfer["archive_bytes"]

    def register(self):
        self.command(
            "mei",
            "source",
            "add-directory",
            "test",
            self.root,
            "--target",
            source.EXECUTION,
        )


@unittest.skipUnless(
    source and HANDOFF and DEVELOPMENT,
    "需提供 GHRAH_LOCAL_HANDOFF 和 GHRAH_DEVELOPMENT_BUILDS",
)
class DevelopmentTests(RealBatches):
    def setUp(self):
        super().setUp()
        shutil.copytree(Path(HANDOFF) / "desktop-settings", self.root)
        self.base = source.describe(self.root)["releases"][0]

    def request(self, base, label, number, parts=("web", "service")):
        receipts = [Path(DEVELOPMENT) / label / p / "build.json" for p in parts]
        return SimpleNamespace(
            action="derive",
            source=self.root,
            base=base,
            revision=None,
            development_revision=number,
            replace=[(p, sha(p)) for p in receipts],
        )

    def test_derive_partial_then_complete_and_return_to_release(self):
        def plan(key):
            return source.read(self.root / "releases" / key / source.PLAN)["assembly"]

        base = self.base["sha256"]
        before = plan(base)
        page = self.request(base, "dev1", 1, ("web",))
        first = source.publish(page)
        self.assertEqual(source.publish(page)["status"], "unchanged")
        self.assertEqual(len(first["changes"]["added"]), 2)
        service = self.request(first["default"], "dev1", 2, ("service",))
        second = source.publish(service)
        selected = plan(second["default"])
        self.assertEqual(selected["profile"]["revision"], self.base["revision"])
        self.assertEqual(selected["profile"]["development_revision"], 2)
        self.assertEqual(selected["revision"], 1)
        members = {p["id"]: p for p in selected["lock"]["members"]}
        changed = {"agentconf-settings-web", "ghrah-agentconf-client"}
        for pin in before["lock"]["members"]:
            after = members[pin["id"]]
            if pin["id"] in changed:
                self.assertEqual(after["development_revision"], 1)
                self.assertEqual(after["revision"], pin["revision"])
            else:
                self.assertEqual(after, pin)
        index = source.Index.load(self.root)
        profile = source.profiles(index)[second["default"]]
        for rule in profile["requires"]:
            self.assertEqual(
                rule.get("development_revision"),
                members[rule["id"]].get("development_revision"),
            )
        final = self.request(second["default"], "simulated-r6", None)
        final.revision = self.base["revision"] + 1
        official = plan(source.publish(final)["default"])
        self.assertNotIn("development_revision", official["profile"])
        self.assertFalse(
            any("development_revision" in p for p in official["lock"]["members"])
        )

    def test_refuse_unbound_receipt_and_reused_number(self):
        base = self.base["sha256"]
        request = self.request(base, "dev1", 1, ("web",))
        original = sha(self.root / "index.json")
        receipt = request.replace[0][0]
        copied = self.work / "copy"
        shutil.copytree(receipt.parent, copied)
        for number in (None, 0, 2):
            record = source.read(receipt)
            if number is None:
                del record["development_revision"]
            else:
                record["development_revision"] = number
            path = copied / "build.json"
            write(path, record)
            request.replace = [(path, sha(path))]
            with self.assertRaisesRegex(
                (ValueError, MeiError), "development_revision|开发修订"
            ):
                source.publish(request)
            self.assertEqual(sha(self.root / "index.json"), original)
        request = self.request(base, "dev1", None)
        request.revision = self.base["revision"] + 1
        with self.assertRaisesRegex(ValueError, "开发组合"):
            source.publish(request)
        first = source.publish(self.request(base, "dev1", 1))
        with self.assertRaisesRegex(ValueError, "开发序号必须递增"):
            source.publish(self.request(first["default"], "dev2", 1))
        self.assertEqual(sha(self.root / "index.json"), first["index_sha256"])


@unittest.skipUnless(
    source and EDITOR, "需 GHRAH_EDITOR_BATCHES 指向 r21、r22 上级目录"
)
class EditorTests(RealBatches):
    def args(self, revision):
        return SimpleNamespace(
            action="import",
            batch=Path(EDITOR) / f"r{revision}",
            sample=f"editor-{revision}",
            source=self.root,
            manifest_sha256=None,
        )

    def test_same_registration_and_parallel_writers(self):
        self.assertEqual(source.publish(self.args(21))["packages"], 12)
        self.register()
        self.assertEqual(self.sync(), 1472014)
        args = self.args(22)
        cmd = [
            sys.executable,
            "-B",
            "-m",
            "scripts.local_source",
            "import",
            "--source",
            self.root,
            "--batch",
            args.batch,
            "--sample",
            args.sample,
            "--json",
        ]
        workers = [
            subprocess.Popen(cmd, cwd=ROOT, env=self.env, stdout=subprocess.PIPE)
            for _ in range(2)
        ]
        results = [json.loads(p.communicate(timeout=60)[0])["status"] for p in workers]
        self.assertCountEqual(results, ["published", "unchanged"])
        self.assertEqual(self.sync(), 9886)
        self.assertEqual(self.sync(), 0)
        self.assertEqual(len(list((self.root / "pool").iterdir())), 14)
        self.assertEqual(len(source.describe(self.root)["history"]), 2)
        self.assertEqual(source.publish(self.args(21))["status"], "unchanged")

    def test_interrupt_before_and_after_commit(self):
        source.publish(self.args(21))
        before = source.describe(self.root)
        with (
            patch.object(source, "activate", side_effect=InterruptedError),
            self.assertRaises(InterruptedError),
        ):
            source.publish(self.args(22))
        self.assertEqual(source.describe(self.root), before)
        activate = source.activate

        def lost_reply(*args):
            activate(*args)
            raise InterruptedError

        with (
            patch.object(source, "activate", lost_reply),
            self.assertRaises(InterruptedError),
        ):
            source.publish(self.args(22))
        self.assertEqual(source.publish(self.args(22))["status"], "unchanged")
        self.assertEqual(source.describe(self.root)["packages"], 14)

    def test_yank_requires_coherent_default_and_preserves_history(self):
        first = source.publish(self.args(21))
        new = source.publish(self.args(22))
        request = SimpleNamespace(
            action="yank", source=self.root, reason="回归测试", archive=[new["default"]]
        )
        with self.assertRaisesRegex(ValueError, "混选.*text-editor"):
            source.publish(request)
        self.assertEqual(sha(self.root / "index.json"), new["index_sha256"])
        request.archive = new["changes"]["added"]
        self.assertEqual(source.publish(request)["default"], first["default"])
        self.assertEqual(source.publish(request)["status"], "unchanged")
        self.assertTrue(source.publish(self.args(22))["yanked"])
        summary = source.describe(self.root)
        self.assertEqual(summary["history"][0]["reason"], request.reason)
        self.assertEqual(len(list((self.root / "pool").iterdir())), 14)

    def test_reject_corrupt_plan_missing_blob_and_symlink(self):
        args = self.args(21)
        copy = self.work / "input"
        shutil.copytree(args.batch, copy)
        args.batch = copy
        plan = copy / "release/runtime-plan.json"
        original = plan.read_bytes()
        plan.write_bytes(original + b" ")
        with self.assertRaisesRegex(ValueError, "摘要不符"):
            source.publish(args)
        plan.write_bytes(original)
        archive = next((copy / "index/pool").iterdir())
        saved = archive.rename(self.work / "original")
        with self.assertRaisesRegex(ValueError, archive.stem):
            source.publish(args)
        archive.symlink_to(saved)
        with self.assertRaisesRegex(ValueError, "普通文件"):
            source.publish(args)
        self.assertFalse((self.root / "index.json").exists())

    def test_detect_damage_to_old_evidence(self):
        old = source.publish(self.args(21))
        folder = self.root / "releases" / old["default"]
        (folder / "origin.json").rename(folder / "missing")
        with self.assertRaisesRegex(ValueError, "普通文件"):
            source.publish(self.args(22))
        self.assertEqual(sha(self.root / "index.json"), old["index_sha256"])

    def test_lost_pointer_does_not_reset_history(self):
        source.publish(self.args(21))
        (self.root / "index.json").rename(self.work / "saved")
        with self.assertRaisesRegex(ValueError, "活动索引缺失"):
            source.publish(self.args(22))
        self.assertFalse((self.root / "index.json").exists())


@unittest.skipUnless(
    source and SETTINGS, "需 GHRAH_SETTINGS_BATCHES 指向已核验的四批组合"
)
class SettingsTests(RealBatches):
    def args(self, name):
        return SimpleNamespace(
            action="import",
            batch=Path(SETTINGS) / name / "runtime",
            sample="agentconf-" + name,
            source=self.root,
            manifest_sha256=None,
        )

    def test_only_page_and_rebuild_profile(self):
        old = source.publish(self.args("previous"))
        self.register()
        self.sync()
        receipt = Path(SETTINGS) / "release/agentconf-settings-web.build.json"
        request = SimpleNamespace(
            action="derive",
            source=self.root,
            base=old["default"],
            revision=62556603,
            replace=[(receipt, sha(receipt))],
        )
        change = source.publish(request)
        self.assertEqual(len(change["changes"]["added"]), 2)
        self.assertEqual(source.publish(request)["status"], "unchanged")
        self.assertEqual(self.sync(), 38808)
        self.assertEqual(source.publish(self.args("web"))["status"], "unchanged")
        self.assertEqual(
            source.describe(self.root)["releases"][0]["plan_sha256"],
            source.read(source.batch.SAMPLES)["agentconf-web"]["plan_sha256"],
        )

    def test_both_packages_and_relocated_source(self):
        source.publish(self.args("previous"))
        self.register()
        self.sync()
        event = source.publish(self.args("service"))
        self.assertEqual(event["packages"], 14)
        self.assertEqual(self.sync(), 64070)
        self.assertEqual(self.sync(), 0)
        moved = self.work / "交接"
        shutil.copytree(self.root, moved)
        self.assertEqual(source.describe(moved), source.describe(self.root))
        self.env["MEI_HOME"] = str(self.work / "other")
        self.root = moved
        self.register()
        expected = source.Index.load(self.args("service").batch / "index")
        self.assertEqual(self.sync(), sum(row["size"] for row in expected.entries))

    def test_reject_duplicate_identity(self):
        source.publish(self.args("service"))
        before = source.describe(self.root)
        args = self.args("service")
        args.batch = Path(SETTINGS).parent / "service/runtime"
        if not args.batch.exists():
            self.skipTest("无早期同号试构建")
        with self.assertRaisesRegex(ValueError, "摘要不符"):
            source.publish(args)
        with (
            tempfile.TemporaryDirectory() as temp,
            self.assertRaisesRegex(MeiError, "禁止同号重发"),
        ):
            source.prepare(
                source.Index.load(self.root),
                Path(temp),
                list((args.batch / "index/pool").glob("*.ghpkg")),
                [],
            )
        self.assertEqual(source.describe(self.root), before)

    def test_nightly_requires_success_and_matching_receipts(self):
        # 独立临时复制，只演练成功和错件两种输入，不发布为正式 Nightly。
        root = Path(SETTINGS) / "distribution/.build/nightly"
        report = source.read(root / "nightly.json")
        staged = self.work / "simulated"
        candidate = staged / "candidate"
        for name in ("runtime/index", "runtime/release", "locks", "receipts"):
            shutil.copytree(
                root / "candidate" / name,
                candidate / name,
                ignore=shutil.ignore_patterns("packages"),
            )
        shutil.copyfile(root / "candidate/candidate.json", candidate / "candidate.json")
        report["result"] = "success"
        write(staged / "nightly.json", report)
        args = SimpleNamespace(
            action="import",
            source=self.root,
            batch=staged,
            sample=None,
            manifest_sha256=sha(staged / "nightly.json"),
        )
        result = source.publish(args)
        self.assertEqual(
            result["default"], report["verified"]["packages"]["ghrah"]["sha256"]
        )
        (candidate / "receipts/agentconf-settings-web.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "摘要不符"):
            source.publish(args)
        self.assertEqual(sha(self.root / "index.json"), result["index_sha256"])
