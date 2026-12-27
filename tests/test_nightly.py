"""验证主线选源、锁定批次和历史复建。"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import build, compare_delivery, nightly


class NightlyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.report = self.root / "nightly.json"
        self.enterContext(
            patch.multiple(
                nightly,
                BASE=self.root,
                REPORT=self.report,
                CANDIDATE=self.root / "candidate",
            )
        )
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "NIGHTLY_PREVIOUS": "",
                    "NIGHTLY_MODE": "main",
                    "GITHUB_SHA": "a" * 40,
                    "GITHUB_EVENT_NAME": "schedule",
                    "GITHUB_RUN_ID": "12",
                    "GITHUB_RUN_ATTEMPT": "1",
                    "GITHUB_STEP_SUMMARY": str(self.root / "summary"),
                },
            )
        )

    def test_only_upstream_changed(self):
        head = "b" * 40
        with (
            patch.object(build, "output", side_effect=["a" * 40, ""]),
            patch.object(
                subprocess, "check_output", return_value=f"{head}\trefs/heads/main\n"
            ),
        ):
            batch = nightly.inputs()
            original = batch["baseline_sources"].copy()
            with patch.object(nightly, "inputs", return_value=batch):
                nightly.freeze()
        record = build.read(self.report)
        self.assertEqual(record["sources"], dict.fromkeys(original, head))
        self.assertEqual(record["observations"]["mei"]["state"], "main")
        self.assertEqual(record["observations"]["mei"]["head"], head)

    def test_unavailable_is_not_unchanged(self):
        with patch.object(
            subprocess, "check_output", side_effect=subprocess.TimeoutExpired("git", 30)
        ):
            self.assertEqual(
                nightly.observe("mei", "main", "a" * 40)["state"], "unavailable"
            )

    def test_attempt_cannot_reuse_previous_receipt(self):
        batch = dict(nightly.inputs(), result="pending")
        build.write(self.report, batch)
        with (
            patch.dict(os.environ, GITHUB_RUN_ATTEMPT="2"),
            patch.object(sys, "argv", ["nightly", "finish"]),
            self.assertRaisesRegex(ValueError, "尝试次数"),
        ):
            nightly.main()
        self.assertEqual(build.read(self.report), batch)

    def test_failed_build_never_releases_an_installer(self):
        with patch.dict(os.environ, NIGHTLY_STEP="linux"):
            nightly.finish(dict(nightly.inputs(), observations={}), "failure")
        record = build.read(self.report)
        self.assertEqual(record["result"], "failure")
        self.assertNotIn("installer_sha256", record)
        self.assertEqual(record["failed_step"], "linux")

    def test_final_check_detects_replacement(self):
        batch = dict(nightly.inputs(), verified={"candidate_sha256": "a" * 64})
        with (
            patch.object(nightly, "check", return_value={"candidate_sha256": "b" * 64}),
            self.assertRaisesRegex(ValueError, "受验批次"),
        ):
            nightly.finish(batch, "success")
        self.assertEqual(build.read(self.report)["result"], "failure")

    def test_reject_unreviewed_member_lock(self):
        batch = nightly.inputs()
        batch["sources"] = batch["baseline_sources"]
        profile = {key: batch[key] for key in ("version", "revision", "target")}
        profile["id"] = "ghrah"
        build.write(
            self.root / "candidate.json",
            {
                "distribution": {"commit": batch["commit"], "dirty": False},
                "sources": batch["baseline_sources"],
                "profile": profile,
            },
        )
        release = self.root / "runtime/release"
        release.mkdir(parents=True)
        build.write(release / "runtime-plan.json", {"assembly": {"profile": profile}})
        build.write(release / "distribution-lock.json", {})
        (self.root / "locks").mkdir()
        for lock in nightly.split_build.LOCKS:
            (self.root / "locks" / lock.name).write_bytes(lock.read_bytes())
        with self.assertRaisesRegex(ValueError, "组合锁"):
            nightly.check(batch, self.root)

    def test_delivery_must_match_reviewed_receipt_and_package_identity(self):
        package = self.root / "test.ghpkg"
        package.write_bytes(b"new")
        receipt = self.root / "receipt.json"
        item = {
            "file": package.name,
            "size": 3,
            "sha256": build.sha(package),
            "version": "1",
            "revision": 2,
            "requires": [],
        }
        build.write(
            receipt,
            {
                "schema": 1,
                "source": "b" * 40,
                "source_mode": "commit",
                "target": build.TARGET,
                "packages": {"test": item},
            },
        )
        baseline = {"test": dict(item, revision=1, sha256="0" * 64)}
        digest = build.sha(receipt)

        def compare():
            return compare_delivery.compare(baseline, self.root, digest, ["test"])

        self.assertTrue(compare()["packages"]["test"]["changed"])
        baseline["test"]["revision"] = 2
        with self.assertRaisesRegex(ValueError, "不同字节"):
            compare()
        package.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "独立归档"):
            compare()
        receipt.write_text("{}")
        with self.assertRaisesRegex(ValueError, "回执摘要"):
            compare()


class SplitTests(unittest.TestCase):
    def test_all_ten_members_and_host_have_independent_sources(self):
        config = nightly.selection()["policy"]
        self.assertEqual(
            set(config["sources"]),
            {
                "ghrah-kernel",
                "ghrah-service-manager",
                "ghrah-core",
                "ghrah-observer",
                "ghrah-agent",
                "ghrah-agentconf-client",
                "mei",
                "ghrah-toolchain",
            },
        )
        self.assertEqual(sum(map(len, config["recipes"].values())), 10)
        self.assertIn("ghrah-observer-backend", config["recipes"]["ghrah-observer"])
        for filename in (
            ".github/workflows/nightly.yml",
            ".github/actions/nightly/run.sh",
            "scripts/nightly.py",
            "scripts/split_build.py",
            "scripts/simulate-nightly.sh",
        ):
            code = (build.ROOT / filename).read_text()
            self.assertNotIn("ghrah-monorepo", code)
            self.assertNotIn("scripts/ci.py", code)
            self.assertNotIn("uses: ./.github/actions/packages", code)

    def test_local_checkout_uses_only_locked_repositories(self):
        config = nightly.selection()["policy"]
        with patch.object(build, "checkout") as checkout:
            nightly.split_build.sources(Path("/out"), config, "/repos")
        self.assertEqual(
            [call.args for call in checkout.call_args_list],
            [
                (Path("/repos") / name, Path("/out") / name, sha)
                for name, sha in config["sources"].items()
            ],
        )

    def test_refuse_duplicate_owner_missing_repo_and_external_recipe(self):
        config = nightly.selection()["policy"]
        config["recipes"]["ghrah-agent"]["ghrah-core"] = "."
        with self.assertRaisesRegex(ValueError, "成员重复"):
            nightly.split_build.validate(config)
        del config["recipes"]["ghrah-agent"]["ghrah-core"]
        config["recipes"]["ghrah-agent"]["ghrah-subject"] = "../old"
        with self.assertRaisesRegex(ValueError, "配方路径"):
            nightly.split_build.validate(config)
        del config["sources"]["ghrah-kernel"]
        with self.assertRaisesRegex(ValueError, "配方归属"):
            nightly.split_build.validate(config)

    def test_refuse_other_recipe_commit_and_unreviewed_archive(self):
        record = {
            "source_mode": "commit",
            "target": build.TARGET,
            "sources": {"main": {"commit": "a" * 40}, "recipe": {"commit": "b" * 40}},
            "archives": {"ghrah-core": {"sha256": "0" * 64}},
        }
        verify = nightly.split_build.verify_record
        with self.assertRaisesRegex(ValueError, "来源"):
            verify(record, "ghrah-core", "a" * 40, "0" * 64)
        record["sources"]["recipe"]["commit"] = "a" * 40
        with self.assertRaisesRegex(ValueError, "摘要"):
            verify(record, "ghrah-core", "a" * 40, "1" * 64)
