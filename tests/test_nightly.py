"""验证主线选源、锁定批次和历史复建。"""

import datetime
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

    def test_schedule_is_independent_of_release_tags(self):
        events = (
            (build.ROOT / ".github/workflows/nightly.yml")
            .read_text()
            .split("permissions:", 1)[0]
        )
        self.assertIn("cron: '39 19 * * *'", events)
        self.assertIn("workflow_dispatch:", events)
        self.assertNotIn("push:", events)
        self.assertNotIn("tags:", events)

    def test_only_the_frozen_heads_are_checked_out(self):
        heads = dict.fromkeys(nightly.inputs()["baseline_sources"], "b" * 40)
        with (
            patch.object(build, "output", side_effect=["a" * 40, ""]),
            patch.object(
                nightly, "observe", return_value={"head": "b" * 40, "state": "main"}
            ),
        ):
            nightly.freeze()
        snapshot = self.root / "snapshot.json"
        with (
            patch.dict(
                os.environ,
                NIGHTLY_SNAPSHOT_SHA256=build.sha(snapshot),
                NIGHTLY_REPOS="/repos",
            ),
            patch.object(sys, "argv", ["nightly", "sources"]),
            patch.object(nightly.split_build, "sources") as checkout,
            patch.object(nightly, "observe") as observe,
        ):
            nightly.main()
            self.assertEqual(checkout.call_args.args[1]["sources"], heads)
            observe.assert_not_called()
            altered = build.read(self.report)
            altered["sources"]["mei"] = "c" * 40
            build.write(self.report, altered)
            with self.assertRaisesRegex(ValueError, "来源快照"):
                nightly.main()

    def test_main_missing_stops_at_freeze(self):
        with (
            patch.dict(os.environ, NIGHTLY_STEP="freeze"),
            patch.object(build, "output", side_effect=["a" * 40, ""]),
            patch.object(nightly, "observe", return_value={"state": "unavailable"}),
            self.assertRaisesRegex(ValueError, "无法读取"),
        ):
            nightly.freeze()
        failure = build.read(self.report)
        self.assertEqual(failure["failed_step"], "freeze")
        self.assertEqual(failure["sources"], {})

    def test_retry_uses_first_heads_and_not_current_main(self):
        batch = nightly.inputs()
        first = dict(
            batch,
            sources=dict.fromkeys(batch["baseline_sources"], "b" * 40),
            observations={k: {"head": "b" * 40} for k in batch["baseline_sources"]},
            linux_revision=30000000,
            date="2026-12-28",
            serial=30000000,
        )
        build.write(self.report, first)
        batch["attempt"] = "2"
        with (
            patch.dict(os.environ, NIGHTLY_RETRY=str(self.report)),
            patch.object(nightly, "observe") as observe,
        ):
            nightly.resolve(batch)
            observe.assert_not_called()
            self.assertEqual(batch["sources"], first["sources"])
            self.assertEqual(batch["serial"], first["serial"])
            self.assertEqual(batch["date"], first["date"])
            self.report.unlink()
            with self.assertRaisesRegex(ValueError, "新运行"):
                nightly.resolve(batch)
            observe.assert_not_called()
            build.write(self.report, dict(first, serial=30000002))
            with self.assertRaisesRegex(ValueError, "首次运行"):
                nightly.resolve(batch)
            del first["sources"]["mei"]
            build.write(self.report, first)
            with self.assertRaisesRegex(ValueError, "首次运行"):
                nightly.resolve(batch)

    def test_history_reuses_revision_and_rejects_changed_bytes(self):
        ledger = nightly.history.load_history(None)
        now = datetime.datetime(2026, 12, 27, tzinfo=datetime.UTC)
        serial = nightly.history.serial(now, ledger, local=True)
        self.assertLessEqual(serial, 2147483647)
        self.assertNotEqual(serial, nightly.history.serial(now, ledger, local=False))
        first = nightly.history.allocate(ledger, "ghrah", ["a"], serial)
        next_serial = nightly.history.serial(now, ledger, local=True)
        self.assertEqual(
            nightly.history.allocate(ledger, "ghrah", ["a"], next_serial), first
        )
        self.assertGreater(
            nightly.history.allocate(ledger, "ghrah", ["b"], next_serial), first
        )
        original = {"version": "1", "revision": 2, "sha256": "a" * 64}
        nightly.history.remember(ledger, "member", original)
        with self.assertRaisesRegex(ValueError, "不同字节"):
            nightly.history.remember(ledger, "member", dict(original, sha256="b" * 64))

    def test_pinned_replay_is_local_only(self):
        with patch.dict(os.environ, NIGHTLY_MODE="r31"):
            with self.assertRaisesRegex(ValueError, "仅在本地"):
                nightly.inputs()
            with patch.dict(os.environ, GITHUB_EVENT_NAME="local"):
                batch = dict(nightly.inputs(), sources={}, observations={})
                nightly.resolve(batch)
                self.assertEqual(batch["sources"], batch["baseline_sources"])

    def test_unavailable_is_not_unchanged(self):
        with patch.object(
            subprocess, "check_output", side_effect=subprocess.TimeoutExpired("git", 30)
        ):
            self.assertEqual(nightly.observe("mei", "main")["state"], "unavailable")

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
    def test_linux_build_selects_target_for_multi_target_recipe(self):
        split = nightly.split_build
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict(os.environ),
            patch.object(split.platform, "machine", return_value="x86_64"),
            patch.object(sys, "platform", "linux"),
            patch.object(build, "copy_wheels"),
            patch.object(split, "bootstrap", return_value=sys.executable),
            patch.object(split, "run", side_effect=StopIteration) as run,
        ):
            work = Path(folder).resolve()
            (work / "ghrah-core").mkdir()
            config = {
                "python": split.platform.python_version(),
                "recipes": {"ghrah-core": {"ghrah-core": "."}},
            }
            with self.assertRaises(StopIteration):
                split.packages(work, config, work / "wheels", {})
            args = run.call_args.args
            self.assertEqual(args[4:7], ("mei", "recipe", "build"))
            self.assertEqual(args[args.index("--target") + 1], "linux-x86_64")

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
            "scripts/nightly_windows.py",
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
